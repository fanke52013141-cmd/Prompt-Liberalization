"""Successive independent batches spend slots without recycling exposed sources."""
from .conftest import accept_service_fixture, fixture_batch_ids
from .conftest import accept_fixture_batch
import json

import pytest

from .conftest import setup_project_with_data, start_run, import_items, make_items, wait_run
from prompt_lib.acceptance_jobs import bind_exam
from prompt_lib.core import BizError
from prompt_lib.db import DB, get_db
from prompt_lib.domain import DataService, PromptService, ProjectsService
from prompt_lib.runs import AcceptanceService


def locked(client, data):
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'], final_source='demo',
                    max_candidates=0, dev_ids=data['item_ids'][:1])
    response = client.post(f"/workflow-api/v1/runs/{run['id']}/lock", json={'candidate_id': 'baseline'})
    assert response.status_code == 200, response.text
    return response.json()


def add_batch(client, data, count=2):
    items = make_items(count, prefix='batch2_', group_prefix='batch2_')
    for index, item in enumerate(items):
        item['origin'] = 'synthetic'
        item['runtime_input']['question'] = f'第二轮独立业务来源 {index}'
    import_items(client, data['pid'], items)
    service = DataService(get_db())
    service.assign_split(data['pid'], [item['case_id'] for item in items], 'sealed_test')
    service.freeze_manifest(data['pid'])
    return items


def test_second_round_uses_only_new_batch_and_keeps_old_report(client):
    data = setup_project_with_data(client, demo=True)
    run = locked(client, data)
    first = accept_service_fixture(AcceptanceService(), run['id'])
    db = get_db()
    first_job = dict(db.one('SELECT * FROM acceptance_jobs WHERE run_id=?', (run['id'],)))
    old_ids = {item['item_id'] for item in json.loads(first_job['manifest_json'])}
    add_batch(client, data)
    next_run = locked(client, data)
    second = accept_service_fixture(AcceptanceService(), next_run['id'])
    second_job = db.one('SELECT * FROM acceptance_jobs WHERE run_id=?', (next_run['id'],))
    assert old_ids.isdisjoint(item['item_id'] for item in json.loads(second_job['manifest_json']))
    assert second['id'] != first['id']
    assert dict(db.one('SELECT * FROM acceptance_jobs WHERE id=?', (first_job['id'],))) == first_job
    assert (first_job['family_index'], second_job['family_index']) == (1, 2)
    assert (first_job['alpha_threshold'], second_job['alpha_threshold']) == (.025, .0125)
    stats = json.loads(db.one('SELECT stats_json FROM acceptance_reports WHERE id=?', (second['id'],))[0])
    assert stats['test_sequence']['family_index'] == 2
    assert stats['test_sequence']['manifest_hash'] == second_job['manifest_hash']
    assert accept_service_fixture(AcceptanceService(), next_run['id'])['id'] == second['id']


def test_reimported_old_exam_input_is_not_a_new_batch(client):
    data = setup_project_with_data(client, demo=True)
    run = locked(client, data)
    accept_service_fixture(AcceptanceService(), run['id'])
    duplicate = make_items(12)[10]
    duplicate.update(case_id='claimed_new', source_group_id='claimed_new')
    import_items(client, data['pid'], [duplicate])
    with pytest.raises(BizError, match='新') as error:
        DataService().assign_split(data['pid'], ['claimed_new'], 'sealed_test')
    assert error.value.code == 'DATA_EXPOSURE_CONFLICT'


def test_bound_but_cancelled_exam_spends_sequence_and_sources(client):
    data = setup_project_with_data(client, demo=True)
    run = locked(client, data)
    db = get_db()
    baseline = PromptService(db).get(data['prompt_id'])
    first = bind_exam(db, run, baseline, baseline, ProjectsService(db).get(data['pid'])['contract'], fixture_batch_ids(db, (run)["project_id"]))
    AcceptanceService(db).cancel(run['id'])
    add_batch(client, data)
    next_run = locked(client, data)
    second = bind_exam(db, next_run, baseline, baseline, ProjectsService(db).get(data['pid'])['contract'], fixture_batch_ids(db, (next_run)["project_id"]))
    assert second['family_index'] == 2
    assert db.one('SELECT state FROM acceptance_jobs WHERE id=?', (first['id'],))[0] == 'cancelled'
    assert db.one("SELECT COUNT(*) FROM dataset_exposures WHERE purpose='sealed_test'")[0] == 4


