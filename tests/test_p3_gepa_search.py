"""P3: the same approved evidence boundary must drive real SDK proposals.

Only synthetic cases, loopback fixtures and the pinned local SDK are used.
These tests measure orchestration and selection, not a vendor's model quality.
"""
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
from types import SimpleNamespace

import pytest

from prompt_gepa.adapter import PromptAdapter, reflection_details
from prompt_gepa.search import PairedQualityImprovement, optimize
from prompt_lib.core import BizError
from prompt_lib.db import get_db
from prompt_lib.domain import DataService, FeedbackService, ProjectsService, RubricService
from prompt_lib.gepa_search import ApplicationSearch
from prompt_lib.ledger import BudgetState, Ledger
from .conftest import import_items, start_run, wait_run
from .test_content_protocol import prepare

API = "/workflow-api/v1"
SECRET = "NEVER_REFLECT_GOLD_237"
SCHEMA = {"type": "object", "properties": {"approved": {"type": "boolean"}},
          "additionalProperties": False, "required": ["approved"]}
METRIC = {"type": "structured", "reference_field": "gold", "schema": SCHEMA}
SEED = "审核是否通过，返回 JSON。"
EDIT_A = SEED + "明确输出 approved 布尔字段。"
EDIT_B = EDIT_A + "复核所有否定表达。"


def test_safe_diagnostics_are_idempotent_and_do_not_expand_the_frozen_schema():
    feedback = {"metric": {"status": "format_failure", "usable": False,
                           "reference": SECRET, "prediction": SECRET,
                           "fields": {"approved": {"matched": False, "invalid": True, "gold": SECRET},
                                      SECRET: {"matched": False, "missing": True}},
                           "extra_field_count": 1},
                "diagnosis": {"field_errors": [{"field": SECRET, "error": "missing"},
                                                {"field": "approved", "error": SECRET}],
                              "error_types": [SECRET]}}
    once = reflection_details(feedback, "{}", metric_config=METRIC)
    assert once["metric"] == {"status": "format_failure", "usable": False}
    assert once["diagnosis"] == {"field_errors": [{"field": "approved", "error": "invalid"}],
                                 "error_types": ["format_failure", "extra_field"]}
    assert once == reflection_details(once, "{}", metric_config=METRIC)
    assert SECRET not in json.dumps(once)


def test_mixed_batch_routes_only_verified_dev_cases_and_rejects_trace_mutation(client, monkeypatch):
    data, captures = prepare(client, monkeypatch)
    ids = data["item_ids"][:6]
    feedback = FeedbackService()
    feedback.add(data["pid"], ids[4], "REVIEW_NOT_AN_AUTO_PASS",
                 severity="severe", status="confirmed_error")
    feedback.add(data["pid"], ids[0], "RESOLVED_MUST_NOT_BLOCK",
                 severity="severe", status="resolved")
    seed = start_run(client, data["pid"], data["prompt_id"], data["rubric_id"],
                     dev_ids=ids, max_candidates=0)
    snapshot = seed["snapshot"]
    snapshot["data"]["select_item_ids"] = data["item_ids"][8:10]
    db = get_db()
    app = ApplicationSearch(db, ProjectsService().get(data["pid"]), snapshot, seed["id"],
                            BudgetState(seed["budget"]), Ledger(db), lambda: False)
    app.adapter.batch_factory = SimpleNamespace
    dims = [d["name"] for d in app._rubric["dimensions"]]
    # The frozen protocol requires >=2 only on the first dimension.
    def generate(db, project, version, item, *args, **kwargs):
        i = ids.index(item["id"])
        return {"status": "failed" if i == 3 else "ok", "text": f"OUT_{i}", "id": f"o{i}"}

    def evaluate(text, *args, **kwargs):
        if text == "OUT_2":
            return {"abstain": True, "error": "bad_json"}
        if text == "OUT_5":
            return {"abstain": True, "error": "AUTH_FAILED"}
        return {"abstain": False, "severe": False, "task_protocol": data["protocol"],
                "scores": {d: (1 if text == "OUT_1" or i else 2) for i, d in enumerate(dims)}}

    monkeypatch.setattr("prompt_lib.gepa_search.generate_once", generate)
    monkeypatch.setattr("prompt_lib.gepa_search.evaluate_once", evaluate)
    captures.clear()
    parent = {"body": app.baseline["body"]}
    batch = app.adapter.evaluate([app.adapter.train[key] for key in ids], parent, True)
    rows = [row["result"] for row in batch.trajectories]
    assert [r["observation_state"] for r in rows] == [
        "pass", "fail", "unknown", "provider_error", "human_conflict", "provider_error"]
    assert [r["quality_score"] for r in rows] == [1., 0., None, None, None, None]
    assert batch.scores == [1., 0., 0., 0., 0., 0.]
    # No confirmed failure: no physical optimizer request, not a negative example.
    restricted = SimpleNamespace(trajectories=batch.trajectories[2:])
    skipped = app.adapter.make_reflective_dataset(parent, restricted, ["body"])
    assert app.propose_protocol_revision(parent, skipped, ["body"]) == {}
    assert not captures
    records = app.adapter.make_reflective_dataset(parent, batch, ["body"])
    tampered = deepcopy(records)
    tampered["body"][0]["Generated Outputs"] = SECRET
    with pytest.raises(BizError) as invalid:
        app.propose_protocol_revision(parent, tampered, ["body"])
    assert invalid.value.code == "GEPA_REFLECTION_INVALID" and not captures
    records["body"].append(deepcopy(records["body"][0]))  # padded SDK batch
    assert app.propose_protocol_revision(parent, records, ["body"]) == {"body": "LOW_MEAN_GOOD"}
    messages = "\n".join(m["content"] for role, request in captures if role == "optimizer" for m in request)
    assert messages.count("OUT_0") == messages.count("OUT_1") == 1
    assert f"【正确案例 {ids[0]}】" in messages and f"【失败案例 {ids[1]}】" in messages
    assert all(token not in messages for token in ["OUT_2", "OUT_3", "OUT_4", "OUT_5",
                                                  "REVIEW_NOT_AN_AUTO_PASS", SECRET])
    event = app.proposals[0]
    assert event["positive_item_ids"] == [ids[0]] and event["failure_item_ids"] == [ids[1]]
    assert event["state_counts"] == {"pass": 1, "fail": 1, "unknown": 1,
                                     "human_conflict": 1, "provider_error": 2}
    assert event["excluded_by_state"]["human_conflict"] == [ids[4]]


