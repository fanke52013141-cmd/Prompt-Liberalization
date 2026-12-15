"""Production gates, exercised without patching admission or release code.

The optional local HTTP fixture verifies the declared provider contract only.
Its scripted outputs and synthetic comparisons are NOT proof of model lift.
"""
import json

import pytest

from prompt_lib.db import get_db
from .conftest import accept_fixture_batch, setup_project_with_data, start_run
from .test_human_acceptance import setup_exam, submit

API = '/workflow-api/v1'


def counts(db):
    return tuple(db.one('SELECT count(*) FROM ' + table)[0] for table in (
        'ledger', 'acceptance_jobs', 'acceptance_reports', 'exam_family_slots',
        "dataset_exposures WHERE purpose='sealed_test'", "sealed_artifacts WHERE access_state='sealed'"))


@pytest.mark.parametrize('source,code', [(None, 'JUDGE_NOT_ADMITTED'), ('demo', 'EXAM_DEMO_ONLY')])
def test_unqualified_exam_exposes_nothing_not_even_on_replay(client, source, code):
    data = setup_project_with_data(client)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:2], max_candidates=0, final_source=source)
    assert run['state'] == 'completed'
    rid = run['id']
    assert client.post(f'{API}/runs/{rid}/lock', json={'candidate_id': 'baseline'}).status_code == 200
    before = counts(get_db())
    assert before[-1] == 2
    for _ in range(2):
        response = accept_fixture_batch(client, f'{API}/runs/{rid}/accept')
        assert response.status_code == 422 and response.json()['code'] == code, response.text
        assert counts(get_db()) == before


def test_explicit_model_exam_without_admission_never_starts_search(client):
    data = setup_project_with_data(client)
    before = counts(get_db())
    result = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                       dev_ids=data['item_ids'][:2], max_candidates=1, final_source='model')
    assert result.status_code == 422 and result.json()['code'] == 'JUDGE_NOT_ADMITTED'
    assert counts(get_db()) == before
    assert get_db().one('SELECT count(*) FROM runs')[0] == 0


def complete_human(client, run, view):
    # Predetermined outcomes exercise both sides of the *software* gate.
    private = get_db().one('SELECT review_json FROM acceptance_jobs WHERE run_id=?', (run['id'],))
    mapping = {entry['public_id']: entry for entry in json.loads(private[0]).values()}
    for pair in view['pairs']:
        for index, side in enumerate(('A', 'B')):
            target = mapping[pair['public_id']]['outputs'][index]['side'] == 'candidate'
            response = submit(client, run, view, pair, side, usable=target)
            assert response.status_code == 200, response.text
    response = accept_fixture_batch(client, f"{API}/runs/{run['id']}/accept")
    assert response.status_code == 202, response.text
    return response.json()


def release(client, report, mode='active'):
    return client.post(f"{API}/projects/{report['project_id']}/releases", json={
        'prompt_version_id': report['candidate_ref'], 'report_ref': report['id'], 'mode': mode})


@pytest.mark.parametrize('grade', ['demo', 'synthetic', 'unconfirmed'])
def test_perfect_trial_is_not_business_evidence_even_with_human_reviews(client, loopback_models, grade):
    _, run, view = setup_exam(client, n=20, max_candidates=1,
                              models=None if grade == 'demo' else loopback_models,
                              demo=grade == 'synthetic', declare_origin=grade != 'unconfirmed')
    report = complete_human(client, run, view)
    assert report['evidence_grade'] == grade
    assert report['stats']['measurement']['worst_case']['gain'] == 1
    assert report['stats']['measurement']['worst_case']['p'] < .025
    assert report['decision'] == 'trial_improvement'
    assert report['formal_eligible'] is False and report['evidence_status'] != '有效'
    assert report['stats']['severe_upper_bound_95'] is None
    assert release(client, report).status_code == 422
    trial = release(client, report, mode='trial')
    assert trial.status_code == 201 and trial.json()['status'] == 'trial'
    assert get_db().one("SELECT count(*) FROM releases WHERE status='active'")[0] == 0
    package = client.get(f"{API}/reports/{report['id']}/package").json()
    assert package['verification']['evidence_grade'] == grade
    assert not package['verification']['formal_eligible']
    assert '试用' in package['adoption_status']


