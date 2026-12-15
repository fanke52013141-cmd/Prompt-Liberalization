"""Development feedback: evidence partition, whitelist, and revision contract."""
import json

import pytest

from prompt_core.metrics import evaluate_metric
from prompt_core.reflection import (STATES, observation_state, partition_reflection,
                                    safe_metric_diagnostics)
from prompt_lib import engine
from prompt_lib.db import get_db
from prompt_lib.domain import DataService, ProjectsService, PromptService, RubricService
from prompt_lib.ledger import BudgetState, Ledger
from prompt_lib.providers import CallResult, MockProvider, ProviderError

from .conftest import import_items, wait_run

API = "/workflow-api/v1"
SECRET = "NOT_AUTHORIZED_FOR_REFLECTION"
CONFIG = {"type": "structured", "reference_field": "gold", "critical_fields": ["boards"],
          "schema": {"type": "object", "additionalProperties": False,
                     "properties": {"boards": {"type": "integer"}, "padding": {"type": "integer"},
                                    "layout": {"type": "string", "enum": ["2x2"]},
                                    "note": {"type": ["string", "null"]}},
                     "required": ["boards", "padding", "layout"]}}
RUBRIC = {"dimensions": [{"name": "正确"}], "severity_examples": ["不可修改原片镜头数量"]}
PROJECT = {"contract": {"runtime_fields": [{"name": "shot_count"}]}}
FAILURE = {"item_id": "d1", "case_id": "bad", "observation_state": "fail",
           "runtime_input": {"shot_count": 5}, "output_text": "错误输出", "dims": {"正确": 0}}
PLAN = {"case_id": "bad", "current_rule": "每板数量不明确", "cause_hypothesis": "可能忽略尾板",
        "minimal_edit": "明确四格上限", "affected_behavior": "非整除情形", "protect": "整板不补空"}


def test_only_valid_failures_are_sampled_and_disputes_are_not_successes():
    base = {"gen_status": "ok", "eval_abstain": False, "dims": {"正确": 3}, "usable": True}
    rows = [dict(base, item_id="positive"),
            dict(base, item_id="low_but_authorized", dims={"正确": 1}),
            dict(base, item_id="human"),
            dict(base, item_id="unknown", eval_abstain=True, usable=None),
            dict(base, item_id="bad", usable=False, dims={"正确": 0},
                 diagnosis={"field_errors": [{"field": "boards", "error": "mismatch"}]}),
            dict(base, item_id="severe", severe=True),
            dict(base, item_id="down", gen_status="failed", usable=False),
            dict(base, item_id="throttled", eval_error="RATE_LIMITED", eval_abstain=True)]
    confirmed = {"item_id": "human", "status": "confirmed_error", "severity": "severe"}
    frozen = {"human": [confirmed], "positive": [confirmed]}
    failures, keep, audit = partition_reflection(rows, frozen, seed=34)
    assert partition_reflection(rows[::-1], frozen, seed=34) == (failures, keep, audit)
    assert {r["item_id"] for r in failures} == {"bad", "severe"}
    assert {r["item_id"] for r in keep} == {"low_but_authorized", "positive"}
    assert audit["state_counts"] == dict(zip(STATES, [2, 2, 1, 2, 1]))
    assert audit["review_item_ids"] == ["human"] and audit["eligible_count"] == 2
    assert "field:boards:mismatch" in audit["covered_labels"]
    already_excluded = dict(rows[2], observation_state="human_conflict")
    assert partition_reflection([already_excluded], {})[:2] == ([], [])
    for status in ("retired", "resolved", "pending", "unverified", "preference"):
        assert observation_state(rows[2], [dict(confirmed, status=status)]) == "pass"


