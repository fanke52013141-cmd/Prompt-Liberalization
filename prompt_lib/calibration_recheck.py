"""Optional pointwise judge reliability checks. Never grants severity admission."""
import json

from prompt_core.calibration import calibration_decision
from .core import BizError, canonical_hash
from .dataset_policy import calibration_groups


def evidence_hash(db, pid, rubric_id, build_refs, audit_refs):
    """Bind the human labels, frozen output and visible inputs, not just their IDs."""
    material = []
    with db._lock:
        groups = calibration_groups(db._conn, pid, build_refs + audit_refs)
        for oid in build_refs + audit_refs:
            row = db.one(
                "SELECT a.id AS annotation,a.rubric_id,a.scores_json,a.project_id,a.gold_status,a.source,a.side,"
                "o.id,o.text,o.status,i.runtime_input_json,i.evaluation_only_json,i.source_group_id "
                "FROM annotations a JOIN outputs o ON o.id=a.output_id JOIN dataset_items i ON o.item_id=i.id "
                "WHERE o.id=? AND a.gold_status IN ('human_verified','adjudicated') "
                "AND a.source!='human_severity' ORDER BY a.created_at DESC,a.rowid DESC LIMIT 1", (oid,))
            if (row is None or row["rubric_id"] != rubric_id or row["project_id"] != pid
                    or (row["source"] == "human" and row["side"] not in ("A", "B"))
                    or row["status"] != "ok" or not (row["text"] or "").strip()):
                raise BizError("BLIND_GOLD_INVALID", "盲评复判须使用同项目同标准下已核验的完整输出", status=422)
            material.append(canonical_hash({"group": groups[oid], "example": dict(row)}))
    return canonical_hash({"build": build_refs, "audit": audit_refs, "material": material})


def preflight(audit, dims, policy, confirmed):
    expected = len(audit) * 2
    if type(confirmed) is not int or confirmed != expected:
        raise BizError("BLIND_RECHECK_CONFIRMATION_REQUIRED",
                       f"盲评复判至多额外调用 {expected} 次，请确认调用数再执行", status=422)
    if len(audit) < policy["min_groups"]:
        raise BizError("AUDIT_SUPPORT_LOW", "审计独立来源数未达到冻结门槛，未发出请求", status=422)
    for name in dims:
        scores = [row["human"].get(name) for row in audit]
        if (any(type(h) is not int or not 0 <= h <= 3 for h in scores)
                or 0 not in scores or 3 not in scores):
            raise BizError("BLIND_CONTROL_REQUIRED",
                           f"维度「{name}」须有完整人工金标及 0 分、3 分正负对照，未发出请求", status=422)


def audit_hash(metrics):
    return canonical_hash({"audit": metrics["audit"], "binding": metrics["evaluator_binding"],
                           "evidence": metrics["blind_evidence_hash"],
                           "policy": metrics["executed_model_config"]["calibration_policy"]})


def valid_blind_evidence(db, judge, metrics):
    """Legacy ordinal audits remain legacy; they never inherit a recheck claim."""
    policy = json.loads(judge["model_config_json"]).get("calibration_policy") or {}
    executed = metrics.get("executed_model_config", {}).get("calibration_policy") or {}
    if "blind_recheck" not in policy and "blind_recheck" not in executed:
        return "blind_evidence_hash" not in metrics and "blind_recheck" not in (metrics.get("audit") or {})
    if policy != executed or not calibration_decision(metrics["audit"], policy)["eligible"]:
        return False
    live_hash = evidence_hash(db, judge["project_id"], judge["rubric_id"],
                              json.loads(judge["build_refs_json"]), json.loads(judge["audit_refs_json"]))
    if live_hash != metrics.get("blind_evidence_hash"):
        return False
    return db.one("SELECT 1 FROM audit_log WHERE action='judge.blind_calibration' "
                  "AND target=? AND payload_hash=?", (judge["id"], audit_hash(metrics))) is not None
