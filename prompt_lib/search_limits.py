"""Frozen dispatch guards. Search attempts are distinct from GEPA metric calls.

Run these inside the ledger's IMMEDIATE transaction before allocating an attempt.
The wall-clock deadline is never reset on pause, crash or resume. A reserved
attempt counts even if a response is lost; receipt replays never reserve again.
"""
from datetime import datetime, timezone
import json
import math

from .core import BizError


def validate_limits(options, errors, *, protocol=False):
    strategy = options.get("strategy", "reflection")
    limits = {
        "max_rounds": (1 if strategy == "gepa" else 0, 10000),
        "max_candidates": (0, 10000),
        "stall_rounds": (1, 10000),
        "timeout_seconds": (1, 604800),
        "max_model_calls": (1, 1000000),
        "dev_sample_size": (1, 1000000),
        "length_limit_chars": (1, 1000000),
    }
    for field, (low, high) in limits.items():
        if field in options and not (type(options[field]) is int and low <= options[field] <= high):
            errors["optimization." + field] = f"须为 {low} 至 {high} 之间的整数"
    if "target_score" in options and options["target_score"] is not None:
        target = options["target_score"]
        ceiling = 1 if protocol or strategy == "gepa" else 3
        if type(target) not in (int, float) or not 0 <= target <= ceiling or not math.isfinite(target):
            errors["optimization.target_score"] = f"目标分须为 0 至 {ceiling} 的有限数值"


def check_deadline(options, created_at):
    timeout = options.get("timeout_seconds")
    if timeout is not None:
        started = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if (datetime.now(timezone.utc) - started).total_seconds() >= timeout:
            raise BizError("SEARCH_TIMEOUT", "搜索期限已到，停止新请求；在途请求仍按实际结果入账。", status=409)


def check_search_deadline(conn, run_id):
    """Check immutable wall-clock and physical-attempt caps under the dispatch lock."""
    run = conn.execute("SELECT snapshot_json,created_at FROM runs WHERE id=?", (run_id,)).fetchone()
    if run is None:  # independent audit or other non-experiment ledger
        return
    options = json.loads(run["snapshot_json"]).get("optimization") or {}
    check_deadline(options, run["created_at"])
    cap = options.get("max_model_calls")
    if cap is not None:
        used = conn.execute("SELECT COUNT(*) FROM ledger WHERE run_id=? AND phase='search'",
                            (run_id,)).fetchone()[0]
        if used >= cap:
            raise BizError("SEARCH_CALL_LIMIT", f"已达到搜索模型请求上限 {cap} 次（含重试）；未派发新请求。", status=409)


def reached_target(result, target):
    """Do not promote proxy zeroes, unknowns, or a disputed case into a target."""
    return (target is not None and result.get("quality_n", 0) > 0
            and result["quality_n"] == len(result.get("items") or ())
            and not result.get("severe") and result.get("quality_score") is not None
            and result["quality_score"] >= target)


def model_usage(db, run_id, options):
    by_role = dict.fromkeys(("generation", "evaluation", "optimizer"), 0)
    by_role.update({r["role"]: r["n"] for r in db.query(
        "SELECT role,COUNT(*) n FROM ledger WHERE run_id=? AND phase='search' GROUP BY role", (run_id,))})
    return {"model_calls_by_role": by_role, "model_calls": sum(by_role.values()),
            "max_model_calls": options.get("max_model_calls")}


def search_usage(db, run_id, options):
    data = model_usage(db, run_id, options)
    if options.get("strategy") == "gepa":
        # One read snapshot: current progress events and receipts commit together.
        history = db.one(
            "WITH counts AS (SELECT "
            "(SELECT COUNT(*) FROM gepa_metric_receipts WHERE run_id=?) AS receipts, "
            "(SELECT payload_json FROM run_events WHERE run_id=? AND type='gepa_completed' "
            "ORDER BY seq DESC LIMIT 1) AS completed_json) "
            "SELECT *, CASE WHEN receipts=0 THEN "
            "(SELECT COUNT(*) FROM run_events WHERE run_id=? AND type='gepa_evaluation') "
            "ELSE 0 END AS events FROM counts", (run_id, run_id, run_id))
        count, source = history["receipts"], "receipts"
        completed = json.loads(history["completed_json"] or "{}")
        old_count = completed.get("metric_calls")
        # Legacy interrupted runs recorded events but never produced an SDK total.
        # The event counter could restart at 1. Count persisted events, not MAX(count).
        # Historical evidence is for display only, never a new dispatch/replay receipt.
        if not count:
            if type(old_count) is int and old_count >= 0:
                count, source = old_count, "legacy_summary"
            elif history["events"]:
                count, source = history["events"], "legacy_events"
        data.update(metric_call_limit=options.get("gepa_max_metric_calls", 40), metric_calls=count,
                    metric_calls_source=source, search_stop_reason=completed.get("search_stop_reason"),
                    rounds=completed.get("rounds"), reflection_minibatch_size=completed.get("reflection_minibatch_size"))
    return data
