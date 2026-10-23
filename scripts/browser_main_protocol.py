"""Own an isolated main service for browser protocol/workflow regressions."""
import argparse
import gc
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node', required=True)
    parser.add_argument('--browser', required=True)
    parser.add_argument('--node-path')
    args = parser.parse_args()
    from fastapi.testclient import TestClient
    from prompt_lib.api import create_app
    from prompt_lib.db import DB, set_db
    from tests.conftest import setup_project_with_data, start_run, wait_run
    from prompt_lib.domain import RubricService
    directory = tempfile.TemporaryDirectory(prefix='main-protocol-browser-')
    with directory as temp:
        path = str(Path(temp) / 'main.db')
        db = DB(path)
        set_db(db)
        try:
            with TestClient(create_app(str(ROOT / 'web'))) as client:
                data = setup_project_with_data(client)
                adoption = setup_project_with_data(client,n=20)
                service=RubricService(db)
                rubric=service.create_draft(adoption['pid'])
                schema=rubric['schema']
                schema['task_protocol']={'goal':'减少不可用输出','scope':'隔离软件测试材料',
                    'usable_criterion':'满足全部逐项门槛','thresholds':{d['name']:2 for d in schema['dimensions']}}
                service.update_draft(rubric['id'],schema)
                service.publish(rubric['id'])
                seed=start_run(client,adoption['pid'],adoption['prompt_id'],rubric['id'],max_candidates=0,dev_ids=adoption['item_ids'][:4])
                draft=seed['snapshot']
                draft['acceptance']={'evaluation_source':'human'}
                draft['optimization']['max_candidates']=1
                response=client.post(f"/workflow-api/v1/projects/{adoption['pid']}/runs",json=draft)
                exam=wait_run(client,response.json()['id'])
                target=next(c for c in exam['candidates'] if c['decision']=='kept')
                client.post(f"/workflow-api/v1/runs/{exam['id']}/lock",json={'candidate_id':target['candidate_id']})
                materials=client.get(f"/workflow-api/v1/projects/{adoption['pid']}/exam-materials").json()['items']
                response=client.post(f"/workflow-api/v1/runs/{exam['id']}/accept",json={'batch_item_ids':[item['id'] for item in materials]})
                assert response.json()['state']=='waiting_human',response.text
        finally:
            db._conn.close()
            gc.collect()
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        server = subprocess.Popen([sys.executable, str(ROOT / 'run_server.py'), '--db', path, '--port', str(port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        try:
            base = f'http://127.0.0.1:{port}'
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError('Owned main service exited before readiness')
                try:
                    with urllib.request.urlopen(base + '/workflow-api/v1/projects', timeout=1):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Owned main service readiness timeout')
            env = dict(os.environ)
            if args.node_path:
                env['NODE_PATH'] = args.node_path
            results = ROOT / '.verification-results'
            results.mkdir(exist_ok=True)
            result = subprocess.run([args.node, str(ROOT / 'scripts/browser_main_protocol.js'), base, args.browser,
                data['pid'], data['rubric_id'], str(results / 'main-protocol.png'),adoption['pid'],exam['id']],
                env=env, capture_output=True, text=True, encoding='utf-8', timeout=150)
            output = result.stdout + result.stderr
            (results / 'browser-main-protocol.log').write_text(output, encoding='utf-8')
            print(output, end='')
            return result.returncode
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
            # Windows can briefly retain SQLite handles after the owned process exits.
            for attempt in range(20):
                gc.collect()
                try:
                    directory.cleanup()
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(.1)


if __name__ == '__main__':
    raise SystemExit(main())
