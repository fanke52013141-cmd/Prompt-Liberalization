"""Reusable launch choices must match physical provider requests, without secrets."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from .conftest import setup_project_with_data, start_run, wait_run
from prompt_lib.db import DB, get_db


def endpoint(data):
    return f"/workflow-api/v1/projects/{data['pid']}/execution-settings"


def test_settings_save_reopen_conflict_and_no_model_calls(client):
    data=setup_project_with_data(client)
    url=endpoint(data)
    first=client.get(url).json()
    assert not first['saved'] and first['config']['models']['generation']['connection_id']=='conn_mock'
    config=first['config']
    config['models']['optimizer']['params']={'temperature':.3,'max_tokens':1000}
    response=client.put(url,json={'config':config,'context_hash':first['context_hash']})
    assert response.status_code==200,response.text
    assert response.json()['saved']
    assert client.put(url,json={'config':config,'context_hash':first['context_hash']}).status_code==409
    db=get_db()
    assert db.one('SELECT COUNT(*) FROM ledger')[0]==0
    reopened=DB(db.path)
    try:
        from prompt_lib.execution_settings import ExecutionSettings
        assert ExecutionSettings(reopened).view(data['pid'])==response.json()
    finally:
        reopened._conn.close()


@pytest.mark.parametrize('patch',[
    {'api_key':'do-not-store'}, {'params':{'invented':1}}, {'params':{'max_tokens':1.5}},
    {'params':{'temperature':4}}, {'connection_id':'missing'}, {'params':{'seed':True}}])
def test_bad_settings_do_not_replace_saved_configuration(client,patch):
    data=setup_project_with_data(client)
    url=endpoint(data)
    before=client.get(url).json()
    config=json.loads(json.dumps(before['config']))
    config['models']['generation'].update(patch)
    response=client.put(url,json={'config':config,'context_hash':before['context_hash']})
    assert response.status_code==422,response.text
    assert client.get(url).json()==before


def test_three_roles_reach_http_with_frozen_models_and_params(client):
    data=setup_project_with_data(client)
    received=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append(body)
            role=body['model']
            if role=='eval-selected':
                dims=[d['name'] for d in json.loads(get_db().one('SELECT schema_json FROM rubrics WHERE id=?',(data['rubric_id'],))[0])['dimensions']]
                text=json.dumps({'scores':{d:1 for d in dims},'abstain':False,'severe':False,'violations':[]})
            elif role=='opt-selected':
                text=json.dumps({'new_body':'提出有依据、可以核对的建议。','hypothesis':'预期减少空泛建议，须复测','change_summary':'明确依据'})
            else:
                text='这是一份用于隔离软件验证的输出。'
            payload=json.dumps({'choices':[{'message':{'content':text},'finish_reason':'stop'}],
                                'usage':{'prompt_tokens':10,'completion_tokens':10}}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(payload)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        for role,model in [('generation','gen-selected'),('evaluation','eval-selected'),('optimizer','opt-selected')]:
            response=client.put('/workflow-api/v1/settings/connections',json={
                'id':'local-'+role,'name':role,'provider':'openai_compat','model':model,
                'base_url':f'http://127.0.0.1:{server.server_port}/v1','api_key':'fixture-secret'})
            assert response.status_code==200
        url=endpoint(data); saved=client.get(url).json();config=saved['config']
        for index,(role,model) in enumerate([('generation','gen-selected'),('evaluation','eval-selected'),('optimizer','opt-selected')]):
            config['models'][role]={'connection_id':'local-'+role,'model':model,'params':{'temperature':.1*(index+1),'max_tokens':512+index}}
        result=client.put(url,json={'config':config,'context_hash':saved['context_hash']})
        assert result.status_code==200,result.text
        assert 'fixture-secret' not in result.text and not received
        seed=start_run(client,data['pid'],data['prompt_id'],data['rubric_id'],dev_ids=data['item_ids'][:1],max_candidates=0)
        draft=seed['snapshot'];draft['models']=result.json()['config']['models'];draft['budget']=result.json()['config']['budget']
        draft['optimization']['max_candidates']=1
        response=client.post(f"/workflow-api/v1/projects/{data['pid']}/runs",json=draft)
        assert response.status_code==202,response.text
        run=wait_run(client,response.json()['id'])
        assert run['state']=='completed',run
        assert {request['model'] for request in received}=={'gen-selected','eval-selected','opt-selected'}
        for request in received:
            role=next(role for role,value in config['models'].items() if value['model']==request['model'])
            assert request['temperature']==config['models'][role]['params']['temperature']
            assert request['max_tokens']==config['models'][role]['params']['max_tokens']
            assert run['snapshot']['models'][role]['model']==request['model']
        assert 'fixture-secret' not in json.dumps(run)
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)


def test_invalid_budget_and_deleted_connection_never_fall_back(client):
    data=setup_project_with_data(client);url=endpoint(data)
    before=client.get(url).json();config=json.loads(json.dumps(before['config']))
    config['budget']['total_limit']=1
    assert client.put(url,json={'config':config,'context_hash':before['context_hash']}).status_code in (400,422)
    assert client.get(url).json()==before
    saved=client.put(url,json={'config':before['config'],'context_hash':before['context_hash']})
    assert saved.status_code==200
    before=saved.json()
    get_db().execute("UPDATE settings SET value_json='[]' WHERE key='connections'")
    response=client.put(url,json={'config':before['config'],'context_hash':before['context_hash']})
    assert response.status_code==422 and response.json()['code']=='CONNECTION_NOT_FOUND'
    assert get_db().one('SELECT COUNT(*) FROM ledger')[0]==0
