"""Executable content criteria must change actual search and exam behavior."""
from .conftest import accept_fixture_batch
import json

import pytest

from .conftest import setup_project_with_data, start_run
from prompt_core.content_protocol import content_protocol
from prompt_lib import engine
from prompt_lib.db import get_db
from prompt_lib.domain import RubricService, PromptService, ProjectsService
from prompt_lib.gepa_search import ApplicationSearch
from prompt_lib.ledger import BudgetState, Ledger
from prompt_lib.providers import MockProvider, CallResult


def prepare(client, monkeypatch):
    data = setup_project_with_data(client, demo=True)
    service = RubricService()
    rubric = service.create_draft(data['pid'])
    schema = rubric['schema']
    dims = [d['name'] for d in schema['dimensions']]
    schema['task_protocol'] = {'goal': '优先通过关键检查，不用文风分数补偿', 'scope': '本项目的文本输出',
        'usable_criterion': '关键维度至少2分，其他维度只作诊断',
        'thresholds': {dim: 2 if index == 0 else 0 for index, dim in enumerate(dims)},
        'min_gain': .15, 'min_test_groups': 7, 'max_unknown_ratio': .1}
    service.update_draft(rubric['id'], schema)
    published = service.publish(rubric['id'])
    data['rubric_id'] = published['id']
    data['protocol'] = content_protocol(published['schema'])
    baseline = PromptService().create_version(data['pid'], 'protocol test', 'HIGH_MEAN_BAD', [], [], {})
    data['prompt_id'] = baseline['id']
    captured = []

    class Provider(MockProvider):
        def complete(self, role, model, messages, params, request_key):
            captured.append((role, messages))
            text = '\n'.join(m['content'] for m in messages)
            if role == 'generation':
                return CallResult('LOW_MEAN_GOOD' if 'LOW_MEAN_GOOD' in text else 'HIGH_MEAN_BAD', 'stop', {'in': 5, 'out': 5})
            if role == 'evaluation':
                good = 'LOW_MEAN_GOOD' in messages[-1]['content']
                scores = {dim: (2 if good else 1 if index == 0 else 3) for index, dim in enumerate(dims)}
                return CallResult(json.dumps({'scores': scores, 'abstain': False, 'severe': False, 'violations': []}), 'stop', {'in': 5, 'out': 5})
            if role == 'optimizer':
                if '只返回JSON' in text:
                    return CallResult(json.dumps({'new_body': 'LOW_MEAN_GOOD',
                        'hypothesis': '约束关键检查，预期修复低于门槛的输出；需复测',
                        'change_summary': '增加关键检查，不以风格补偿'}), 'stop', {'in': 5, 'out': 5})
                return CallResult('LOW_MEAN_GOOD', 'stop', {'in': 5, 'out': 5})
            return super().complete(role, model, messages, params, request_key)

    monkeypatch.setattr(engine, '_get_provider', Provider)
    return data, captured


def test_real_run_and_gepa_signal_follow_critical_threshold_not_dimension_mean(client, monkeypatch):
    data, captured = prepare(client, monkeypatch)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:2], max_candidates=0)
    assert run['state'] == 'completed', run
    assert run['baseline_score'] == 0
    detail = client.get(f"/workflow-api/v1/runs/{run['id']}?detail=true").json()['baseline_detail']
    assert detail['items'][0]['diagnosis']['observations'][0]['observed'] == 1
    assert detail['items'][0]['diagnosis']['cause_hypotheses'] == []
    snapshot = run['snapshot']
    assert snapshot['task_protocol_binding']['protocol'] == data['protocol']
    snapshot['data']['select_item_ids'] = data['item_ids'][8:10]
    db = get_db()
    search = ApplicationSearch(db, ProjectsService().get(data['pid']), snapshot, run['id'],
                               BudgetState(run['budget']), Ledger(db), lambda: False)
    case = next(iter(search.adapter.train.values()))
    bad, good = search.evaluate('HIGH_MEAN_BAD', case), search.evaluate('LOW_MEAN_GOOD', case)
    assert sum(bad['feedback']['scores'].values()) > sum(good['feedback']['scores'].values())
    assert (bad['score'], good['score']) == (0, 1)
    search.reflect([{'role': 'user', 'content': '依据已提供的开发轨迹改写'}])
    reflection = '\n'.join(m['content'] for role, messages in captured if role == 'optimizer' for m in messages)
    assert data['protocol']['goal'] in reflection
    assert 'thresholds' in reflection
    assert '题目9' not in reflection and '题目11' not in reflection