def test_unpaired_or_recovered_measurements_do_not_create_quality_gains():
    def batch(scores):
        return SimpleNamespace(trajectories=[{"case": {"id": i}, "result": {"quality_score": x}}
                                             for i, x in enumerate(scores)])
    criterion = PairedQualityImprovement()
    proposal = SimpleNamespace(eval_before=batch([0., 1., None]), eval_after=batch([0., 1., 1.]))
    assert not criterion.should_accept(proposal, None)
    proposal.eval_after = batch([1., None, 1.])
    assert not criterion.should_accept(proposal, None)
    proposal.eval_after = batch([1., 1., None])
    assert criterion.should_accept(proposal, None)
    proposal.eval_after.trajectories[0]["case"]["id"] = 4
    assert not criterion.should_accept(proposal, None)


def test_actual_sdk_does_not_advance_on_unknown_to_known_alone():
    pytest.importorskip("gepa")
    def cases(purpose):
        return [{"purpose": purpose, "id": f"{purpose}-{i}", "source_group": f"{purpose}{i}",
                 "input": i} for i in range(3)]

    def evaluate(body, case):
        unknown = body == "base" and case["input"] == 0
        good = case["input"] != 1 and not unknown
        return {"status": "evaluation_unknown" if unknown else "ok",
                "score": int(good), "usable": None if unknown else good, "output": str(good)}

    adapter = PromptAdapter(cases("dev"), cases("select"), evaluate, lambda: False)
    adapter.paired_quality_only = True
    adapter.propose_new_texts = lambda *args: {"body": "recovered"}
    result = optimize("base", adapter, lambda _: pytest.fail(), max_metric_calls=9)
    assert result["candidates"] == [{"body": "base"}] and result["best_idx"] == 0
    assert any(r["body"] == "recovered" for r in result["evaluations"])


