"""Independent sampling is a content/source property, not a row or case-ID count."""
from copy import deepcopy
import json

import pytest

from .conftest import import_items, make_items, make_project, setup_project_with_data, start_run, wait_run
from prompt_lib.dataset_policy import evidence_partition, source_assured
from prompt_lib.db import DB, get_db
from prompt_lib.domain import DataService


API = "/workflow-api/v1"


def _records(n=8, *, duplicate=False, unknown=False):
    rows = make_items(n, prefix="trial", group_prefix="event")
    for i, row in enumerate(rows):
        if unknown:
            row.pop("source_group_id")
        j = 0 if duplicate else i
        row["runtime_input"] = {"question": f"独立题 {j}", "student_answer": "答", "grade_level": "初中"}
        row["evaluation_only"] = {"expert_answer": f"HIDDEN_{j}"}
    return rows


def _freeze(client, pid, records):
    import_items(client, pid, records)
    endpoint = f"{API}/projects/{pid}"
    result = client.post(endpoint + "/split",
                         json={"case_ids": [r["case_id"] for r in records], "split": "sealed_test"})
    assert result.status_code == 200, result.text
    return client.post(endpoint + "/manifests/freeze", json={})


@pytest.mark.parametrize("duplicate, unknown, groups, missing", [
    (True, True, 1, 8), (False, True, 1, 8), (True, False, 1, 0), (False, False, 8, 0)])
def test_eight_rows_are_not_eight_independent_sources_by_default(client, duplicate, unknown, groups, missing):
    pid = make_project(client)["id"]
    records = _records(duplicate=duplicate, unknown=unknown)
    if duplicate:
        records[-1]["runtime_input"]["question"] = "  独立题\u200b　 ０ "
        records[-1]["evaluation_only"]["expert_answer"] = " HIDDEN_０ "
    response = _freeze(client, pid, records)
    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["groups"], result["unconfirmed_n"], result["duplicate_n"]) == (groups, missing, 7 if duplicate else 0)
    db = get_db()
    rows = db.query("SELECT * FROM dataset_items WHERE project_id=?", (pid,))
    assert evidence_partition(db._conn, pid, rows)["all_sources_assured"] is (not unknown)
    meta = client.get(f"{API}/projects/{pid}/exam-materials")
    assert meta.status_code == 200
    assert len({item["effective_group"] for item in meta.json()["items"]}) == groups
    assert "HIDDEN_" not in meta.text and "独立题" not in meta.text


def test_full_http_binding_draws_once_per_transitive_component_and_rolls_back_partial(client):
    data = setup_project_with_data(client, n=10)
    pid = data["pid"]
    # A/X, B/X and B/Y are a single component despite two raw labels AND inputs.
    rows = _records(3)
    rows[1]["runtime_input"] = rows[0]["runtime_input"]
    rows[1]["evaluation_only"] = rows[0]["evaluation_only"]
    rows[2]["source_group_id"] = " ＥＶＥＮＴ００２ "
    assert _freeze(client, pid, rows).status_code == 200
    metadata = client.get(f"{API}/projects/{pid}/exam-materials").json()
    ids = [r["id"] for r in metadata["items"]]
    assert len(ids) == 3 and metadata["group_n"] == 1
    draft = start_run(client, pid, data["prompt_id"], data["rubric_id"],
                      dev_ids=data["item_ids"][:2], max_candidates=0)["snapshot"]
    draft["acceptance"] = {"evaluation_source": "human"}
    response = client.post(f"{API}/projects/{pid}/runs", json=draft)
    assert response.status_code == 202, response.text
    rid = response.json()["id"]
    assert wait_run(client, rid)["state"] == "completed"
    run = f"{API}/runs/{rid}"
    assert client.post(run + "/lock", json={"candidate_id": "baseline"}).status_code == 200
    db = get_db()
    before = db.one("SELECT COUNT(*) FROM ledger")[0]
    partial = client.post(run + "/accept", json={"batch_item_ids": ids[:2]})
    assert partial.status_code == 409 and partial.json()["code"] == "EXAM_BATCH_SOURCE_INCOMPLETE"
    assert db.one("SELECT COUNT(*) FROM ledger")[0] == before
    assert db.one("SELECT COUNT(*) FROM exam_family_slots")[0] == 0
    assert db.one("SELECT COUNT(*) FROM sealed_artifacts WHERE access_state='sealed'")[0] == 3
    started = client.post(run + "/accept", json={"batch_item_ids": ids})
    assert started.status_code == 202, started.text
    assert len(client.get(run + "/acceptance-review").json()["pairs"]) == 1
    job = db.one("SELECT * FROM acceptance_jobs WHERE run_id=?", (rid,))
    assert len(json.loads(job["manifest_json"])) == 1
    assert json.loads(job["binding_json"])["batch_item_ids"] == sorted(ids)
    assert db.one("SELECT COUNT(*) FROM dataset_exposures WHERE purpose='sealed_test'")[0] == 3


