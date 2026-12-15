"""P1: controlled outputs through the real HTTP, generation and metric paths."""
import json
from types import SimpleNamespace

import pytest

from prompt_core.metrics import (apply_metric_veto, evaluate_metric, metric_for_output,
                                 summarize_metric, validate_metric_config)
from prompt_lib import engine
from prompt_lib.db import get_db
from prompt_lib.domain import DataService, ProjectsService
from prompt_lib.gepa_search import ApplicationSearch
from prompt_lib.ledger import BudgetState, Ledger
from prompt_lib.providers import CallResult, MockProvider
from .conftest import import_items, wait_run

API = "/workflow-api/v1"
CLASS = {"type": "classification", "reference_field": "gold", "average": "macro",
         "labels": ["ok", "reject", "hold"], "critical_labels": ["reject"]}
STRUCT = {"type": "structured", "reference_field": "gold",
          "schema": {"type": "object", "additionalProperties": False,
                     "properties": {"price": {"type": "number"}, "unit": {"type": "string", "enum": ["元", "美元"]},
                                    "paid": {"type": "boolean"}, "sku": {"type": ["string", "null"]}},
                     "required": ["price", "unit", "paid"]},
          "critical_fields": ["sku", "unit"], "tolerances": {"price": 0.01}}
GOLD = {"price": 1.1, "unit": "元", "paid": True}


def test_class_metrics_keep_invalid_outputs_and_abstentions_distinct():
    rows = [evaluate_metric(a, b, CLASS) for a, b in (
        ("ok", "ok"), ("reject", "ok"), ("hold", "hold"), ("hold", "reject"),
        ("bad", "reject"), ("ok", "unknown"), ("ok", None))]
    rows += [metric_for_output("reject", {"gold": "reject"}, CLASS, generation_ok=False)]
    report = summarize_metric(rows, CLASS)
    assert (report["known"], report["unknown"], report["accuracy"]) == (6, 2, 2 / 6)
    assert report["format_failures"] == report["generation_failures"] == 1
    assert report["critical_errors"] == 4
    assert report["confusion_matrix"]["ok"] == {"ok": 1, "reject": 1, "hold": 0}
    assert report["invalid_by_class"]["reject"] == 2
    assert report["per_class"]["reject"]["fn"] == 3
    assert report["per_class"]["ok"]["precision"] == 1
    assert report["per_class"]["ok"]["recall"] == 0.5
    assert report["macro_f1"] == pytest.approx((2 / 3 + 0 + 2 / 3) / 3)
    assert summarize_metric(rows[:1], CLASS)["macro_f1"] is None
    assert summarize_metric([], CLASS)["accuracy"] is None


@pytest.mark.parametrize("patch", [
    {"type": "classification", "labels": ["x", "x"], "average": "macro"},
    {**CLASS, "critical_labels": ["other"]}, {**CLASS, "critical_labels": ["ok", "ok"]},
    {**CLASS, "critical_fields": []}, {**CLASS, "reference_field": " "},
    {**STRUCT, "schema": {**STRUCT["schema"], "additionalProperties": True}},
    {**STRUCT, "schema": {**STRUCT["schema"], "required": ["oops"]}},
    {**STRUCT, "schema": {**STRUCT["schema"], "properties": {"price": {"type": "array"}}, "required": []},
     "critical_fields": [], "tolerances": {}},
    {**STRUCT, "critical_fields": ["oops"]}, {**STRUCT, "tolerances": {"unit": 0}},
    {**STRUCT, "tolerances": {"price": -1}}, {**STRUCT, "tolerances": {"price": True}},
    {**STRUCT, "tolerances": {"price": float("nan")}}, {**STRUCT, "schema": {**STRUCT["schema"], "$ref": "x"}},
])
def test_unsupported_metric_settings_are_not_ignored(patch):
    with pytest.raises(ValueError):
        validate_metric_config(patch)


def test_strict_extraction_schema_field_breakdown_and_critical_inventions():
    gold = {**GOLD, "sku": None}
    accepted = json.dumps({**gold, "price": 1.11})
    assert evaluate_metric(accepted, json.dumps(gold), STRUCT)["usable"]
    assert not evaluate_metric(accepted, gold, {**STRUCT, "tolerances": {}})["usable"]
    assert not evaluate_metric(json.dumps({**gold, "price": 1.1101}), gold, STRUCT)["usable"]
    rows = [evaluate_metric(json.dumps(row), gold, STRUCT) for row in
            (gold, {**gold, "sku": "GOLD_SECRET"}, {**gold, "paid": 1}, {**gold, "unit": "吨"},
             {**gold, "extra": 1}, {"unit": "元", "sku": None, "paid": True})]
    report = summarize_metric(rows, STRUCT)
    assert report["schema_valid_rate"] == 2 / 6
    assert report["accuracy"] == 1 / 6
    assert report["field_accuracy"] == 20 / 24
    assert report["extra_field_count"] == 1 and report["critical_errors"] == 2
    assert report["per_field"]["price"]["missing"] == 1
    assert report["per_field"]["sku"]["invented"] == 1
    assert report["per_field"]["paid"]["invalid"] == 1
    assert "GOLD_SECRET" not in json.dumps([report, rows])
    assert evaluate_metric(json.dumps({**GOLD, "sku": "s"}), GOLD, STRUCT)["critical_error"]
    assert "sku" not in evaluate_metric(json.dumps(GOLD), GOLD, STRUCT)["fields"]
    assert summarize_metric([], STRUCT)["field_accuracy"] is None