def test_structured_diagnostics_survive_resanitization_without_values_or_untrusted_keys():
    gold = {"boards": 2, "padding": 3, "layout": "2x2", "note": None}
    result = evaluate_metric(json.dumps({"boards": 1, "layout": "vertical", "note": "made up", SECRET: 1}),
                             gold, CONFIG)
    expected = {"error_types": ["format_failure", "extra_field"],
                "field_errors": [{"field": "boards", "error": "mismatch"},
                                 {"field": "padding", "error": "missing"},
                                 {"field": "layout", "error": "invalid"},
                                 {"field": "note", "error": "invented"}]}
    result["fields"][SECRET] = {"matched": False}
    result["field_errors"] = [{"field": "boards", "error": "missing"}]
    assert safe_metric_diagnostics(result, CONFIG) == expected
    damaged = {**expected, "reference": SECRET, "raw": SECRET,
               "field_errors": [*expected["field_errors"], {"field": SECRET, "error": "invalid"},
                                {"field": "note", "error": SECRET}, {"field": [], "error": []}],
               "error_types": [*expected["error_types"], SECRET]}
    assert safe_metric_diagnostics(damaged, CONFIG) == expected
    assert safe_metric_diagnostics(result, None) == {}
    assert safe_metric_diagnostics(dict(result, usable=True), CONFIG) == {}
    assert safe_metric_diagnostics(dict(result, status="unknown"), CONFIG) == {}
    assert safe_metric_diagnostics(dict(result, generation_failed=True), CONFIG) == {}


@pytest.mark.parametrize("kind,code", [("classification", "classification_mismatch"),
                                       ("exact_match", "exact_mismatch")])
def test_labels_and_exact_answers_are_never_transmitted(kind, code):
    row = {"status": "ok", "usable": False, "prediction": "generated", "reference": SECRET}
    assert safe_metric_diagnostics(row, {"type": kind}) == {"error_types": [code]}
    assert safe_metric_diagnostics(dict(row, status="format_failure"), {"type": kind}) == {
        "error_types": ["format_failure"]}


def test_optimizer_reconstructs_spans_and_scores_and_filters_non_dev_rows():
    diagnosis = {"violations": [{"rule_id": "severity_1", "start": 0, "end": 2,
                                 "quote": "错误", "explanation": SECRET}],
                 "observations": [{"dimension": SECRET}], "raw": SECRET, "reference": SECRET}
    fail = {**FAILURE, "diagnosis": diagnosis, "dims": {"正确": 0, SECRET: 2},
            "runtime_input": {"shot_count": 5, "gold": SECRET}, "evaluation_only": {"gold": SECRET},
            "feedback": [{"item_id": "d2", "problem": SECRET}, {"status": "resolved", "quote": SECRET}]}
    excluded = [dict(FAILURE, case_id=SECRET, **kwargs) for kwargs in
                [{"purpose": "select"}, {"split": "sealed_test"}, {"evaluation_unknown": True},
                 {"generation_status": "failed"}, {"observation_state": "pass"},
                 {"observation_state": "human_conflict"}, {"eval_error": "NETWORK"},
                 {"output_text": {"reference": SECRET}}]]
    high_risk = {"case_id": SECRET, "dims": {"正确": 3},
                 "feedback": [{"status": "confirmed_error", "severity": "severe"}]}
    def payload():
        msgs = engine.build_optimizer_messages({"body": "规则"}, PROJECT, RUBRIC,
            {"failures": [fail, *excluded], "correct": [high_risk]}, [{"rationale": SECRET}], 2000)
        return "\n".join(m["content"] for m in msgs)
    text = payload()
    assert SECRET not in text and "dimension_below_threshold" in text and "severity_1" in text
    assert "失败案例 bad" in text and "reflection_plan" in text
    diagnosis["violations"][0]["quote"] = SECRET
    assert "violations" not in payload() and SECRET not in payload()


def _propose(monkeypatch, text, **extra):
    monkeypatch.setattr(engine, "call_model", lambda *a, **kw: CallResult(text, "stop", {}))
    return engine.propose_revision(None, {}, {"body": "旧版"}, PROJECT, RUBRIC,
                                  {"failures": [FAILURE], **extra}, [], "run", None, None)


