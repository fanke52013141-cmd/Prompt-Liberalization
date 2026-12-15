"""Deterministic task metrics with explicit invalid, missing, and hard-risk cases."""
from copy import deepcopy

from .structured_metrics import evaluate_structured, structured_summary, validate_structured_config


def validate_metric_config(config):
    if not isinstance(config, dict) or config.get("type") not in ("exact_match", "classification", "structured"):
        raise ValueError("unsupported metric")
    kind = config["type"]
    if "reference_field" in config and (
            not isinstance(config["reference_field"], str) or not config["reference_field"].strip()):
        raise ValueError("reference_field must be a nonempty evaluation-only key")
    if "strip" in config and type(config["strip"]) is not bool:
        raise ValueError("strip must be an explicit boolean")
    if kind == "classification":
        labels = config.get("labels")
        if (not isinstance(labels, list) or len(labels) < 2
                or any(not isinstance(x, str) or not x.strip() for x in labels)
                or len(set(labels)) != len(labels)
                or (config.get("strip") and any(x != x.strip() for x in labels))):
            raise ValueError("classification requires unique explicit labels")
        average = config.get("average")
        if average not in ("macro", "micro", "binary"):
            raise ValueError("classification requires explicit averaging")
        if average == "binary" and config.get("positive_class") not in labels:
            raise ValueError("binary metrics require positive_class")
        critical = config.get("critical_labels", [])
        if (not isinstance(critical, list) or any(x not in labels for x in critical)
                or len(set(critical)) != len(critical)):
            raise ValueError("critical_labels must be unique declared labels")
    if kind == "structured":
        validate_structured_config(config)
    supported = {"type", "reference_field"} | {
        "structured": {"schema", "critical_fields", "tolerances"},
        "classification": {"strip", "labels", "average", "positive_class", "critical_labels"},
        "exact_match": {"strip"},
    }[kind]
    if set(config) - supported:
        raise ValueError("unsupported metric option")
    return deepcopy(config)


def evaluate_metric(output, reference, config):
    validate_metric_config(config)
    kind = config["type"]
    if reference is None:
        return {"status": "unknown", "usable": None, "error": "missing_reference"}
    if kind == "structured":
        return evaluate_structured(output, reference, config)
    if not isinstance(output, str) or not isinstance(reference, str):
        if kind == "classification" and not isinstance(reference, str):
            return {"status": "unknown", "usable": None, "error": "invalid_reference"}
        raise ValueError("output and reference must be strings")
    if config.get("strip", False):
        output, reference = output.strip(), reference.strip()
    if kind == "classification":
        labels = config["labels"]
        if reference not in labels:
            return {"status": "unknown", "usable": None, "error": "invalid_reference"}
        critical = config.get("critical_labels", [])
        return {"status": "ok" if output in labels else "format_failure", "usable": output == reference,
                "prediction": output if output in labels else None, "reference": reference,
                "critical_error": output != reference and (output in critical or reference in critical)}
    return {"status": "ok", "usable": output == reference, "prediction": output, "reference": reference}


def metric_for_output(output, evaluation_only, config, *, generation_ok=True):
    """Never allow failed generations to match an empty gold value."""
    reference = (evaluation_only or {}).get(config["reference_field"])
    row = evaluate_metric(output if generation_ok else "", reference, config)
    if not generation_ok:
        row["generation_failed"] = True
        if row["status"] != "unknown":
            row.update(status="generation_failure", usable=False)
    return row


def apply_metric_veto(reviewed_side, result):
    """Intersect human and objective evidence; neither can upgrade the other."""
    side = dict(reviewed_side)
    if result["usable"] is None:
        side["usable"] = None
    elif not result["usable"]:
        side["usable"] = False
    if result.get("critical_error") is True:
        side["severe"] = True
    if side.get("severe") is True:
        side["usable"] = False
    return side


def _overview(results, known):
    return {"total": len(results), "known": len(known), "unknown": len(results) - len(known),
            "accuracy": sum(row["usable"] for row in known) / len(known) if known else None,
            "format_failures": sum(r["status"] == "format_failure" for r in known),
            "generation_failures": sum(bool(r.get("generation_failed")) for r in results),
            "critical_errors": sum(r.get("critical_error") is True for r in known)}


def classification_summary(results, labels, *, average, positive_class=None):
    validate_metric_config({"type": "classification", "labels": labels,
                            "average": average, "positive_class": positive_class})
    known = [r for r in results if r["status"] != "unknown"]
    # Rows are gold labels, columns are predictions; no reserved label needed for malformed output.
    matrix = {gold: dict.fromkeys(labels, 0) for gold in labels}
    invalid = dict.fromkeys(labels, 0)
    for row in known:
        gold, prediction = row["reference"], row.get("prediction")
        if prediction in matrix:
            matrix[gold][prediction] += 1
        else:
            invalid[gold] += 1
    counts = {}
    for label in labels:
        tp = matrix[label][label]
        fp = sum(row[label] for row in matrix.values()) - tp
        fn = sum(matrix[label].values()) + invalid[label] - tp
        counts[label] = {"tp": tp, "fp": fp, "fn": fn, "support": tp + fn,
                         "precision": tp / (tp + fp) if tp + fp else None,
                         "recall": tp / (tp + fn) if tp + fn else None,
                         "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None}
    macro = (sum(m["f1"] for m in counts.values()) / len(labels)
             if all(m["f1"] is not None for m in counts.values()) else None)
    if average == "binary":
        f1 = counts[positive_class]["f1"]
    elif average == "macro":
        f1 = macro
    else:
        tp = sum(m["tp"] for m in counts.values())
        denom = sum(2 * m["tp"] + m["fp"] + m["fn"] for m in counts.values())
        f1 = 2 * tp / denom if denom else None
    return {**_overview(results, known), "average": average, "positive_class": positive_class,
            "f1": f1, "macro_f1": macro, "per_class": counts,
            "confusion_matrix": matrix, "invalid_by_class": invalid}


def summarize_metric(results, config):
    """Only aggregate evidence leaves the evaluator; never include per-row reference data."""
    if not config or config["type"] == "exact_match":
        return None
    if config["type"] == "classification":
        summary = classification_summary(results, config["labels"], average=config["average"],
                                         positive_class=config.get("positive_class"))
    else:
        known = [row for row in results if row["status"] != "unknown"]
        summary = {**_overview(results, known), **structured_summary(known, config)}
    return {"type": config["type"], **summary}
