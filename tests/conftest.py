"""测试夹具：每个用例使用独立临时数据库与应用实例。"""
import json
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def accept_fixture_batch(client, url):
    """Explicitly select all fixture sources for a new exam; resume bound jobs."""
    rid=url.rstrip('/').split('/')[-2]
    run=client.get(f'/workflow-api/v1/runs/{rid}').json()
    if run.get('acceptance_job'):
        return client.post(url)
    materials=client.get(f"/workflow-api/v1/projects/{run['project_id']}/exam-materials").json()['items']
    return client.post(url,json={'batch_item_ids':[item['id'] for item in materials]})


def fixture_batch_ids(db, pid):
    return [row[0] for row in db.query("SELECT item_id FROM sealed_artifacts WHERE project_id=? AND access_state='sealed' ORDER BY item_id",(pid,))]


def accept_service_fixture(service, rid):
    if service.job(rid):
        return service.accept(rid)
    run=service.db.one('SELECT project_id FROM runs WHERE id=?',(rid,))
    return service.accept(rid,fixture_batch_ids(service.db,run[0]))


@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient

    from prompt_lib.db import DB, set_db
    db = DB(str(tmp_path / "test.db"))
    set_db(db)
    from prompt_lib.api import create_app
    app = create_app(str(REPO / "web"))
    with TestClient(app) as c:
        yield c


def make_project(client, name="测试项目", task="student_feedback"):
    r = client.post("/workflow-api/v1/projects",
                    json={"name": name, "description": "测试", "task_type": task})
    assert r.status_code == 201, r.text
    return r.json()


def make_items(n=12, sentinel=None, prefix="c", group_prefix="g"):
    items = []
    for i in range(1, n + 1):
        it = {"case_id": f"{prefix}{i:03d}", "source_group_id": f"{group_prefix}{i:03d}",
              "origin": "real",
              "runtime_input": {"question": f"题目{i}", "student_answer": f"学员答案{i}",
                                "grade_level": "初中"},
              "evaluation_only": {"expert_answer": sentinel or f"参考{i}"}}
        items.append(it)
    return items


def import_items(client, pid, items):
    content = "\n".join(json.dumps(it, ensure_ascii=False) for it in items)
    r = client.post("/workflow-api/v1/projects/" + pid + "/imports/preview",
                    json={"fmt": "jsonl", "content": content})
    assert r.status_code == 200, r.text
    batch = r.json()
    r = client.post(f"/workflow-api/v1/projects/{pid}/imports/{batch['id']}/commit",
                    json={"exclude_case_ids": []})
    assert r.status_code == 200, r.text
    return batch


def setup_project_with_data(client, n=12, *, demo=False, declare_origin=True):
    """项目 + 导入 + 分配 dev(8)/select(2)/sealed_test(2) + 冻结 + 已发布标准 + 基线提示词。"""
    pid = make_project(client)["id"]
    items = make_items(n)
    if demo:
        for item in items:
            item["origin"] = "synthetic"
    if not declare_origin:
        for item in items:
            item.pop("origin")
    import_items(client, pid, items)
    listing = client.get(f"/workflow-api/v1/projects/{pid}/items?size=100").json()
    ids = [it["id"] for it in listing["items"]]
    client.post(f"/workflow-api/v1/projects/{pid}/split",
                json={"case_ids": ids[:8], "split": "dev"})
    client.post(f"/workflow-api/v1/projects/{pid}/split",
                json={"case_ids": ids[8:10], "split": "select"})
    client.post(f"/workflow-api/v1/projects/{pid}/split",
                json={"case_ids": ids[10:], "split": "sealed_test"})
    fr = client.post(f"/workflow-api/v1/projects/{pid}/manifests/freeze", json={"seed": 42})
    assert fr.status_code == 200, fr.text
    rub = client.post(f"/workflow-api/v1/projects/{pid}/rubrics").json()
    pub = client.post(f"/workflow-api/v1/rubrics/{rub['id']}/publish")
    assert pub.status_code == 200, pub.text
    pv = client.post(f"/workflow-api/v1/projects/{pid}/prompts", json={
        "name": "基线", "body": "你是一名教研老师。请点评学员答案。",
        "variables": ["question", "student_answer", "grade_level"],
        "frozen_segments": [{"name": "安全声明", "text": "不得虚构学员错误。"}], "params": {}})
    assert pv.status_code == 201, pv.text
    return {"pid": pid, "item_ids": ids, "rubric_id": rub["id"], "prompt_id": pv.json()["id"]}


def start_run(client, pid, prompt_id, rubric_id, max_candidates=2, budget=None, mode="explore",
              dev_ids=None, wait=True, idem_key=None, final_source=None):
    mans = client.get(f"/workflow-api/v1/projects/{pid}/manifests").json()["manifests"]
    draft = {
        "mode": mode,
        "prompt": {"baseline_id": prompt_id},
        "rubric_id": rubric_id,
        "judge_id": None,
        "manifest_id": mans[0]["id"] if mans else "",
        "data": {"dev_item_ids": dev_ids or [], "select_item_ids": []},
        "models": {"generation": {"connection_id": "conn_mock"},
                   "evaluation": {"connection_id": "conn_mock"},
                   "optimizer": {"connection_id": "conn_mock"}},
        "optimization": {"max_candidates": max_candidates, "dev_sample_size": 6,
                         "min_delta": 0.02},
        "budget": budget or {"mode": "token", "total_limit": 10_000_000,
                             "search_limit": 8_000_000, "acceptance_limit": 1_000_000},
    }
    if final_source:
        draft["acceptance"] = {"evaluation_source": final_source}
    headers = {"Idempotency-Key": idem_key} if idem_key else {}
    r = client.post(f"/workflow-api/v1/projects/{pid}/runs", json=draft, headers=headers)
    if r.status_code != 202:
        return r
    run = r.json()
    if wait:
        run = wait_run(client, run["id"])
    return run


def wait_run(client, rid, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        run = client.get(f"/workflow-api/v1/runs/{rid}").json()
        if run["state"] in ("completed", "failed", "cancelled", "paused_budget", "paused_interrupted"):
            return run
        time.sleep(0.2)
    raise TimeoutError(f"run {rid} not settled: {run['state']}")


@pytest.fixture
def loopback_models(client):
    """API-compatible local fixture for policy checks; no external model or business claim."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from prompt_lib.providers import MockProvider

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            role = payload["model"].removeprefix("fixture-")
            response = MockProvider({}).complete(role, payload["model"], payload["messages"], payload, "fixture")
            content = json.dumps({"choices": [{"message": {"content": response.text},
                                                "finish_reason": response.finish}],
                                  "usage": {"prompt_tokens": response.usage["in"],
                                            "completion_tokens": response.usage["out"]}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}/v1"
            response = client.put("/workflow-api/v1/settings/connections", json={
                "id": "local_fixture", "name": "Loopback only", "provider": "openai_compat",
                "base_url": endpoint, "model": "fixture-generation", "api_key": "PRIVATE_FIXTURE_ONLY"})
            assert response.is_success, response.text
            yield {role: {"connection_id": "local_fixture", "model": f"fixture-{role}"}
                   for role in ("generation", "evaluation", "optimizer")}
        finally:
            server.shutdown()
            worker.join(5)
