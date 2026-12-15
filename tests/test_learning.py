"""Closed exam learning is explicit, traceable and cannot manufacture new evidence."""
from .conftest import accept_fixture_batch
import json
import sqlite3
import pytest

from .test_content_protocol import prepare
from .conftest import start_run, import_items, make_items
from prompt_lib.db import get_db
from prompt_lib.domain import DataService


def setup_learning(client,monkeypatch):
    data,captured=prepare(client,monkeypatch)
    run=start_run(client,data['pid'],data['prompt_id'],data['rubric_id'], final_source='demo',max_candidates=0,dev_ids=data['item_ids'][:1])
    client.post(f"/workflow-api/v1/runs/{run['id']}/lock",json={'candidate_id':'baseline'})
    report=accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept").json()
    path=f"/workflow-api/v1/projects/{data['pid']}/reports/{report['id']}/learning"
    response=client.get(path)
    assert response.status_code==200,response.text
    view=response.json()
    body={'context_hash':view['context_hash'],'item_id':view['items'][0]['item_id'],
          'problem':'LEARNING_OBSERVATION:缺少核对依据','expected':'下一轮先检查事实再给结论',
          'confirm_development_use':True}
    return data,run,report,path,view,body,captured


def test_transfer_preserves_originals_is_idempotent_and_reaches_next_optimizer(client,monkeypatch):
    data,run,report,path,view,body,captured=setup_learning(client,monkeypatch)
    db=get_db()
    before=[dict(row) for row in db.query('SELECT * FROM sealed_artifacts')]
    old_report=dict(db.one('SELECT * FROM acceptance_reports WHERE id=?',(report['id'],)))
    response=client.post(path,json=body)
    assert response.status_code==200,response.text
    transfer=response.json()
    again=client.post(path,json=body)
    assert again.json()['id']==transfer['id'] and again.json()['idempotent']
    assert db.one('SELECT COUNT(*) FROM learning_transfers')[0]==1
    from prompt_lib.db import DB
    from prompt_lib.learning import LearningService
    reopened=DB(db.path)
    try:
        restored=LearningService(reopened).view(data['pid'],report['id'])
        assert restored['items'][0]['transfer']['id']==transfer['id']
        assert LearningService(reopened).transfer(data['pid'],report['id'],body)['idempotent']
    finally:
        reopened._conn.close()
    copied=db.one('SELECT * FROM dataset_items WHERE id=?',(transfer['development_item_id'],))
    assert copied['split']=='dev'
    assert copied['source_group_id']==view['items'][0]['source_group_id']
    assert json.loads(copied['runtime_input_json'])==view['items'][0]['runtime_input']
    original=db.one('SELECT sealed_json FROM sealed_artifacts WHERE item_id=?',(body['item_id'],))
    assert json.loads(copied['evaluation_only_json'])==json.loads(original[0])['evaluation_only']
    DataService(db).freeze_manifest(data['pid'])
    next_run=start_run(client,data['pid'],data['prompt_id'],data['rubric_id'],max_candidates=1,
                       dev_ids=[copied['id'],data['item_ids'][0]])
    assert next_run['state']=='completed',next_run
    assert any(entry['id']==transfer['feedback_id'] for entry in next_run['snapshot']['development_feedback'])
    request='\n'.join(message['content'] for role,messages in captured if role=='optimizer' for message in messages)
    assert body['problem'] in request and body['expected'] in request
    assert before==[dict(row) for row in db.query('SELECT * FROM sealed_artifacts')]
    assert old_report==dict(db.one('SELECT * FROM acceptance_reports WHERE id=?',(report['id'],)))
    assert client.post(path,json={**body,'problem':'覆盖原意见'}).status_code==409


def test_learning_copy_and_renamed_content_cannot_return_to_independent_exam(client,monkeypatch):
    data,_,_,path,view,body,_=setup_learning(client,monkeypatch)
    transfer=client.post(path,json=body).json()
    response=client.post(f"/workflow-api/v1/projects/{data['pid']}/split",json={
        'case_ids':[transfer['development_item_id']],'split':'sealed_test'})
    assert response.status_code==409 and response.json()['code']=='DATA_EXPOSURE_CONFLICT'
    item=make_items(1,prefix='renamed',group_prefix='renamed')[0]
    item['runtime_input']=view['items'][0]['runtime_input']
    import_items(client,data['pid'],[item])
    response=client.post(f"/workflow-api/v1/projects/{data['pid']}/split",json={
        'case_ids':[item['case_id']],'split':'sealed_test'})
    assert response.status_code==409


@pytest.mark.parametrize('patch',[{'confirm_development_use':False},{'problem':''},{'expected':''},
                                {'context_hash':'stale'},{'item_id':'foreign-item'}])
def test_transfer_requires_explicit_valid_context_and_user_observation(client,monkeypatch,patch):
    _,_,_,path,_,body,_=setup_learning(client,monkeypatch)
    response=client.post(path,json={**body,**patch})
    assert response.status_code in (409,422),response.text
    assert get_db().one('SELECT COUNT(*) FROM learning_transfers')[0]==0


def test_foreign_project_and_unfinished_exam_cannot_open_learning(client,monkeypatch):
    data,run,report,path,_,_,_=setup_learning(client,monkeypatch)
    assert client.get(path.replace(data['pid'],'another-project')).status_code==404
    get_db().execute("UPDATE acceptance_jobs SET state='waiting_human' WHERE run_id=?",(run['id'],))
    assert client.get(path).status_code==409


def test_transfer_rolls_back_all_records_when_audit_fails(client,monkeypatch):
    from prompt_lib.learning import LearningService
    data,_,report,_,_,body,_=setup_learning(client,monkeypatch)
    db=get_db()
    tables=('dataset_items','dataset_versions','expert_feedback','dataset_exposures','learning_transfers')
    counts={table:db.one('SELECT COUNT(*) FROM '+table)[0] for table in tables}
    db.execute("CREATE TEMP TRIGGER reject_learning BEFORE INSERT ON audit_log "
               "WHEN NEW.action='acceptance.learning_transfer' BEGIN SELECT RAISE(ABORT,'interrupted learning'); END")
    with pytest.raises(sqlite3.DatabaseError):
        LearningService(db).transfer(data['pid'],report['id'],body)
    assert counts=={table:db.one('SELECT COUNT(*) FROM '+table)[0] for table in tables}
