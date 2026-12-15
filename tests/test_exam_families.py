"""Renaming, recreating or deleting projects must not reset task exam slots."""
import json
import pytest

from .conftest import setup_project_with_data, fixture_batch_ids
from .test_exam_batches import locked, add_batch
from prompt_lib.acceptance_jobs import bind_exam
from prompt_lib.db import DB,get_db
from prompt_lib.domain import PromptService,ProjectsService


def bind(data,run,ids):
    db=get_db();base=PromptService(db).get(data['prompt_id'])
    return bind_exam(db,run,base,base,ProjectsService(db).get(data['pid'])['contract'],ids)


def test_same_task_new_project_uses_next_slot_with_fresh_sources(client):
    first=setup_project_with_data(client, demo=True);second=setup_project_with_data(client, demo=True)
    add_batch(client,second)
    first_run=locked(client,first);second_run=locked(client,second)
    one=bind(first,first_run,fixture_batch_ids(get_db(),first['pid']))
    ids=[row[0] for row in get_db().query("SELECT id FROM dataset_items WHERE project_id=? AND case_id LIKE 'batch2_%'",(second['pid'],))]
    two=bind(second,second_run,ids)
    assert (one['family_index'],two['family_index'])==(1,2)
    assert two['alpha_threshold']==.0125
    assert json.loads(one['binding_json'])['test_sequence']['family_id']==json.loads(two['binding_json'])['test_sequence']['family_id']
    assert bind_exam(get_db(),second_run,PromptService().get(second['prompt_id']),PromptService().get(second['prompt_id']),ProjectsService().get(second['pid'])['contract'])['id']==two['id']


def test_cancel_delete_and_reopen_preserve_spent_family_budget(client):
    first=setup_project_with_data(client, demo=True);run=locked(client,first);db=get_db()
    one=bind(first,run,fixture_batch_ids(db,first['pid']))
    from prompt_lib.runs import AcceptanceService
    AcceptanceService(db).cancel(run['id'])
    ProjectsService(db).delete(first['pid'])
    assert db.one('SELECT COUNT(*) FROM acceptance_jobs')[0]==0
    reopened=DB(db.path)
    try:
        assert reopened.one('SELECT COUNT(*) FROM exam_family_slots')[0]==1
    finally:
        reopened._conn.close()
    second=setup_project_with_data(client, demo=True);next_run=locked(client,second)
    two=bind(second,next_run,fixture_batch_ids(db,second['pid']))
    assert two['family_index']==2 and two['alpha_threshold']==.0125
    assert db.one('SELECT job_id FROM exam_family_slots WHERE slot_index=1')[0]==one['id']


def test_legacy_jobs_backfill_once_without_rewriting_bound_evidence(client):
    data=setup_project_with_data(client, demo=True);run=locked(client,data);db=get_db()
    job=bind(data,run,fixture_batch_ids(db,data['pid']))
    # Emulate an older binding that did not carry a family identifier.
    binding=json.loads(job['binding_json']);binding['test_sequence'].pop('family_id')
    db.execute('UPDATE acceptance_jobs SET binding_json=? WHERE id=?',(json.dumps(binding),job['id']))
    db.execute('DELETE FROM exam_family_slots')
    before=dict(db.one('SELECT * FROM acceptance_jobs WHERE id=?',(job['id'],)))
    for _ in range(2):
        reopened=DB(db.path)
        try:
            assert dict(reopened.one('SELECT * FROM acceptance_jobs WHERE id=?',(job['id'],)))==before
            assert reopened.one('SELECT COUNT(*) FROM exam_family_slots')[0]==1
        finally:
            reopened._conn.close()


def test_different_task_structures_can_be_linked_without_rewriting_history(client):
    from prompt_lib.exam_families import family_for,allocate,view
    first=setup_project_with_data(client, demo=True)
    second=ProjectsService().create('不同字段但同一业务','','article_title')
    db=get_db();pid2=second['id']
    with db.tx() as conn:
        one=allocate(conn,first['pid'],'fixture-one')
        two=allocate(conn,pid2,'fixture-two')
    assert one[0]!=two[0] and (one[1],two[1])==(1,1)
    url=f"/workflow-api/v1/projects/{first['pid']}/exam-family/link"
    body={'other_project_id':pid2,'context_hash':view(db,first['pid'])['context_hash'],
          'other_context_hash':view(db,pid2)['context_hash'],'reason':'同一业务输入字段更名','confirm_same_task':True}
    bad=client.post(url,json={**body,'confirm_same_task':False})
    assert bad.status_code==422
    response=client.post(url,json=body)
    assert response.status_code==200,response.text
    assert response.json()['spent_attempts']==2
    assert view(db,pid2)['family_id']==response.json()['family_id']
    with db.tx() as conn:
        assert allocate(conn,pid2,'fixture-three')[1]==3
        assert allocate(conn,first['pid'],'fixture-four')[1]==4
    assert dict(db.one('SELECT family_id,slot_index FROM exam_family_slots WHERE job_id=?',('fixture-one',)))=={'family_id':one[0],'slot_index':1}
    assert client.post(url,json=body).status_code==409
    reopened=DB(db.path)
    try:
        assert view(reopened,first['pid'])['spent_attempts']==4
        with reopened.tx() as conn:
            assert allocate(conn,pid2,'fixture-five')[1]==5
    finally:
        reopened._conn.close()


@pytest.mark.parametrize('split',['select','sealed_test'])
def test_explicit_link_shares_source_exposure_across_different_input_shapes(client,split):
    from prompt_lib.exam_families import view,link
    from prompt_lib.core import canonical_hash,new_id,now_iso
    first=setup_project_with_data(client, demo=True)
    run=locked(client,first)  # Actually expose development materials.
    db=get_db()
    second=ProjectsService(db).create('输入字段改变后的同一业务','','article_title')
    original=db.one('SELECT source_group_id FROM dataset_items WHERE id=?',(first['item_ids'][0],))[0]
    # Fixture: alternate input representation of an already seen source.
    for suffix,source in [('seen',original),('fresh','new-unseen-business-source')]:
        runtime={'renamed_input':'the source is unchanged even though fields differ'}
        db.execute('INSERT INTO dataset_items(id,project_id,case_id,source_group_id,origin,runtime_input_json,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?)',
                   (new_id('item'),second['id'],suffix,source,'real',json.dumps(runtime),canonical_hash(runtime),now_iso()))
    body={'other_project_id':second['id'],'context_hash':view(db,first['pid'])['context_hash'],
          'other_context_hash':view(db,second['id'])['context_hash'],'reason':'同一业务的字段名称发生变化','confirm_same_task':True}
    link(db,first['pid'],body)
    response=client.post(f"/workflow-api/v1/projects/{second['id']}/split",json={'case_ids':['seen'],'split':split})
    assert response.status_code==409 and response.json()['code']=='DATA_EXPOSURE_CONFLICT'
    assert db.one("SELECT split FROM dataset_items WHERE project_id=? AND case_id='seen'",(second['id'],))[0]=='unassigned'
    response=client.post(f"/workflow-api/v1/projects/{second['id']}/split",json={'case_ids':['fresh'],'split':split})
    assert response.status_code==200,response.text
