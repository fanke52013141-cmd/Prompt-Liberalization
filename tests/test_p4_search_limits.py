"""Real pinned engine + loopback transport only. No external API or credentials."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

from prompt_gepa.adapter import PromptAdapter
from prompt_gepa.search import optimize
from prompt_lib import search_limits
from prompt_lib.core import BizError
from prompt_lib.db import get_db
from prompt_lib.gepa_search import ApplicationSearch
from prompt_lib.providers import MockProvider
from .conftest import setup_project_with_data, wait_run

API = "/workflow-api/v1"


def _adapter(*, unknown=False, unchanged=False):
    def cases(split):
        return [{"purpose": split, "id": split + str(i), "source_group": split + str(i),
                 "input": str(i)} for i in range(3)]
    seen = []

    def evaluate(body, case):
        seen.append((body, case["id"]))
        return {"status": "evaluation_unknown" if unknown else "ok", "output": body,
                "usable": None if unknown else body == "child", "score": int(body == "child")}

    adapter = PromptAdapter(cases("dev"), cases("select"), evaluate, lambda: False)
    adapter.paired_quality_only = True
    adapter.propose_new_texts = lambda *_: {} if unchanged else {"body": "child"}
    return adapter, seen


@pytest.mark.parametrize("cap", [1, 4, 7, 8, 9, 10, 11, 12, 13, 17, 40])
def test_sdk_complete_batches_and_counter_not_post_facto(cap):
    pytest.importorskip("gepa")
    adapter, seen = _adapter()
    result = optimize("seed", adapter, lambda _: pytest.fail(), max_metric_calls=cap)
    assert result["metric_calls"] == len(seen) == len(result["evaluations"]) <= cap
    if cap < 8:
        assert result["search_stop_reason"] == "metric_budget_insufficient"
        assert not seen and not result["candidates"] and result["best_idx"] is None
        return
    assert result["best_idx"] == 1 and result["candidates"][1] == {"body": "child"}
    assert result["search_stop_reason"] == "metric_budget"
    assert result["metric_remaining"] < result["next_round_reserve"]
    assert result["reflection_minibatch_size"] == min(3, (cap - 6) // 2)
    assert all(set(scores) == set(adapter.selection) for scores in result["selection_scores"])


def test_misbehaving_sdk_cannot_start_an_over_limit_batch(monkeypatch):
    from types import SimpleNamespace
    adapter, seen = _adapter()
    adapter.batch_factory = SimpleNamespace

    def oversize(seed_candidate, adapter, valset, **kwargs):
        adapter.evaluate(valset, seed_candidate)
        adapter.evaluate(valset * 2, seed_candidate)

    monkeypatch.setattr("prompt_gepa.search.load_sdk", lambda: SimpleNamespace(optimize=oversize))
    with pytest.raises(RuntimeError, match="未开始本批"):
        optimize("seed", adapter, lambda _: pytest.fail(), max_metric_calls=8)
    assert seen == [("seed", item) for item in adapter.selection]


@pytest.mark.parametrize("opts,reason,rounds", [
    ({"max_rounds": 1}, "max_rounds", 1),
    ({"stall_rounds": 2}, "stalled_no_gain", 2),
    ({"target_score": 0}, "selection_target", 0),
])
def test_real_sdk_stops_before_next_optimizer(opts, reason, rounds):
    pytest.importorskip("gepa")
    adapter, seen = _adapter(unchanged=True)
    result = optimize("seed", adapter, lambda _: pytest.fail(), max_metric_calls=100, **opts)
    assert (result["search_stop_reason"], result["rounds"]) == (reason, rounds)
    assert len(seen) == 3 + rounds * 3
    assert result["candidates"] == [{"body": "seed"}]


def test_unknown_placeholder_is_not_evidence_of_target():
    pytest.importorskip("gepa")
    adapter, _ = _adapter(unknown=True, unchanged=True)
    result = optimize("seed", adapter, lambda _: pytest.fail(), max_metric_calls=100,
                      target_score=0, max_rounds=1)
    assert result["search_stop_reason"] == "max_rounds"
    assert not search_limits.reached_target({"quality_n": 0, "quality_score": 0}, 0)


def _draft(client, strategy="gepa", **limits):
    data = setup_project_with_data(client)
    root = f"{API}/projects/{data['pid']}"
    return root, {
        "mode": "explore", "prompt": {"baseline_id": data["prompt_id"]},
        "manifest_id": client.get(root + "/manifests").json()["manifests"][0]["id"],
        "rubric_id": data["rubric_id"], "data": {"dev_item_ids": data["item_ids"][:3],
            "select_item_ids": data["item_ids"][8:10]},
        "models": {role: {"connection_id": "conn_mock"} for role in ("generation", "evaluation", "optimizer")},
        "optimization": {"strategy": strategy, "gepa_max_metric_calls": 8, "max_rounds": 1,
                         "dev_sample_size": 3, "min_delta": .02, **limits},
        "budget": {"mode": "token", "total_limit": 2000000, "search_limit": 1500000,
                   "acceptance_limit": 500000}, "acceptance": {"evaluation_source": "human"}}


def _start(client, root, draft):
    response = client.post(root + "/runs", json=draft)
    assert response.status_code == 202, response.text
    return wait_run(client, response.json()["id"])


@contextmanager
def _transport(client, draft, *, on_call=None, fail_optimizer=False):
    wire = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            role = data["model"]
            wire.append(role)
            if on_call:
                on_call()
            if fail_optimizer and role == "optimizer":
                self.send_error(503)
                return
            out = MockProvider({}).complete(role, role, data["messages"], data, "limits")
            body = json.dumps({"choices": [{"message": {"content": out.text},
                                              "finish_reason": out.finish}],
                               "usage": {"prompt_tokens": 30, "completion_tokens": 40}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = client.put(API + "/settings/connections", json={
                "id": "only_local_p4", "name": "local P4", "provider": "openai_compat",
                "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                "model": "generation", "api_key": "local-only"})
            assert result.is_success, result.text
            draft["models"] = {k: {"connection_id": "only_local_p4", "model": k} for k in draft["models"]}
            yield wire
        finally:
            server.shutdown()
            thread.join(5)


def test_api_refuses_impossible_limits_before_baseline(client):
    pytest.importorskip("gepa")
    root, draft = _draft(client)
    for key, invalid in (("gepa_max_metric_calls", 5), ("target_score", 2),
                         ("timeout_seconds", -1), ("max_model_calls", 2.5),
                         ("max_rounds", False), ("stall_rounds", 0)):
        bad = {**draft, "optimization": {**draft["optimization"], key: invalid}}
        for path in ("/runs/validate", "/runs"):
            response = client.post(root + path, json=bad)
            assert response.status_code == 422, response.text
            assert "optimization." + key in response.json()["field_errors"]
    assert not client.get(root + "/runs").json()["runs"]
    assert not get_db().query("SELECT * FROM ledger")


@pytest.mark.parametrize("strategy", ["reflection", "gepa"])
def test_http_model_attempt_cap_and_roles_are_distinct(client, strategy):
    if strategy == "gepa":
        pytest.importorskip("gepa")
    root, draft = _draft(client, strategy, max_model_calls=3)
    with _transport(client, draft) as wire:
        run = _start(client, root, draft)
    assert run["state"] == "cancelled" and run["stop_reason"] == "search_call_limit"
    assert run["search_usage"]["model_calls"] == len(wire) == 3
    assert Counter(wire) == Counter(run["search_usage"]["model_calls_by_role"])
    assert not run["candidates"] and not run["budget"]["reserved"]["search"]


@pytest.mark.parametrize("strategy", ["reflection", "gepa"])
def test_no_new_send_after_inflight_deadline(client, strategy, monkeypatch):
    if strategy == "gepa":
        pytest.importorskip("gepa")
    root, draft = _draft(client, strategy, timeout_seconds=5)

    class Clock(datetime):
        delay = 0

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=cls.delay)

    monkeypatch.setattr(search_limits, "datetime", Clock)
    with _transport(client, draft, on_call=lambda: setattr(Clock, "delay", 10)) as wire:
        run = _start(client, root, draft)
    assert run["state"] == "cancelled" and run["stop_reason"] == "search_timeout"
    assert wire == ["generation"]
    assert run["budget"]["spent"]["search"] == 70 and not run["budget"]["reserved"]["search"]


def test_gepa_http_503_no_retry_or_false_result(client):
    pytest.importorskip("gepa")
    root, draft = _draft(client)
    with _transport(client, draft, fail_optimizer=True) as wire:
        run = _start(client, root, draft)
    assert run["state"] == "paused_interrupted" and run["stop_reason"] == "call_result_unconfirmed"
    assert wire.count("optimizer") == 1 and wire[-1] == "optimizer"
    assert not run["candidates"] and run["budget"]["reserved"]["search"] > 0
    assert run["search_usage"]["model_calls"] == len(wire)


def test_gepa_resume_replays_completed_slots_once_then_completes(client, monkeypatch):
    pytest.importorskip("gepa")
    root, draft = _draft(client)
    original = ApplicationSearch._evaluate_callback
    fresh = []

    def intercept(self, body, item):
        if len(fresh) == 3:
            raise BizError("BUDGET_EXHAUSTED", "测试：在开发配对批次中途暂停。")
        fresh.append((body, item["id"]))
        return original(self, body, item)

    monkeypatch.setattr(ApplicationSearch, "_evaluate_callback", intercept)
    with _transport(client, draft) as wire:
        paused = _start(client, root, draft)
        assert paused["state"] == "paused_budget"
        assert paused["search_usage"]["metric_calls"] == 3
        assert not paused["candidates"]
        rid = paused["id"]
        monkeypatch.setattr(ApplicationSearch, "_evaluate_callback", original)
        response = client.post(f"{API}/runs/{rid}/resume")
        assert response.is_success, response.text
        run = wait_run(client, rid)
    assert run["state"] == "completed", run["error"]
    usage = run["search_usage"]
    events = client.get(f"{API}/runs/{rid}/events").json()["events"]
    metrics = [event["payload"]["count"] for event in events if event["type"] == "gepa_evaluation"]
    summary, = [event["payload"] for event in events if event["type"] == "gepa_completed"]
    assert 3 < summary["metric_calls"] == usage["metric_calls"] <= 8
    assert metrics == list(range(1, usage["metric_calls"] + 1))
    assert usage["model_calls"] == summary["model_calls"] == len(wire)
    assert Counter(wire) == Counter(summary["model_calls_by_role"])
    assert wire.count("optimizer") == 1
    assert not get_db().query("SELECT logical_id FROM ledger WHERE run_id=? GROUP BY logical_id HAVING COUNT(*)>1", (rid,))
    rows = get_db().query("SELECT result_json FROM gepa_metric_receipts WHERE run_id=?", (rid,))
    assert len(rows) == len(metrics)
    assert all("output" not in json.loads(r[0]) and "参考" not in r[0] for r in rows)


@pytest.mark.parametrize("timeline,summary,expected", [
    ([], None, (0, "receipts")),
    ([1, 2, 3, 1, 2, 3], None, (6, "legacy_events")),
    ([1, 2, 3], {}, (3, "legacy_events")),
    ([1, 2, 3], {"metric_calls": 12}, (12, "legacy_summary")),
])
def test_legacy_gepa_history_is_visible_without_manufacturing_receipts(client, monkeypatch, timeline, summary, expected):
    from prompt_lib.runs import RunService

    # Frozen legacy payloads: the per-process progress index can restart at 1.
    monkeypatch.setattr(RunService, "start", lambda self, rid: None)
    root, draft = _draft(client)
    response = client.post(root + "/runs", json=draft)
    assert response.status_code == 202, response.text
    rid = response.json()["id"]
    url = f"{API}/runs/{rid}"
    db = get_db()
    service = RunService(db)
    with db.tx() as conn:
        conn.execute("UPDATE runs SET state=? WHERE id=?",
                     ("paused_interrupted" if summary is None else "completed", rid))
        for count in timeline:
            service._emit(conn, rid, None, "gepa_evaluation", {"count": count})
        if summary is not None:
            service._emit(conn, rid, None, "gepa_completed", summary)
        service._emit(conn, rid + "-other", None, "gepa_evaluation", {"count": 999})

    before = client.get(url + "/events").json()
    for _ in range(2):
        usage = client.get(url + "?detail=true").json()["search_usage"]
        assert (usage["metric_calls"], usage.get("metric_calls_source")) == expected
        assert usage["max_model_calls"] is None and usage["model_calls"] == 0
    assert client.get(url + "/events").json() == before
    assert not db.query("SELECT 1 FROM gepa_metric_receipts WHERE run_id=?", (rid,))
    assert not db.query("SELECT 1 FROM ledger WHERE run_id=?", (rid,))


def test_current_gepa_receipts_ignore_extra_historical_evaluation_events(client):
    from prompt_lib.runs import RunService

    pytest.importorskip("gepa")
    root, draft = _draft(client)
    run = _start(client, root, draft)
    rid = run["id"]
    assert run["state"] == "completed"
    db = get_db()
    count = db.one("SELECT COUNT(*) FROM gepa_metric_receipts WHERE run_id=?", (rid,))[0]
    assert count > 0 and run["search_usage"]["metric_calls"] == count

    service = RunService(db)
    with db.tx() as conn:
        service._emit(conn, rid, None, "gepa_evaluation", {"count": 999})
        service._emit(conn, rid, None, "gepa_completed", {"metric_calls": 999})
    usage = client.get(f"{API}/runs/{rid}?detail=true").json()["search_usage"]
    assert usage["metric_calls"] == count and usage["metric_calls_source"] == "receipts"
    assert usage["model_calls"] == run["search_usage"]["model_calls"]
    assert db.one("SELECT COUNT(*) FROM gepa_metric_receipts WHERE run_id=?", (rid,))[0] == count


def test_project_delete_cleans_only_its_metric_receipts(client):
    pytest.importorskip("gepa")
    db = get_db()

    def receipts(run_id):
        return [tuple(row) for row in db.query(
            "SELECT position,identity_hash,result_hash FROM gepa_metric_receipts WHERE run_id=? ORDER BY position",
            (run_id,))]

    a, config_a = _draft(client)
    b, config_b = _draft(client)
    first, second = _start(client, a, config_a), _start(client, b, config_b)
    assert first["state"] == second["state"] == "completed"
    before_a, before_b = receipts(first["id"]), receipts(second["id"])
    assert before_a and before_b
    assert client.post(a + "/archive").is_success
    assert receipts(first["id"]) == before_a  # archive is not deletion
    assert client.delete(a).json() == {"deleted": first["project_id"]}
    assert not receipts(first["id"])
    assert receipts(second["id"]) == before_b
    assert client.get(b).is_success