@pytest.mark.parametrize("first,second", [("dev","select"), ("dev","sealed_test"), ("select","sealed_test")])
def test_cross_partition_normalization_never_reveals_the_label(client, first, second):
    pid = make_project(client)["id"]
    rows = _records(2)
    rows[1]["runtime_input"]["question"] = "独立题\u200b  ０"
    import_items(client, pid, rows)
    for split, row in zip((first, second), rows):
        DataService().assign_split(pid, [row["case_id"]], split)
    response = client.post(f"{API}/projects/{pid}/manifests/freeze", json={})
    assert response.status_code == 409 and response.json()["code"] == "DATA_CONTENT_OVERLAP"
    assert "HIDDEN" not in response.text
    assert get_db().one("SELECT COUNT(*) FROM sealed_artifacts")[0] == 0
    assert get_db().one("SELECT COUNT(*) FROM split_manifests")[0] == 0


def test_conflicting_gold_blocks_sealing_without_disclosing_answers(client):
    pid = make_project(client)["id"]
    rows = _records(2, duplicate=True)
    rows[1]["evaluation_only"] = {"expert_answer":"HIDDEN_CONFLICT"}
    response = _freeze(client, pid, rows)
    assert response.status_code == 409 and response.json()["code"] == "DATA_LABEL_CONFLICT"
    assert "HIDDEN" not in response.text
    assert get_db().one("SELECT COUNT(*) FROM sealed_artifacts")[0] == 0


def test_near_duplicates_are_reviewed_before_freeze_and_can_be_confirmed_as_one_source(client):
    pid = make_project(client)["id"]
    rows = _records(2, duplicate=True)
    rows[1]["runtime_input"]["question"] = "独立题 0？"
    response = _freeze(client, pid, rows)
    assert response.status_code == 409 and response.json()["code"] == "DATA_NEAR_DUPLICATE_REVIEW"
    assert get_db().one("SELECT COUNT(*) FROM sealed_artifacts")[0] == 0
    assert client.post(f"{API}/projects/{pid}/groups",
                       json={"assignments": {"trial002":"event001"}}).status_code == 200
    result = client.post(f"{API}/projects/{pid}/manifests/freeze", json={})
    assert result.status_code == 200 and result.json()["groups"] == 1
    response = client.post(f"{API}/projects/{pid}/groups", json={"assignments": {"trial002":"another"}})
    assert response.status_code == 409 and response.json()["code"] == "SEALED_ARTIFACT_LOCKED"


def test_csv_mapping_valid_rows_provenance_and_edited_source_snapshot(client):
    pid = make_project(client)["id"]
    endpoint = f"{API}/projects/{pid}/imports"
    body = {"fmt":"csv", "field_map":{"编号":"case_id","事件":"source_group_id","题目":"runtime:question",
            "回答":"runtime:student_answer","年级":"runtime:grade_level","参考":"eval:expert_answer","性质":"origin"},
            "content":"\ufeff编号,事件,题目,回答,年级,参考,性质\na,A,问题,回答,高中,GOLD,real\nb,B,x,b,c,z,invalid\n"}
    batch = client.post(endpoint + "/preview", json=body).json()
    assert batch["valid"] == 1 and len(batch["errors"]) == 1
    assert client.post(endpoint + f"/{batch['id']}/commit", json={}).status_code == 200
    db = get_db()
    rows = db.query("SELECT * FROM dataset_items")
    assert len(rows) == 1
    assert json.loads(rows[0]["evaluation_only_json"]) == {"expert_answer":"GOLD"}
    assert source_assured(rows[0]) and rows[0]["source_group_id"] == "A" and rows[0]["origin_declared"]
    body["content"] = body["content"].replace("a,A", "c,C")
    batch = client.post(endpoint + "/preview", json=body).json()
    key = "src:" + batch["id"]
    payload = json.loads(db.one("SELECT value_json FROM settings WHERE key=?", (key,))[0])
    payload["valid"][0]["origin"] = "synthetic"
    db.execute("UPDATE settings SET value_json=? WHERE key=?", (json.dumps(payload), key))
    response = client.post(endpoint + f"/{batch['id']}/commit", json={})
    assert response.status_code == 409 and response.json()["code"] == "PREVIEW_HASH_MISMATCH"
    assert db.one("SELECT COUNT(*) FROM dataset_items")[0] == 1