def test_upgrade_recovers_exam_content_exposure_from_bound_manifest(client):
    data = setup_project_with_data(client, demo=True)
    run = locked(client, data)
    accept_service_fixture(AcceptanceService(), run['id'])
    db = get_db()
    db.execute("DELETE FROM dataset_exposures WHERE purpose='sealed_test'")
    reopened = DB(db.path)
    try:
        assert reopened.one("SELECT COUNT(*) FROM dataset_exposures WHERE purpose='sealed_test'")[0] == 2
    finally:
        reopened._conn.close()


def test_actual_report_decision_uses_spent_threshold_not_fixed_point_zero_five(client):
    from .test_human_acceptance import setup_exam, submit
    data, run, view = setup_exam(client, n=17, max_candidates=1)

    def complete(run, view):
        # Software fixture supplies known paired outcomes through the real blind API.
        private = json.loads(get_db().one('SELECT review_json FROM acceptance_jobs WHERE run_id=?', (run['id'],))[0])
        by_public = {entry['public_id']: entry for entry in private.values()}
        for pair in view['pairs']:
            for index, side in enumerate(('A', 'B')):
                candidate = by_public[pair['public_id']]['outputs'][index]['side'] == 'candidate'
                result = submit(client, run, view, pair, side, usable=candidate)
                assert result.status_code == 200, result.text
        return accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept").json()

    first = complete(run, view)
    assert first['stats']['measurement']['worst_case']['p'] == .015625
    assert first['decision'] == 'trial_improvement'
    assert first['formal_eligible'] is False
    add_batch(client, data, count=7)
    response = client.post(f"/workflow-api/v1/projects/{data['pid']}/runs", json=run['snapshot'])
    assert response.status_code == 202, response.text
    second_run = wait_run(client, response.json()['id'])
    assert client.post(f"/workflow-api/v1/runs/{second_run['id']}/lock", json={'candidate_id': second_run['candidates'][0]['candidate_id']}).status_code == 200
    assert accept_fixture_batch(client, f"/workflow-api/v1/runs/{second_run['id']}/accept").json()['state'] == 'waiting_human'
    second_view = client.get(f"/workflow-api/v1/runs/{second_run['id']}/acceptance-review").json()
    second = complete(second_run, second_view)
    assert second['stats']['measurement']['worst_case']['p'] == .015625
    assert second['stats']['test_sequence']['alpha_threshold'] == .0125
    assert second['decision'] == 'no_improvement'


def test_explicit_batch_preserves_prepared_future_material_and_survives_resume(client):
    data=setup_project_with_data(client, demo=True)
    run=locked(client,data)
    db=get_db();before={r[0] for r in db.query("SELECT item_id FROM sealed_artifacts WHERE access_state='sealed'")}
    add_batch(client,data)
    all_ids={r[0] for r in db.query("SELECT item_id FROM sealed_artifacts WHERE access_state='sealed'")}
    future=all_ids-before
    base=PromptService(db).get(data['prompt_id']);contract=ProjectsService(db).get(data['pid'])['contract']
    first=bind_exam(db,run,base,base,contract,sorted(before))
    assert {r[0] for r in db.query("SELECT item_id FROM sealed_artifacts WHERE access_state='sealed'") }==future
    assert json.loads(first['binding_json'])['batch_item_ids']==sorted(before)
    assert bind_exam(db,run,base,base,contract)['id']==first['id']
    with pytest.raises(BizError) as error:
        bind_exam(db,run,base,base,contract,sorted(future))
    assert error.value.code=='EXAM_BATCH_LOCKED'
    next_run=locked(client,data)
    second=bind_exam(db,next_run,base,base,contract,sorted(future))
    assert second['family_index']==2
    assert {a['item_id'] for a in json.loads(second['manifest_json'])}==future


