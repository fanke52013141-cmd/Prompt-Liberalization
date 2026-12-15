"""Six steps must reflect current criteria, tasks and durable use decisions."""
from .conftest import fixture_batch_ids
from .conftest import accept_fixture_batch
import json

from .conftest import start_run
from .test_content_protocol import prepare
from prompt_lib.db import DB, get_db
from prompt_lib.domain import RubricService


def search(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'], final_source='demo',
                    dev_ids=data['item_ids'][:2], max_candidates=1)
    assert run['state'] == 'completed', run
    assert any(c['decision'] == 'kept' for c in run['candidates'])
    return data, run


def progress(client, data):
    return client.get(f"/workflow-api/v1/projects/{data['pid']}/progress").json()


def decide(client, data, run, kind, **overrides):
    view = progress(client, data)
    return client.post(f"/workflow-api/v1/projects/{data['pid']}/workflow/decision", json={
        'run_id':run['id'], 'context_hash':view['context_hash'], 'decision':kind,
        'candidate_id':run['candidates'][0]['candidate_id'], **overrides})


def test_six_steps_and_keep_original_survive_reopen_without_pointer_change(client, monkeypatch):
    data, run = search(client, monkeypatch)
    view = progress(client, data)
    assert [s['key'] for s in view['steps']] == ['prepare','confirm_eval','baseline','optimize','verify','decide']
    assert view['current'] == 'verify' and not view['complete']
    response = decide(client, data, run, 'keep_original')
    assert response.status_code == 200, response.text
    again = decide(client, data, run, 'keep_original')
    assert again.json()['id'] == response.json()['id'] and again.json()['idempotent']
    assert progress(client, data)['complete']
    db = get_db()
    assert db.one('SELECT COUNT(*) FROM releases')[0] == 0
    reopened = DB(db.path)
    try:
        from prompt_lib.workflow import WorkflowService
        restored = WorkflowService(reopened).view(data['pid'])
        assert restored['decision']['id'] == response.json()['id'] and restored['complete']
    finally:
        reopened._conn.close()


def test_trial_is_unverified_and_idempotent_and_does_not_become_active(client, monkeypatch):
    data, run = search(client, monkeypatch)
    response = decide(client, data, run, 'save_trial')
    assert response.status_code == 200, response.text
    db = get_db()
    saved = db.one('SELECT * FROM releases WHERE id=?', (response.json()['release_ref'],))
    assert saved['status'] == 'trial' and saved['report_ref'] == ''
    assert db.one("SELECT COUNT(*) FROM releases WHERE status='active'")[0] == 0
    assert decide(client, data, run, 'save_trial').json()['idempotent']
    assert db.one('SELECT COUNT(*) FROM releases')[0] == 1
    assert decide(client, data, run, 'keep_original').status_code == 409


def test_stale_context_and_foreign_run_cannot_write_decisions(client, monkeypatch):
    data, run = search(client, monkeypatch)
    assert decide(client, data, run, 'keep_original', context_hash='old-page').status_code == 409
    second, _ = prepare(client, monkeypatch)
    response = decide(client, second, run, 'keep_original')
    assert response.status_code == 409, response.text
    assert get_db().one('SELECT COUNT(*) FROM workflow_decisions')[0] == 0


def test_ineligible_report_cannot_be_adopted_via_sixth_step(client, monkeypatch):
    data, run = search(client, monkeypatch)
    candidate = run['candidates'][0]['candidate_id']
    client.post(f"/workflow-api/v1/runs/{run['id']}/lock", json={'candidate_id':candidate})
    report = accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept")
    assert report.status_code == 202, report.text
    assert report.json()['decision'] == 'evaluation_invalid'
    response = decide(client, data, run, 'adopt', report_id=report.json()['id'])
    assert response.status_code == 422, response.text
    assert get_db().one('SELECT COUNT(*) FROM workflow_decisions')[0] == 0
    assert get_db().one('SELECT COUNT(*) FROM releases')[0] == 0


