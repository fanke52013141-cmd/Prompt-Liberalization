"""Pure policy checks: no DB, judge, provider, selection or held-out data."""
from collections import Counter
from copy import deepcopy
from itertools import product
import json

import pytest

from prompt_core.inspector_rules import assess


def answer(q, f, u, severe, decision):
    return {'qualified': q, 'failed': f, 'unknown': u,
            'severe': severe, 'decision': decision}


def rate(*answers, **bounds):
    return {'family': 'rate_gate', 'answers': list(answers), **bounds}


def label(case, minimum, percent):
    """Independent integer oracle using the required number of good items."""
    total = case['qualified'] + case['failed'] + case['unknown']
    if case['severe']:
        return '退回'
    if total < minimum:
        return '补测'
    required = (percent * total + 99) // 100
    if case['qualified'] >= required:
        return '通过'
    if case['qualified'] + case['unknown'] >= required:
        return '补测'
    return '退回'


def test_development_only_fixture_and_three_fresh_policy_questions():
    # Based only on the previously published synthetic development examples.
    # Deliberately do not include any labels or values from selection or exam.
    dev = [answer(17, 3, 0, 0, '退回'), answer(13, 1, 2, 0, '补测'),
           answer(18, 0, 0, 1, '退回'), answer(10, 0, 0, 0, '补测')]
    draws = assess(rate(*dev[:3]))
    full = assess(rate(*dev))
    assert draws['candidate_count'] == full['candidate_count'] == 620
    assert draws['remaining_count'] == 188
    assert full['remaining_count'] == 108
    assert not draws['rule_text'] and not full['rule_text']
    fresh = [answer(10, 1, 0, 0, '补测'), answer(12, 0, 0, 0, '通过'),
             answer(89, 10, 1, 0, '补测')]
    result = assess(rate(*fresh))
    assert result['status'] == 'resolved'
    assert result['parameters'] == {'min_samples': 12, 'percent': 90}
    assert '90%' in result['rule_text'] and '12' in result['rule_text']
    assert '89' not in result['rule_text']  # Answer rows themselves never become policy.
    assert result['questions'] == [] and result['remaining_count'] == 1
    assert result == assess(rate(*reversed(fresh), *dev))


def test_active_questions_separate_every_default_rule_pair():
    # Exercise the complete adaptive decision tree, not 620 copies of one path.
    stack = [(rate(), list(product(range(1, 21), range(70, 101))))]
    leaves = set()
    while stack:
        spec, members = stack.pop()
        result = assess(spec)
        assert result['remaining_count'] == len(members)
        if len(members) == 1:
            assert result['status'] == 'resolved'
            m, t = members[0]
            assert result['parameters'] == {'min_samples': m, 'percent': t}
            leaves.add((m, t))
            continue
        assert result['status'] == 'ambiguous' and not result['rule_text']
        question, = result['questions']
        assert question['required'] and question['why'] and len(question['options']) > 1
        case = question['case']
        assert 1 <= sum(case.values()) <= 100 and case['severe'] == 0
        splits = Counter(label(case, m, t) for m, t in members)
        assert question['counts'] == dict(splits)
        assert sum(splits.values()) == len(members) and max(splits.values()) < len(members)
        assert len(spec['answers']) < 16
        for option in question['options']:
            remaining = [pair for pair in members if label(case, *pair) == option]
            stack.append((rate(*spec['answers'], {**case, 'decision': option}), remaining))
    assert leaves == set(product(range(1, 21), range(70, 101)))


def test_minimax_and_integer_edges():
    question, = assess(rate())['questions']
    assert question['counts'] == {'通过': 195, '补测': 217, '退回': 208}
    assert question['case'] == {'qualified': 11, 'failed': 2, 'unknown': 0, 'severe': 0}
    assert assess(rate(min_samples=[1, 100], percent=[0, 100]))['candidate_count'] == 10100
    policy = dict(min_samples=[12, 12], percent=[90, 90])
    assert assess(rate(**policy))['status'] == 'resolved'
    for row in [answer(1, 0, 0, 1, '退回'), answer(0, 1, 0, 0, '补测'),
                answer(18, 2, 0, 0, '通过'), answer(17, 2, 1, 0, '补测'),
                answer(16, 3, 1, 0, '退回'), answer(0, 0, 12, 0, '补测')]:
        assert assess(rate(row, **policy))['status'] == 'resolved'
        opposite = '补测' if row['decision'] != '补测' else '退回'
        result = assess(rate({**row, 'decision': opposite}, **policy))
        assert result['status'] == 'conflict' and not result['rule_text']
    assert assess(rate(min_samples=[100, 100], percent=[0, 0]))['parameters']['percent'] == 0


