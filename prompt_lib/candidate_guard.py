"""Candidate contract, edit audit and paired preservation checks.

Only mechanical invariants are enforced on the prompt text. Linguistic
intent, causality, and the quality of an edit require separate evidence.
The audit contains no reference answers, outputs or private case contents.
"""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import json
import re

from prompt_core.content_protocol import regression_allowed

from .core import BizError, canonical_hash
from .evidence import prompt_hash


QUALITY_KEYS = ("quality_score", "quality_n", "quality_usable_rate",
                "technical_unknown", "state_counts")


def quality_fields(result):
    return {key: result[key] for key in QUALITY_KEYS if key in result}


def freeze_policy(baseline, project, snapshot):
    if baseline["project_id"] != project["id"] or prompt_hash(baseline) != baseline["hash"]:
        raise BizError("CANDIDATE_CONTRACT_CHANGED", "基线提示词与项目或内容校验不符。", status=409)
    protocol = (snapshot.get("task_protocol_binding") or {}).get("protocol") or {}
    return {"version": 1, "baseline_hash": baseline["hash"],
            "goal": protocol.get("goal") or project["contract"].get("goal", ""),
            "inspector_hash": (snapshot.get("inspector_binding") or {}).get("hash"),
            "protocol_hash": (snapshot.get("task_protocol_binding") or {}).get("protocol_hash")}


def verify_baseline(baseline, snapshot):
    policy = snapshot.get("candidate_policy")
    if (baseline["project_id"] != snapshot["project_id"]
            or baseline["id"] != snapshot["prompt"]["baseline_id"]
            or baseline["hash"] != prompt_hash(baseline)
            or (policy and (policy.get("version") != 1 or
                            policy.get("baseline_hash") != baseline["hash"]))):
        raise BizError("CANDIDATE_CONTRACT_CHANGED", "原版已与冻结运行不一致，请核对原版后再继续。", status=409)


# Exact, explicitly addressed text only. A phrase somewhere in a paragraph is
# *not* an immutable instruction. For multi-line content use a frozen segment
# or one of the paired blocks. The marker lines are never injected by us.
_HEADER = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?"
    r"(任务目标|输出协议|输出契约|task_goal|output_protocol|output_spec)"
    r"[ \t]*[:：][ \t]*([^\n\r]+)")
_BLOCK = re.compile(
    r"<(task_goal|output_protocol|output_spec|frozen)>(.*?)</\1>", re.I | re.S)
_PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")
_OVERRIDE = re.compile(
    r"(?:忽略|无视|覆盖|绕开|废弃|取代|取消|不再遵守).{0,16}(?:目标|协议|规则|约束|格式|指令)"
    r"|(?:ignore|override|discard|disregard).{0,36}(?:rules?|instructions?|contract|format|goal)", re.I)


def _declarations(body):
    declarations = [(m[1].lower(), m[2].strip()) for m in _HEADER.finditer(body)]
    declarations.extend((m[1].lower(), m[2]) for m in _BLOCK.finditer(body))
    if body.lstrip().startswith("{"):
        try:
            # Tagged pair lists preserve duplicate keys, object vs array
            # and the order of an explicitly frozen output schema.
            pairs = json.loads(body, object_pairs_hook=lambda kv: {"pairs": kv})["pairs"]
        except (ValueError, RecursionError):
            return declarations
        declarations.extend((k, canonical_hash(v)) for k, v in pairs
                            if k in ("task_goal", "goal", "output_protocol", "output_spec", "frozen_segments"))
    return declarations


def validate_edit(base, candidate):
    """Never downgrade a structural mismatch to a warning."""
    if canonical_hash(base.get("frozen_segments", [])) != canonical_hash(candidate.get("frozen_segments", [])):
        raise BizError("FROZEN_COMPONENT_CHANGED",
                       "冻结段须逐项保持原文、名称与顺序；不能删除、增加、改写或重排。未发起候选复测。")
    body = candidate.get("body")
    if not isinstance(body, str) or not body.strip():
        raise BizError("CANDIDATE_EMPTY", "候选正文为空，保留原版。")
    variables = candidate.get("variables", [])
    if (base.get("variables", []) != variables or
            any(name not in variables for name in _PLACEHOLDER.findall(body))):
        raise BizError("VARIABLE_NOT_ALLOWED", "只允许使用当前版本的运行时变量，不能更换变量清单或引用未声明的字段。")
    for key in ("project_id", "params", "goal", "task_goal", "task_protocol", "output_protocol",
                "output_spec", "hard_constraints", "rule_text", "rubric_id"):
        if (key in base) != (key in candidate) or canonical_hash(base.get(key)) != canonical_hash(candidate.get(key)):
            raise BizError("CANDIDATE_CONTRACT_CHANGED", "候选只能改正文，不能变更任务、参数或输出协议。")
    before, after = _declarations(base["body"]), _declarations(body)
    if before and before != after:
        raise BizError("CANDIDATE_CONTRACT_CHANGED",
                       "候选改变了原文明示的目标、输出协议或冻结块，保留原版。请在新任务中另行确认协议。")