def test_new_protocol_does_not_inherit_old_baseline_or_decision(client, monkeypatch):
    data, run = search(client, monkeypatch)
    assert decide(client, data, run, 'keep_original').status_code == 200
    service = RubricService()
    new = service.create_draft(data['pid'])
    schema = service.get(data['rubric_id'])['schema']
    schema['task_protocol']['min_gain'] = .2
    service.update_draft(new['id'], schema)
    service.publish(new['id'])
    view = progress(client, data)
    assert view['current'] == 'baseline'
    assert view['run_id'] is None and view['decision'] is None and not view['complete']
    assert decide(client, data, run, 'save_trial').status_code == 409


def test_paused_task_has_specific_recovery_action_instead_of_new_run(client, monkeypatch):
    data, run = search(client, monkeypatch)
    get_db().execute("UPDATE runs SET state='paused_budget' WHERE id=?", (run['id'],))
    view = progress(client, data)
    assert view['current'] == 'optimize'
    assert view['active_task']['run_id'] == run['id']
    assert view['next_action'] == '增加额度并继续'
    assert view['next_page'] == 'run/' + run['id'] and not view['complete']


def test_waiting_exam_cannot_be_skipped_by_saving_a_use_decision(client, monkeypatch):
    from prompt_lib.acceptance_jobs import bind_exam
    from prompt_lib.domain import PromptService, ProjectsService
    data, run = search(client, monkeypatch)
    db = get_db()
    base = PromptService(db).get(run['baseline_prompt_id'])
    candidate = PromptService(db).get(run['candidates'][0]['prompt_version_id'])
    job = bind_exam(db,run,base,candidate,ProjectsService(db).get(data['pid'])['contract'], fixture_batch_ids(db, (run)["project_id"]))
    db.execute("UPDATE acceptance_jobs SET state='waiting_human' WHERE id=?", (job['id'],))
    view=progress(client,data)
    assert view['current'] == 'verify' and view['next_page'] == 'review/' + run['id']
    response=decide(client,data,run,'save_trial')
    assert response.status_code == 409 and response.json()['code'] == 'WORKFLOW_TASK_PENDING'
    assert db.one('SELECT COUNT(*) FROM workflow_decisions')[0] == 0


def test_later_baseline_preserves_search_report_and_saved_decision(client, monkeypatch):
    data, run = search(client, monkeypatch)
    candidate = run['candidates'][0]['candidate_id']
    assert client.post(f"/workflow-api/v1/runs/{run['id']}/lock", json={'candidate_id':candidate}).status_code == 200
    report = accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept").json()
    saved = decide(client, data, run, 'keep_original')
    assert saved.status_code == 200, saved.text
    before = progress(client, data)

    baseline = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                         dev_ids=data['item_ids'][:2], max_candidates=0)
    assert baseline['state'] == 'completed'
    after = progress(client, data)
    assert after['run_id'] == run['id']
    assert after['report_id'] == report['id']
    assert after['decision']['id'] == saved.json()['id']
    assert after['context_hash'] == before['context_hash']
    assert after['complete'] and not after['active_task']
    assert decide(client, data, run, 'keep_original').json()['idempotent']


def test_later_baseline_keeps_pending_search_available_for_decision(client, monkeypatch):
    data, run = search(client, monkeypatch)
    baseline = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                         dev_ids=data['item_ids'][:2], max_candidates=0)
    assert baseline['state'] == 'completed'
    view = progress(client, data)
    assert view['run_id'] == run['id'] and view['current'] == 'verify'
    saved = decide(client, data, run, 'save_trial')
    assert saved.status_code == 200, saved.text
    assert progress(client, data)['complete']


def test_new_search_replaces_cycle_after_additional_baseline(client, monkeypatch):
    data, first = search(client, monkeypatch)
    assert decide(client, data, first, 'keep_original').status_code == 200
    start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
              dev_ids=data['item_ids'][:2], max_candidates=0)
    second = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                       dev_ids=data['item_ids'][:2], max_candidates=1)
    assert second['state'] == 'completed'
    view = progress(client, data)
    assert view['run_id'] == second['id'] and view['decision'] is None
    assert view['report_id'] is None and not view['complete']
    assert decide(client, data, first, 'save_trial').status_code == 409


def test_baseline_without_search_does_not_create_cycle(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:2], max_candidates=0)
    assert run['state'] == 'completed'
    view = progress(client, data)
    assert view['run_id'] is None and view['report_id'] is None and view['decision'] is None
    assert view['current'] == 'optimize' and not view['complete']
