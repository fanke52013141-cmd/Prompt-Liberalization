"""Isolated evidence and adoption regressions; no model or running service required."""
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("lite_evidence_test_app", ROOT / "server.py")
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


class Handler:
    def __init__(self, body):
        data = json.dumps(body).encode()
        self.headers = {"Content-Length": str(len(data))}
        self.rfile = io.BytesIO(data)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="lite-evidence-")
        app.DATA_DIR = self.directory.name
        app.DB_PATH = str(Path(self.directory.name) / "test.db")
        app.init_db()
        self.conn = app.db()
        for key, value in {"api_base": "http://127.0.0.1:1/v1", "api_key": "offline", "model": "mock"}.items():
            self.conn.execute("UPDATE settings SET v=? WHERE k=?", (value, key))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.directory.cleanup()

    def project(self, n=15):
        pid = self.conn.execute("INSERT INTO prompts(name) VALUES('evidence')").lastrowid
        base = self.conn.execute("INSERT INTO versions(prompt_id,version_no,content) VALUES(?,1,'baseline')", (pid,)).lastrowid
        cand = self.conn.execute("INSERT INTO versions(prompt_id,version_no,content) VALUES(?,2,'candidate')", (pid,)).lastrowid
        ids = [self.conn.execute("INSERT INTO cases(prompt_id,input_text) VALUES(?,?)", (pid, "input-%s-%s" % (pid, i))).lastrowid for i in range(n)]
        self.conn.commit()
        return pid, base, cand, ids

    def verdict(self, kind="validate", n=15, candidate="unusable", baseline="usable", preference="a"):
        pid, base, cand, ids = self.project(n)
        rid = self.conn.execute("INSERT INTO runs(prompt_id,kind,base_version_id,candidate_version_id,case_ids,state) VALUES(?,?,?,?,?,'done')",
                                (pid, kind, base, cand, json.dumps(ids))).lastrowid
        for cid in ids:
            a = self.conn.execute("INSERT INTO outputs(run_id,case_id,version_id,content,usable) VALUES(?,?,?,'new',?)", (rid, cid, cand, candidate)).lastrowid
            b = self.conn.execute("INSERT INTO outputs(run_id,case_id,version_id,content,usable) VALUES(?,?,?,'old',?)", (rid, cid, base, baseline)).lastrowid
            self.conn.execute("INSERT INTO pairs(run_id,case_id,output_a_id,output_b_id,a_is_candidate,rating_a,rating_b,preference) VALUES(?,?,?,?,1,?,?,?)",
                              (rid, cid, a, b, candidate, baseline, preference))
        self.conn.commit()
        run = app.get_run(self.conn, rid)
        return pid, cand, rid, app.compute_verdict(self.conn, run)

    def create_exam(self, project, ids=None):
        pid, base, cand, cases = project
        return app.api_create_run(Handler({"prompt_id": pid, "kind": "validate", "base_version_id": base,
            "candidate_version_id": cand, "case_ids": cases if ids is None else ids}), None)

    def adopt(self, pid, cand, rid=None, force=False):
        return app.api_adopt(Handler({"version_id": cand, "run_id": rid, "force": force}),
                             re.match(r"/api/prompts/(\d+)/adopt", "/api/prompts/%d/adopt" % pid))

    def test_preference_cannot_mask_complete_quality_regression(self):
        _, _, _, v = self.verdict()
        self.assertFalse(v["can_adopt"])
        self.assertEqual(v["counts"]["base_usable"], 15)
        self.assertEqual(v["counts"]["cand_usable"], 0)
        self.assertEqual(v["measurement"]["worst_case"]["gain"], -1)

    def test_exploration_worse_is_a_normal_result(self):
        _, _, _, v = self.verdict(kind="explore", n=8, preference="b")
        self.assertEqual(v["conclusion_level"], "worse")
        self.assertIn("保留原版", v["headline"])

    def test_unknown_is_not_known_failure_and_stays_in_denominator(self):
        _, _, _, v = self.verdict(candidate="unknown", baseline="unusable")
        self.assertEqual(v["measurement"]["total"], 15)
        self.assertEqual(v["measurement"]["unknown_pairs"], 15)
        self.assertEqual(v["measurement"]["bounds"]["candidate"]["high"], 1)
        self.assertFalse(v["can_adopt"])

    def test_unpaired_generation_failure_remains_in_measurement(self):
        pid, base, cand, ids = self.project(5)
        rid = self.conn.execute("INSERT INTO runs(prompt_id,kind,base_version_id,candidate_version_id,case_ids) VALUES(?,'validate',?,?,?)",
                                (pid, base, cand, json.dumps(ids))).lastrowid
        self.conn.execute("INSERT INTO outputs(run_id,case_id,version_id,status) VALUES(?,?,?,'error')", (rid, ids[0], cand))
        self.conn.commit()
        v = app.compute_verdict(self.conn, app.get_run(self.conn, rid))
        self.assertEqual(v["measurement"]["total"], 5)
        self.assertEqual(v["measurement"]["counts"]["candidate"]["unusable"], 1)

    def test_foreign_report_cannot_adopt_even_with_manual_flag(self):
        _, _, rid, _ = self.verdict(candidate="usable", baseline="unusable")
        pid, _, cand, _ = self.project(1)
        for force in (False, True):
            with self.assertRaises(app.ApiError):
                self.adopt(pid, cand, rid, force)
        self.assertIsNone(self.conn.execute("SELECT official_version_id FROM prompts WHERE id=?", (pid,)).fetchone()[0])

    def test_saved_boolean_does_not_grant_adoption(self):
        pid, cand, rid, _ = self.verdict(candidate="usable", baseline="unusable")
        self.conn.execute("UPDATE runs SET verdict=? WHERE id=?", (json.dumps({"can_adopt": True}), rid))
        self.conn.commit()
        self.assertTrue(self.adopt(pid, cand, rid)["need_force"])

    def test_manual_use_is_persisted_and_remains_unverified(self):
        pid, _, cand, _ = self.project(1)
        result = self.adopt(pid, cand, force=True)
        self.assertEqual(result["mode"], "manual_unverified")
        self.assertEqual(self.conn.execute("SELECT mode FROM adoption_events").fetchone()[0], "manual_unverified")
        prompt = app.prompt_row(self.conn, pid)
        self.assertIn("未独立验证", app.pick_use_version(self.conn, prompt)[1])

    def test_exploration_cases_are_not_new_exam_data(self):
        project = self.project(5)
        pid, base, _, ids = project
        self.conn.execute("INSERT INTO runs(prompt_id,kind,base_version_id,case_ids) VALUES(?,'explore',?,?)", (pid, base, json.dumps(ids)))
        self.conn.commit()
        with self.assertRaises(app.ApiError):
            self.create_exam(project)

    def test_reimporting_exposed_content_does_not_make_it_new(self):
        project = self.project(5)
        pid, base, _, ids = project
        self.conn.execute("INSERT INTO runs(prompt_id,kind,base_version_id,case_ids) VALUES(?,'explore',?,?)", (pid, base, json.dumps(ids)))
        copies = [self.conn.execute("INSERT INTO cases(prompt_id,input_text) SELECT prompt_id,input_text FROM cases WHERE id=?", (cid,)).lastrowid for cid in ids]
        self.conn.commit()
        with self.assertRaises(app.ApiError):
            self.create_exam(project, copies)

    def test_duplicate_case_ids_do_not_satisfy_sample_minimum(self):
        project = self.project(1)
        with self.assertRaises(app.ApiError):
            self.create_exam(project, project[3] * 5)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_invalid_version_releases_creation_transaction(self):
        project = self.project(5)
        pid, base, cand, cases = project
        with self.assertRaises(app.ApiError) as caught:
            app.api_create_run(Handler({"prompt_id": pid, "kind": "validate",
                "base_version_id": -1, "candidate_version_id": cand, "case_ids": cases}), None)
        # Retain the exception traceback: GC must not be needed to release the lock.
        self.assertIsNotNone(caught.exception)
        self.assertTrue(self.create_exam(project)["ok"])

    def test_same_source_is_not_multiple_independent_cases(self):
        project = self.project(5)
        self.conn.execute("UPDATE cases SET source_group_id='one-source' WHERE prompt_id=?", (project[0],))
        self.conn.commit()
        with self.assertRaises(app.ApiError):
            self.create_exam(project)

    def test_real_fresh_cases_can_start_a_comparison(self):
        result = self.create_exam(self.project(5))
        self.assertTrue(result["ok"])

    def test_migration_is_idempotent_and_keeps_existing_content(self):
        self.project(1)
        app.init_db()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0], 1)
        versions = [row[0] for row in self.conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
        self.assertEqual(versions, ["lite_001_evidence_boundaries", "lite_002_dispatch_guard"])


if __name__ == "__main__":
    unittest.main()
