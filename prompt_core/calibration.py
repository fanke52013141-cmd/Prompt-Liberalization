"""Explicit audit gates; completing an audit never implies reliability."""
def calibration_decision(audit, policy):
    required = ("min_groups", "min_exact_rate", "max_abstain_rate")
    if not isinstance(policy, dict) or any(k not in policy for k in required):
        return {"eligible": False, "reasons": ["POLICY_NOT_FROZEN"]}
    n = audit.get("n", 0)
    if type(n) is not int or n < 0:
        return {"eligible": False, "reasons": ["AUDIT_INVALID"]}
    reasons = []
    if type(policy["min_groups"]) is not int or policy["min_groups"] < 5:
        return {"eligible": False, "reasons": ["POLICY_INVALID"]}
    for key in required[1:]:
        if type(policy[key]) not in (int, float) or not 0 <= policy[key] <= 1:
            return {"eligible": False, "reasons": ["POLICY_INVALID"]}
    if "blind_recheck" in policy and not valid_recheck_policy(policy["blind_recheck"]):
        return {"eligible": False, "reasons": ["POLICY_INVALID"]}
    if n < policy["min_groups"]:
        reasons.append("AUDIT_SUPPORT_LOW")
    dimensions = audit.get("per_dim", {})
    if not dimensions:
        reasons.append("DIMENSIONS_MISSING")
    for name, metric in dimensions.items():
        if any(type(metric.get(key, 0)) is not int or not 0 <= metric.get(key, 0) <= n
               for key in ("n", "abstain")):
            reasons.append("METRIC_INVALID:" + name)
            continue
        if metric.get("exact_rate", 0) is None or type(metric.get("exact_rate", 0)) not in (int, float) or not 0 <= metric.get("exact_rate", 0) <= 1:
            reasons.append("METRIC_INVALID:" + name)
            continue
        if metric.get("n", 0) + metric.get("abstain", 0) != n:
            reasons.append("GOLD_COVERAGE:" + name)
        # Historical audits expose a rounded rate. Use integral counts when present.
        exact = metric.get("exact_rate", 0)
        if "exact" in metric:
            if type(metric["exact"]) is not int or not 0 <= metric["exact"] <= metric.get("n", 0):
                reasons.append("METRIC_INVALID:" + name)
                continue
            exact = metric["exact"] / max(1, metric["n"])
        if not metric.get("n") or exact < policy["min_exact_rate"]:
            reasons.append("AGREEMENT_LOW:" + name)
        if metric.get("abstain", 0) / max(1, n) > policy["max_abstain_rate"]:
            reasons.append("ABSTENTION_HIGH:" + name)
    if "blind_recheck" in policy:
        reasons.extend(_recheck_reasons(audit.get("blind_recheck"), n, dimensions, policy["blind_recheck"]))
    return {"eligible": not reasons, "reasons": reasons,
            "scope": "ordinal_score_agreement_only",
            "severe_admission": False,
            "note": "维度0分不是严重问题金标；严重风险验收仍需独立人工核验。"}


_RECHECK_KEYS = {"min_repeat_agreement", "min_order_agreement", "min_control_recall"}


def valid_recheck_policy(policy):
    return (isinstance(policy, dict) and set(policy) == _RECHECK_KEYS
            and all(type(v) in (float, int) and 0 < v <= 1 for v in policy.values()))


def _recheck_reasons(report, n, dimensions, policy):
    if (not isinstance(report, dict) or report.get("n") != n or not dimensions
            or not isinstance(report.get("per_dim"), dict)
            or set(report["per_dim"]) != set(dimensions)):
        return ["BLIND_RECHECK_MISSING"]
    reasons = []
    for dim in dimensions:
        result = report["per_dim"][dim]
        if not isinstance(result, dict):
            reasons.append("BLIND_RECHECK_INVALID:" + dim)
            continue
        for key, threshold in (("repeat_agreement", "min_repeat_agreement"),
                               ("order_agreement", "min_order_agreement"),
                               ("positive_recall", "min_control_recall"),
                               ("negative_recall", "min_control_recall")):
            actual = result.get(key)
            if type(actual) not in (float, int) or not policy[threshold] <= actual <= 1:
                reasons.append(key.upper() + "_LOW:" + dim)
        controls = [result.get(prefix + "_support") for prefix in ("positive", "negative")]
        if any(type(value) is not int or value < 1 for value in controls) or sum(controls) > n:
            reasons.append("BLIND_CONTROL_MISSING:" + dim)
    return reasons


def assess_blind_reliability(rows, dims, policy):
    """One vote per independent audit group. Abstentions are not agreement.

    Rechecks are pointwise: same payload repeated, then the reference/output
    blocks exchanged. They do not estimate a pairwise preference win rate.
    Both controls must match verified human extremes in all three judgments.
    """
    if not valid_recheck_policy(policy):
        raise ValueError("invalid blind_recheck policy")
    report = {"n": len(rows), "per_dim": {}, "order_test": "reference_output_swap",
              "extra_judgments": 2 * len(rows)}
    for dim in dims:
        repeat = order = 0
        support = {0: 0, 3: 0}
        correct = {0: 0, 3: 0}
        for row in rows:
            def score(key):
                value = row[key].get(dim)
                return value if type(value) is int and 0 <= value <= 3 else None
            human, first, again, swapped = (score(k) for k in ("human", "first", "repeat", "swapped"))
            repeat += first is not None and first == again
            order += first is not None and first == swapped
            if human in support:
                support[human] += 1
                correct[human] += first == again == swapped == human
        report["per_dim"][dim] = {
            "repeat_agreement": repeat / len(rows) if rows else None,
            "order_agreement": order / len(rows) if rows else None,
            "positive_support": support[3], "negative_support": support[0],
            "positive_recall": correct[3] / support[3] if support[3] else None,
            "negative_recall": correct[0] / support[0] if support[0] else None}
    report["reasons"] = _recheck_reasons(report, len(rows), dims, policy)
    report["eligible"] = not report["reasons"]
    return report
