"""No credentials or external service. Both servers listen on ephemeral loopback ports."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("lite_dispatch_app", Path(__file__).resolve().parents[1] / "server.py")
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="lite-dispatch-")
        self.addCleanup(temporary.cleanup)
        app.DATA_DIR = temporary.name
        app.DB_PATH = str(Path(temporary.name) / "lab.db")
        app.init_db()
        env = patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
        env.start()
        self.addCleanup(env.stop)
        self.sent = []
        self.mode = "lost"
        self.release = threading.Event()
        self.arrived = threading.Event()
        task = self

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                conn = app.db()
                try:
                    attempt = conn.execute("SELECT status,request_hash FROM ledger ORDER BY id DESC LIMIT 1").fetchone()
                    task.sent.append((request, dict(attempt)))
                finally:
                    conn.close()
                if task.mode == "block":
                    task.arrived.set()
                    task.release.wait(5)
                if task.mode == "lost":
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if isinstance(task.mode, int):
                    self.send_error(task.mode)
                    return
                data = {"choices": [{"message": {"content": "offline result"}}]}
                if task.mode != "no-usage":
                    data["usage"] = {"prompt_tokens": 3, "completion_tokens": 5}
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def serve(handler):
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}"

        peer = serve(Peer)
        self.url = serve(app.Handler)
        self.request("/settings", {"api_base": peer + "/v1", "api_key": "test", "model": "localhost",
                                   "price_in": "1", "price_out": "2"})
        result = self.request("/prompts", {"name": "test", "content": "input {输入}"})
        self.pid = result["prompt_id"]
        self.vid = result["version_id"]

    def request(self, path, payload=None, status=200):
        req = urllib.request.Request(self.url + "/api" + path,
                                     data=json.dumps(payload).encode() if payload is not None else None,
                                     headers={"content-type": "application/json"})
        try:
            response = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            data = json.loads(response.read())
            self.assertEqual(response.status, status, data)
            return data

    def wait_state(self, path, state):
        for _ in range(200):
            result = self.request(path)["run"]
            if result["state"] == state:
                return result
            time.sleep(0.01)
        self.fail(result)

    def test_http_uncertainty_reopen_and_one_shot_authorization(self):
        payload = {"prompt_id": self.pid, "input": "sample"}
        result = self.request("/use", payload)
        self.assertIn("可能已计费", result["message"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1]["status"], "sent_unknown")
        app.init_db()  # durable, not an in-memory error cache
        challenge = self.request("/use", payload, 409)
        self.assertIn("重复计费", challenge["message"])
        body = dict(payload, retry_of=challenge["retry_of"], confirmed_possible_duplicate=True)
        self.request("/use", dict(body, confirmed_possible_duplicate="true"), 409)
        self.request("/use", dict(body, input="changed"), 409)
        self.assertEqual(len(self.sent), 1)
        self.mode = "ok"
        self.assertTrue(self.request("/use", body)["ok"])
        self.request("/use", body, 409)
        self.assertEqual(len(self.sent), 2)
        recent, old = self.request("/ledger")["entries"]
        self.assertEqual(recent["retry_of"], old["id"])
        self.assertEqual(recent["request_hash"], old["request_hash"])
        self.assertGreater(old["reserved_estimate"], 0)
        self.assertIsNone(old["est_cost"])
        self.assertEqual(self.request("/ledger")["unconfirmed"], 1)

    def test_failure_types_without_automatic_retries(self):
        for mode, expected in [(401, "error"), (429, "error"), (503, "sent_unknown"),
                               ("no-usage", "usage_unknown")]:
            before = len(self.sent)
            self.mode = mode
            self.request("/use", {"prompt_id": self.pid, "input": str(mode)})
            self.assertEqual(len(self.sent), before + 1)
            self.assertEqual(self.request("/ledger")["entries"][0]["status"], expected)

    def test_in_flight_even_an_issued_attempt_id_does_not_allow_second_send(self):
        self.mode = "block"
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                worker = pool.submit(self.request, "/settings/test", {})
                self.assertTrue(self.arrived.wait(3))
                out = self.request("/settings/test", {"retry_of": 1, "confirmed_possible_duplicate": True}, 409)
                self.assertFalse(out["retry_of"])
                self.release.set()
                self.assertTrue(worker.result(timeout=5)["ok"])
                self.assertEqual(len(self.sent), 1)
        finally:
            self.release.set()

    def batch(self):
        pre = f"/prompts/{self.pid}"
        self.request(pre + "/cases", {"cases": [{"input": "first"}, {"input": "second"}]})
        ids = [item["id"] for item in self.request(pre)["cases"]]
        rid = self.request("/runs", {"prompt_id": self.pid, "kind": "explore",
                                     "base_version_id": self.vid, "case_ids": ids})["run_id"]
        path = "/runs/" + str(rid)
        return path, rid, ids

    def test_stop_wins_late_disconnect_refusal_and_receipt(self):
        for outcome, ledger_status in (("lost", "sent_unknown"), (400, "error"), ("ok", "ok")):
            self.arrived.clear()
            self.release.clear()
            self.mode = "block"
            before = len(self.sent)
            path, _, _ = self.batch()
            try:
                self.request(path + "/step/base", {})
                self.assertTrue(self.arrived.wait(4))
                self.assertEqual(self.request(path)["base_done"], 0)
                self.request(path + "/stop", {})
                self.request(path + "/step/base", {}, 409)
                self.mode = outcome
            finally:
                self.release.set()
            self.wait_state(path, "stopped")
            self.assertEqual(self.request("/ledger")["entries"][0]["status"], ledger_status)
            self.assertEqual(len(self.sent), before + 1)

    def test_restart_after_reservation_keeps_unknown_and_cancel_intent(self):
        for cancelled in (False, True):
            path, rid, ids = self.batch()
            conn = app.db()
            settings = app.get_settings(conn)
            conn.execute("UPDATE runs SET state='generating_base' WHERE id=?", (rid,))
            conn.commit()
            conn.close()
            _, key = app._claim(settings, {"max_tokens": 120}, "test", rid, [self.vid, ids[0]], {})
            app._ACTIVE_CALLS.discard(key)  # restart boundary
            if cancelled:
                self.request(path + "/stop", {})
            app.recover_interrupted()
            app.recover_interrupted()
            run = self.request(path)["run"]
            self.assertEqual(run["state"], "stopped" if cancelled else "paused_unknown")
            self.assertEqual(self.request(path + "/outputs")["outputs"][0]["status"], "sent_unknown")
            if not cancelled:
                self.request(path + "/step/base", {}, 409)
                self.assertGreater(run["paused_output"], 0)
        self.assertEqual(self.request("/ledger")["unconfirmed"], 2)
        self.assertEqual(self.sent, [])

    def test_batch_waits_for_user_and_skip_never_reissues_the_lost_observation(self):
        path, _, _ = self.batch()
        self.request(path + "/step/base", {})
        paused = self.wait_state(path, "paused_unknown")
        self.request(path + "/step/base", {}, 409)
        self.request(path + "/step/base", {"skip_unknown": True}, 409)
        self.assertEqual(len(self.sent), 1)
        self.mode = "ok"
        grant = {"skip_unknown": paused["paused_output"]}
        self.request(path + "/step/base", grant)
        self.wait_state(path, "rating_base")
        self.request(path + "/step/base", grant, 409)
        self.assertEqual(len(self.sent), 2)
        self.assertNotEqual(self.sent[0][0]["messages"], self.sent[1][0]["messages"])
        outputs = self.request(path + "/outputs")["outputs"]
        self.assertEqual([row["status"] for row in outputs], ["sent_unknown", "ok"])
        self.assertEqual(self.request("/ledger")["unconfirmed"], 1)


if __name__ == "__main__":
    unittest.main()
