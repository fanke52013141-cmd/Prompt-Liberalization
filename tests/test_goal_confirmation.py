"""Goal changes require a new explicit protocol without rewriting old evidence."""
import copy
import json

import pytest

from .conftest import start_run, wait_run
from .test_content_protocol import prepare
from prompt_lib.core import BizError, canonical_hash
from prompt_lib.db import get_db
from prompt_lib.domain import RubricService
from prompt_lib.runs import RunService
from prompt_lib.task_protocol import verify


def baseline(client, data):
    return start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                     dev_ids=data['item_ids'][:2], max_candidates=0)


def change_goal(client, data, goal='优先减少无依据的事实断言'):
    response = client.put(f"/workflow-api/v1/projects/{data['pid']}/goal", json={'goal': goal})
    assert response.status_code == 200, response.text
    return response.json()


def test_changed_goal_blocks_new_work_without_changing_old_evidence(client, monkeypatch):
    data, captured = prepare(client, monkeypatch)
    old = baseline(client, data)
    db = get_db()
    service = RubricService()
    original = service.get(data['rubric_id'])
    counts = (db.one('SELECT COUNT(*) FROM runs')[0], len(captured))
    change_goal(client, data)

    view = client.get(f"/workflow-api/v1/projects/{data['pid']}/progress").json()
    assert view['goal_confirmation_required'] and view['current'] == 'confirm_eval'
    assert not view['steps'][1]['done'] and not view['complete']
    blocked = baseline(client, data)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()['code'] == 'GOAL_PROTOCOL_CONFIRMATION_REQUIRED'
    assert (db.one('SELECT COUNT(*) FROM runs')[0], len(captured)) == counts
    assert service.get(data['rubric_id']) == original
    assert verify(db, old['snapshot']) == data['protocol']
    assert RunService().get(old['id'])['snapshot_hash'] == old['snapshot_hash']


def test_republishing_old_version_cannot_confirm_changed_goal(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    service = RubricService()
    original = service.get(data['rubric_id'])
    change_goal(client, data)
    assert service.publish(original['id']) == original
    assert client.get(f"/workflow-api/v1/projects/{data['pid']}/progress").json()['goal_confirmation_required']


def test_new_confirmed_protocol_uses_new_goal_and_keeps_old_hash(client, monkeypatch):
    data, captured = prepare(client, monkeypatch)
    old = RubricService().get(data['rubric_id'])
    project = change_goal(client, data)
    schema = copy.deepcopy(old['schema'])
    schema['task_protocol']['goal'] = project['contract']['goal']
    schema['goal_confirmation_revision'] = project['contract']['goal_revision']
    service = RubricService()
    draft = service.create_draft(data['pid'])
    service.update_draft(draft['id'], schema)
    new = service.publish(draft['id'])
    assert new['schema']['goal_binding'] == {'revision': 1, 'goal_hash': canonical_hash(project['contract']['goal'])}
    assert 'goal_confirmation_revision' not in new['schema']
    assert service.get(old['id']) == old
    view = client.get(f"/workflow-api/v1/projects/{data['pid']}/progress").json()
    assert not view['goal_confirmation_required'] and view['current'] == 'baseline'
    data['rubric_id'] = new['id']
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:2], max_candidates=1)
    assert run['state'] == 'completed', run
    assert run['snapshot']['task_protocol_binding']['protocol']['goal'] == project['contract']['goal']
    optimizer = '\n'.join(message['content'] for role, messages in captured if role == 'optimizer' for message in messages)
    assert project['contract']['goal'] in optimizer and old['schema']['task_protocol']['goal'] not in optimizer


