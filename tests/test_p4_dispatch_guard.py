"""One physical send per admitted operation; only ephemeral localhost providers."""
import json
import socket
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from prompt_lib.core import BizError
from prompt_lib.db import DB, get_db
from prompt_lib.engine import call_model, generate_once
from prompt_lib.ledger import BudgetState, Ledger
from prompt_lib.providers import ProviderError


LIMITS = {"mode": "token", "total_limit": 100000, "search_limit": 80000, "acceptance_limit": 20000}
CONFIG = {"connection_id": "conn_local", "model": "loopback"}
SECRET = "LOCAL_TEST_NOT_A_SECRET"
API = "/workflow-api/v1"


def seed(db, rid="r", pid="p"):
    db.execute("INSERT INTO runs(id,project_id,state,snapshot_json,snapshot_hash,budget_state_json,"
               "created_at,updated_at) VALUES(?,?,'running','{}','hash',?,'now','now')",
               (rid, pid, json.dumps(LIMITS)))


def invoke(db, rid="r", key="task", *, role="generation", phase="search", content="synthetic"):
    return call_model(db, role, CONFIG, [{"role": "user", "content": content}], {}, rid, key, phase,
                      BudgetState(LIMITS), Ledger(db), max_attempts=2)


def authorize(ledger, rid, row):
    return ledger.authorize_retry(rid, row["attempt_id"], {
        "request_hash": row["request_hash"], "reason": "允许一次新尝试",
        "evidence": "已查供应商，仍未收到响应", "confirmed_possible_duplicate": True})


def configure(client, port):
    reply = client.put(API + "/settings/connections", json={
        "id": CONFIG["connection_id"], "model": CONFIG["model"], "name": "isolated",
        "base_url": f"http://127.0.0.1:{port}/v1", "provider": "openai_compat", "api_key": SECRET})
    assert reply.is_success, reply.text


