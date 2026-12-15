"""Seeded greedy coverage sampling; labels describe observations, not causes."""
import random


def sample_reflection(items, limit, seed):
    if type(limit) is not int or limit < 1:
        raise ValueError("reflection limit must be a positive integer")
    # Low-level sampler also describes technical observations for diagnostic
    # callers; partition_reflection prefilters the optimiser path to real errors.
    pool = sorted(items, key=lambda item: item["item_id"])
    random.Random(seed).shuffle(pool)
    def labels(item):
        result = {"dimension:" + str(k) for k, v in item.get("dims", {}).items()
                  if type(v) is int and v <= 1}
        diagnostic = item.get("diagnosis")
        if isinstance(diagnostic, dict):
            for row in diagnostic.get("field_errors", ()):
                if isinstance(row, dict) and row.get("error") in _FIELD_CODES:
                    result.add(f"field:{row.get('field')}:{row['error']}")
            for code in diagnostic.get("error_types", ()):
                if code in ("format_failure", "extra_field", "classification_mismatch", "exact_mismatch"):
                    result.add("metric:" + code)
        if item.get("severe") is True:
            result.add("severe_observed")
        if item.get("gen_status") != "ok":
            result.add("generation_failure")
        if item.get("eval_abstain"):
            result.add("evaluation_unknown")
        if item.get("usable") is False:
            result.add("unusable")
        return result
    remaining = [item for item in pool if labels(item)]
    selected, covered = [], set()
    while remaining and len(selected) < limit:
        best = max(remaining, key=lambda item: len(labels(item) - covered))
        selected.append(best)
        covered.update(labels(best))
        remaining.remove(best)
    return selected, {"seed": seed, "item_ids": [item["item_id"] for item in selected],
                      "covered_labels": sorted(covered), "eligible_count": sum(bool(labels(item)) for item in pool),
                      "sampling": "seeded_error_coverage", "causal_claim": False}


# This partition is used for optimisation, not for recomputing the task metric.
# For instance generation failure may count against usability, but is not
# evidence that changing the text would fix the request.
STATES = ("pass", "fail", "unknown", "provider_error", "human_conflict")
_FIELD_CODES = ("missing", "invalid", "invented", "mismatch")
_PROVIDER_ERRORS = ("NETWORK", "TIMEOUT", "AUTH_FAILED", "RATE_LIMITED", "CONFIG_INVALID",
                    "PARAM_UNSUPPORTED", "PROVIDER_HTTP", "INVALID_RESPONSE", "UNKNOWN",
                    "AUTH", "RATE_LIMIT", "generation_failure")


def observation_state(item, feedback=()):
    """Classify a single *development* observation; never infer from a scalar zero."""
    # Once excluded, a persisted row must not become a positive if a caller
    # omits the feedback mapping while repacking it.
    if item.get("observation_state") in ("unknown", "provider_error", "human_conflict"):
        return item["observation_state"]
    if item.get("gen_status") != "ok" or item.get("eval_error") in _PROVIDER_ERRORS:
        return "provider_error"
    if item.get("eval_abstain", False) is not False or type(item.get("usable")) is not bool:
        return "unknown"
    if item["usable"] is False or item.get("severe") is True:
        return "fail"
    # Honour the frozen protocol's usable threshold, not a hardcoded score cut.
    if any(fb.get("status") == "confirmed_error" and fb.get("severity") == "severe"
           and ("item_id" not in fb or fb["item_id"] == item.get("item_id"))
           for fb in feedback):
        return "human_conflict"
    return "pass"


def partition_reflection(items, fb_by_item, *, limit=5, seed=20260927):
    """Reserve positives as constraints and route disagreements to human review."""
    groups = {state: [] for state in STATES}
    for item in sorted(items, key=lambda it: it["item_id"]):
        feedback = fb_by_item.get(item["item_id"], ())
        groups[observation_state(item, feedback)].append(item)
    failures, audit = sample_reflection(groups["fail"], limit, seed)
    audit.update(state_counts={state: len(group) for state, group in groups.items()},
                 review_item_ids=[item["item_id"] for item in groups["human_conflict"]],
                 protected_item_ids=[item["item_id"] for item in groups["pass"][:3]])
    return failures, groups["pass"][:3], audit


def safe_metric_diagnostics(metric, config):
    """Project a local metric into field names + fixed observation codes only.

    The whitelist comes from the frozen metric, never keys supplied by a model.
    A second pass may receive this projection instead of the raw metric. Rebuild
    it, including ordering, rather than trusting even apparently clean records.
    """
    if not isinstance(metric, dict) or not isinstance(config, dict):
        return {}
    if (metric.get("status", "ok") not in ("ok", "format_failure")
            or metric.get("usable", False) is not False or metric.get("generation_failed")):
        return {}
    kind = config.get("type")
    if kind not in ("structured", "classification", "exact_match"):
        return {}
    previous = metric.get("error_types")
    # Never let an unverified prior annotation overrule a raw local measurement.
    raw = "fields" in metric or "prediction" in metric
    previous = previous if not raw and isinstance(previous, list) else []
    errors = []
    if metric.get("status") == "format_failure" or "format_failure" in previous:
        errors.append("format_failure")
    result = {}
    if kind == "structured":
        schema = config.get("schema")
        names = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(names, dict):
            return {}
        extra = metric.get("extra_field_count")
        if (type(extra) is int and extra > 0) or "extra_field" in previous:
            errors.append("extra_field")  # unexpected keys may themselves carry private data
        fields, prior = metric.get("fields"), metric.get("field_errors")
        fields = fields if isinstance(fields, dict) else {}
        codes = _FIELD_CODES
        seen = {(row["field"], row["error"]) for row in (prior if not raw and isinstance(prior, list) else ())
                if isinstance(row, dict) and isinstance(row.get("field"), str)
                and row["field"] in names and row.get("error") in codes}
        for name in names:
            row = fields.get(name)
            if not isinstance(row, dict) or row.get("matched") is not False:
                continue
            reasons = [code for code in codes[:-1] if row.get(code) is True]
            seen.update((name, code) for code in (reasons or ["mismatch"]))
        if seen:
            result["field_errors"] = [{"field": name, "error": code} for name in names
                                      for code in codes if (name, code) in seen]
    elif not errors:
        code = "classification_mismatch" if kind == "classification" else "exact_mismatch"
        if metric.get("usable") is False or code in previous:
            errors.append(code)
    if errors:
        result["error_types"] = errors
    return result