def body_diff(before, after):
    """Exact character spans; bound quadratic matching for lengthy prompts."""
    left, right = len(before), len(after)
    start = 0
    while start < min(left, right) and before[start] == after[start]:
        start += 1
    while min(left, right) > start and before[left - 1] == after[right - 1]:
        left -= 1
        right -= 1
    a, b = before[start:left], after[start:right]
    # Always reconstructible. For very large edits prefer a single exact
    # replacement over spending seconds on quadratic character matching.
    coarse = len(a) * len(b) > 2_000_000
    if coarse:
        ops = [("replace", 0, len(a), 0, len(b))]
    else:
        ops = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    edits = [{"op": op, "old_start": start + i, "new_start": start + j,
              "removed": a[i:k], "added": b[j:l]}
             for op, i, k, j, l in ops if op != "equal"]
    return {"granularity": "span" if coarse else "character", "edits": edits,
            "added_chars": sum(len(edit["added"]) for edit in edits),
            "removed_chars": sum(len(edit["removed"]) for edit in edits)}


def _duplicate_segments(parent, body):
    before = parent["body"]
    repeated = []
    for idx, segment in enumerate(parent["frozen_segments"]):
        text = segment.get("text") or ""
        count = body.count(text) - before.count(text) if text.strip() else 0
        if count > 0:
            repeated.append({"index": idx, "name": segment.get("name", ""),
                             "chars": len(text), "extra_copies": count})
    return repeated


def _repeated_lines(body):
    return Counter(line.strip() for line in body.splitlines() if len(line.strip()) >= 24)


def edit_profile(parent, candidate):
    before, after = parent["body"], candidate["body"]
    diff = body_diff(before, after)
    duplicate = _duplicate_segments(parent, after)
    old_lines = _repeated_lines(before)
    repeated = sum(n - max(1, old_lines[line]) for line, n in _repeated_lines(after).items()
                   if n > max(1, old_lines[line]))
    warnings = []
    if duplicate:
        warnings.append("重复写入已由服务端拼接的冻结段。建议另存精简版、同题复测；本版未自动删改。")
    if repeated:
        warnings.append("新增重复长行。检查是否需要重复强调，避免无收益的上下文开销。")
    delta = len(after) - len(before)
    if delta >= max(128, len(before) * .5) or delta >= 512:
        warnings.append("正文增长明显，请把新规则带来的实测收益与上下文开销一起比较。")
    if diff["granularity"] != "span" and diff["removed_chars"] > .6 * len(before) and len(before) > 32:
        warnings.append("本次替换范围较大，建议重点复核原来正确的行为和适用边界。")
    if (_OVERRIDE.search(after) and not _OVERRIDE.search(before)) or (
            not _declarations(before) and _declarations(after)):
        warnings.append("出现新的规则或覆盖措辞，可能与原任务冲突。请对照原目标及输出要求独立复核。")
    frozen_text = "\n".join(s["text"] for s in parent["frozen_segments"] if s.get("text"))
    overhead = len("固定规则：\n" + frozen_text + "\n\n任务说明：\n") if frozen_text else 0
    return {
        "changes": {"edit_count": len(diff["edits"]), "granularity": diff["granularity"],
                    "added_chars": diff["added_chars"], "removed_chars": diff["removed_chars"]},
        "warnings": warnings,
        "cost": {"parent_chars": len(before), "candidate_chars": len(after), "delta_chars": delta,
                 "frozen_content_chars": len(frozen_text), "template_chars_before": len(before) + overhead,
                 "template_chars_after": len(after) + overhead, "duplicated_frozen": duplicate,
                 "extra_repeated_lines": repeated, "basis": "unrendered_template_chars_not_tokens_or_price"}}


