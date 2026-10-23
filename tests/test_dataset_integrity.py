"""Frozen artifacts survive repeated operations and cannot launder search data."""
from .conftest import fixture_batch_ids
import json
import sqlite3

import pytest

from .conftest import setup_project_with_data, start_run, import_items, make_items
from prompt_lib.db import get_db
from prompt_lib.domain import DataService, PromptService, ProjectsService
from prompt_lib.acceptance_jobs import bind_exam
from prompt_lib.core import BizError


def artifacts(db, pid):
    return [dict(row) for row in db.query(
        "SELECT * FROM sealed_artifacts WHERE project_id=? ORDER BY item_id", (pid,))]


def test_repeated_freeze_is_idempotent_and_preserves_every_sealed_byte(client):
    data = setup_project_with_data(client)
    db = get_db()
    before = artifacts(db, data["pid"])
    manifest_count = db.one("SELECT COUNT(*) FROM split_manifests")[0]
    response = client.post(f"/workflow-api/v1/projects/{data['pid']}/manifests/freeze", json={"seed": 42})
    assert response.status_code == 200, response.text
    assert artifacts(db, data["pid"]) == before
    assert db.one("SELECT COUNT(*) FROM split_manifests")[0] == manifest_count


def test_freezing_new_sources_preserves_old_payload_and_consumed_state(client):
    data = setup_project_with_data(client)
    db = get_db()
    db.execute("UPDATE sealed_artifacts SET access_state='consumed' WHERE project_id=?", (data["pid"],))
    before = artifacts(db, data["pid"])
    new = make_items(1, prefix="new", group_prefix="new")
    new[0]["runtime_input"]["question"] = "真正全新的任务输入"
    import_items(client, data["pid"], new)
    DataService(db).assign_split(data["pid"], ["new001"], "sealed_test")
    DataService(db).freeze_manifest(data["pid"])
    after = {row["item_id"]: row for row in artifacts(db, data["pid"])}
    for row in before:
        assert after[row["item_id"]] == row
    assert len(after) == len(before) + 1


def test_used_development_case_cannot_be_promoted_to_independent_exam(client):
    data = setup_project_with_data(client)
    run = start_run(client, data["pid"], data["prompt_id"], data["rubric_id"],
                    max_candidates=1, dev_ids=data["item_ids"][:1])
    db = get_db()
    assert run["state"] == "completed"
    before = artifacts(db, data["pid"])
    with pytest.raises(BizError) as error:
        DataService(db).assign_split(data["pid"], [data["item_ids"][0]], "sealed_test")
        DataService(db).freeze_manifest(data["pid"])
        pv = PromptService(db).get(data["prompt_id"])
        bind_exam(db, run, pv, pv, ProjectsService(db).get(data["pid"])["contract"], fixture_batch_ids(db, (run)["project_id"]))
    assert error.value.code == "DATA_EXPOSURE_CONFLICT"
    assert artifacts(db, data["pid"]) == before


def test_renamed_duplicate_content_cannot_cross_development_and_sealed_sets(client):
    data = setup_project_with_data(client)
    duplicate = make_items(1)[0]
    duplicate.update(case_id="different_id", source_group_id="claimed_new_source")
    import_items(client, data["pid"], [duplicate])
    db = get_db()
    before = artifacts(db, data["pid"])
    with pytest.raises(BizError) as error:
        DataService(db).assign_split(data["pid"], ["different_id"], "sealed_test")
        DataService(db).freeze_manifest(data["pid"])
    assert error.value.code == "DATA_CONTENT_OVERLAP"
    assert artifacts(db, data["pid"]) == before


def test_corrupt_legacy_sealed_payload_is_rejected_without_overwriting_it(client):
    data = setup_project_with_data(client)
    db = get_db()
    row = artifacts(db, data["pid"])[0]
    payload = json.loads(row["sealed_json"])
    payload.update(runtime_input={}, evaluation_only={})
    db.execute("UPDATE sealed_artifacts SET sealed_json=? WHERE item_id=?", (json.dumps(payload), row["item_id"]))
    before = artifacts(db, data["pid"])
    response = client.post(f"/workflow-api/v1/projects/{data['pid']}/manifests/freeze", json={"seed": 42})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "SEALED_ARTIFACT_INVALID"
    assert artifacts(db, data["pid"]) == before