def test_protocol_controls_final_policy_and_remains_bound(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'], final_source='demo',
                    dev_ids=data['item_ids'][:1], max_candidates=0)
    client.post(f"/workflow-api/v1/runs/{run['id']}/lock", json={'candidate_id': 'baseline'})
    report = accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept")
    assert report.status_code == 202, report.text
    policy = report.json()['stats']['policy']
    assert policy['min_observed_improvement'] == .15
    assert policy['min_test_groups'] == 7 and policy['max_unknown_ratio'] == .1
    assert policy['task_protocol_binding'] == run['snapshot']['task_protocol_binding']


def test_real_sdk_uses_protocol_proposal_and_persists_testable_hypothesis(client, monkeypatch):
    pytest.importorskip('gepa')
    from .conftest import wait_run
    data, captured = prepare(client, monkeypatch)
    from prompt_lib.domain import FeedbackService
    feedback = FeedbackService().add(data['pid'],data['item_ids'][0],
        'EXPERT_OBSERVATION:关键检查未满足',quote='保留用户原话',expected='逐项核查后输出')
    excluded = FeedbackService().add(data['pid'],data['item_ids'][8],
        'SELECTION_EXPERT_MUST_NOT_REFLECT',expected='只用于比较')
    base = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                     dev_ids=data['item_ids'][:2], max_candidates=0)
    draft = base['snapshot']
    draft['data']['select_item_ids'] = data['item_ids'][8:10]
    draft['optimization'].update(strategy='gepa', gepa_max_metric_calls=12, max_candidates=2)
    response = client.post(f"/workflow-api/v1/projects/{data['pid']}/runs", json=draft)
    assert response.status_code == 202, response.text
    run = wait_run(client, response.json()['id'])
    assert run['state'] == 'completed', run
    proposals = [json.loads(row[0]) for row in get_db().query(
        "SELECT payload_json FROM run_events WHERE run_id=? AND type='gepa_proposal'", (run['id'],))]
    assert proposals and proposals[0]['hypothesis'].startswith('约束关键检查')
    assert feedback['id'] in {entry['id'] for entry in run['snapshot']['development_feedback']}
    assert all(entry['id'] != excluded['id'] for entry in run['snapshot']['development_feedback'])
    assert set(proposals[0]['evidence_item_ids']) <= set(data['item_ids'][:2])
    assert proposals[0]['causal_claim_verified'] is False
    assert proposals[0]['diagnoses'][0]['protocol_hash'] == run['snapshot']['task_protocol_binding']['protocol_hash']
    kept = [c for c in run['candidates'] if c['decision'] == 'kept']
    assert kept and kept[0]['selection']['candidate_score'] == 1
    detail = client.get(f"/workflow-api/v1/runs/{run['id']}?detail=true").json()
    assert detail['rounds'][0]['detail']['proposals'][0] == proposals[0]
    optimizer = '\n'.join(m['content'] for role, messages in captured if role == 'optimizer' for m in messages)
    assert 'dimension_below_threshold' in optimizer and 'HIGH_MEAN_BAD' in optimizer
    assert 'EXPERT_OBSERVATION:关键检查未满足' in optimizer
    assert 'SELECTION_EXPERT_MUST_NOT_REFLECT' not in optimizer
    assert '题目9' not in optimizer and '题目11' not in optimizer


def test_changed_protocol_is_rejected_before_exam_calls(client, monkeypatch):
    data, captured = prepare(client, monkeypatch)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:1], max_candidates=0)
    client.post(f"/workflow-api/v1/runs/{run['id']}/lock", json={'candidate_id': 'baseline'})
    db = get_db()
    schema = RubricService().get(data['rubric_id'])['schema']
    schema['task_protocol']['min_gain'] = .01
    db.execute('UPDATE rubrics SET schema_json=? WHERE id=?', (json.dumps(schema), data['rubric_id']))
    before = len(captured)
    response = accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept")
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'TASK_PROTOCOL_CHANGED'
    assert len(captured) == before
    assert db.one('SELECT COUNT(*) FROM acceptance_jobs')[0] == 0


