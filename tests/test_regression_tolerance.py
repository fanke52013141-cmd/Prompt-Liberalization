"""A predeclared tradeoff may allow ordinary regressions, never severe errors."""
from .conftest import accept_fixture_batch
import json
import re
import pytest

from .test_content_protocol import prepare
from .test_exam_batches import add_batch
from .test_human_acceptance import submit
from .conftest import start_run, wait_run
from prompt_lib.domain import RubricService, PromptService
from prompt_lib.db import get_db
from prompt_lib.engine import decide_keep
from prompt_core.content_protocol import content_protocol
from prompt_lib import engine
from prompt_lib.providers import CallResult
from prompt_lib.core import BizError


def with_tolerance(data, limit):
    service=RubricService()
    draft=service.create_draft(data['pid'])
    schema=service.get(data['rubric_id'])['schema']
    schema['task_protocol']['max_regression_fraction']=limit
    service.update_draft(draft['id'],schema)
    service.publish(draft['id'])
    data['rubric_id']=draft['id']
    return content_protocol(schema)


@pytest.mark.parametrize('limit,expected', [(0,'regression'),(.1,'trial_improvement')])
def test_actual_exam_uses_declared_tradeoff_before_adoption(client,monkeypatch,limit,expected):
    data,_=prepare(client,monkeypatch)
    with_tolerance(data,limit)
    add_batch(client,data,count=10)
    template=start_run(client,data['pid'],data['prompt_id'],data['rubric_id'],
                       max_candidates=0,dev_ids=data['item_ids'][:2])
    draft=template['snapshot']
    draft['acceptance']={'evaluation_source':'human'}
    draft['optimization']['max_candidates']=1
    response=client.post(f"/workflow-api/v1/projects/{data['pid']}/runs",json=draft)
    run=wait_run(client,response.json()['id'])
    assert run['state']=='completed',run
    candidate=next(c for c in run['candidates'] if c['decision']=='kept')
    client.post(f"/workflow-api/v1/runs/{run['id']}/lock",json={'candidate_id':candidate['candidate_id']})
    assert accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept").json()['state']=='waiting_human'
    view=client.get(f"/workflow-api/v1/runs/{run['id']}/acceptance-review").json()
    private=json.loads(get_db().one('SELECT review_json FROM acceptance_jobs WHERE run_id=?',(run['id'],))[0])
    mapping={entry['public_id']:entry for entry in private.values()}
    assert len(view['pairs'])==12
    for index,pair in enumerate(view['pairs']):
        for side_index,side in enumerate(('A','B')):
            is_candidate=mapping[pair['public_id']]['outputs'][side_index]['side']=='candidate'
            usable=is_candidate if index else not is_candidate
            response=submit(client,run,view,pair,side,usable=usable)
            assert response.status_code==200,response.text
    report=accept_fixture_batch(client, f"/workflow-api/v1/runs/{run['id']}/accept").json()
    assert report['stats']['measurement']['worst_case']['gain']>0
    assert report['decision']==expected,report
    assert report['gates']['普通质量回退门槛']['result']==('通过' if limit else '未通过')
    response=client.post(f"/workflow-api/v1/projects/{data['pid']}/releases",json={
        'prompt_version_id':candidate['prompt_version_id'],'report_ref':report['id'],'mode':'active'})
    # Passing an ordinary risk tolerance never upgrades mock evidence.
    assert report['formal_eligible'] is False
    assert response.status_code==422,response.text
    assert response.json()['code']=='REPORT_NOT_VERIFIED'


def test_search_retention_uses_fixed_denominator_and_never_tolerates_severe_error():
    previous={'score':.25,'severe':0,'length':100,'evaluation_coverage':1}
    candidate={'score':.75,'severe':0,'length':110,'evaluation_coverage':1,'n':4,
               'regressions':1,'task_protocol':{'max_regression_fraction':.25}}
    assert decide_keep(previous,candidate,.05)['decision']=='kept'
    candidate['task_protocol']['max_regression_fraction']=.24
    assert decide_keep(previous,candidate,.05)['decision']=='discarded'
    candidate['task_protocol']['max_regression_fraction']=1
    candidate['severe']=1
    assert decide_keep(previous,candidate,.05)['decision']=='discarded'


@pytest.mark.parametrize('strategy',['reflection','gepa'])
def test_application_search_paths_retain_allowed_tradeoff_on_actual_outputs(client,monkeypatch,strategy):
    if strategy=='gepa':
        pytest.importorskip('gepa')
    data,_=prepare(client,monkeypatch)
    with_tolerance(data,.25)
    data['prompt_id']=PromptService().create_version(data['pid'],'with input','HIGH_MEAN_BAD',[],['question'],{})['id']
    original=engine._get_provider
    class Tradeoff(original):
        def complete(self,role,model,messages,params,request_key):
            if role=='generation':
                text='\n'.join(message['content'] for message in messages)
                candidate='LOW_MEAN_GOOD' in text
                first=bool(re.search(r'题目1(?!\d)',text))
                usable=not first if candidate else first
                return CallResult('LOW_MEAN_GOOD' if usable else 'HIGH_MEAN_BAD','stop',{'in':5,'out':5})
            return super().complete(role,model,messages,params,request_key)
    monkeypatch.setattr(engine,'_get_provider',Tradeoff)
    seed=start_run(client,data['pid'],data['prompt_id'],data['rubric_id'],max_candidates=0,dev_ids=data['item_ids'][:4])
    draft=seed['snapshot']
    draft['data']['select_item_ids']=data['item_ids'][8:10]
    draft['optimization'].update(strategy=strategy,max_candidates=1,gepa_max_metric_calls=20)
    response=client.post(f"/workflow-api/v1/projects/{data['pid']}/runs",json=draft)
    assert response.status_code==202,response.text
    run=wait_run(client,response.json()['id'])
    assert run['state']=='completed',run
    kept=[c for c in run['candidates'] if c['decision']=='kept']
    assert kept and kept[0]['regressions']==1,run
    assert kept[0]['selection']['passed']
    assert '25.0%' in kept[0]['rationale']


@pytest.mark.parametrize('limit',[-.01,1.01,float('nan'),True])
def test_invalid_tolerance_cannot_publish(client,monkeypatch,limit):
    data,_=prepare(client,monkeypatch)
    with pytest.raises(BizError) as error:
        with_tolerance(data,limit)
    assert getattr(error.value,'code',None)=='TASK_PROTOCOL_INVALID'