def test_freeze_failure_rolls_back_version_artifact_and_public_view_together(client):
    data = setup_project_with_data(client)
    db = get_db()
    new = make_items(1, prefix="failure", group_prefix="failure")
    new[0]["runtime_input"]["question"] = "新的原文必须在冻结失败后保留"
    import_items(client, data["pid"], new)
    DataService(db).assign_split(data["pid"], ["failure001"], "sealed_test")
    before = artifacts(db, data["pid"])
    counts = [db.one("SELECT COUNT(*) FROM " + table)[0] for table in ("dataset_versions", "split_manifests", "audit_log")]
    db.execute("CREATE TEMP TRIGGER reject_new_seal BEFORE INSERT ON sealed_artifacts "
               "WHEN NEW.item_id NOT IN (SELECT item_id FROM sealed_artifacts) "
               "BEGIN SELECT RAISE(ABORT,'freeze interrupted'); END")
    with pytest.raises(sqlite3.DatabaseError):
        DataService(db).freeze_manifest(data["pid"])
    assert counts == [db.one("SELECT COUNT(*) FROM " + table)[0] for table in ("dataset_versions", "split_manifests", "audit_log")]
    assert artifacts(db, data["pid"]) == before
    assert json.loads(db.one("SELECT runtime_input_json FROM dataset_items WHERE case_id='failure001'")[0]) == new[0]["runtime_input"]
    db.execute("DROP TRIGGER reject_new_seal")
    DataService(db).freeze_manifest(data["pid"])
    assert len(artifacts(db, data["pid"])) == len(before) + 1


def test_copying_used_input_to_another_same_task_project_does_not_restore_independence(client):
    first = setup_project_with_data(client)
    start_run(client, first["pid"], first["prompt_id"], first["rubric_id"],
              max_candidates=0, dev_ids=first["item_ids"][:1])
    second = setup_project_with_data(client)
    with pytest.raises(BizError) as error:
        DataService(get_db()).assign_split(second["pid"], second["item_ids"][:1], "sealed_test")
    assert error.value.code == "DATA_EXPOSURE_CONFLICT"


def test_final_exam_rechecks_exposure_even_if_split_assignment_was_bypassed(client):
    data = setup_project_with_data(client)
    run = start_run(client, data["pid"], data["prompt_id"], data["rubric_id"],
                    max_candidates=0, dev_ids=data["item_ids"][:1])
    db = get_db()
    item_id = data["item_ids"][0]
    row = db.one("SELECT * FROM dataset_items WHERE id=?", (item_id,))
    payload = {"runtime_input": json.loads(row["runtime_input_json"]), "evaluation_only": json.loads(row["evaluation_only_json"]),
               "source_group_id": row["source_group_id"]}
    db.execute("INSERT INTO sealed_artifacts VALUES(?,?,?,?, 'sealed','test')",
               (item_id, data["pid"], json.dumps(payload), row["content_hash"]))
    db.execute("UPDATE dataset_items SET split='sealed_test',runtime_input_json='{}',evaluation_only_json='{}' WHERE id=?", (item_id,))
    pv = PromptService(db).get(data["prompt_id"])
    with pytest.raises(BizError) as error:
        bind_exam(db, run, pv, pv, ProjectsService(db).get(data["pid"])["contract"], fixture_batch_ids(db, (run)["project_id"]))
    assert error.value.code == "DATA_EXPOSURE_CONFLICT"
    assert db.one("SELECT COUNT(*) FROM acceptance_jobs")[0] == 0
    assert db.one("SELECT access_state FROM sealed_artifacts WHERE item_id=?", (item_id,))[0] == "sealed"


def test_upgrade_backs_up_and_recovers_legacy_search_history(client):
    from pathlib import Path
    from prompt_lib.db import DB, set_db
    data = setup_project_with_data(client)
    start_run(client, data["pid"], data["prompt_id"], data["rubric_id"],
              max_candidates=0, dev_ids=data["item_ids"][:1])
    db = get_db()
    db.execute("DROP TABLE dataset_exposures")
    db.execute("DELETE FROM schema_migrations WHERE version='main_012_dataset_exposures'")
    path = db.path
    db._conn.close()
    reopened = DB(path)
    set_db(reopened)
    assert list((Path(path).parent / "backups").glob("main-upgrade-*/manifest.json"))
    assert reopened.one("SELECT COUNT(*) FROM dataset_exposures")[0] > 0
    with pytest.raises(BizError) as error:
        DataService(reopened).assign_split(data["pid"], data["item_ids"][:1], "sealed_test")
    assert error.value.code == "DATA_EXPOSURE_CONFLICT"