def test_unknown_stays_unknown_while_sdk_receives_declared_conservative_signal(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)

    class Unknown(MockProvider):
        def complete(self, role, *args, **kwargs):
            if role == 'evaluation':
                return CallResult('broken JSON', 'stop', {'in': 5, 'out': 5})
            return super().complete(role, *args, **kwargs)

    monkeypatch.setattr(engine, '_get_provider', Unknown)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:1], max_candidates=0)
    assert run['state'] == 'completed'
    detail = client.get(f"/workflow-api/v1/runs/{run['id']}?detail=true").json()['baseline_detail']
    assert detail['evaluation_coverage'] == 0
    assert detail['items'][0]['usable'] is None and detail['items'][0]['score'] is None
    assert detail['items'][0]['diagnosis']['status'] == 'unknown'
    snapshot = run['snapshot']
    snapshot['data']['select_item_ids'] = data['item_ids'][8:10]
    db = get_db()
    search = ApplicationSearch(db, ProjectsService().get(data['pid']), snapshot, run['id'],
                               BudgetState(run['budget']), Ledger(db), lambda: False)
    result = search.evaluate('HIGH_MEAN_BAD', next(iter(search.adapter.train.values())))
    assert result['score'] == 0 and result['usable'] is None
    assert result['status'] == 'evaluation_unknown'
    assert result['feedback']['diagnosis']['unknown_reason'] == 'bad_json'


def test_empty_text_is_programmatically_rejected_without_a_judge_call(client, monkeypatch):
    data, captured = prepare(client, monkeypatch)
    before = len(captured)
    result = engine.evaluate_once('', data['rubric_id'], {'connection_id': 'conn_mock'})
    from prompt_lib.providers import is_usable
    assert is_usable(result) is False and result['severe'] is None
    assert result['diagnosis']['unknown_reason'] == 'empty_text'
    assert len(captured) == before


def test_protocol_proposal_restores_hypothesis_without_replaying_model_call(client, monkeypatch):
    pytest.importorskip('gepa')
    data, captured = prepare(client, monkeypatch)
    from prompt_lib.domain import FeedbackService
    feedback=FeedbackService().add(data['pid'],data['item_ids'][0],'FROZEN_EXPERT_ORIGINAL',expected='冻结时的期望')
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:1], max_candidates=0)
    FeedbackService().update(feedback['id'],{'problem':'CHANGED_AFTER_RUN_START'})
    snapshot = run['snapshot']
    snapshot['data']['select_item_ids'] = data['item_ids'][8:10]
    db = get_db()
    def rebuild():
        return ApplicationSearch(db, ProjectsService().get(data['pid']), snapshot, run['id'],
                                 BudgetState(run['budget']), Ledger(db), lambda: False)
    first = rebuild()
    candidate = {'body': 'HIGH_MEAN_BAD'}
    batch = first.adapter.evaluate([next(iter(first.adapter.train.values()))], candidate, capture_traces=True)
    records = first.adapter.make_reflective_dataset(candidate, batch, ['body'])
    proposal = first.propose_protocol_revision(candidate, records, ['body'])
    request='\n'.join(message['content'] for role,messages in captured if role=='optimizer' for message in messages)
    assert 'FROZEN_EXPERT_ORIGINAL' in request and 'CHANGED_AFTER_RUN_START' not in request
    before = len(captured)
    restored = rebuild()
    assert restored.propose_protocol_revision(candidate, records, ['body']) == proposal
    assert restored.proposals == first.proposals and len(restored.proposals) == 1
    assert len(captured) == before
    assert db.one("SELECT COUNT(*) FROM run_events WHERE run_id=? AND type='gepa_proposal'", (run['id'],))[0] == 1


def test_conflicting_final_policy_is_not_silently_ignored(client, monkeypatch):
    data, _ = prepare(client, monkeypatch)
    run = start_run(client, data['pid'], data['prompt_id'], data['rubric_id'],
                    dev_ids=data['item_ids'][:1], max_candidates=0)
    draft = run['snapshot']
    draft['acceptance']['policy'] = {'min_observed_improvement': .01}
    response = client.post(f"/workflow-api/v1/projects/{data['pid']}/runs", json=draft)
    assert response.status_code == 422, response.text
    assert 'acceptance.policy' in response.json()['field_errors']


@pytest.mark.parametrize('patch', [{'thresholds': {}}, {'primary_metric': 'f1'}, {'min_gain': float('nan')},
                                 {'max_unknown_ratio': .9}, {'min_test_groups': True}, {'invented_option': True}])
def test_unsupported_or_incomplete_protocol_cannot_publish(client, patch):
    data = setup_project_with_data(client)
    service = RubricService()
    draft = service.create_draft(data['pid'])
    schema = draft['schema']
    schema['task_protocol'] = {'goal': '目标', 'scope': '范围', 'usable_criterion': '要求',
                              'thresholds': {d['name']: 2 for d in schema['dimensions']}, **patch}
    service.update_draft(draft['id'], schema)
    response = client.post(f"/workflow-api/v1/rubrics/{draft['id']}/publish")
    assert response.status_code == 422, response.text
    assert response.json()['code'] == 'TASK_PROTOCOL_INVALID'