def test_revision_must_cite_a_real_failure_and_not_overwrite_protected_contract(monkeypatch):
    revision = {"new_body": "每板最多四格", "hypothesis": "减少多余镜头", "reflection_plan": [PLAN]}
    parsed = _propose(monkeypatch, json.dumps(revision))
    assert parsed["ok"] and parsed["reflection_plan"] == [{**PLAN, "causal_claim_verified": False}]
    for field in ("params", "frozen_segments", "variables", "goal", "hard_constraints", "output_spec",
                  "task_protocol", "output_protocol", "rubric", "rule_text"):
        bad = _propose(monkeypatch, json.dumps({**revision, field: SECRET}))
        assert not bad["ok"] and "正文" in bad["reason"] and SECRET not in bad["reason"]
    for plan in ([dict(PLAN, case_id="good")], [dict(PLAN, cause_hypothesis="")],
                 [dict(PLAN, causal_claim_verified=True)], "bad"):
        assert not _propose(monkeypatch, json.dumps(dict(revision, reflection_plan=plan)))["ok"]
    assert not _propose(monkeypatch, '{"new_body":"旧","new_body":"新","hypothesis":"H"}')["ok"]
    assert not _propose(monkeypatch, '{"new_body":"无依据改写"}')["ok"]


def test_old_body_only_compatibility_requires_explicit_optin_and_never_rescues_bad_json(monkeypatch):
    body = "```\n你是分类助手。只输出一个标签，信息不足按规则返回未知。\n```"
    assert not _propose(monkeypatch, body)["ok"]
    parsed = _propose(monkeypatch, body, gepa_legacy_text=True)
    assert parsed["ok"] and parsed["legacy_body_only"] and not parsed["hypothesis"]
    for text in ("plain", body + " trailing", "```\n{\n```", "```\n \n```", "```json\n{}\n```"):
        assert not _propose(monkeypatch, text, gepa_legacy_text=True)["ok"]


def test_no_observed_failures_no_optimizer_dispatch(monkeypatch):
    monkeypatch.setattr(engine, "call_model", lambda *a, **kw: pytest.fail("optimizer called"))
    only_positive = engine.propose_revision(None, {}, {"body": "旧版"}, PROJECT, RUBRIC,
        {"correct": [{"case_id": "ok", "usable": True}]}, [], "run", None, None)
    assert not only_positive["ok"]
    for state in ("pass", "unknown", "provider_error", "human_conflict"):
        result = engine.propose_revision(None, {}, {"body": "旧版"}, PROJECT, RUBRIC,
            {"failures": [dict(FAILURE, observation_state=state)]}, [], "run", None, None)
        assert not result["ok"] and "不调用" in result["reason"]


