"""Lite UI HTTP contracts: real local server, per-test SQLite, synthetic transport only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request


SPEC = importlib.util.spec_from_file_location("lite_ui_app", Path(__file__).resolve().parents[1] / "server.py")
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


class LiteUIContracts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="lite-ui-")
        self.addCleanup(folder.cleanup)
        app.DATA_DIR = folder.name
        app.DB_PATH = str(Path(folder.name) / "lab.db")
        app.init_db()
        transport = patch.object(app, "_post_chat", return_value={
            "choices": [{"message": {"content": "local output"}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 3},
        })
        self.peer = transport.start()
        self.addCleanup(transport.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}/api/"
        self.request("settings", {"api_base": "http://127.0.0.1:1/v1", "api_key": "synthetic", "model": "fake"})
        first = self.request("prompts", {"name": "first", "content": "initial {输入}"})
        self.pid, self.base_vid = first["prompt_id"], first["version_id"]
        self.path = f"prompts/{self.pid}"
        self.trial = self.request(self.path + "/versions", {"content": "trial {输入}"})["version_id"]
        self.request(self.path + "/set_trial", {"version_id": self.trial})
        self.request(self.path + "/adopt", {"version_id": self.base_vid, "force": True})

    def request(self, path, body=None, status=200):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            res = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=8)
        except urllib.error.HTTPError as exc:
            res = exc
        with res:
            value = json.load(res)
            if status is None:
                return res.status, value
            self.assertEqual(res.status, status, value)
            return value

    def test_saving_cap_preserves_masked_key_without_returning_it(self):
        response = self.request("settings", {"api_key": True, "cap_value": "4"})
        self.assertIs(response["settings"]["api_key"], True)
        self.assertEqual(response["settings"]["cap_value"], "4")
        self.assertNotIn("synthetic", json.dumps(response))
        self.request("settings/test", {"api_key": True})
        self.assertEqual(self.peer.call_args.args[0]["api_key"], "synthetic")

    def test_changing_endpoint_cannot_reuse_masked_key(self):
        for path in ("settings", "settings/test"):
            self.request(path, {"api_base": "http://127.0.0.1:2/v1", "api_key": True}, 400)
        self.peer.assert_not_called()
        self.assertEqual(self.request("settings")["settings"]["api_base"], "http://127.0.0.1:1/v1")

    def test_selection_matches_dispatched_version_and_usage(self):
        self.request(self.path + "/use_pref", {"pref": "trial"})
        item = self.request("use/options")["options"][0]
        self.assertEqual(item["version_no"], 2)
        result = self.request("use", {"prompt_id": self.pid, "input": "sample",
                                     "expected_version_id": item["version_id"],
                                     "expected_version_hash": item["version_hash"]})
        self.assertEqual(result["version_id"], self.trial)
        self.assertEqual(self.peer.call_args.args[1]["messages"][0]["content"], "trial sample")
        row = self.request("use/" + str(result["use_id"]))["usage"]
        self.assertEqual((row["prompt_id"], row["version_id"], row["input_text"]), (self.pid, self.trial, "sample"))

    def test_stale_selection_or_changed_content_never_dispatches(self):
        preview = self.request("use/options")["options"][0]
        body = {"prompt_id": self.pid, "input": "sample", "expected_version_id": preview["version_id"],
                "expected_version_hash": preview["version_hash"]}
        self.request(self.path + "/use_pref", {"pref": "trial"})
        self.request("use", body, 409)
        self.request(self.path + "/use_pref", {"pref": "official"})
        with closing(app.db()) as conn:
            conn.execute("UPDATE versions SET content='edited in another tab' WHERE id=?", (self.base_vid,))
            conn.commit()
        self.request("use", body, 409)
        self.peer.assert_not_called()
        self.assertEqual(self.request("ledger")["entries"], [])

    def test_replayed_feedback_adds_one_exploration_case_not_an_exam_case(self):
        uid = self.request("use", {"prompt_id": self.pid, "input": "sample"})["use_id"]
        def send(_):
            return self.request(f"use/{uid}/feedback", {"result": "edited", "edited_text": "revision",
                                                       "add_to_pool": True})
        with ThreadPoolExecutor(max_workers=4) as workers:
            receipts = list(workers.map(send, range(4)))
        self.assertEqual(len({r["case_id"] for r in receipts}), 1)
        self.assertTrue(all("不作为新考题" in r["message"] for r in receipts))
        cases = self.request(self.path)["cases"]
        self.assertEqual(len(cases), 1)
        self.assertFalse(cases[0]["eligible_for_exam"])
        self.assertEqual(self.request("exams")["exams"][0]["fresh_cases"], 0)

    def test_unchecked_feedback_does_not_add_to_pool_or_unlock_exam(self):
        uid = self.request("use", {"prompt_id": self.pid, "input": "daily sample"})["use_id"]
        result = self.request(f"use/{uid}/feedback", {"result": "as_is", "add_to_pool": False})
        self.assertIsNone(result["case_id"])
        self.assertIn("未存入", result["message"])
        self.assertEqual(self.request(self.path)["cases"], [])
        self.request(self.path + "/cases", {"cases": [{"input": "daily sample"}]})
        self.assertFalse(self.request(self.path)["cases"][0]["eligible_for_exam"])

    def test_same_version_rejected_before_consuming_cases_even_with_string_id(self):
        self.request(self.path + "/cases", {"cases": [{"input": f"sample {i}"} for i in range(5)]})
        ids = [row["id"] for row in self.request(self.path)["cases"]]
        for candidate in (self.base_vid, str(self.base_vid)):
            self.request("runs", {"prompt_id": self.pid, "kind": "validate", "base_version_id": self.base_vid,
                                  "candidate_version_id": candidate, "case_ids": ids}, 409)
        detail = self.request(self.path)
        self.assertEqual(detail["runs"], [])
        self.assertTrue(all(row["eligible_for_exam"] and row["used_in"] == "[]" for row in detail["cases"]))
        self.peer.assert_not_called()

    def test_invalid_historical_same_version_run_never_starts(self):
        with closing(app.db()) as conn:
            rid = conn.execute("INSERT INTO runs(prompt_id,kind,base_version_id,candidate_version_id) "
                               "VALUES(?,'validate',?,?)", (self.pid, self.trial, self.trial)).lastrowid
            conn.commit()
        for step in ("base", "candidate"):
            self.request(f"runs/{rid}/step/{step}", {}, 409)
        self.assertEqual(self.request(f"runs/{rid}")["run"]["state"], "ready")
        self.peer.assert_not_called()

    def make_pairs(self):
        with closing(app.db()) as conn:
            rid = conn.execute("INSERT INTO runs(prompt_id,kind,base_version_id,candidate_version_id,state) "
                               "VALUES(?,'explore',?,?,'comparing')", (self.pid, self.base_vid, self.trial)).lastrowid
            for name in ("A", "B"):
                cid = conn.execute("INSERT INTO cases(prompt_id,input_text) VALUES(?,?)", (self.pid, name)).lastrowid
                for version in (self.base_vid, self.trial):
                    conn.execute("INSERT INTO outputs(run_id,case_id,version_id,content) VALUES(?,?,?,'test')",
                                 (rid, cid, version))
            app.make_pairs(conn, rid)
            conn.commit()
        return rid, self.request(f"runs/{rid}/pairs")["pairs"]

    def test_same_vote_replay_keeps_second_pair_blind_and_original_a_b_ratings(self):
        rid, pairs = self.make_pairs()
        path = "pairs/" + str(pairs[0]["id"])
        vote = {"rating_a": "usable", "rating_b": "unusable", "preference": "a"}
        first = self.request(path, vote)
        self.assertEqual(first, self.request(path, vote))
        self.request(path, dict(vote, rating_b="minor"), 409)
        saved, other = self.request(f"runs/{rid}/pairs")["pairs"]
        self.assertEqual((saved["rating_a"], saved["rating_b"], saved["preference"]), ("usable", "unusable", "a"))
        self.assertIsNone(other["a_is_candidate"])
        self.assertFalse(other["judged"])
        self.assertEqual(self.request(f"runs/{rid}")["pairs_judged"], 1)

    def test_concurrent_conflicting_votes_have_one_winner(self):
        rid, pairs = self.make_pairs()
        path = "pairs/" + str(pairs[0]["id"])
        votes = [{"rating_a": "usable", "rating_b": "minor", "preference": pref} for pref in ("a", "b")]
        barrier = threading.Barrier(2, timeout=4)
        def submit(vote):
            barrier.wait()
            return self.request(path, vote, status=None)[0]
        with ThreadPoolExecutor(max_workers=2) as workers:
            statuses = list(workers.map(submit, votes))
        self.assertCountEqual(statuses, [200, 409])
        saved, other = self.request(f"runs/{rid}/pairs")["pairs"]
        self.assertEqual(saved["preference"], votes[statuses.index(200)]["preference"])
        self.assertFalse(other["judged"])


if __name__ == "__main__":
    unittest.main()
