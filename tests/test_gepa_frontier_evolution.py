"""The official engine must actually mutate a complementary, lower-mean parent."""
import pytest

from prompt_gepa.adapter import PromptAdapter
from prompt_gepa.search import optimize


def test_real_sdk_mutates_complementary_parent_instead_of_only_mean_winner():
    pytest.importorskip('gepa')
    def view(purpose):
        return [{'id': f'{purpose}{i}', 'purpose': purpose, 'source_group': f'{purpose}_source{i}',
                 'input': {'index': i}, 'reference': {}} for i in range(3)]
    train, selection = view('dev'), view('select')
    outcomes = {'seed': {'dev': [0,0,0], 'select': [0,0,0]},
                'A': {'dev': [1,0,0], 'select': [1,1,0]},
                'B': {'dev': [0,1,1], 'select': [0,0,1]},
                'C': {'dev': [1,1,1], 'select': [1,0,1]}}
    def evaluate(body, item):
        score = outcomes[body][item['purpose']][item['input']['index']]
        return {'score': score, 'usable': bool(score), 'status': 'ok', 'output': body}
    adapter = PromptAdapter(train, selection, evaluate, lambda: False)
    parent_calls = []
    def propose(candidate, records, components):
        parent_calls.append(candidate['body'])
        assert components == ['body']
        assert all(record['Case ID'].startswith('dev') for record in records['body'])
        return {'body': {'seed':'A', 'A':'B', 'B':'C', 'C':'C'}[candidate['body']]}
    adapter.propose_new_texts = propose
    result = optimize('seed', adapter, lambda _: pytest.fail('Custom proposal should be owned by adapter'),
                      max_metric_calls=100, seed=1)
    indices = {candidate['body']: index for index,candidate in enumerate(result['candidates'])}
    assert {'A','B','C'} <= set(indices), result
    a, b, c = (indices[key] for key in ('A','B','C'))
    assert sum(result['selection_scores'][b].values()) < sum(result['selection_scores'][a].values())
    assert any(result['candidates'][parent]['body'] == 'B' for parent in result['parents'][c])
    assert 'B' in parent_calls
    assert b in result['frontier']['select2'] or c in result['frontier']['select2']