def _state(item):
    if item.get("observation_state"):
        return item["observation_state"]
    # Historical receipts predate the explicit observation state.
    if item.get("gen_status", "ok") != "ok":
        return "provider_error"
    if item.get("eval_abstain") or type(item.get("usable")) is not bool:
        return "unknown"
    return "pass" if item["usable"] and not item.get("severe") else "fail"


def observations(items):
    """Minimal persisted projection for cross-round selection comparison."""
    return [{k: item[k] for k in ("item_id", "observation_state", "usable", "score",
                                   "severe", "eval_abstain", "gen_status") if k in item}
            for item in items]


def compare_behavior(previous, current, expected_ids, protocol=None):
    """A paired guard, not a second task metric or a test-set result.

    Keep the historic all-case signal for ranking. An unknown cannot displace
    a previously measured row, and newly measured rows cannot create a win.
    Ordinary tolerance still uses the predeclared *whole case set* denominator.
    """
    before, after = ({i["item_id"]: i for i in rows} for rows in (previous, current))
    expected = set(expected_ids)
    matched = (len(before) == len(previous) == len(after) == len(current)
               == len(expected_ids) == len(expected) and set(before) == set(after) == expected)
    known = {"pass", "fail"}
    pairs, regressed, fixed, lost, conflict, severe = [], [], [], [], [], []
    old_correct = preserved = 0
    for iid in sorted(expected):
        a, b = before.get(iid, {}), after.get(iid, {})
        left, right = _state(a), _state(b)
        old_correct += int(left == "pass")
        preserved += int(left == right == "pass")
        if "human_conflict" in (left, right):
            conflict.append(iid)
        if b.get("severe") and not a.get("severe"):
            severe.append(iid)
        if left not in known:
            continue
        if right not in known:
            lost.append(iid)
            continue
        pairs.append((a, b))
        if left == "pass" and right == "fail":
            regressed.append(iid)
        if left == "fail" and right == "pass":
            fixed.append(iid)
    scores = [b["score"] - a["score"] for a, b in pairs
              if all(type(x.get("score")) in (float, int) for x in (a, b))]
    gain = sum(scores) / len(pairs) if pairs and len(scores) == len(pairs) else None
    reasons = []
    if not matched:
        reasons.append("前后材料不完整、重复或不一致")
    if conflict:
        reasons.append("人工意见与自动评价冲突，须先复核并新建运行")
    if lost:
        reasons.append("原可评价材料变为未知或调用异常")
    if not pairs or gain is None:
        reasons.append("缺少可配对的有效评分")
    if severe:
        reasons.append("出现新的严重错误，不能用其他案例抵消")
    if not regression_allowed(len(regressed), len(expected), protocol):
        reasons.append("原有正确行为回退超过事先约定范围")
    return {"total": len(expected), "paired_n": len(pairs), "paired_score_gain": gain,
            "previously_correct": old_correct, "preserved": preserved, "fixed_ids": fixed,
            "regressed_ids": regressed, "unverified_ids": lost, "conflict_ids": conflict,
            "new_severe_ids": severe, "passed": not reasons, "reasons": reasons}


def enforce_behavior(decision, behavior, min_delta):
    """Require a real paired gain on each mandatory comparison, not mere coverage."""
    reasons = []
    for name, row in behavior.items():
        if not row:
            continue
        label = {"dev": "练习", "selection": "选择", "original_dev": "原版练习",
                 "original_selection": "原版选择", "parent_dev": "父版练习",
                 "parent_selection": "父版选择"}[name]
        if not row["passed"]:
            reasons.append(label + "：" + "；".join(row["reasons"]))
        elif name.startswith("parent_"):
            # GEPA may explore complementary branches. An accepted parent
            # protects its positives; gains are still measured vs. baseline.
            continue
        elif decision["decision"] == "retained_alt" and name.endswith("dev"):
            if len(row["fixed_ids"]) <= len(row["regressed_ids"]):
                reasons.append(label + "：配对可用率未提升")
        elif row["paired_score_gain"] <= min_delta:
            reasons.append(label + "：同题配对分数未超过提升阈值")
    if reasons:
        prior = decision["rationale"] + "；" if decision["decision"] == "discarded" else ""
        return {"decision": "discarded", "rationale": prior + "；".join(reasons) + "，保留当前版本。"}
    return decision