@pytest.fixture()
def peer(client, monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    db = get_db()
    seed(db)
    state = SimpleNamespace(mode="normal", observed=[], arrived=threading.Event(), release=threading.Event())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == f"Bearer {SECRET}"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert payload["model"] == CONFIG["model"]
            # A different DB connection must see the reservation before transmission.
            check = sqlite3.connect(db.path)
            try:
                state.observed.append(check.execute(
                    "SELECT attempt_id,reserved_tokens FROM ledger WHERE status='reserved'").fetchall())
            finally:
                check.close()
            mode = state.mode
            if mode == "block":
                state.arrived.set()
                assert state.release.wait(10)
            if mode == "disconnect":
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            status = mode if isinstance(mode, int) else 200
            response = {"choices": [{"message": {"content": "admitted"}, "finish_reason": "stop"}]}
            if mode != "no-usage":
                response["usage"] = {"prompt_tokens": 7, "completion_tokens": 4}
            body = json.dumps(response).encode()
            if mode == "bad-json":
                body = b"not JSON"
            if mode == "no-choice":
                body = b'{"choices":[]}'
            self.send_response(status)
            self.send_header("X-Request-ID", "request-local-7")
            self.send_header("Retry-After", "1.2.3")  # must not turn rejection into a parse crash
            self.send_header("Content-Length", str(len(body) + (200 if mode == "broken-body" else 0)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            configure(client, server.server_port)
            yield state
        finally:
            state.release.set()
            server.shutdown()
            thread.join(5)


@pytest.mark.parametrize("mode", ["disconnect", "broken-body", "bad-json", "no-choice", 408, 409, 500, 503])
def test_uncertain_http_does_not_retry_on_reopen_or_new_alias(peer, mode):
    peer.mode = mode
    db = get_db()
    with pytest.raises(ProviderError) as first:
        invoke(db)
    assert first.value.outcome == "sent_unknown"
    row, = Ledger(db).public_attempts("r")
    assert peer.observed == [[(row["attempt_id"], row["reserved_tokens"])]]
    assert row["status"] == row["dispatch_outcome"] == "sent_unknown"
    assert row["request_hash"] and row["reserved_tokens"] > 0 and not row["retry_authorization_json"]
    assert row["provider_request_id"] == ("" if mode == "disconnect" else "request-local-7")
    assert SECRET not in json.dumps(row) and "messages" not in row and "response_json" not in row
    reopened = DB(db.path)
    try:
        for key in ("task", "alias"):
            with pytest.raises(BizError) as exc:
                invoke(reopened, key=key)
            assert exc.value.code == "CALL_RESULT_UNCONFIRMED"
        assert Ledger(reopened).public_attempts("r") == [row]
        reserved = json.loads(reopened.one("SELECT budget_state_json FROM runs WHERE id='r'")[0])["reserved"]
        assert reserved == {"search": row["reserved_tokens"], "acceptance": 0}
    finally:
        reopened._conn.close()
    assert len(peer.observed) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 429])
def test_rejection_is_terminal_for_this_observation_but_not_the_next(peer, status):
    db = get_db()
    peer.mode = status
    for _ in range(2):
        with pytest.raises(ProviderError) as exc:
            invoke(db)
        assert exc.value.outcome == "rejected" and exc.value.http_status == status
    row, = Ledger(db).public_attempts("r")
    assert row["status"] == "failed" and row["dispatch_outcome"] == "rejected"
    assert row["http_status"] == status and row["reserved_tokens"] == 0
    assert len(peer.observed) == 1 and Ledger(db).reconcile("r")["unknown_tokens"] == 0
    peer.mode = "normal"
    assert invoke(db, key="independent").text == "admitted"
    assert len(peer.observed) == 2


def test_no_connection_releases_only_that_reservation(client, monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    db = get_db()
    seed(db)
    with socket.socket() as refused:
        refused.bind(("127.0.0.1", 0))  # bound without listen: no request was accepted
        configure(client, refused.getsockname()[1])
        with pytest.raises(ProviderError) as exc:
            invoke(db)
        assert exc.value.outcome == "not_sent"
    row, = Ledger(db).public_attempts("r")
    assert (row["status"], row["dispatch_outcome"], row["reserved_tokens"]) == ("failed", "not_sent", 0)
    assert Ledger(db).reconcile("r")["total_upper_bound"] == 0


@pytest.mark.parametrize("authorized", [False, True])
def test_simultaneous_aliases_cannot_escape_atomic_reservation(peer, authorized):
    db = get_db()
    ledger = Ledger(db)
    other = DB(db.path)
    if authorized:
        peer.mode = "disconnect"
        with pytest.raises(ProviderError):
            invoke(db)
        previous, = ledger.public_attempts("r")
        authorize(ledger, "r", previous)
        # A stale caller without the exact grant must not implicitly consume it.
        with pytest.raises(BizError) as stale:
            ledger.reserve("r", "r:task", "generation", "loopback", "search", 3000,
                           BudgetState(LIMITS), previous["request_hash"])
        assert stale.value.code == "CALL_RESULT_UNCONFIRMED"
        assert ledger.public_attempts("r")[0]["retry_consumed"] == 0
    peer.mode = "block"
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            worker = pool.submit(invoke, db)
            try:
                assert peer.arrived.wait(5)
                blocked = [pool.submit(invoke, other, "r", key) for key in ("task", "alias") * 5]
                for future in blocked:
                    with pytest.raises(BizError) as busy:
                        future.result(timeout=5)
                    assert busy.value.code in ("CALL_RESULT_UNCONFIRMED", "CALL_ALREADY_IN_FLIGHT")
                # Another project must not share authorization, output or a reservation.
                seed(other, "r2", "p2")
                peer.mode = "normal"
                assert invoke(other, rid="r2").text == "admitted"
                assert len(peer.observed) == 2 + int(authorized)
            finally:
                peer.release.set()
            assert worker.result(timeout=5).text == "admitted"
        assert invoke(other).text == "admitted" and len(peer.observed) == 2 + int(authorized)
        rows = ledger.public_attempts("r")
        assert len(rows) == 1 + int(authorized) and rows[-1]["status"] == "ok"
        if authorized:
            assert rows[0]["status"] == "sent_unknown" and rows[0]["retry_consumed"] == 1
            assert rows[0]["reserved_tokens"] == previous["reserved_tokens"]
            assert rows[1]["request_hash"] == rows[0]["request_hash"]
            assert rows[1]["attempt_id"] != rows[0]["attempt_id"]
        assert ledger.reconcile("r")["known_tokens"] == ledger.reconcile("r2")["known_tokens"] == 11
    finally:
        other._conn.close()


def test_repeated_unknown_needs_fresh_grant_and_original_can_still_settle(peer):
    db = get_db()
    ledger = Ledger(db)
    peer.mode = "disconnect"
    with pytest.raises(ProviderError):
        invoke(db)
    first, = ledger.public_attempts("r")
    authorize(ledger, "r", first)
    for changed in (dict(content="changed"), dict(role="optimizer"), dict(phase="acceptance")):
        with pytest.raises(BizError) as conflict:
            invoke(db, **changed)
        assert conflict.value.code == "CALL_IDENTITY_CONFLICT"
    assert ledger.public_attempts("r")[0]["retry_consumed"] == 0
    with pytest.raises(ProviderError):
        invoke(db)
    authorize(ledger, "r", first)  # idempotent old authorization, not an extra grant
    with pytest.raises(BizError) as blocked:
        invoke(db)
    assert blocked.value.code == "CALL_RESULT_UNCONFIRMED"
    older, latest = ledger.public_attempts("r")
    assert older["retry_consumed"] == 1 and not latest["retry_authorization_json"]
    assert ledger.reconcile("r")["unknown_tokens"] == 2 * first["reserved_tokens"]
    authorize(ledger, "r", latest)
    ledger.reconcile_response("r", first["attempt_id"], {
        "request_hash": first["request_hash"], "reason": "恢复首条响应", "evidence": "已核实原供应商记录",
        "text": "restored", "finish": "stop", "actual_in": 5, "actual_out": 2})
    assert invoke(db).text == "restored" and len(peer.observed) == 2
    assert ledger.reconcile("r")["known_tokens"] == 7
    assert ledger.reconcile("r")["unknown_tokens"] == latest["reserved_tokens"]
    assert ledger.public_attempts("r")[1]["retry_consumed"] == 0


def test_usage_unknown_replays_without_sharing_with_an_independent_observation(peer):
    db = get_db()
    peer.mode = "no-usage"
    assert invoke(db).text == invoke(db).text == "admitted"
    row, = Ledger(db).public_attempts("r")
    assert row["status"] == "usage_unknown" and row["reserved_tokens"] > 0
    peer.mode = "normal"
    assert invoke(db, key="independent").text == "admitted"
    assert len(peer.observed) == 2
    assert Ledger(db).reconcile("r")["unknown_tokens"] == row["reserved_tokens"]


@pytest.mark.parametrize("state", ["stopping", "cancelled"])
def test_cancel_forbids_resend_but_does_not_prevent_reconciling_previous_risk(peer, state):
    db = get_db()
    ledger = Ledger(db)
    peer.mode = "disconnect"
    with pytest.raises(ProviderError):
        invoke(db)
    first, = ledger.public_attempts("r")
    db.execute("UPDATE runs SET state=? WHERE id='r'", (state,))
    with pytest.raises(BizError) as denied:
        authorize(ledger, "r", first)
    assert denied.value.code == "RUN_CANCELLED"
    with pytest.raises(BizError) as stopped:
        invoke(db, key="other", content="new")
    assert stopped.value.code == "RUN_CANCELLED"
    ledger.reconcile_not_accepted("r", first["attempt_id"], {
        "request_hash": first["request_hash"], "reason": "明确无费用", "evidence": "未受理回执",
        "confirmed_not_accepted": True})
    assert ledger.reconcile("r")["unknown_tokens"] == 0
    assert db.one("SELECT state FROM runs WHERE id='r'")[0] == state and len(peer.observed) == 1


def test_rejects_cross_project_item_or_run_before_reading_cache(peer):
    db = get_db()
    with pytest.raises(BizError) as err:
        generate_once(db, {"id": "different"}, {}, {}, CONFIG, "r", "search",
                      BudgetState(LIMITS), Ledger(db), logical_id="task")
    assert err.value.code == "CALL_IDENTITY_CONFLICT"
    assert not peer.observed and not Ledger(db).public_attempts("r")


def test_legacy_multiple_unconfirmed_rows_migrate_intact_without_implicit_authorization(tmp_path):
    db = DB(str(tmp_path / "legacy.db"))
    seed(db)
    ledger = Ledger(db)
    first = ledger.reserve("r", "r:task", "generation", "loopback", "search", 100, BudgetState(LIMITS), "hash")
    ledger.mark_sent_unknown(first, BudgetState(LIMITS))
    # Recreate an earlier version that wrote a second unauthorized attempt.
    with db.tx() as conn:
        conn.execute("INSERT INTO ledger(id,run_id,logical_id,attempt_id,attempt_index,role,model,phase,"
                     "reserved_tokens,status,request_hash,created_at) VALUES("
                     "'old2','r','r:task','old2',2,'generation','loopback','search',100,'sent_unknown','hash','now')")
        conn.execute("DROP INDEX ledger_run_request")
        conn.execute("ALTER TABLE ledger DROP COLUMN transport_json")
        conn.execute("DELETE FROM schema_migrations WHERE version='main_021_transport_outcomes'")
    db._conn.close()
    reopened = DB(db.path)
    try:
        guard = Ledger(reopened)
        with pytest.raises(BizError) as blocked:
            guard.reserve("r", "r:task", "generation", "loopback", "search", 100, BudgetState(LIMITS), "hash")
        assert blocked.value.code == "CALL_RESULT_UNCONFIRMED"
        rows = guard.public_attempts("r")
        assert [row["attempt_id"] for row in rows] == [first, "old2"]
        assert all(row["dispatch_outcome"] == "sent_unknown" for row in rows)
        assert guard.reconcile("r")["unknown_tokens"] == 200
        assert len(list((tmp_path / "backups").glob("main-upgrade-*"))) == 1
    finally:
        reopened._conn.close()