def test_real_http_snapshot_to_optimizer_keeps_four_grid_errors_separate_from_gold(client, monkeypatch):
    """Five development outcomes on one prompt, including an unavailable generation."""
    captured = []
    correct = {"boards": 2, "padding": 3, "layout": "2x2"}
    cases = ["bad", "positive", "unknown", "down", "human", "select", "sealed_test"]

    class FixtureProvider(MockProvider):
        def complete(self, role, model, messages, params, fingerprint):
            text = "\n".join(m["content"] for m in messages)
            captured.append((role, text))
            if role == "optimizer":
                result = {"new_body": "逐板计数，每板四格。", "hypothesis": "正确识别尾板",
                          "change_summary": "明确四格上限", "reflection_plan": [PLAN]}
            else:
                assert role == "generation"
                if "[案例 down]" in text:
                    raise ProviderError("AUTH_FAILED", "fixture", http_status=401)
                result = dict(correct, boards=1, padding=0) if "[案例 bad]" in text else correct
            return CallResult(json.dumps(result, ensure_ascii=False), "stop", {"in": 5, "out": 5})

    monkeypatch.setattr(engine, "_get_provider", FixtureProvider)
    contract = {"label": "分镜板", "runtime_fields": [{"name": "shot_count"}],
                "evaluation_fields": [{"name": "gold"}], "is_demo": True,
                "dimensions": [{"name": "正确", "anchors": {"0": "错", "1": "低", "2": "中", "3": "对"}}]}
    pid = client.post(API + "/projects", json={"name": "四格专用", "task_type": "custom",
                      "goal": "按四格分镜板计数", "contract": contract}).json()["id"]
    endpoint = f"{API}/projects/{pid}"
    items = []
    for name in cases:
        reference = SECRET if name == "unknown" else json.dumps(
            dict(correct, note=SECRET) if name == "bad" else correct)
        items.append({"case_id": name, "source_group_id": "source-" + name, "origin": "synthetic",
                      "runtime_input": {"shot_count": f"5 shots, {name}"},
                      "evaluation_only": {"gold": reference}})
    import_items(client, pid, items)
    service = DataService()
    ids = {row["case_id"]: row["id"] for row in service.list_items(pid)["items"]}
    dev = [ids[name] for name in cases[:5]]
    service.assign_split(pid, dev, "dev")
    for split in cases[5:]:
        service.assign_split(pid, [ids[split]], split)
    manifest = service.freeze_manifest(pid)
    pv = client.post(endpoint + "/prompts", json={"name": "基线", "body": "计算分镜板 {{shot_count}}",
                     "variables": ["shot_count"]}).json()
    rub = client.post(endpoint + "/rubrics").json()
    assert client.post(f"{API}/rubrics/{rub['id']}/publish").status_code == 200
    roles = {name: {"connection_id": "conn_mock"} for name in ("generation", "evaluation", "optimizer")}
    roles["evaluation"]["metric"] = CONFIG
    draft = {"mode": "explore", "prompt": {"baseline_id": pv["id"]}, "rubric_id": rub["id"],
             "manifest_id": manifest["manifest_id"], "models": roles,
             "data": {"dev_item_ids": dev, "select_item_ids": [ids["select"]]},
             "optimization": {"max_candidates": 0, "dev_sample_size": 5, "min_delta": 0.02},
             "budget": {"mode": "token", "total_limit": 1000000,
                        "search_limit": 800000, "acceptance_limit": 100000},
             "acceptance": {"evaluation_source": "human"}}
    response = client.post(endpoint + "/runs", json=draft)
    assert response.status_code == 202, response.text
    run = wait_run(client, response.json()["id"])
    assert run["state"] == "completed", run
    db = get_db()
    budget, ledger = BudgetState(run["budget"]), Ledger(db)
    project, version = ProjectsService().get(pid), PromptService().get(pv["id"])
    conflict = {"item_id": ids["human"], "severity": "severe", "status": "confirmed_error"}
    result = engine.score_prompt(db, project, version, dev, rub["id"], run["snapshot"]["models"],
        run["id"], "search", budget, ledger, execution_key="baseline", development_feedback=[conflict],
        case_bindings=run["snapshot"]["data"]["case_bindings"])
    assert result["state_counts"] == dict.fromkeys(STATES, 1)
    assert result["quality_n"] == 2 and result["technical_unknown"] == 2
    assert {it["case_id"]: it["quality_score"] for it in result["items"]} == {
        "positive": 3, "bad": 0, "down": None, "human": None, "unknown": None}
    assert result["quality_score"] == 1.5 and result["quality_usable_rate"] == 0.5
    assert result["score"] == 6 / 5 and result["evaluation_coverage"] == 3 / 5
    failed, protected, _ = partition_reflection(result["items"], {ids["human"]: [conflict]})
    revision = engine.propose_revision(db, roles["optimizer"], version, project,
        RubricService().get(rub["id"])["schema"],
        {"failures": failed, "correct": protected, "metric_config": CONFIG},
        [], run["id"], budget, ledger)
    assert revision["ok"] and revision["reflection_plan"][0]["case_id"] == "bad"
    [optimizer] = [text for role, text in captured if role == "optimizer"]
    assert "失败案例 bad" in optimizer and "正确案例 positive" in optimizer
    assert '"field": "boards", "error": "mismatch"' in optimizer
    assert '"field": "padding", "error": "mismatch"' in optimizer
    assert all(f"5 shots, {name}" not in optimizer for name in cases[2:])
    assert SECRET not in str(captured) and "evaluation_only" not in str(captured)