@contextmanager
def _vendor(mode):
    """Actual local HTTP transport; rule-based fixture, never a paid endpoint."""
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            role, messages = body["model"], body["messages"]
            seen.append((role, messages))
            text = "\n".join(m["content"] for m in messages)
            if role == "generation":
                prompt = messages[0]["content"]
                key = re.search(r"input：CASE_([ds]\d)\b", text).group(1)
                passing = {SEED: {"d0", "s0"}, EDIT_A: {"d0", "d1", "s0", "s1"},
                           EDIT_B: {"d0", "d1", "d2", "s1", "s2"}}[prompt]
                if mode == "conflict" and key == "d2":
                    passing.add("d2")
                output = ({"approved": True} if key in passing else
                          {} if key == "d1" else {"approved": False})
            elif role == "evaluation":
                generated = json.loads(re.search(r"<output>\n(.*?)\n</output>", text, re.S).group(1))
                output = {"abstain": False, "scores": {"正确": 2 if generated.get("approved") else 1},
                          "severe": False, "violations": []}
            else:
                old = re.search(r"<current_prompt>\n(.*?)\n</current_prompt>", text, re.S).group(1)
                if mode == "evolve":
                    new = {SEED: EDIT_A, EDIT_A: EDIT_B, EDIT_B: EDIT_B}[old]
                elif mode == "guard":
                    new = old + " {{gold}}"
                else:
                    new = old
                output = {"new_body": new, "change_summary": "局部修订",
                          "hypothesis": "先补齐缺失字段，再检查否定词；假设待复测"}
                if mode == "evolve":
                    output["reflection_plan"] = [{
                        "case_id": re.search(r"【失败案例 ([^】]+)】", text).group(1),
                        "current_rule": "审核结果", "cause_hypothesis": "格式不明确",
                        "minimal_edit": "补充字段格式", "protect": "保留已通过的布尔判断"}]
            content = json.dumps(output, ensure_ascii=False) if mode != "invalid" or role != "optimizer" else "{"
            response = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 40, "completion_tokens": 12}}
            raw = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/v1", seen
        finally:
            httpd.shutdown()
            thread.join(5)


def _run_http(client, mode):
    pytest.importorskip("gepa")
    contract = {"label": "审批", "runtime_fields": [{"name": "input"}],
                "evaluation_fields": [{"name": "gold"}, {"name": "note"}], "is_demo": True,
                "dimensions": [{"name": "正确", "anchors": {"0": "错", "1": "低", "2": "中", "3": "对"}}]}
    project = client.post(API + "/projects", json={"name": "GEPA local", "task_type": "custom",
                          "goal": "审核", "contract": contract}).json()
    pid = project["id"]
    endpoint = f"{API}/projects/{pid}"
    groups = {"dev": ["d0", "d1", "d2"], "select": ["s0", "s1", "s2"], "sealed_test": ["holdout"]}
    import_items(client, pid, [{"case_id": k, "source_group_id": "src-" + k, "origin": "synthetic",
                                "runtime_input": {"input": "CASE_" + k},
                                "evaluation_only": {"gold": '{"approved":true}', "note": SECRET + k}}
                               for keys in groups.values() for k in keys])
    service = DataService()
    ids = {row["case_id"]: row["id"] for row in service.list_items(pid)["items"]}
    for split, keys in groups.items():
        service.assign_split(pid, [ids[k] for k in keys], split)
    manifest = service.freeze_manifest(pid)
    prompt = client.post(endpoint + "/prompts", json={"name": "基线", "body": SEED,
                                                        "variables": ["input"]}).json()
    rubric = client.post(endpoint + "/rubrics").json()
    if mode == "conflict":
        schema = rubric["schema"]
        schema.update(severity_examples=["不能编造审核条件。"], task_protocol={
            "goal": "按审批说明检查", "scope": "布尔值", "usable_criterion": "符合标准",
            "thresholds": {"正确": 2}})
        RubricService().update_draft(rubric["id"], schema)
        FeedbackService().add(pid, ids["d2"], "MANUAL_CONFLICT", status="confirmed_error", severity="severe")
    assert client.post(f"{API}/rubrics/{rubric['id']}/publish").status_code == 200
    with _vendor(mode) as (url, seen):
        configured = client.put(API + "/settings/connections", json={
            "id": "conn_sdk_fixture", "name": "SDK fixture", "provider": "openai_compat",
            "base_url": url, "model": "generation", "api_key": "local-only"})
        assert configured.status_code in (200, 201), configured.text
        models = {role: {"connection_id": "conn_sdk_fixture", "model": role}
                  for role in ("generation", "evaluation", "optimizer")}
        if mode != "conflict":
            models["evaluation"]["metric"] = METRIC
        draft = {"mode": "explore", "prompt": {"baseline_id": prompt["id"]}, "seed": 1,
                 "rubric_id": rubric["id"], "manifest_id": manifest["manifest_id"],
                 "data": {"dev_item_ids": [ids[key] for key in groups["dev"]],
                          "select_item_ids": [ids[key] for key in groups["select"]]},
                 "models": models, "optimization": {"strategy": "gepa", "max_candidates": 3,
                     "gepa_max_metric_calls": 21 if mode == "evolve" else 12,
                     "dev_sample_size": 3, "min_delta": 0.02},
                 "budget": {"mode": "token", "total_limit": 1000000, "search_limit": 800000,
                            "acceptance_limit": 100000}, "acceptance": {"evaluation_source": "human"}}
        response = client.post(endpoint + "/runs", json=draft)
        assert response.status_code == 202, response.text
        run = wait_run(client, response.json()["id"])
    events = client.get(f"{API}/runs/{run['id']}/events").json()["events"]
    expected = {"generation", "optimizer"}
    if mode == "conflict":
        expected.add("evaluation")
    assert {role for role, _ in seen} == expected
    # The rubric judge is allowed to see the reference. No other role is.
    outbound = json.dumps([messages for role, messages in seen if role != "evaluation"], ensure_ascii=False)
    assert not any(token in outbound for token in (SECRET, "evaluation_only", "CASE_holdout"))
    requests = ["\n".join(m["content"] for m in messages) for role, messages in seen if role == "optimizer"]
    assert all("CASE_s" not in request for request in requests)
    return run, requests, ids, events, seen