def test_export_and_promotion_recheck_binding_at_every_exit(client, loopback_models):
    loopback_models['generation']['params'] = {'temperature': 0.2, 'seed': 32, 'max_tokens': 512,
                                               'metadata': 'PRIVATE_METADATA'}
    _, run, view = setup_exam(client, n=20, max_candidates=1, models=loopback_models)
    report = complete_human(client, run, view)
    assert report['formal_eligible'] and report['evidence_grade'] == 'business'
    report_url = f"{API}/reports/{report['id']}"
    first = release(client, report)
    second = release(client, report)
    assert first.status_code == second.status_code == 201, (first.text, second.text)
    package = client.get(report_url + '/package').json()
    assert package['execution']['params'] == {'temperature': 0.2, 'seed': 32, 'max_tokens': 512}
    assert package['execution']['provider'] == 'openai_compat'
    assert package['prompt']['frozen_segments'][0]['text'] == '不得虚构学员错误。'
    assert package['verification']['formal_eligible'] is True
    assert 'active' in package['adoption_status']
    blob = json.dumps(package, ensure_ascii=False)
    for forbidden in ('api_key', 'base_url', '127.0.0.1', 'PRIVATE_METADATA', 'PRIVATE_FIXTURE_ONLY',
                      'expert_answer', '参考11', '学员答案11', 'review_json'):
        assert forbidden not in blob
    # Successful rollback retains a certified configuration.
    rollback = client.post(f"{API}/releases/{second.json()['id']}/rollback",
                           json={'target_release_id': first.json()['id']})
    assert rollback.status_code == 200, rollback.text
    db = get_db()
    current = db.one("SELECT id FROM releases WHERE status='active'")[0]
    # A changed source after completion cannot be re-adopted via any release path.
    db.execute("UPDATE dataset_items SET origin='synthetic' WHERE split='sealed_test'")
    assert release(client, report).json()['code'] == 'SEALED_ARTIFACT_INVALID'
    bad = client.post(f"{API}/releases/{current}/rollback", json={'target_release_id': first.json()['id']})
    assert bad.status_code == 409 and bad.json()['code'] == 'SEALED_ARTIFACT_INVALID'
    assert db.one("SELECT id FROM releases WHERE status='active'")[0] == current
    assert client.get(report_url).json()['formal_eligible'] is False
    assert 'active' not in client.get(report_url + '/package').json()['adoption_status']
    db.execute("UPDATE dataset_items SET origin='real' WHERE split='sealed_test'")
    # A changed candidate body cannot borrow the stored prompt hash.
    original = db.one('SELECT body FROM prompt_versions WHERE id=?', (report['candidate_ref'],))[0]
    db.execute("UPDATE prompt_versions SET body='changed' WHERE id=?", (report['candidate_ref'],))
    assert release(client, report).status_code == 422
    db.execute('UPDATE prompt_versions SET body=? WHERE id=?', (original, report['candidate_ref']))
    assert client.get(report_url).json()['formal_eligible'] is True
    # Historical display remains readable, without silently promoting old claims.
    stats = dict(report['stats'])
    stats.pop('provenance')
    db.execute('UPDATE acceptance_reports SET stats_json=? WHERE id=?', (json.dumps(stats), report['id']))
    old_row = dict(db.one('SELECT * FROM acceptance_reports WHERE id=?', (report['id'],)))
    historical = client.get(report_url).json()
    assert historical['decision'] == 'verified_improvement'
    assert historical['evidence_grade'] == 'unconfirmed' and not historical['formal_eligible']
    legacy_pkg = client.get(report_url + '/package').json()
    assert not legacy_pkg['execution']['available'] and not legacy_pkg['verification']['formal_eligible']
    assert release(client, report).json()['code'] == 'REPORT_EVIDENCE_UNVERIFIED'
    assert old_row == dict(db.one('SELECT * FROM acceptance_reports WHERE id=?', (report['id'],)))
