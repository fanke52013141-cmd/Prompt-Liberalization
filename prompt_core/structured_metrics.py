"""Strict, local extraction metrics. V1 supports a closed, flat JSON object only."""
import json
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import isfinite


def _number(value):
    return type(value) is int or (type(value) in (float, Decimal) and isfinite(value))


def _decimal(text):
    # Parsing via float would silently turn 9007199254740993.0 into 9007199254740992.
    # Keep text precision while rejecting exponents outside finite JSON interoperability.
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("invalid JSON number") from exc
    if not -324 <= value.adjusted() <= 308 or not isfinite(value):
        raise ValueError("number outside supported range")
    return value


def _same(a, b, tolerance=0):
    # bool is a subclass of int; binary floating point is not a decimal tolerance.
    if _number(a) and _number(b):
        return abs(Fraction(str(a)) - Fraction(str(b))) <= Fraction(str(tolerance))
    return type(a) is type(b) and a == b


def _fits(value, kind):
    if isinstance(kind, list):
        return any(_fits(value, item) for item in kind)
    return {"number": _number(value), "integer": type(value) is int,
            "string": isinstance(value, str), "boolean": type(value) is bool,
            "null": value is None}[kind]


def _valid(value, spec):
    return _fits(value, spec["type"]) and (
        "enum" not in spec or any(_same(value, member) for member in spec["enum"]))


def _names(names, allowed):
    return (isinstance(names, list) and all(isinstance(k, str) and k in allowed for k in names)
            and len(set(names)) == len(names))


def validate_structured_config(config):
    schema = config.get("schema")
    if (not isinstance(schema, dict) or schema.get("type") != "object"
            or set(schema) - {"type", "properties", "required", "additionalProperties"}
            or schema.get("additionalProperties") is not False):
        raise ValueError("structured requires a closed object schema (additionalProperties=false)")
    fields = schema.get("properties")
    if (not isinstance(fields, dict) or not fields
            or any(not isinstance(name, str) or not name.strip() for name in fields)
            or not _names(schema.get("required"), fields)
            or not _names(config.get("critical_fields", []), fields)):
        raise ValueError("invalid structured fields, required or critical_fields")
    tolerances = config.get("tolerances", {})
    if not isinstance(tolerances, dict) or set(tolerances) - set(fields):
        raise ValueError("tolerances must be keyed by declared numeric fields")
    for name, spec in fields.items():
        if not isinstance(spec, dict) or set(spec) - {"type", "enum"}:
            raise ValueError("unsupported field schema: " + name)
        kind = spec.get("type")
        base = kind
        if isinstance(kind, list):
            if len(kind) != 2 or kind.count("null") != 1:
                raise ValueError("only a scalar or a nullable scalar is supported: " + name)
            base = next(t for t in kind if t != "null")
        if base not in ("string", "boolean", "number", "integer"):
            raise ValueError("unsupported field type: " + name)
        if "enum" in spec:
            values = spec["enum"]
            if (not isinstance(values, list) or not values
                    or any(not _fits(v, kind) or any(_same(v, old) for old in values[:i])
                           for i, v in enumerate(values))):
                raise ValueError("enum must have unique typed values: " + name)
        if name in tolerances:
            if base not in ("integer", "number") or not _number(tolerances[name]) or tolerances[name] < 0:
                raise ValueError("tolerance must be a finite non-negative absolute number: " + name)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ambiguous JSON key")
        result[key] = value
    return result


def _object(value):
    try:
        if isinstance(value, str):
            value = json.loads(value, object_pairs_hook=_unique, parse_float=_decimal)
    except (ValueError, RecursionError, OverflowError):
        return None
    return value if isinstance(value, dict) else None


def _conforms(obj, schema):
    fields = schema["properties"]
    return (obj is not None and set(schema["required"]) <= obj.keys() <= fields.keys()
            and all(_valid(value, fields[key]) for key, value in obj.items()))


def evaluate_structured(output, reference, config):
    schema = config["schema"]
    gold = _object(reference)
    if not _conforms(gold, schema):
        return {"status": "unknown", "usable": None, "error": "invalid_reference"}
    parsed = _object(output) if isinstance(output, str) else None
    valid = _conforms(parsed, schema)
    obj = parsed or {}
    fields = {}
    critical = False
    for key, spec in schema["properties"].items():
        if key not in gold and key not in obj:
            continue  # omission on both sides is not a matched field
        present = key in obj
        typed = present and _valid(obj[key], spec)
        invented = present and obj[key] is not None and gold.get(key) is None
        matched = typed and key in gold and _same(obj[key], gold[key], config.get("tolerances", {}).get(key, 0))
        fields[key] = {"matched": matched, "missing": not present, "invented": invented,
                       "invalid": present and not typed}
        if not matched and key in config.get("critical_fields", []):
            critical = True
    # Malformed JSON cannot establish that a critical value was not invented.
    critical = critical or (parsed is None and bool(config.get("critical_fields")))
    return {"status": "ok" if valid else "format_failure",
            "usable": valid and all(field["matched"] for field in fields.values()),
            "critical_error": critical, "schema_valid": valid,
            "extra_field_count": len(obj.keys() - schema["properties"].keys()), "fields": fields}


def structured_summary(known, config):
    fields = {}
    for name in config["schema"]["properties"]:
        rows = [r["fields"][name] for r in known if name in r["fields"]]
        totals = {k: sum(row[k] for row in rows) for k in ("matched", "missing", "invented", "invalid")}
        fields[name] = {**totals, "support": len(rows),
                        "accuracy": totals["matched"] / len(rows) if rows else None}
    support = sum(field["support"] for field in fields.values())
    matched = sum(field["matched"] for field in fields.values())
    return {"schema_valid_rate": sum(r["schema_valid"] for r in known) / len(known) if known else None,
            "field_accuracy": matched / support if support else None,
            "extra_field_count": sum(r["extra_field_count"] for r in known), "per_field": fields}