def test_real_http_sdk_preserves_positives_pareto_parent_and_rejects_selection_regression(client):
    run, requests, ids, events, seen = _run_http(client, "evolve")
    assert run["state"] == "completed", run["error"]
    assert run["snapshot"]["package_lock"]["gepa"] == "0.1.4"
    assert len(requests) == 2
    assert f"【正确案例 {ids['d0']}】" in requests[0]
    assert f"【失败案例 {ids['d1']}】" in requests[0] and f"【失败案例 {ids['d2']}】" in requests[0]
    assert f"【正确案例 {ids['d1']}】" in requests[1]
    assert all(text in requests[0] for text in ("field_errors", "missing", "mismatch", "approved"))
    proposals = [e["payload"] for e in events if e["type"] == "gepa_proposal"]
    assert len(proposals) == 2
    assert proposals[1]["parent_id"] == proposals[0]["candidate_id"]
    assert proposals[0]["search_policy"] == {
        "candidate_selection_strategy": "pareto", "frontier_type": "instance", "use_merge": False,
        "acceptance": "paired_known_strict_gain", "component": "body"}
    persisted = get_db().one("SELECT parent_id FROM prompt_versions WHERE id=?", (proposals[1]["candidate_id"],))
    assert persisted[0] == proposals[0]["candidate_id"]
    assert proposals[0]["reflection_plan"][0]["causal_claim_verified"] is False
    assert set(proposals[1]["positive_item_ids"]) == {ids["d0"], ids["d1"]}
    assert len(run["candidates"]) == 2
    a, b = run["candidates"]
    assert a["decision"] == "kept" and a["selection"]["passed"]
    assert run["current_best_pv"] == a["prompt_version_id"]
    assert a["selection"]["baseline_score"] < a["selection"]["candidate_score"]
    assert a["selection"]["candidate_score"] == b["selection"]["candidate_score"]
    assert b["decision"] == "discarded" and not b["selection"]["passed"]
    assert b["selection"]["regressions"] == 1 and b["score"] > a["score"]
    assert b["gepa"]["parents"] == [1] and ids["s2"] in b["gepa"]["frontier_cases"]
    assert len([r for r, _ in seen if r == "generation"]) == 18  # 6 cases × 3 bodies, no repeats


@pytest.mark.parametrize("mode", ["no_change", "guard", "invalid"])
def test_real_sdk_no_change_or_unsafe_edit_never_spawns_phantom_candidates(client, mode):
    run, requests, ids, events, seen = _run_http(client, mode)
    assert len(requests) == 1  # order and padding cannot trigger another identical paid request
    assert len([r for r, _ in seen if r == "generation"]) == 6
    assert not run["candidates"]
    assert not any(e["type"] == "gepa_proposal" for e in events)
    if mode == "invalid":
        assert run["state"] == "failed" and run["error"]
    else:
        assert run["state"] == "completed", run["error"]
        assert run["stop_reason"] in ("no_change", "no_improvement")
        event = "gepa_no_change" if mode == "no_change" else "gepa_rejected"
        reasons = [e["payload"]["reason"] for e in events if e["type"] == event]
        assert reasons == ["unchanged_body" if mode == "no_change" else "VARIABLE_NOT_ALLOWED"]


def test_real_http_content_protocol_routes_human_conflict_outside_both_groups(client):
    run, requests, ids, events, seen = _run_http(client, "conflict")
    assert run["state"] == "completed", run["error"]
    assert len(requests) == 1 and not run["candidates"]
    assert f"【正确案例 {ids['d0']}】" in requests[0]
    assert f"【失败案例 {ids['d1']}】" in requests[0]
    assert "CASE_d2" not in requests[0] and "MANUAL_CONFLICT" not in requests[0]
    event, = [e["payload"] for e in events if e["type"] == "gepa_no_change"]
    assert event["excluded_by_state"]["human_conflict"] == [ids["d2"]]
    assert event["state_counts"]["pass"] == event["state_counts"]["fail"] == 1
    assert event["protocol_hash"] == run["snapshot"]["task_protocol_binding"]["protocol_hash"]
    assert any(SECRET in str(messages) for role, messages in seen if role == "evaluation")