@pytest.mark.parametrize("bad", [
    '{"price":1.1,"price":2,"unit":"元","paid":true}', "ERR\n{}\n", "null", "[]",
    '{"price":NaN,"unit":"元","paid":true}', '{"price":1e999,"unit":"元","paid":true}',
    '{"price":true,"unit":"元","paid":true}', '{"price":"1.10","unit":"元","paid":true}',
])
def test_bad_output_counts_as_failure_bad_gold_is_unknown(bad):
    assert evaluate_metric(bad, GOLD, STRUCT)["status"] == "format_failure"
    assert evaluate_metric(json.dumps(GOLD), bad, STRUCT)["status"] == "unknown"


def test_human_and_deterministic_disagreements_are_not_upgraded():
    human = {"usable": True, "severe": False}
    veto = evaluate_metric("reject", "ok", CLASS)
    assert apply_metric_veto(human, veto) == {"usable": False, "severe": True}
    assert human["usable"] is True
    unknown = evaluate_metric("ok", None, CLASS)
    assert apply_metric_veto(human, unknown)["usable"] is None
    dissent = {"usable": False, "severe": True}
    assert apply_metric_veto(dissent, evaluate_metric("ok", "ok", CLASS)) == dissent
    assert engine.decide_keep({"score": 1, "severe": 1}, {"score": 2, "severe": 1,
        "metric_summary": {"critical_errors": 1}}, 0)["decision"] == "discarded"


@pytest.mark.parametrize(("config", "reference", "right", "wrong"), [
    (CLASS, "reject", "reject", "ok"),
    (STRUCT, json.dumps(GOLD), json.dumps(GOLD), json.dumps({**GOLD, "sku": "unfounded"})),
])
def test_real_trial_http_known_pass_and_hard_error_no_judge_call(client, monkeypatch, config, reference, right, wrong):
    contract = {"label": "专业任务", "runtime_fields": [{"name": "input"}],
                "evaluation_fields": [{"name": "gold"}], "is_demo": True,
                "dimensions": [{"name": "正确", "anchors": {"0": "错", "1": "低", "2": "中", "3": "对"}}]}
    project = client.post(API + "/projects", json={"name": "提取", "task_type": "custom",
        "goal": "只按公开输入生成", "contract": contract}).json()
    pid = project["id"]
    endpoint = f"{API}/projects/{pid}"
    import_items(client, pid, [{"case_id": "case", "source_group_id": "d", "origin": "synthetic",
        "runtime_input": {"input": "ASK"}, "evaluation_only": {"gold": reference}}])
    iid = DataService().list_items(pid)["items"][0]["id"]
    prompt = client.post(endpoint + "/prompts", json={"name": "基线", "body": "判断 {{input}}",
                                                        "variables": ["input"]}).json()
    rubric = client.post(endpoint + "/rubrics").json()
    assert client.post(f"{API}/rubrics/{rubric['id']}/publish").status_code == 200
    seen = []
    outputs = iter((right, wrong))

    class Recorder(MockProvider):
        def complete(self, role, model, messages, params, request_key):
            seen.append((role, messages))
            return CallResult(next(outputs), "stop", {"in": 2, "out": 2})

    monkeypatch.setattr(engine, "_get_provider", Recorder)
    for i in range(2):
        r = client.post(f"{API}/prompts/{prompt['id']}/trial", json={"item_id": iid,
            "generation_model": {"connection_id": "conn_mock", "model": f"mock-{i}", "metric": config}})
        assert r.status_code == 200, r.text
        result = r.json()["evaluation"]
        assert result["scores"] == {"正确": 3 if i == 0 else 0}
        assert result["severe"] is (None if i == 0 else True)
    assert [role for role, _ in seen] == ["generation", "generation"]
    assert "gold" not in json.dumps(seen) and reference not in json.dumps(seen)


def test_numeric_json_is_not_rounded_before_tolerance_and_reference_check():
    gold = '{"unit":"元","paid":true,"price":9007199254740993.0}'
    predicted = '{"unit":"元","paid":true,"price":9007199254740992.0}'
    assert not evaluate_metric(predicted, gold, STRUCT)["usable"]
    assert evaluate_metric(predicted, gold, {**STRUCT, "tolerances": {"price": 1}})["usable"]