def test_missing_origin_is_not_a_real_declaration_and_legacy_case_id_is_not_a_source(client):
    pid = make_project(client)["id"]
    rows = _records(3)
    rows[0].pop("origin")
    rows[1]["source_group_id"] = rows[1]["case_id"]
    rows[2]["source_group_id"] = "\u200b "
    import_items(client, pid, rows)
    items = client.get(f"{API}/projects/{pid}/items").json()["items"]
    assert not items[0]["origin_declared"] and items[0]["source_assured"]
    assert items[1]["origin_declared"] and items[1]["source_assured"]
    assert not items[2]["source_assured"]
    assert not source_assured({**items[1], "source_assurance":"legacy"})
    assert not source_assured({"case_id":"A","source_group_id":"Ａ"})


def test_historical_exposure_indices_recover_without_changing_original_hashes(client):
    data = setup_project_with_data(client)
    pid = data["pid"]
    start_run(client, pid, data["prompt_id"], data["rubric_id"], max_candidates=0, dev_ids=data["item_ids"][:1])
    db = get_db()
    before = [dict(row) for row in db.query("SELECT * FROM dataset_exposures")]
    db.execute("DELETE FROM dataset_input_keys")
    db.execute("DELETE FROM dataset_source_keys")
    reopened = DB(db.path)
    try:
        assert [dict(row) for row in reopened.query("SELECT * FROM dataset_exposures")] == before
        assert reopened.one("SELECT COUNT(*) FROM dataset_input_keys")[0] > 0
        assert reopened.one("SELECT COUNT(*) FROM dataset_source_keys")[0] > 0
    finally:
        reopened._conn.close()
    copy = deepcopy(make_items(1)[0])
    copy.update(case_id="new_id", source_group_id="renamed")
    copy["runtime_input"]["question"] = "  题目１\u200b "
    import_items(client, pid, [copy])
    response = client.post(f"{API}/projects/{pid}/split", json={"case_ids":["new_id"],"split":"sealed_test"})
    assert response.status_code == 409 and response.json()["code"] == "DATA_EXPOSURE_CONFLICT"


@pytest.mark.parametrize("severity", [True, False])
def test_clone_across_judge_build_and_audit_stops_before_evaluation(client, severity):
    from .test_annotation import _insert_output, _rubric_dims, _annotate_output
    from .test_severity_gold import context, submit, judge
    data = setup_project_with_data(client)
    pid, db = data["pid"], get_db()
    rows = _records(2, duplicate=True)
    import_items(client, pid, rows)
    DataService().assign_split(pid, [r["case_id"] for r in rows], "dev")
    items = db.query("SELECT id FROM dataset_items WHERE case_id LIKE 'trial%'")
    refs = []
    for i, item in enumerate(items):
        oid = _insert_output(client, pid, data["prompt_id"], "测试输出" + str(i))
        db.execute("UPDATE outputs SET item_id=? WHERE id=?", (item["id"],oid))
        if severity:
            refs.append(submit(client, data, context(client,data,oid)).json()["id"])
        else:
            dims = _rubric_dims(client, data)
            _annotate_output(client, pid, data, oid, dims, {d:2 for d in dims})
            refs.append(oid)
    jid = judge(data)["id"]
    before = db.one("SELECT COUNT(*) FROM ledger")[0]
    endpoint = f"{API}/judges/{jid}"
    if severity:
        res = client.post(endpoint + "/severity-audit/validate", json={"build_gold_ids":refs[:1],"audit_gold_ids":refs[1:]})
    else:
        res = client.post(endpoint + "/calibrate", json={"build_refs":refs[:1],"audit_refs":refs[1:]})
    assert res.status_code == 422 and res.json()["code"] == "SOURCE_OVERLAP", res.text
    assert db.one("SELECT COUNT(*) FROM ledger")[0] == before


def test_running_subset_does_not_bypass_a_new_overlap_with_omitted_selection_or_sealed_ids(client):
    data = setup_project_with_data(client)
    pid = data["pid"]
    copy = make_items(11)[10]
    copy.update(case_id="renamed", source_group_id="alias")
    copy["evaluation_only"] = {"expert_answer":"SENTINEL_CHANGED"}
    import_items(client, pid, [copy])
    DataService().assign_split(pid, ["renamed"], "dev")
    db = get_db()
    iid = db.one("SELECT id FROM dataset_items WHERE case_id='renamed'")[0]
    # The plan must reveal grouping, NOT whether a sealed label agrees.
    plan = client.get(f"{API}/projects/{pid}/group-plan")
    assert plan.status_code == 200 and plan.json()["duplicate_n"] == 1
    assert "SENTINEL_CHANGED" not in plan.text
    response = start_run(client, pid, data["prompt_id"], data["rubric_id"], dev_ids=[iid], max_candidates=0)
    assert response.status_code == 409 and response.json()["code"] == "DATA_CONTENT_OVERLAP"
    assert db.one("SELECT COUNT(*) FROM ledger")[0] == 0
    assert db.one("SELECT COUNT(*) FROM runs")[0] == 0