def test_stale_confirmation_cannot_bind_a_goal_changed_after_form_load(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    first = change_goal(client, data, '第一个新目标')
    service = RubricService()
    draft = service.create_draft(data['pid'])
    schema = copy.deepcopy(service.get(data['rubric_id'])['schema'])
    schema['goal_confirmation_revision'] = first['contract']['goal_revision']
    schema['task_protocol']['goal'] = '第一个新目标'
    service.update_draft(draft['id'], schema)
    before = service.get(draft['id'])
    change_goal(client, data, '页面打开之后的第二个新目标')
    with pytest.raises(BizError) as error:
        service.publish(draft['id'])
    assert error.value.code == 'GOAL_PROTOCOL_CONFIRMATION_REQUIRED'
    assert service.get(draft['id']) == before
    assert service.get(draft['id'])['status'] == 'draft'


def test_goal_changed_between_validation_and_creation_is_rechecked(client, monkeypatch):
    data, captured = prepare(client, monkeypatch)
    old = baseline(client, data)
    service = RunService()
    validated = service.validate_snapshot(data['pid'], old['snapshot'])
    before = len(captured)
    change_goal(client, data)
    with pytest.raises(BizError) as error:
        service.create_run(data['pid'], validated)
    assert error.value.code == 'GOAL_PROTOCOL_CONFIRMATION_REQUIRED'
    assert get_db().one('SELECT COUNT(*) FROM runs')[0] == 1 and len(captured) == before


def test_unchanged_goal_is_idempotent_and_reverting_requires_confirmation(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    first = change_goal(client, data, '新目标')
    again = change_goal(client, data, '  新目标  ')
    assert again['contract']['goal_revision'] == first['contract']['goal_revision'] == 1
    reverted = change_goal(client, data, '')
    assert reverted['contract']['goal_revision'] == 2
    assert client.get(f"/workflow-api/v1/projects/{data['pid']}/progress").json()['goal_confirmation_required']


def test_prebinding_protocol_is_compatible_until_goal_actually_changes(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    service = RubricService()
    schema = service.get(data['rubric_id'])['schema']
    schema.pop('goal_binding')
    get_db().execute('UPDATE rubrics SET schema_json=?,hash=? WHERE id=?',
                     (json.dumps(schema), canonical_hash(schema), data['rubric_id']))
    assert not client.get(f"/workflow-api/v1/projects/{data['pid']}/progress").json()['goal_confirmation_required']
    assert baseline(client, data)['state'] == 'completed'
    change_goal(client, data)
    assert baseline(client, data).json()['code'] == 'GOAL_PROTOCOL_CONFIRMATION_REQUIRED'


def test_existing_paused_run_resumes_under_its_original_goal(client, monkeypatch):
    data, captured = prepare(client, monkeypatch)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:2], max_candidates=1,
                    budget={'mode':'token','total_limit':3000,'search_limit':2000,'acceptance_limit':1000})
    assert run['state'] == 'paused_budget', run
    change_goal(client, data)
    response = client.patch(f"/workflow-api/v1/runs/{run['id']}/budget", json={
        'revision':run['revision'], 'limits':{'total_limit':10000000,'search_limit':8000000,'acceptance_limit':1000000}})
    assert response.status_code == 200, response.text
    response = client.post(f"/workflow-api/v1/runs/{run['id']}/resume")
    assert response.status_code == 200, response.text
    resumed = wait_run(client, run['id'])
    assert resumed['state'] == 'completed', resumed
    assert resumed['snapshot_hash'] == run['snapshot_hash']
    optimizer = '\n'.join(message['content'] for role,messages in captured if role=='optimizer' for message in messages)
    assert data['protocol']['goal'] in optimizer and '优先减少无依据的事实断言' not in optimizer


def test_goal_change_prevents_new_use_decisions_on_old_goal(client, monkeypatch):
    from .test_workflow import search, decide
    data, run = search(client, monkeypatch)
    change_goal(client, data)
    before = get_db().one('SELECT COUNT(*) FROM releases')[0]
    response = decide(client, data, run, 'save_trial')
    assert response.status_code == 409 and response.json()['code'] == 'GOAL_PROTOCOL_CONFIRMATION_REQUIRED'
    assert get_db().one('SELECT COUNT(*) FROM releases')[0] == before
    # Keeping the existing version is still an explicit, non-promoting choice.
    assert decide(client, data, run, 'keep_original').status_code == 200