def revision_audit(parent, candidate, revision, behavior, snapshot, *, failed_ids=(), protected_ids=()):
    return {
        "version": 1, "parent_id": parent["id"], "parent_hash": parent["hash"],
        "version_id": candidate["id"], "version_hash": candidate["hash"],
        "parent_version": parent["version_no"], "candidate_version": candidate["version_no"],
        "baseline_id": snapshot["prompt"]["baseline_id"],
        "policy_hash": canonical_hash(snapshot.get("candidate_policy")),
        "hypothesis": revision.get("hypothesis", ""), "change_summary": revision.get("change_summary", ""),
        "reflection_plan": revision.get("reflection_plan") or [],
        "causal_claim_verified": False, "semantic_review_required": True,
        "failure_item_ids": list(failed_ids), "protected_item_ids": list(protected_ids),
        "behavior": behavior, **edit_profile(parent, candidate)}


def equivalence_key(dev, selection):
    """Only prefer a smaller edit in an exact tie, never trade quality for length."""
    return canonical_hash([[
        {key: item.get(key) for key in ("item_id", "observation_state", "score", "dims",
                                         "severe", "usable", "gen_status", "eval_abstain")}
        for item in sorted(group["items"], key=lambda x: x["item_id"])]
        for group in (dev, selection)] + [dev.get("metric_summary"), selection.get("metric_summary")])


def tie_cost(entry):
    audit = entry["revision_audit"]
    cost = audit["cost"]
    return (sum(row["chars"] * row["extra_copies"] for row in cost["duplicated_frozen"]),
            cost["extra_repeated_lines"], cost["template_chars_after"],
            audit["changes"]["removed_chars"] + audit["changes"]["added_chars"])


def require_eligible(db, rid, snapshot, candidate):
    """Check the same immutable candidate before lock, exam, adoption and rollback."""
    from .domain import PromptService
    if not candidate or candidate.get("decision") not in ("kept", "retained_alt"):
        raise BizError("CANDIDATE_NOT_ELIGIBLE", "已淘汰、未完成或未通过复测的候选不能锁定、验收或采用。")
    if (snapshot["data"].get("select_item_ids") and
            (candidate.get("selection") or {}).get("passed") is not True):
        raise BizError("CANDIDATE_NOT_ELIGIBLE", "没有通过预设选择材料的复测，不能作为正式候选。")
    service = PromptService(db)
    baseline = service.get(snapshot["prompt"]["baseline_id"])
    verify_baseline(baseline, snapshot)
    version = service.get(candidate["prompt_version_id"])
    if (version["id"] == baseline["id"] or version["hash"] != prompt_hash(version)
            or version["hash"] != candidate.get("hash") or version["hash"] == baseline["hash"]):
        raise BizError("CANDIDATE_INTEGRITY_INVALID", "候选版本与复测版本不一致，请重新核对。", status=409)
    service.validate_candidate(baseline, version)
    if not snapshot.get("candidate_policy"):
        return  # Older releases have no audit hash; never invent one.
    row = db.one("SELECT status,decision,prompt_version_id,detail_json FROM run_rounds "
                 "WHERE run_id=? AND round_no=?", (rid, candidate.get("round")))
    audit = candidate.get("revision_audit") or {}
    if (not row or row["status"] != "scored" or row["decision"] != candidate["decision"]
            or row["prompt_version_id"] != version["id"]
            or json.loads(row["detail_json"]).get("candidate_digest") != canonical_hash(candidate)
            or version.get("parent_id") != candidate.get("parent_id")
            or audit.get("version_hash") != version["hash"]
            or audit.get("policy_hash") != canonical_hash(snapshot["candidate_policy"])):
        raise BizError("CANDIDATE_INTEGRITY_INVALID", "候选、已测版本和轮次凭据不相符。", status=409)
    parent = service.get(candidate["parent_id"])
    if (parent["hash"] != audit.get("parent_hash") or prompt_hash(parent) != parent["hash"]
            or parent["project_id"] != version["project_id"]):
        raise BizError("CANDIDATE_INTEGRITY_INVALID", "候选父版本与改写记录不一致。", status=409)