def test_optimizer_receives_only_confirmed_generic_rules_not_gold_or_summary():
    secret = "PRIVATE_SENTINEL"
    brief = {"output_protocol": "只输出 JSON", "hard_constraints": ["不得编造单号"],
             "rule_text": "缺失时留空", "evaluation_only": {"gold": secret},
             "output_spec": {**STRUCT, "reference_field": secret, "reference": secret},
             "metric_summary": {"per_field": secret}}
    messages = engine.build_optimizer_messages({"body": "正文"}, {"contract": {"inspector_brief": brief}},
        {"dimensions": []}, {}, [], 100)
    text = json.dumps(messages, ensure_ascii=False)
    assert "缺失时留空" in text and "不得编造单号" in text and "tolerances" in text
    assert secret not in text and "reference_field" not in text and "metric_summary" not in text


def test_structured_run_and_reflection_do_not_send_gold_or_selection_data(client, monkeypatch):
    secret = "GOLD_SKU_DO_NOT_REFLECT"
    captured = []

    class Recorder(MockProvider):
        def complete(self, role, model, messages, params, request_key):
            captured.append((role, messages))
            return CallResult("{}", "stop", {"in": 2, "out": 2})

    monkeypatch.setattr(engine, "_get_provider", Recorder)
    contract = {"label": "提取", "runtime_fields": [{"name": "input"}],
                "evaluation_fields": [{"name": "gold"}], "is_demo": True,
                "dimensions": [{"name": "正确", "anchors": {"0": "错", "1": "低", "2": "中", "3": "对"}}]}
    project = client.post(API + "/projects", json={"name": "隐私", "task_type": "custom",
                          "goal": "提取", "contract": contract}).json()
    pid = project["id"]
    endpoint = f"{API}/projects/{pid}"
    splits = ["dev", "select", "sealed_test"]
    import_items(client, pid, [{"case_id": k, "source_group_id": "src-" + k, "origin": "synthetic",
        "runtime_input": {"input": "PRIVATE_" + k},
        "evaluation_only": {"gold": json.dumps({**GOLD, "sku": secret + k})}} for k in splits])
    svc = DataService()
    ids = {row["case_id"]: row["id"] for row in svc.list_items(pid)["items"]}
    for split in splits:
        svc.assign_split(pid, [ids[split]], split)
    manifest = svc.freeze_manifest(pid)
    prompt = client.post(endpoint + "/prompts", json={"name": "基线", "body": "写出 JSON {{input}}",
                         "variables": ["input"]}).json()
    rubric = client.post(endpoint + "/rubrics").json()
    assert client.post(f"{API}/rubrics/{rubric['id']}/publish").status_code == 200
    models = {name: {"connection_id": "conn_mock"} for name in ("generation", "evaluation", "optimizer")}
    models["evaluation"]["metric"] = STRUCT
    draft = {"mode": "explore", "prompt": {"baseline_id": prompt["id"]},
             "rubric_id": rubric["id"], "manifest_id": manifest["manifest_id"],
             "data": {"dev_item_ids": [ids["dev"]], "select_item_ids": [ids["select"]]},
             "models": models, "optimization": {"max_candidates": 0, "dev_sample_size": 1, "min_delta": 0.02},
             "budget": {"mode": "token", "total_limit": 1000000, "search_limit": 800000, "acceptance_limit": 100000},
             "acceptance": {"evaluation_source": "human"}}
    response = client.post(endpoint + "/runs", json=draft)
    assert response.status_code == 202, response.text
    run = wait_run(client, response.json()["id"])
    assert run["state"] == "completed", run["error"]
    db = get_db()
    detail = json.loads(db.one("SELECT baseline_detail_json FROM runs WHERE id=?", (run["id"],))[0])
    assert detail["severe"] == 1 and detail["score"] == 0
    search = ApplicationSearch(db, ProjectsService(db).get(pid), run["snapshot"], run["id"],
                               BudgetState(run["budget"]), Ledger(db), lambda: False)
    adapter = search.adapter
    adapter.batch_factory = SimpleNamespace
    candidate = {"body": search.baseline["body"] + " 验证"}
    batch = adapter.evaluate([adapter.train[ids["dev"]]], candidate, capture_traces=True)
    record = adapter.make_reflective_dataset(candidate, batch, ["body"])["body"][0]
    assert record["Feedback"]["details"]["metric"] == {"status": "format_failure", "usable": False}
    search.reflect([{"role": "user", "content": json.dumps(record)}])
    assert {role for role, _ in captured} == {"generation", "optimizer"}
    payload = json.dumps([captured, record, detail, batch.trajectories, adapter.records])
    for forbidden in ("evaluation_only", secret, "PRIVATE_select", "PRIVATE_sealed_test"):
        assert forbidden not in payload
