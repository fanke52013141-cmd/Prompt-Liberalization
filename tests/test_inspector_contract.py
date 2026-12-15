"""Exercise actual Inspector HTTP boundaries; all outputs are local fixtures."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path

import pytest

from .conftest import (accept_fixture_batch, import_items, make_items, setup_project_with_data, wait_run)
from .test_evidence_scope import complete_human, release
from .test_human_acceptance import submit
from prompt_lib.db import DB, get_db, set_db
from prompt_lib.providers import CallResult, MockProvider
from prompt_lib.runs import RunService
from prompt_lib.core import BizError

API = "/workflow-api/v1"


def setup(client, *, structured=False, n=12, real=False):
    pid = client.post(f"{API}/projects", json={
        "name": "契约专项", "task_type": "student_feedback", "goal": "按业务规则交付"}).json()["id"]
    base = f"{API}/projects/{pid}"
    items = make_items(n)
    for item in items:
        item["origin"] = "real" if real else "synthetic"
        item["evaluation_only"] = {"expert_answer": '{"amount": 1.00}' if structured else "退回",
                                   "expert_comment": "EVAL_ONLY_SENTINEL"}
    import_items(client, pid, items)
    ids = [r["id"] for r in client.get(base + "/items?size=100").json()["items"]]
    for split, selected in (("dev", ids[:8]), ("select", ids[8:10]), ("sealed_test", ids[10:])):
        assert client.post(base + "/split", json={"case_ids": selected, "split": split}).is_success
    manifest = client.post(base + "/manifests/freeze", json={"seed": 42}).json()["manifest_id"]
    prompt = client.post(base + "/prompts", json={
        "name": "业务基线", "body": "按规则输出结果。", "variables": ["question"]}).json()
    view = client.get(base + "/inspector")
    assert view.status_code == 200 and "EVAL_ONLY_SENTINEL" not in view.text
    data = view.json()
    assert data["sources"]["counts"] == {"dev": 8, "select": 2, "sealed_test": n - 10}
    assert data["sources"]["scope"] == "user_declared_not_verified"
    contract = data["template"]
    assert contract["manifest_id"] == manifest
    if structured:
        task = "structured"
        metric = {"type": task, "reference_field": "expert_answer",
                  "schema": {"type": "object", "properties": {"amount": {"type": "number"}},
                             "required": ["amount"], "additionalProperties": False},
                  "tolerances": {"amount": 0.01}, "critical_fields": ["amount"]}
        answers = {"missing": "缺失则转人工", "conflict": "以核准金额为准，单位元"}
    else:
        task = "classification"
        metric = {"type": task, "reference_field": "expert_answer", "average": "macro",
                  "labels": ["通过", "补测", "退回"], "critical_labels": ["退回"]}
        answers = {"priority": "退回优先于通过", "unknown": "补测"}
    contract.update(task_type=task, output_protocol="只输出指定结果", hard_constraints=["不编造"],
                    metric=metric, rule_check={"family": "manual", "task_type": task, "answers": answers})
    run = {"prompt": {"baseline_id": prompt["id"]}, "data": {"dev_item_ids": ids[:2],
           "select_item_ids": ids[8:10]}, "models": {r: {"connection_id": "conn_mock"}
           for r in ("generation", "evaluation", "optimizer")}, "optimization": {"max_candidates": 0},
           "budget": contract["budget"], "acceptance": {"evaluation_source": "human"}}
    return base, contract, run


def save(client, base, contract, current=None):
    response = client.post(base + "/inspector/draft", json={"contract": contract, "expected_hash": current})
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, base, draft):
    response = client.post(base + "/inspector/confirm", json={"expected_hash": draft["hash"], "confirm": True})
    assert response.status_code == 200, response.text
    active = response.json()
    assert active["id"] == draft["id"] and active["status"] == "confirmed"
    assert active["current"] and not active["issues"]
    return active


def start(client, base, config, active):
    result = client.post(base + "/runs", json={**config, "inspector_id": active["id"]})
    assert result.status_code == 202, result.text
    run = wait_run(client, result.json()["id"])
    assert run["state"] == "completed", run["error"]
    return run


def provider(monkeypatch, output):
    from prompt_lib import engine
    requests = []

    class Fixture(MockProvider):
        def complete(self, role, model, messages, params, fingerprint):
            requests.append((role, json.dumps(messages, ensure_ascii=False)))
            if role == "generation":
                return CallResult(output, "stop", {"in": 5, "out": 5})
            return super().complete(role, model, messages, params, fingerprint)

    monkeypatch.setattr(engine, "_get_provider", Fixture)
    return requests


def test_draft_cannot_certify_itself_or_escape_rule_clarification(client):
    base, c, config = setup(client)
    c["rule_check"] = {"family": "rate_gate", "answers": []}
    draft = save(client, base, c)
    assert draft["status"] == "draft" and not draft["current"]
    assert draft["assessment"]["candidate_count"] == 620
    assert draft["assessment"]["status"] == "ambiguous"
    confirm_url = base + "/inspector/confirm"
    for fake in (False, 1, "true", None):
        assert client.post(confirm_url, json={"confirm": fake, "expected_hash": draft["hash"]}).status_code == 422
    body = {"confirm": True, "expected_hash": draft["hash"]}
    assert client.post(confirm_url, json={**body, "assessment": {"status": "resolved"}}).status_code == 422
    assert client.post(confirm_url, json=body).json()["code"] == "inspector_pending"
    assert client.post(base + "/runs", json=config).json()["code"] == "inspector_pending"
    c["rule_check"] = {}
    assert client.post(base + "/inspector/draft",
                       json={"contract": c, "expected_hash": draft["hash"]}).status_code == 422
    assert client.get(base + "/rubrics").json()["rubrics"] == []
    assert get_db().one("SELECT count(*) FROM ledger")[0] == 0
    c["rule_check"] = {"family": "rate_gate", "min_samples": [12, 12], "percent": [90, 90], "answers": []}
    resolved = save(client, base, c, draft["hash"])
    assert resolved["assessment"]["status"] == "resolved"
    assert client.post(confirm_url, json=body).status_code == 409
    active = confirm(client, base, resolved)
    assert active["version"] == 1 and active["hash"] != draft["hash"]
    assert client.get(base + "/inspector").json()["active"] == active
    assert client.post(base + "/inspector/discard", json={"expected_hash": active["hash"]}).status_code == 409
    rubric = client.get(f"{API}/rubrics/{active['contract']['rubric_id']}").json()
    assert rubric["status"] == "published" and len(rubric["schema"]["dimensions"]) == 1
    assert client.put(f"{API}/rubrics/{rubric['id']}", json={}).status_code == 409
    assert get_db().one("SELECT count(*) FROM ledger")[0] == 0


def test_two_reviewers_cannot_publish_the_same_draft_or_overwrite_history(client):
    base, c, config = setup(client)
    draft = save(client, base, c)
    payload = {"confirm": True, "expected_hash": draft["hash"]}
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: client.post(base + "/inspector/confirm", json=payload), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    view = client.get(base + "/inspector").json()
    assert len(view["history"]) == len(client.get(base + "/rubrics").json()["rubrics"]) == 1
    previous = view["active"]
    config["inspector_id"] = previous["id"]
    assert client.post(base + "/runs/validate", json=config).is_success
    c.update(output_protocol="仅返回一个标签")
    fresh = save(client, base, c)
    assert client.post(base + "/runs/validate", json=config).json()["code"] == "inspector_pending"
    assert client.post(base + "/inspector/discard", json={"expected_hash": fresh["hash"]}).json()["active"] == previous
    assert client.post(base + "/runs/validate", json=config).is_success
    second = confirm(client, base, save(client, base, c))
    assert second["version"] == 2
    assert client.post(base + "/runs/validate", json=config).json()["code"] == "inspector_mismatch"
    history = client.get(base + "/inspector").json()["history"]
    assert [(r["hash"], r["current"]) for r in history] == [(second["hash"], True), (previous["hash"], False)]


@pytest.mark.parametrize("field", ["metric", "input", "goal", "budget", "questions", "manifest",
                                   "extra", "source", "structure", "rubric"])
def test_malformed_or_inconsistent_contract_never_publishes(client, field):
    base, c, _ = setup(client)
    if field == "metric":
        c["metric"]["reference_field"] = "question"
    elif field == "input":
        c["input_fields"].append("expert_answer")
    elif field == "goal":
        c["goal"] = "另一个题目"
    elif field == "budget":
        c["budget"]["search_limit"] = -1
    elif field == "questions":
        c["rule_check"]["task_type"] = "structured"
    elif field == "manifest":
        c["manifest_id"] = "man_foreign"
    elif field == "extra":
        c["rule_check"]["evaluation_only"] = {"gold": "no"}
    elif field == "source":
        c["origin_verified"] = True
    elif field == "structure":
        c["metric"]["labels"] = {"bad": 1}
    else:
        c["rubric_id"] = "rub_forged"
    out = client.post(base + "/inspector/draft", json={"contract": c, "expected_hash": None})
    if out.status_code == 200:
        assert out.json()["issues"]
        out = client.post(base + "/inspector/confirm", json={"expected_hash": out.json()["hash"], "confirm": True})
    assert out.status_code == 422, out.text
    assert client.get(base + "/rubrics").json()["rubrics"] == []


def test_lock_covers_policy_metric_budget_manifest_and_transaction_boundaries(client):
    base, c, config = setup(client)
    active = confirm(client, base, save(client, base, c))
    assert client.post(base + "/runs", json=config).json()["code"] == "inspector_mismatch"
    config["inspector_id"] = active["id"]
    endpoint = base + "/runs/validate"
    result = client.post(endpoint, json=config)
    assert result.status_code == 200, result.text
    snapshot = result.json()["snapshot"]
    assert snapshot["models"]["evaluation"]["metric"] == c["metric"]
    assert snapshot["rubric_id"] == active["contract"]["rubric_id"]
    assert snapshot["manifest_id"] == c["manifest_id"]
    assert snapshot["acceptance"]["policy"] == active["policy"]
    assert snapshot["inspector_binding"]["hash"] == active["hash"]
    assert "answers" not in json.dumps(snapshot)
    changed_models = deepcopy(config["models"])
    changed_models["evaluation"]["metric"] = {**c["metric"], "critical_labels": []}
    for mutation in ({"models": changed_models}, {"rubric_id": "other"}, {"manifest_id": "other"},
                     {"acceptance": {"evaluation_source": "model"}}, {"acceptance": {"use_sealed_test": False}},
                     {"acceptance": {"policy": {"min_test_groups": 1}}},
                     {"data": {"dev_item_ids": config["data"]["select_item_ids"]}},
                     {"inspector_binding": {"hash": "forged"}},
                     {"budget": {**config["budget"], "total_limit": 3000000}}):
        out = client.post(endpoint, json={**config, **mutation})
        assert out.status_code == 422 and out.json()["code"] == "inspector_mismatch", out.text
    client.put(base + "/goal", json={"goal": "变更后的目标"})
    client.put(base + "/goal", json={"goal": c["goal"]})
    assert not client.get(base + "/inspector").json()["active"]["current"]
    assert client.post(endpoint, json=config).json()["code"] == "inspector_stale"
    with pytest.raises(BizError) as changed:
        RunService().create_run(snapshot["project_id"], snapshot)
    assert changed.value.code == "inspector_stale"
    assert get_db().one("SELECT count(*) FROM ledger")[0] == get_db().one("SELECT count(*) FROM runs")[0] == 0


def test_new_manifest_or_declared_source_invalidates_old_contract(client):
    base, c, config = setup(client)
    draft = save(client, base, c)
    assert client.post(base + "/manifests/freeze", json={"seed": 43}).is_success
    assert client.post(base + "/inspector/confirm",
                       json={"confirm": True, "expected_hash": draft["hash"]}).status_code in (409, 422)
    c["manifest_id"] = client.get(base + "/inspector").json()["template"]["manifest_id"]
    active = confirm(client, base, save(client, base, c, draft["hash"]))
    assert active["sources"]["synthetic_declared"] == 12
    get_db().execute("UPDATE dataset_items SET origin='real' WHERE split='dev'")
    assert not client.get(base + "/inspector").json()["active"]["current"]
    result = client.post(base + "/runs/validate", json={**config, "inspector_id": active["id"]})
    assert result.status_code == 409 and result.json()["code"] == "inspector_stale"


@pytest.mark.parametrize(("output", "structured", "accuracy", "critical"), [
    ("通过", False, 0.0, 2), ("退回", False, 1.0, 0),
    ('{"amount":1.01}', True, 1.0, 0), ('{"amount":1.02}', True, 0.0, 2)])
def test_real_endpoints_intersect_objective_metrics_with_human_veto(
        client, monkeypatch, output, structured, accuracy, critical):
    base, c, config = setup(client, structured=structured)
    calls = provider(monkeypatch, output)
    active = confirm(client, base, save(client, base, c))
    assert calls == []
    run = start(client, base, config, active)
    assert run["baseline_metric_summary"]["accuracy"] == accuracy
    assert run["baseline_metric_summary"]["critical_errors"] == critical
    if structured:
        assert run["baseline_metric_summary"]["field_accuracy"] == accuracy
    else:
        assert run["baseline_metric_summary"]["confusion_matrix"]["退回"][output] == 2
    run_url = f"{API}/runs/{run['id']}"
    assert client.post(run_url + "/lock", json={"candidate_id": "baseline"}).is_success
    exam = accept_fixture_batch(client, run_url + "/accept")
    assert exam.status_code == 202 and exam.json()["state"] == "waiting_human", exam.text
    review = client.get(run_url + "/acceptance-review").json()
    assert review["contract"]["inspector_brief"]["rule_text"] == active["assessment"]["rule_text"]
    for pair in review["pairs"]:
        for side in ("A", "B"):
            # Deliberately approve both sides; an objective failure must still veto both.
            assert submit(client, run, review, pair, side).status_code == 200
    result = client.post(run_url + "/accept")
    assert result.status_code == 202, result.text
    report = result.json()
    assert report["stats"]["inspector_binding"]["hash"] == active["hash"]
    assert report["stats"]["severe_candidate"] == report["stats"]["severe_baseline"] == critical
    assert report["stats"]["metric_summary"]["candidate"]["accuracy"] == accuracy
    assert report["stats"]["metric_summary"]["baseline"]["total"] == 2
    assert report["formal_eligible"] is False and release(client, report).status_code == 422
    assert all(role == "generation" for role, _ in calls)
    assert all("EVAL_ONLY_SENTINEL" not in text for _, text in calls)


def test_optimizer_receives_only_the_confirmed_rule_and_allowlisted_spec(client, monkeypatch):
    base, c, config = setup(client)
    calls = provider(monkeypatch, "通过")
    c["rule_check"] = {"family": "rate_gate", "min_samples": [12, 12], "percent": [90, 90], "answers": []}
    active = confirm(client, base, save(client, base, c))
    config["optimization"]["max_candidates"] = 1
    run = start(client, base, config, active)
    optimizers = [text for role, text in calls if role == "optimizer"]
    assert optimizers and active["assessment"]["rule_text"] in optimizers[0]
    for role, message in calls:
        assert role != "evaluation"
        for forbidden in ("expert_answer", "EVAL_ONLY_SENTINEL", "rule_check", "remaining_count",
                          "candidate_count", "answers", "group_map_hash"):
            assert forbidden not in message
    assert run["candidates"][0]["decision"] == "discarded"
    assert run["candidates"][0]["metric_summary"]["critical_errors"] == 2
    assert run["candidates"][0]["selection"]["passed"] is False


def test_frozen_budget_cannot_be_raised_above_ceiling_on_pause(client):
    base, c, config = setup(client)
    active = confirm(client, base, save(client, base, c))
    config.update(inspector_id=active["id"], budget={"mode": "token", "total_limit": 50, "search_limit": 40,
                                                   "acceptance_limit": 10})
    response = client.post(base + "/runs", json=config)
    assert response.status_code == 202, response.text
    rid = response.json()["id"]
    run = wait_run(client, rid)
    assert run["state"] == "paused_budget"
    endpoint = f"{API}/runs/{rid}/budget"
    limits = {k: v for k, v in c["budget"].items() if k.endswith("_limit")}
    out = client.patch(endpoint, json={"revision": run["revision"], "limits": {**limits, "total_limit": 2000001}})
    assert out.status_code == 422 and out.json()["code"] == "inspector_mismatch", out.text
    assert client.patch(endpoint, json={"revision": run["revision"], "limits": limits}).is_success
    assert client.post(f"{API}/runs/{rid}/resume").is_success
    assert wait_run(client, rid)["state"] == "completed"


def test_published_content_protocol_and_realistic_adoption_gates(client, loopback_models):
    # Local HTTP stand-in and declared fixture rows, NOT a real model/business claim.
    base, c, config = setup(client, n=20, real=True)
    c = client.get(base + "/inspector").json()["template"]
    c["rule_check"]["answers"] = {"usable": "各项至少二分", "veto": "不能虚构事实"}
    draft = save(client, base, c)
    assert draft["issues"]
    rubric = client.post(base + "/rubrics").json()
    schema = rubric["schema"]
    schema["task_protocol"] = {"goal": c["goal"], "scope": "点评", "usable_criterion": "逐项合格",
                               "thresholds": {d["name"]: 2 for d in schema["dimensions"]},
                               "min_gain": .15, "min_test_groups": 7, "max_unknown_ratio": .1}
    path = f"{API}/rubrics/{rubric['id']}"
    assert client.put(path, json=schema).is_success and client.post(path + "/publish").is_success
    c["rubric_id"] = rubric["id"]
    active = confirm(client, base, save(client, base, c, draft["hash"]))
    assert active["policy"]["min_test_groups"] == 7 and active["policy"]["min_observed_improvement"] == .15
    config["optimization"]["max_candidates"] = 1
    config["models"] = loopback_models
    run = start(client, base, config, active)
    assert run["snapshot"]["task_protocol_binding"]["protocol"]["goal"] == c["goal"]
    url = f"{API}/runs/{run['id']}"
    assert client.post(url + "/lock", json={"candidate_id": run["candidates"][0]["candidate_id"]}).is_success
    result = accept_fixture_batch(client, url + "/accept")
    assert result.status_code == 202 and result.json()["state"] == "waiting_human", result.text
    review = client.get(url + "/acceptance-review").json()
    assert set(c["hard_constraints"]) <= set(review["severity_rules"].values())
    report = complete_human(client, run, review)
    assert report["formal_eligible"] and release(client, report).status_code == 201, report
    fresh = save(client, base, c)
    report_url = f"{API}/reports/{report['id']}"
    assert not client.get(report_url).json()["formal_eligible"]
    assert release(client, report).json()["code"] == "inspector_pending"
    assert client.post(base + "/inspector/discard", json={"expected_hash": fresh["hash"]}).is_success
    assert client.get(report_url).json()["formal_eligible"]
    confirm(client, base, save(client, base, c))
    assert not client.get(report_url).json()["formal_eligible"]
    assert release(client, report).json()["code"] == "inspector_mismatch"


def test_migrate_pre_inspector_db_without_certifying_old_projects(client):
    old = setup_project_with_data(client, demo=True)
    db = get_db()
    path = Path(db.path)
    with db.tx() as conn:
        conn.execute("DROP TABLE inspector_contracts")
        conn.execute("DELETE FROM schema_migrations WHERE version='main_020_inspector_contracts'")
    db._conn.close()
    set_db(DB(str(path)))
    base = f"{API}/projects/{old['pid']}"
    assert list((path.parent / "backups").glob("main-upgrade-*"))
    assert client.get(base + "/inspector").json()["active"] is None
    manifest = client.get(base + "/manifests").json()["manifests"][0]["id"]
    config = {"prompt": {"baseline_id": old["prompt_id"]}, "rubric_id": old["rubric_id"],
              "data": {"dev_item_ids": old["item_ids"][:1]}, "manifest_id": manifest,
              "optimization": {"max_candidates": 0}, **client.get(base + "/execution-settings").json()["config"]}
    result = client.post(base + "/runs", json=config)
    assert result.status_code == 202, result.text
    run = wait_run(client, result.json()["id"])
    assert run["state"] == "completed" and "inspector_binding" not in run["snapshot"]
    assert client.post(base + "/runs/validate", json={**config, "inspector_id": "forged"}).status_code == 422
    get_db()._conn.close()
    set_db(DB(str(path)))
    assert len(list((path.parent / "backups").glob("main-upgrade-*"))) == 1


def test_import_preserves_numeric_boundary_zero_but_not_false_null_or_blank(client):
    response = client.post(f"{API}/projects", json={"name": "批次判断",
        "contract": {"runtime_fields": [{"name": "severe", "type": "integer"}]}})
    assert response.status_code == 201, response.text
    pid = response.json()["id"]
    content = "\n".join(json.dumps({"case_id": str(i), "runtime_input": {"severe": value}})
                       for i, value in enumerate([0, 0.0, False, None, "", "   ", [], {}]))
    preview = client.post(f"{API}/projects/{pid}/imports/preview", json={"fmt": "jsonl", "content": content})
    assert preview.status_code == 200 and preview.json()["valid"] == 2, preview.text


@pytest.mark.parametrize(("structured", "output"), [(False, "退回"), (True, '{"amount":1.01}')])
def test_human_rejects_otherwise_correct_result(client, monkeypatch, structured, output):
    base, c, config = setup(client, structured=structured)
    calls = provider(monkeypatch, output)
    active = confirm(client, base, save(client, base, c))
    run = start(client, base, config, active)
    url = f"{API}/runs/{run['id']}"
    assert client.post(url + "/lock", json={"candidate_id": "baseline"}).is_success
    assert accept_fixture_batch(client, url + "/accept").json()["state"] == "waiting_human"
    view = client.get(url + "/acceptance-review").json()
    for pair in view["pairs"]:
        for side in ("A", "B"):
            result = submit(client, run, view, pair, side, usable=False, reason="复核发现业务条件未满足，不能采用")
            assert result.status_code == 200, result.text
    result = client.post(url + "/accept")
    assert result.status_code == 202, result.text
    report = result.json()
    stats = report["stats"]
    assert stats["metric_summary"]["candidate"]["accuracy"] == stats["metric_summary"]["baseline"]["accuracy"] == 1
    assert stats["candidate_usable_rate"] == stats["baseline_usable_rate"] == 0
    assert stats["neither"] == stats["sealed_total"] == 2
    assert not report["formal_eligible"]
    assert all(role == "generation" and "EVAL_ONLY_SENTINEL" not in msg for role, msg in calls)


def test_professional_run_rejects_foreign_baseline_and_changed_development_material(client):
    base, c, config = setup(client)
    active = confirm(client, base, save(client, base, c))
    other = setup_project_with_data(client, demo=True)
    config.update(inspector_id=active["id"])
    request = {**config, "prompt": {"baseline_id": other["prompt_id"]}}
    response = client.post(base + "/runs", json=request)
    assert response.status_code == 422 and response.json()["code"] == "inspector_mismatch"
    get_db().execute("UPDATE dataset_items SET evaluation_only_json='{}' WHERE id=?",
                     (config["data"]["dev_item_ids"][0],))
    response = client.post(base + "/runs", json=config)
    assert response.status_code == 409 and response.json()["code"] == "inspector_stale"
    assert get_db().one("SELECT count(*) FROM ledger")[0] == 0
    assert get_db().one("SELECT count(*) FROM dataset_exposures")[0] == 0


def test_demo_is_opt_in_and_rejects_mixed_evidence_before_search(client):
    base, c, config = setup(client, real=True)
    active = confirm(client, base, save(client, base, c))
    config.update(inspector_id=active["id"], acceptance={"evaluation_source": "demo"})
    response = client.post(base + "/runs", json=config)
    assert response.status_code == 422 and response.json()["code"] == "inspector_mismatch"
    assert get_db().one("SELECT count(*) FROM ledger")[0] == 0


def test_modified_contract_and_publication_failure_never_certify_or_leave_a_rubric(client, monkeypatch):
    from prompt_lib.domain import RubricService
    base, c, _ = setup(client)
    draft = save(client, base, c)
    old = RubricService._publish

    def fail_after_publish(self, rid, conn):
        old(self, rid, conn)
        raise BizError("fixture_abort", "模拟发布后事务失败", status=409)

    monkeypatch.setattr(RubricService, "_publish", fail_after_publish)
    payload = {"expected_hash": draft["hash"], "confirm": True}
    assert client.post(base + "/inspector/confirm", json=payload).json()["code"] == "fixture_abort"
    assert client.get(base + "/rubrics").json()["rubrics"] == []
    assert client.get(base + "/inspector").json()["draft"] == draft
    get_db().execute("UPDATE inspector_contracts SET contract_json=? WHERE id=?",
                     (json.dumps({**c, "output_protocol": "篡改"}), draft["id"]))
    assert client.post(base + "/inspector/confirm", json=payload).json()["code"] == "inspector_stale"
    assert not get_db().one("SELECT id FROM inspector_contracts WHERE status='confirmed'")


def test_six_step_gate_follows_confirmed_version_without_losing_outstanding_tasks(client):
    base, c, config = setup(client)
    draft = save(client, base, c)
    progress = lambda: client.get(base + "/progress").json()
    assert progress()["current"] == "confirm_eval"
    active = confirm(client, base, draft)
    state = progress()
    assert state["steps"][1]["done"] and state["next_page"] == "baseline"
    assert state["inspector_binding"]["id"] == active["id"]
    assert state["protocol"] is None
    run = start(client, base, config, active)
    assert progress()["current"] == "optimize"
    url = f"{API}/runs/{run['id']}"
    assert client.post(url + "/lock", json={"candidate_id": "baseline"}).is_success
    assert accept_fixture_batch(client, url + "/accept").json()["state"] == "waiting_human"
    save(client, base, c)
    next_step = progress()
    assert next_step["active_task"]["run_id"] == run["id"]
    assert next_step["next_page"] == "review/" + run["id"]
    assert not next_step["steps"][1]["done"]


def test_all_missing_development_labels_are_blocked_before_charging_or_exam(client):
    base, c, config = setup(client)
    c["metric"]["reference_field"] = "expert_comment"  # valid field; not a category
    active = confirm(client, base, save(client, base, c))
    config.update(inspector_id=active["id"])
    for path in ("/runs/validate", "/runs"):
        response = client.post(base + path, json=config)
        assert response.status_code == 422 and response.json()["code"] == "inspector_invalid"
        assert "EVAL_ONLY_SENTINEL" not in response.text
    assert not get_db().one("SELECT id FROM runs")
    assert not get_db().one("SELECT id FROM acceptance_jobs")
    assert not get_db().one("SELECT item_id FROM sealed_artifacts WHERE access_state!='sealed'")


def test_bound_exam_can_finish_under_original_contract_while_new_version_cannot_borrow_it(client):
    base, c, config = setup(client)
    old = confirm(client, base, save(client, base, c))
    run = start(client, base, config, old)
    url = f"{API}/runs/{run['id']}"
    assert client.post(url + "/lock", json={"candidate_id": "baseline"}).is_success
    assert accept_fixture_batch(client, url + "/accept").json()["state"] == "waiting_human"
    review = client.get(url + "/acceptance-review").json()
    before = get_db().one("SELECT count(*) FROM ledger")[0]
    fresh = save(client, base, {**c, "output_protocol": "另一种表示法"})
    pending = client.post(url + "/accept")
    assert pending.status_code == 202 and pending.json()["state"] == "waiting_human", pending.text
    confirm(client, base, fresh)
    assert client.put(base + "/goal", json={"goal": "下一轮新任务"}).is_success
    assert client.post(base + "/manifests/freeze", json={"seed": 1234}).is_success
    for pair in review["pairs"]:
        for side in ("A", "B"):
            assert submit(client, run, review, pair, side).is_success
    result = client.post(url + "/accept")
    assert result.status_code == 202, result.text
    assert result.json()["stats"]["inspector_binding"]["hash"] == old["hash"]
    assert not result.json()["formal_eligible"]
    assert client.get(base + "/progress").json()["active_task"] is None
    assert get_db().one("SELECT count(*) FROM ledger")[0] == before


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("failure", ["dev", "select", None])
def test_critical_search_errors_cannot_be_locked_or_spend_an_exam(client, monkeypatch, structured, failure):
    from prompt_lib import engine
    base, c, config = setup(client, structured=structured)
    config["optimization"]["max_candidates"] = 1
    active = confirm(client, base, save(client, base, c))
    wrong, correct = ('{"amount":2}', '{"amount":1}') if structured else ("通过", "退回")
    bad_item = (config["data"][failure + "_item_ids"][0] if failure else None)
    target = get_db().one("SELECT case_id FROM dataset_items WHERE id=?", (bad_item,)) if failure else None

    class Provider(MockProvider):
        def complete(self, role, model, messages, params, fingerprint):
            if role == "optimizer":
                result = json.dumps({"new_body": "逐条复核后输出。", "hypothesis": "复核",
                                     "change_summary": "加上复核要求"})
            elif role == "generation":
                revised = "逐条复核" in messages[0]["content"]
                fail = target and target["case_id"] in messages[1]["content"]
                result = correct if revised and not fail else wrong
            else:
                return super().complete(role, model, messages, params, fingerprint)
            return CallResult(result, "stop", {"in": 5, "out": 5})

    monkeypatch.setattr(engine, "_get_provider", Provider)
    run = start(client, base, config, active)
    candidate = run["candidates"][0]
    assert candidate["metric_summary"]["critical_errors"] == int(failure == "dev")
    assert candidate["selection"]["candidate_metric_summary"]["critical_errors"] == int(failure == "select")
    url = f"{API}/runs/{run['id']}"
    locked = client.post(url + "/lock", json={"candidate_id": candidate["candidate_id"]})
    if not failure:
        assert candidate["decision"] == "kept" and locked.status_code == 200, locked.text
        assert accept_fixture_batch(client, url + "/accept").json()["state"] == "waiting_human"
        return
    assert candidate["decision"] == "discarded"
    assert locked.status_code == 422 and locked.json()["code"] == "inspector_critical_risk"
    # A lock persisted by an older build must not bypass the same check at exam binding.
    get_db().execute("UPDATE runs SET locked_candidate=? WHERE id=?", (candidate["candidate_id"], run["id"]))
    rejected = accept_fixture_batch(client, url + "/accept")
    assert rejected.status_code == 422 and rejected.json()["code"] == "inspector_critical_risk"
    assert not get_db().one("SELECT id FROM acceptance_jobs")
    assert not get_db().one("SELECT item_id FROM sealed_artifacts WHERE access_state!='sealed'")
    assert not get_db().one("SELECT run_id FROM ledger WHERE phase='acceptance'")
