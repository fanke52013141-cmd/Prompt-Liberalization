"""P4 lifecycle checks through the public workflow API; no external providers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from .conftest import setup_project_with_data
from .test_runs import _draft
from prompt_lib import runs
from prompt_lib.core import BizError
from prompt_lib.db import DB, get_db

API = "/workflow-api/v1"


def _wait(client, url, expected):
    deadline = time.monotonic() + 15
    while True:
        item = client.get(url + "?detail=true").json()
        if item["state"] == expected:
            return item
        assert item["state"] in ("queued", "running", "stopping") and time.monotonic() < deadline, item
        time.sleep(.01)


def _human(client, rounds=3, *, key="human"):
    fixture = setup_project_with_data(client)
    endpoint = f"{API}/projects/{fixture['pid']}/runs"
    draft = _draft(fixture, optimization={"max_rounds": rounds, "stall_rounds": 5,
                                         "dev_sample_size": 3, "human_in_loop": True})
    result = client.post(endpoint, json=draft, headers={"Idempotency-Key": key})
    assert result.status_code == 202, result.text
    return endpoint, draft, f"{API}/runs/{result.json()['id']}"


def _event_types(client, url):
    events = client.get(url + "/events").json()["events"]
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    return [e["type"] for e in events]


def test_waiting_human_cancel_is_immediate_preserves_results_and_never_relaunches(client):
    endpoint, draft, url = _human(client)
    waiting = _wait(client, url, "waiting_human")
    runs.RunService.drain_workers(timeout=3)
    assert waiting["round_no"] == 1 and waiting["stop_reason"] and waiting["baseline_measured"]
    revision = waiting["revision"]
    attempts = client.get(url + "/ledger/attempts").json()["attempts"]
    assert attempts and not any(row["status"] == "reserved" for row in attempts)
    assert client.post(url + "/resume").status_code == 409
    assert client.post(url + "/continue", json={"feedback": "不得静默改写冻结意见"}).status_code == 422
    for invalid in (True, None, -1, "1", 1.5):
        assert client.post(url + "/cancel", json={"revision": invalid}).status_code == 422
    assert client.post(url + "/cancel", json={"revision": revision-1}).status_code == 409
    assert client.get(url).json()["state"] == "waiting_human"

    result = client.post(url + "/cancel", json={"revision": revision})
    assert result.status_code == 200 and result.json()["state"] == "cancelled"
    for _ in range(2):
        assert client.post(url + "/cancel", json={"revision": revision}).json()["revision"] == revision + 1
        assert client.post(endpoint, json=draft, headers={"Idempotency-Key": "human"}).json()["state"] == "cancelled"
        assert client.post(url + "/continue").status_code == client.post(url + "/resume").status_code == 409
    assert runs.RunService().recover_interrupted() == []
    final = client.get(url + "?detail=true").json()
    for field in ("snapshot_hash", "baseline_detail", "candidates", "rounds", "budget"):
        assert final[field] == waiting[field]
    assert client.get(url + "/ledger/attempts").json()["attempts"] == attempts
    events = _event_types(client, url)
    assert events.count("cancelled") == events.count("started") == 1 and "completed" not in events
    assert not client.get(endpoint.removesuffix("/runs") + "/progress").json()["active_task"]


def test_final_round_does_not_require_a_noop_continue(client):
    _, _, url = _human(client, 1)
    run = _wait(client, url, "completed")
    assert run["round_no"] == 1 and "waiting_human" not in _event_types(client, url)


def test_late_previous_worker_cannot_replace_newer_human_checkpoint(client, monkeypatch):
    saved, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = runs.RunService._pause_for_human
    late = []

    def paused(self, rid, number, reason):
        original(self, rid, number, reason)
        if number != 1:
            return
        saved.set()
        release.wait(12)
        for write in (lambda: self._persist_progress(rid, 99, "foreign", 99),
                      lambda: self._record_round(rid, 99, "scored"),
                      lambda: self._set_state(rid, "completed", "done")):
            try:
                write()
            except BizError as exc:
                late.append(exc.code)
        finished.set()

    monkeypatch.setattr(runs.RunService, "_pause_for_human", paused)
    _, _, url = _human(client)
    try:
        assert saved.wait(10)
        prior = _wait(client, url, "waiting_human")
        barrier = threading.Barrier(2)

        def resume(_):
            barrier.wait(5)
            return client.post(url + "/continue", json={"revision": prior["revision"]}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(resume, range(2))) == [200, 409]
        current = _wait(client, url, "waiting_human")
        assert current["round_no"] == 2
        assert current["snapshot_hash"] == prior["snapshot_hash"]
        assert current["baseline_detail"] == prior["baseline_detail"]
        assert current["rounds"][0] == prior["rounds"][0]
        assert client.post(url + "/continue", json={"revision": prior["revision"]}).status_code == 409
    finally:
        release.set()
    assert finished.wait(5)
    assert late == ["RUN_CANCELLED"] * 3
    assert client.get(url + "?detail=true").json() == current
    assert _event_types(client, url).count("resumed") == 1


def test_double_submit_is_serialized_across_database_connections(client, monkeypatch):
    data = setup_project_with_data(client)
    db = get_db()
    second = DB(db.path)
    services = [runs.RunService(db), runs.RunService(second)]
    snapshot = services[0].validate_snapshot(data["pid"], _draft(data))
    start = threading.Barrier(2)
    read_settings = runs._settings

    def gate(*args):
        values = read_settings(*args)
        start.wait(5)
        return values

    # Both creations have finished resolving connections at the same instant.
    monkeypatch.setattr(runs, "_settings", gate)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            made = list(pool.map(lambda svc: svc.create_run(data["pid"], snapshot, "same"), services))
    finally:
        second._conn.close()
    assert len({row["id"] for row in made}) == 1
    assert db.one("SELECT COUNT(*) FROM runs WHERE project_id=?", (data["pid"],))[0] == 1
    rid = made[0]["id"]
    url = f"{API}/runs/{rid}"
    response = client.post(url + "/cancel", json={"revision": made[0]["revision"]})
    assert response.json()["state"] == "cancelled"
    services[0].start(rid)
    assert client.get(url).json()["state"] == "cancelled"
    assert not db.query("SELECT * FROM ledger WHERE run_id=?", (rid,))


def test_simultaneous_http_replays_launch_once_per_project_and_reject_foreign_ids(client, monkeypatch):
    data = [setup_project_with_data(client) for _ in range(2)]
    endpoints = [f"{API}/projects/{d['pid']}/runs" for d in data]
    drafts = [_draft(d, optimization={"max_rounds": 0, "dev_sample_size": 2}) for d in data]
    barrier = threading.Barrier(6)
    original = runs.RunService.create_run

    def create(*args):
        result = original(*args)
        barrier.wait(10)  # Six requests all observed queued before launch.
        return result

    def submit(index):
        return client.post(endpoints[index], json=drafts[index], headers={"Idempotency-Key": "same-key"})

    with monkeypatch.context() as tmp:
        tmp.setattr(runs.RunService, "create_run", create)
        with ThreadPoolExecutor(max_workers=6) as pool:
            result = list(pool.map(submit, [0, 1] * 3))
    assert [r.status_code for r in result] == [202] * 6
    assert len({r.json()["id"] for r in result}) == 2
    db = get_db()
    for index, fixture in enumerate(data):
        ids = {r.json()["id"] for r in result[index::2]}
        assert len(ids) == 1
        rid = ids.pop()
        url = f"{API}/runs/{rid}"
        run = _wait(client, url, "completed")
        assert run["project_id"] == run["snapshot"]["project_id"] == fixture["pid"]
        assert _event_types(client, url).count("started") == 1
        rows = db.query("SELECT * FROM outputs WHERE run_id=?", (rid,))
        assert len(rows) == 2
        assert all(r["project_id"] == fixture["pid"] and r["item_id"] in fixture["item_ids"] for r in rows)
        assert not db.query("SELECT logical_id FROM ledger WHERE run_id=? GROUP BY logical_id HAVING COUNT(*)>1", (rid,))
    assert client.post(endpoints[0], json={**drafts[0], "rubric_id": data[1]["rubric_id"]}).status_code == 422
    assert client.post(endpoints[0], json={**drafts[0], "prompt": drafts[1]["prompt"]}).status_code == 422
    assert db.one("SELECT COUNT(*) FROM runs")[0] == 2


def test_thread_start_failure_leaves_resumable_run_and_no_requests(client, monkeypatch):
    data = setup_project_with_data(client)
    url = f"{API}/projects/{data['pid']}/runs"
    draft = _draft(data)
    start = threading.Thread.start

    def deny(thread):
        if thread.name.startswith("prompt-run-"):
            raise RuntimeError("injected worker exhaustion")
        start(thread)

    with monkeypatch.context() as tmp:
        tmp.setattr(threading.Thread, "start", deny)
        response = client.post(url, json=draft, headers={"Idempotency-Key": "dispatch"})
        assert response.status_code == 503 and response.json()["code"] == "RUN_DISPATCH_FAILED"
    paused = client.post(url, json=draft, headers={"Idempotency-Key": "dispatch"}).json()
    assert paused["state"] == "paused_interrupted" and not paused["reconciliation_required"]
    endpoint = f"{API}/runs/{paused['id']}"
    assert not client.get(endpoint + "/ledger/attempts").json()["attempts"]
    assert client.post(endpoint + "/resume", json={"revision": paused["revision"]}).status_code == 200
    assert _wait(client, endpoint, "completed")["snapshot_hash"] == paused["snapshot_hash"]


def test_receipt_survives_interrupted_output_persistence(client, monkeypatch):
    db = get_db()
    execute = db.execute
    failed = []

    def fail_once(sql, params=()):
        if sql.startswith("INSERT INTO outputs") and not failed:
            failed.append(True)
            raise OSError("injected local write interruption")
        return execute(sql, params)

    monkeypatch.setattr(db, "execute", fail_once)
    _, _, url = _human(client, 1)
    prior = _wait(client, url, "paused_interrupted")
    assert failed and not prior["reconciliation_required"]
    first = db.one("SELECT * FROM ledger WHERE run_id=?", (prior["id"],))
    assert first["response_json"] and first["status"] == "ok"
    assert client.post(url + "/resume", json={"revision": prior["revision"]}).status_code == 200
    final = _wait(client, url, "completed")
    assert final["snapshot_hash"] == prior["snapshot_hash"]
    assert db.one("SELECT COUNT(*) FROM ledger WHERE logical_id=?", (first["logical_id"],))[0] == 1
    assert not db.query("SELECT logical_id FROM ledger WHERE run_id=? GROUP BY logical_id HAVING COUNT(*)>1", (prior["id"],))


@contextmanager
def _provider(client, role="generation", outcome="ok"):
    calls, entered, release = [], threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"])
            entered.set()
            if not release.wait(15) or outcome == "disconnect":
                self.close_connection = True
                return
            message = (json.dumps({"new_body": "先给结论，说明依据。", "hypothesis": "加强点评依据。"})
                       if outcome == "rewrite" else "confirmed response")
            body = json.dumps({"choices": [{"message": {"content": message},
                                           "finish_reason": "stop"}],
                               "usage": {"prompt_tokens": 7, "completion_tokens": 3}}).encode()
            self.send_response(400 if outcome == "rejected" else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        try:
            data = setup_project_with_data(client)
            result = client.put(API + "/settings/connections", json={
                "id": "conn_recovery", "name": "P4 loopback", "provider": "openai_compat",
                "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                "model": f"local-{role}", "api_key": "offline-only"})
            assert result.status_code == 200, result.text
            draft = _draft(data, optimization={"strategy": "single", "dev_sample_size": 2})
            draft["models"][role] = {"connection_id": "conn_recovery"}
            yield f"{API}/projects/{data['pid']}/runs", draft, calls, entered, release
        finally:
            release.set()
            server.shutdown()
            worker.join(5)


@pytest.mark.parametrize("outcome", ["ok", "disconnect"])
def test_http_in_flight_cancel_keeps_receipt_or_hold_and_stops_all_future_dispatches(client, outcome):
    with _provider(client, outcome=outcome) as (endpoint, draft, calls, entered, release):
        result = client.post(endpoint, json=draft)
        assert result.status_code == 202
        url = f"{API}/runs/{result.json()['id']}"
        assert entered.wait(5)
        active = client.get(url).json()
        reserved = active["budget"]["reserved"]["search"]
        assert reserved > 0
        for _ in range(2):
            stopping = client.post(url + "/cancel", json={"revision": active["revision"]}).json()
            assert stopping["state"] == "stopping" and stopping["revision"] == active["revision"] + 1
        assert client.post(url + "/resume").status_code == client.post(url + "/continue").status_code == 409
        release.set()
        final = _wait(client, url, "cancelled")
        assert final["baseline_detail"] == {} and not final["rounds"] and not final["candidates"]
        assert final["stop_reason"] == "user_cancelled"
        attempts = client.get(url + "/ledger/attempts").json()["attempts"]
        assert calls == ["local-generation"] and len(attempts) == 1, attempts
        if outcome == "ok":
            assert attempts[0]["status"] == "ok"
            assert final["budget"]["spent"]["search"] == 10 and final["budget"]["reserved"]["search"] == 0
        else:
            assert attempts[0]["status"] == "sent_unknown"
            assert final["budget"]["reserved"]["search"] == reserved
        types = _event_types(client, url)
        assert types.count("cancel_requested") == types.count("cancelled") == 1
        assert not {"completed", "baseline_done", "waiting_human"}.intersection(types)


def test_disconnected_request_blocks_relaunch_and_cancel_preserves_billable_hold(client):
    with _provider(client, outcome="disconnect") as (endpoint, draft, calls, entered, release):
        release.set()
        result = client.post(endpoint, json=draft)
        assert result.status_code == 202 and entered.wait(5)
        url = f"{API}/runs/{result.json()['id']}"
        pending = _wait(client, url, "paused_interrupted")
        assert pending["reconciliation_required"] and pending["stop_reason"] == "call_result_unconfirmed"
        reserved = pending["budget"]["reserved"]["search"]
        assert reserved > 0
        for _ in range(2):
            response = client.post(url + "/resume", json={"revision": pending["revision"]})
            assert response.status_code == 200 and response.json()["revision"] == pending["revision"]
        assert "resumed" not in _event_types(client, url)
        final = client.post(url + "/cancel", json={"revision": pending["revision"]}).json()
        assert final["state"] == "cancelled" and final["budget"]["reserved"]["search"] == reserved
        assert client.post(url + "/resume").status_code == 409
        attempts = client.get(url + "/ledger/attempts").json()["attempts"]
        assert calls == ["local-generation"] and len(attempts) == 1 and attempts[0]["status"] == "sent_unknown"
        record = attempts[0]
        path = f"{url}/ledger/{record['attempt_id']}"
        evidence = {"request_hash": record["request_hash"], "reason": "隔离故障测试", "evidence": "回环请求日志"}
        retry = client.post(path + "/authorize-retry", json={**evidence, "confirmed_possible_duplicate": True})
        assert retry.status_code == 409
        recovered = client.post(path + "/reconcile-response", json={
            **evidence, "text": "provider receipt", "finish": "stop", "actual_in": 7, "actual_out": 3})
        assert recovered.status_code == 200, recovered.text
        after = client.get(url).json()
        assert after["state"] == "cancelled" and after["budget"]["spent"]["search"] == 10
        assert after["budget"]["reserved"]["search"] == 0 and calls == ["local-generation"]


def test_optimizer_rejection_is_not_reported_as_valid_no_improvement(client):
    with _provider(client, "optimizer", "rejected") as (endpoint, draft, calls, entered, release):
        release.set()
        result = client.post(endpoint, json=draft)
        assert result.status_code == 202 and entered.wait(5)
        url = f"{API}/runs/{result.json()['id']}"
        final = _wait(client, url, "failed")
        assert final["stop_reason"] != "no_improvement" and final["error"]
        assert final["rounds"][-1]["status"] == "rewrite_failed" and final["baseline_measured"]
        assert not final["candidates"] and calls == ["local-optimizer"]
        assert client.post(url + "/lock", json={"candidate_id": "baseline"}).status_code == 409


def test_process_kill_during_stopping_reopens_cancelled_without_redispatch(client):
    """Kill the actual local service while its HTTP call is held by the test provider."""
    db = get_db()
    root = Path(__file__).resolve().parents[1]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"

    def request(method, path, body=None):
        raw = None if body is None else json.dumps(body).encode()
        req = Request(base + path, method=method, data=raw, headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=5) as reply:
            return json.load(reply)

    @contextmanager
    def service():
        proc = subprocess.Popen([sys.executable, str(root / "run_server.py"), "--db", db.path,
                                 "--port", str(port)], cwd=root, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        try:
            deadline = time.monotonic() + 15
            while True:
                assert proc.poll() is None and time.monotonic() < deadline
                try:
                    request("GET", API + "/projects")
                    break
                except OSError:
                    time.sleep(.05)
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(10)

    with _provider(client, outcome="disconnect") as (endpoint, draft, calls, entered, release):
        with service() as first:
            run = request("POST", endpoint, draft)
            url = f"{API}/runs/{run['id']}"
            assert entered.wait(5)
            active = request("GET", url)
            reserved = active["budget"]["reserved"]["search"]
            assert reserved > 0
            assert request("POST", url + "/cancel", {"revision": active["revision"]})["state"] == "stopping"
            first.kill()
            first.wait(10)
        release.set()
        with service():
            after = request("GET", url)
            assert after["state"] == "cancelled" and after["stop_reason"] == "user_cancelled"
            assert after["budget"]["reserved"]["search"] == reserved and after["snapshot_hash"] == run["snapshot_hash"]
            receipts = request("GET", url + "/ledger/attempts")["attempts"]
            assert len(receipts) == 1 and receipts[0]["status"] == "sent_unknown"
            with pytest.raises(HTTPError) as rejected:
                request("POST", url + "/resume")
            assert rejected.value.code == 409
            assert calls == ["local-generation"]
        assert runs.RunService(db).recover_interrupted() == []
        assert client.get(url).json()["revision"] == after["revision"]


@pytest.mark.parametrize("strategy", ["single", "gepa"])
@pytest.mark.parametrize("control", ["cancel", "rollback"])
def test_model_receipt_survives_but_version_requires_its_own_checkpoint(client, strategy, control):
    if strategy == "gepa":
        pytest.importorskip("gepa")
    db = get_db()
    with _provider(client, "optimizer", "rewrite") as (endpoint, draft, calls, entered, release):
        draft["optimization"].update(strategy=strategy, max_rounds=2, gepa_max_metric_calls=10)
        if strategy == "gepa":
            listing = client.get(endpoint.removesuffix("/runs") + "/items?split=select").json()
            draft["data"]["select_item_ids"] = [row["id"] for row in listing["items"] if row["split"] == "select"]
        result = client.post(endpoint, json=draft)
        assert result.status_code == 202, result.text
        url = f"{API}/runs/{result.json()['id']}"
        assert entered.wait(10), client.get(url).json()
        running = client.get(url).json()
        if control == "cancel":
            response = client.post(url + "/cancel", json={"revision": running["revision"]})
            assert response.json()["state"] == "stopping"
        else:
            # Fail specifically *after* the version INSERT, before the owning
            # round / GEPA proposal becomes durable. Receipts must not roll back.
            target = ("run_rounds WHEN NEW.status='candidate_created'" if strategy == "single"
                      else "run_events WHEN NEW.type='gepa_proposal'")
            db.execute("CREATE TRIGGER reject_checkpoint BEFORE INSERT ON " + target +
                       " AND EXISTS(SELECT 1 FROM prompt_versions WHERE origin IN ('optimizer','gepa')) "
                       "BEGIN SELECT RAISE(ABORT,'interrupted candidate checkpoint'); END")
        release.set()
        final = _wait(client, url, "cancelled" if control == "cancel" else "paused_interrupted")
        assert not final["rounds"] and not final["candidates"]
        assert "gepa_proposal" not in _event_types(client, url)
        assert not db.one("SELECT id FROM prompt_versions WHERE origin IN ('gepa','optimizer')")
        receipt = db.one("SELECT * FROM ledger WHERE run_id=? AND role='optimizer'", (final["id"],))
        assert receipt["status"] == "ok" and receipt["response_json"] and calls == ["local-optimizer"]
        if control == "rollback":
            db.execute("DROP TRIGGER reject_checkpoint")
            resumed = client.post(url + "/resume", json={"revision": final["revision"]})
            assert resumed.status_code == 200, resumed.text
            completed = _wait(client, url, "completed")
            assert completed["snapshot_hash"] == running["snapshot_hash"]
            assert db.one("SELECT COUNT(*) FROM prompt_versions WHERE origin IN ('gepa','optimizer')")[0] == 1
            assert db.one("SELECT COUNT(*) FROM ledger WHERE run_id=? AND logical_id=?",
                          (final["id"], receipt["logical_id"]))[0] == 1
