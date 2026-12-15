"""Durable release intents. Loopback answers and votes are synthetic software controls."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from .conftest import fixture_batch_ids, setup_project_with_data, start_run, wait_run
from .test_evidence_scope import complete_human
from .test_human_acceptance import setup_exam
from prompt_lib.db import DB, get_db
from prompt_lib.domain import ProjectsService
from prompt_lib.runs import ReleaseService

API = "/workflow-api/v1"


def post(client, url, body, key):
    return client.post(url, json=body, headers={"Idempotency-Key": key})


def proposal(report, current=None):
    return {"mode": "active", "prompt_version_id": report["candidate_ref"], "report_ref": report["id"],
            "expected_current_release_id": current["id"] if current else "",
            "expected_revision": current["revision"] if current else 0}


def test_trial_receipts_survive_concurrent_db_connections_restart_and_cleanup(client):
    project = setup_project_with_data(client)
    pid, version = project["pid"], project["prompt_id"]
    db = get_db()
    services = [ReleaseService(DB(db.path)) for _ in range(6)]
    try:
        def save(i):
            return services[i].adopt(pid, version, "", "trial", idempotency_key="intent-" + str(i % 3))
        with ThreadPoolExecutor(6) as pool:
            outputs = list(pool.map(save, range(6)))
        assert len({item["id"] for item in outputs}) == 1
        assert sum(not r.get("idempotent") for r in outputs) == 1
        assert db.one("SELECT COUNT(*) FROM release_requests")[0] == 3
    finally:
        for service in services:
            service.db._conn.close()
    reopened = DB(db.path)
    try:
        assert ReleaseService(reopened).adopt(
            pid, version, "", "trial", idempotency_key="intent-1")["id"] == outputs[0]["id"]
        assert ReleaseService(reopened).current(pid) is None
    finally:
        reopened._conn.close()
    url = f"{API}/projects/{pid}/releases"
    body = {"prompt_version_id": version, "mode": "trial", "model_cfg": {"model": "different"}}
    mismatch = post(client, url, body, "intent-1")
    assert mismatch.status_code == 409 and mismatch.json()["code"] == "IDEMPOTENCY_CONFLICT"
    other = post(client, url, body, "different")
    assert other.status_code == 201 and other.json()["id"] != outputs[0]["id"]
    assert post(client, url, body, "another-key").json()["id"] == other.json()["id"]
    alias = {"prompt_version_id": version, "mode": "trial", "model_config": body["model_cfg"]}
    assert post(client, url, alias, "different").json()["id"] == other.json()["id"]
    for conflicting in ({**alias, "model_cfg": {}}, {**alias, "model_config": {"model": "changed"}}):
        assert post(client, url, conflicting, "different").status_code == 409
    assert post(client, url, {**body, "expected_current_release_id": "stale"}, "guard").status_code == 409
    assert len(client.get(url).json()["history"]) == 2
    client.post(f"{API}/projects/{pid}/archive")
    assert post(client, url, body, "different").json()["code"] == "PROJECT_ARCHIVED"
    ProjectsService(db).delete(pid)
    assert db.one("SELECT COUNT(*) FROM release_requests WHERE project_id=?", (pid,))[0] == 0


def test_invalid_release_keys_and_failed_receipt_leave_no_event(client):
    project = setup_project_with_data(client)
    pid, version = project["pid"], project["prompt_id"]
    db = get_db()
    url = f"{API}/projects/{pid}/releases"
    body = {"mode": "trial", "prompt_version_id": version}
    for invalid in ("", "a b", "x" * 129):
        assert post(client, url, body, invalid).status_code == 422
    assert post(client, url, {**body, "idempotency_key": "other"}, "key").status_code == 422
    db.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON release_requests "
               "BEGIN SELECT RAISE(ABORT, 'fixture failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        ReleaseService(db).adopt(pid, version, "", "trial", idempotency_key="key")
    assert db.one("SELECT COUNT(*) FROM releases")[0] == 0
    assert db.one("SELECT COUNT(*) FROM release_requests")[0] == 0


def test_upgrade_preserves_legacy_release_rows_and_revisions(tmp_path):
    db = DB(str(tmp_path / "old.db"))
    with db.tx() as conn:
        conn.execute("DROP TABLE release_requests")
        conn.execute("DELETE FROM schema_migrations WHERE version='main_023_release_requests'")
        for n, state in enumerate(("superseded", "active", "trial")):
            conn.execute("INSERT INTO releases(id,project_id,prompt_version_id,model_config_json,status,revision,created_at) "
                         "VALUES(?, 'project','prompt','{}',?,1,'2025-01-01')", (str(n), state))
    before = [dict(row) for row in db.query("SELECT * FROM releases ORDER BY rowid")]
    db._conn.close()
    for _ in range(2):
        reopened = DB(db.path)
        try:
            assert [dict(row) for row in reopened.query("SELECT * FROM releases ORDER BY rowid")] == before
            assert reopened.one("SELECT COUNT(*) FROM release_requests")[0] == 0
            assert [r["id"] for r in ReleaseService(reopened).history("project")] == ["2", "1", "0"]
            assert len(list((tmp_path / "backups").glob("main-upgrade-*"))) == 1
        finally:
            reopened._conn.close()


def test_denied_report_cannot_be_adopted_or_promoted_via_trial_key(client):
    _, run, view = setup_exam(client, n=20, max_candidates=1, demo=True)
    report = complete_human(client, run, view)
    assert not report["formal_eligible"]
    url = f"{API}/projects/{report['project_id']}/releases"
    body = proposal(report)
    trial = post(client, url, {**body, "mode": "trial"}, "test")
    assert trial.status_code == 201 and trial.json()["status"] == "trial"
    assert post(client, url, body, "test").status_code == 409
    assert post(client, url, body, "new").status_code == 422
    assert client.get(url).json()["current"] is None


def test_current_equivalence_replays_and_new_workflow_choice_revalidate_proof(client, loopback_models):
    _, run, view = setup_exam(client, n=20, max_candidates=1, models=loopback_models)
    report = complete_human(client, run, view)
    assert report["formal_eligible"]
    base = f"{API}/projects/{report['project_id']}"
    url = base + "/releases"
    body = proposal(report)
    with ThreadPoolExecutor(6) as pool:
        writes = list(pool.map(lambda _: post(client, url, body, "one-intent"), range(6)))
    assert sorted(r.status_code for r in writes) == [200] * 5 + [201]
    current = writes[0].json()
    assert {r.json()["id"] for r in writes} == {current["id"]}
    # A distinct intent must name the observed pointer even when the business target is the same.
    assert post(client, url, body, "other-tab").status_code == 409
    same = post(client, url, proposal(report, current), "other-tab")
    assert same.status_code == 200 and same.json()["id"] == current["id"]
    assert post(client, url, {**body, "model_cfg": {"model": "other"}}, "one-intent").status_code == 409
    assert post(client, url, {**body, "model_cfg": {"model": "other"}}, "new").status_code == 409
    outcome = client.post(base + "/workflow/decision", json={
        "decision": "adopt", "run_id": run["id"], "candidate_id": run["candidates"][0]["candidate_id"],
        "context_hash": client.get(base + "/progress").json()["context_hash"], "report_id": report["id"]})
    assert outcome.status_code == 200, outcome.text
    assert outcome.json()["release_ref"] == current["id"]
    assert len(client.get(url).json()["history"]) == 1
    self_rollback = post(client, f"{API}/releases/{current['id']}/rollback",
                         {"target_release_id": current["id"]}, "self")
    assert self_rollback.status_code == 409 and self_rollback.json()["code"] == "ROLLBACK_ALREADY_CURRENT"
    get_db().execute("UPDATE dataset_items SET origin='synthetic' WHERE split='sealed_test'")
    for key, request in (("one-intent", body), ("other-tab", proposal(report, current))):
        denied = post(client, url, request, key)
        assert denied.status_code == 409 and denied.json()["code"] == "SEALED_ARTIFACT_INVALID"
    assert len(client.get(url).json()["history"]) == 1


def two_reports(client, models):
    """Two disjoint exams in one project, with distinct prompts, without bypassing any release gates."""
    data = setup_project_with_data(client, n=26)
    pid = data["pid"]
    base = f"{API}/projects/{pid}"
    draft = start_run(client, pid, data["prompt_id"], data["rubric_id"],
                      dev_ids=data["item_ids"][:2], max_candidates=0)["snapshot"]
    draft["optimization"]["max_candidates"] = 1
    draft["models"] = models
    draft["acceptance"] = {"evaluation_source": "human"}
    reports = []
    for i in range(2):
        if i:
            newer = client.post(base + "/prompts", json={"name": "基线", "body": "请评价这份作答。",
                "variables": ["question", "student_answer", "grade_level"]})
            draft["prompt"]["baseline_id"] = newer.json()["id"]
        run = wait_run(client, client.post(base + "/runs", json=draft).json()["id"])
        url = f"{API}/runs/{run['id']}"
        lock = client.post(url + "/lock", json={"candidate_id": run["candidates"][0]["candidate_id"]})
        assert lock.status_code == 200, lock.text
        exam = client.post(url + "/accept", json={"batch_item_ids": fixture_batch_ids(get_db(), pid)[:8]})
        assert exam.status_code == 202 and exam.json()["state"] == "waiting_human", exam.text
        report = complete_human(client, run, client.get(url + "/acceptance-review").json())
        assert report["formal_eligible"], (report["decision"], report["reason_codes"])
        reports.append(report)
    assert reports[0]["candidate_ref"] != reports[1]["candidate_ref"]
    return base + "/releases", reports


def test_rollback_distinct_versions_retry_and_cas_survive_concurrent_attempts(client, loopback_models):
    url, (old, new) = two_reports(client, loopback_models)
    first = post(client, url, proposal(old), "first").json()
    second = post(client, url, proposal(new, first), "second").json()
    assert (first["revision"], second["revision"]) == (1, 2)
    assert post(client, url, proposal(old), "first").status_code == 409  # cannot revive stale receipt
    assert post(client, url, {**proposal(old, second), "expected_current_release_id": first["id"]}, "cas").status_code == 409
    retry_url = f"{API}/releases/{second['id']}/rollback"
    body = {"target_release_id": first["id"]}
    trial = post(client, url, {**proposal(old, second), "mode": "trial"}, "trial").json()
    assert post(client, retry_url, {"target_release_id": trial["id"]}, "trial-upgrade").status_code == 422
    get_db().execute("UPDATE releases SET status='unknown' WHERE id=?", (first["id"],))
    assert post(client, retry_url, body, "unknown-status").status_code == 409
    get_db().execute("UPDATE releases SET status='superseded' WHERE id=?", (first["id"],))
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: post(client, retry_url, body, "rollback"), range(4)))
    assert all(x.status_code == 200 for x in results)
    assert len({x.json()["id"] for x in results}) == 1
    now = client.get(url).json()
    assert len(now["history"]) == 4 and now["current"]["revision"] == 3
    assert now["current"]["id"] == results[0].json()["id"]
    assert now["current"]["id"] not in (first["id"], second["id"])
    for field in ("model_config", "prompt_version_id", "report_ref"):
        assert now["current"][field] == first[field]
    assert get_db().one("SELECT COUNT(*) FROM audit_log WHERE action='release.rollback'")[0] == 1
    assert post(client, retry_url, body, "another-intent").status_code == 409
    assert post(client, retry_url, {"target_release_id": second["id"]}, "rollback").status_code == 409
    assert client.post(url, json={**proposal(new), "expected_current_release_id": None,
                                  "expected_revision": first["revision"]}).status_code == 409
    get_db().execute("UPDATE dataset_items SET origin='synthetic' WHERE split='sealed_test'")
    replay = post(client, retry_url, body, "rollback")
    assert replay.status_code == 409 and replay.json()["code"] == "SEALED_ARTIFACT_INVALID"
    assert client.get(url).json() == now