def test_duplicates_and_conflicts_are_not_votes():
    row = answer(13, 1, 2, 0, '补测')
    assert assess(rate(row)) == assess(rate(row, row, row))
    result = assess(rate(row, {**row, 'decision': '通过'}))
    assert result['status'] == 'conflict' and result['conflict_at'] == 2
    assert result['remaining_count'] == 0 and not result['questions']


@pytest.mark.parametrize('task,keys', [
    ('classification', ('priority', 'unknown')),
    ('structured', ('missing', 'conflict')),
    ('content_quality', ('usable', 'veto')),
])
def test_manual_requires_both_meaningful_answers(task, keys):
    spec = {'family': 'manual', 'task_type': task}
    result = assess(spec)
    assert result['status'] == 'ambiguous'
    assert [question['id'] for question in result['questions']] == list(keys)
    spec['answers'] = {keys[0]: '规则一'}
    for placeholder in ('', '　', '待定', 'ＴＯＤＯ', '不确定', ' ？ '):
        spec['answers'][keys[1]] = placeholder
        result = assess(spec)
        assert result['status'] == 'ambiguous' and not result['rule_text']
    spec['answers'][keys[1]] = '规则二'
    result = assess(spec)
    assert result['status'] == 'resolved'
    assert result['remaining_count'] is None
    assert all(q['answered'] for q in result['questions'])
    assert all(s in result['rule_text'] for s in ['规则一', '规则二'])


def alternatives():
    # Different rule family from batch acceptance: time vs membership policy.
    return {
        'family': 'alternatives',
        'cases': [{'id': 'member', 'prompt': '会员在配送区域外是否包邮？'},
                  {'id': 'holiday', 'prompt': '节假日下单能否当日发货？'}],
        'hypotheses': [
            {'id': 'A', 'rule_text': '会员跨区免运费，节假日不发货。',
             'decisions': {'member': '包邮', 'holiday': '不发货'}},
            {'id': 'B', 'rule_text': '跨区都收运费，节假日不发货。',
             'decisions': {'member': '收运费', 'holiday': '不发货'}},
            {'id': 'C', 'rule_text': '跨区由客服核价，节假日发货。',
             'decisions': {'member': '人工确认', 'holiday': '发货'}},
        ],
    }


def test_finite_alternatives_ask_most_informative_case_and_freeze_only_policy():
    spec = alternatives()
    before = deepcopy(spec)
    result = assess(spec)
    assert spec == before and result['status'] == 'ambiguous'
    question, = result['questions']
    assert question['id'] == 'member' and max(question['counts'].values()) == 1
    spec['answers'] = {'member': '包邮'}
    result = assess(spec)
    assert result['selected_id'] == 'A'
    assert result['rule_text'] == spec['hypotheses'][0]['rule_text']
    assert '节假日下单能否' not in json.dumps(result, ensure_ascii=False)
    spec['answers']['holiday'] = '发货'
    assert assess(spec)['status'] == 'conflict'


def test_indistinguishable_alternatives_do_not_force_a_winner():
    spec = alternatives()
    spec['hypotheses'][1]['decisions'] = dict(spec['hypotheses'][0]['decisions'])
    spec['answers'] = {'member': '包邮'}
    result = assess(spec)
    assert result['status'] == 'ambiguous' and result['needs_more_cases']
    assert not result['questions'] and not result['rule_text']
    assert result['remaining_count'] == 2


def test_invalid_shapes_and_protected_fields_rejected_without_echoing_values():
    assert assess({})['status'] == 'not_applicable'
    good = answer(1, 0, 1, 0, '补测')
    bad = [None, [], {'family': 'new'}, {'family': 'manual'}, {'status': 'resolved'},
           {'family': 'manual', 'task_type': 'classification', 'answers': {'priority': '\u200b'}},
           rate(percent=[70.0, 100]), rate(percent=[0, 101]), rate(min_samples=[0, 100]),
           rate(min_samples=[5, 3]), rate(min_samples=[True, 10]), rate(answers_file='x'),
           rate(*([good] * 65)), rate(answer(0, 0, 0, 0, '补测')),
           rate({**good, 'failed': False}), rate({**good, 'qualified': -1}),
           rate({**good, 'unknown': '1'}), rate({**good, 'severe': 2}),
           rate({**good, 'decision': '未定义'}), rate({**good, 'split': 'sealed_test'}),
           rate({**good, 'evaluation_only': {'gold': 'CANARY'}}),
           rate(status='resolved'), rate(runtime_input={'CANARY': 3}), rate(select=['CANARY'])]
    spec = alternatives()
    spec['hypotheses'][1]['decisions'].pop('member')
    bad.append(spec)
    spec = alternatives()
    spec['cases'][1]['id'] = 'member'
    bad.append(spec)
    spec = alternatives()
    spec['cases'][0]['evaluation_only'] = {'gold': 'CANARY'}
    bad.append(spec)
    for value in bad:
        with pytest.raises(ValueError) as error:
            assess(value)
        assert 'CANARY' not in str(error.value)