@pytest.mark.parametrize('ids',[[],['missing'],['missing','missing']])
def test_invalid_explicit_batch_never_consumes_material(client,ids):
    data=setup_project_with_data(client, demo=True);run=locked(client,data);db=get_db()
    base=PromptService(db).get(data['prompt_id'])
    with pytest.raises(BizError):
        bind_exam(db,run,base,base,ProjectsService(db).get(data['pid'])['contract'],ids)
    assert db.one('SELECT COUNT(*) FROM acceptance_jobs')[0]==0
    assert db.one("SELECT COUNT(*) FROM sealed_artifacts WHERE access_state='sealed'")[0]==2


def test_same_source_must_be_whole_and_metadata_has_no_raw_text(client):
    data=setup_project_with_data(client, demo=True);db=get_db()
    items=make_items(2,prefix='siblings',group_prefix='siblings')
    for item in items:
        item['origin'] = 'synthetic'
    items[0]['source_group_id']=items[1]['source_group_id']='same-event'
    items[0]['runtime_input']['question']='private future A'
    items[1]['runtime_input']['question']='private future B'
    import_items(client,data['pid'],items)
    DataService(db).assign_split(data['pid'],[i['case_id'] for i in items],'sealed_test')
    DataService(db).freeze_manifest(data['pid'])
    metadata=client.get(f"/workflow-api/v1/projects/{data['pid']}/exam-materials")
    assert metadata.status_code==200 and 'private future' not in metadata.text
    siblings=[i['id'] for i in metadata.json()['items'] if i['source_group_id']=='same-event']
    run=locked(client,data);base=PromptService(db).get(data['prompt_id'])
    with pytest.raises(BizError) as error:
        bind_exam(db,run,base,base,ProjectsService(db).get(data['pid'])['contract'],siblings[:1])
    assert error.value.code=='EXAM_BATCH_SOURCE_INCOMPLETE'
    job=bind_exam(db,run,base,base,ProjectsService(db).get(data['pid'])['contract'],siblings)
    assert len(json.loads(job['manifest_json']))==1 and job['artifact_total']==2
    assert db.one("SELECT COUNT(*) FROM sealed_artifacts WHERE access_state='sealed'")[0]==2


def test_explicit_batch_api_report_is_idempotent_but_cannot_change_members(client):
    data=setup_project_with_data(client, demo=True);run=locked(client,data)
    items=client.get(f"/workflow-api/v1/projects/{data['pid']}/exam-materials").json()['items']
    selected=[items[0]['id']]
    response=client.post(f"/workflow-api/v1/runs/{run['id']}/accept",json={'batch_item_ids':selected})
    assert response.status_code==202,response.text
    report=response.json()
    again=client.post(f"/workflow-api/v1/runs/{run['id']}/accept",json={'batch_item_ids':selected})
    assert again.json()['id']==report['id'] and again.json()['idempotent']
    changed=client.post(f"/workflow-api/v1/runs/{run['id']}/accept",json={'batch_item_ids':[items[1]['id']]})
    assert changed.status_code==409 and changed.json()['code']=='EXAM_BATCH_LOCKED'
    assert get_db().one("SELECT COUNT(*) FROM sealed_artifacts WHERE access_state='sealed'")[0]==1
    for value in (None,[],[1,'bad']):
        bad=client.post(f"/workflow-api/v1/runs/{run['id']}/accept",json={'batch_item_ids':value})
        assert bad.status_code==422,bad.text


def test_new_exam_without_explicit_members_fails_before_consumption(client):
    data=setup_project_with_data(client, demo=True);run=locked(client,data);db=get_db()
    before=db.one('SELECT COUNT(*) FROM ledger')[0]
    response=client.post(f"/workflow-api/v1/runs/{run['id']}/accept")
    assert response.status_code==422 and response.json()['code']=='EXAM_BATCH_REQUIRED'
    assert db.one('SELECT COUNT(*) FROM acceptance_jobs')[0]==0
    assert db.one('SELECT COUNT(*) FROM ledger')[0]==before
    assert db.one("SELECT COUNT(*) FROM sealed_artifacts WHERE access_state='sealed'")[0]==2
