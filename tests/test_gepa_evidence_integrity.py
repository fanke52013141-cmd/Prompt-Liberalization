"""Regression checks at the actual optimization request boundary."""
import json

import pytest

from .conftest import setup_project_with_data, start_run
from prompt_lib.db import get_db
from prompt_lib.domain import DataService
from prompt_lib import engine


def test_default_reflection_receives_real_input_output_and_full_frozen_rules(client, monkeypatch):
    data = setup_project_with_data(client)
    db = get_db()
    case_id = data["item_ids"][0]
    case = DataService(db).get_item_full(case_id)
    case["runtime_input"]["question"] = "开发输入必须到达优化器_独特哨兵"
    db.execute("UPDATE dataset_items SET runtime_input_json=? WHERE id=?",
               (json.dumps(case["runtime_input"]), case_id))
    captured = []
    original = engine._get_provider

    class Recorder:
        def __init__(self, connection):
            self.provider = original(connection)

        def complete(self, role, model, messages, params, fingerprint):
            if role == "optimizer":
                captured.append(messages)
            return self.provider.complete(role, model, messages, params, fingerprint)

    monkeypatch.setattr(engine, "_get_provider", Recorder)
    run = start_run(client, data["pid"], data["prompt_id"], data["rubric_id"],
                    dev_ids=[case_id], max_candidates=1)
    assert run["state"] == "completed", run["error"]
    assert len(captured) == 1
    content = "\n".join(message["content"] for message in captured[0])
    assert case["runtime_input"]["question"] in content
    baseline = client.get(f"/workflow-api/v1/runs/{run['id']}?detail=true").json()["baseline_detail"]
    assert baseline["items"][0]["output_text"] in content
    assert "不得虚构学员错误。" in content
    assert "参考1" not in content
    assert all(f"题目{i}" not in content for i in (9, 10, 11, 12))


@pytest.mark.parametrize("structured", [False, True])
def test_both_severity_rule_formats_work_through_real_reflection_run(client, structured):
    data = setup_project_with_data(client)
    db = get_db()
    if structured:
        schema = json.loads(db.one("SELECT schema_json FROM rubrics WHERE id=?", (data["rubric_id"],))[0])
        schema["severity_examples"] = [{"rule_id": "S1", "description": "不得虚构学员错误"}]
        db.execute("UPDATE rubrics SET schema_json=? WHERE id=?",
                   (json.dumps(schema), data["rubric_id"]))
    run = start_run(client, data["pid"], data["prompt_id"], data["rubric_id"],
                    dev_ids=data["item_ids"][:2], max_candidates=1)
    assert run["state"] == "completed", run["error"]
    assert run["rounds"] and run["rounds"][0]["status"] == "scored"


def test_reflection_honors_frozen_optimizer_params(client, monkeypatch):
    data = setup_project_with_data(client)
    run = start_run(client, data["pid"], data["prompt_id"], data["rubric_id"],
                    dev_ids=data["item_ids"][:1], max_candidates=0)
    from prompt_lib.domain import PromptService, ProjectsService, RubricService
    from prompt_lib.ledger import BudgetState, Ledger
    db = get_db()
    received = []

    def record_call(db, role, config, messages, params, *args, **kwargs):
        received.append(params)
        return engine.CallResult(json.dumps({"new_body": "a revised prompt"}), "stop", {"in": 1, "out": 1})

    monkeypatch.setattr(engine, "call_model", record_call)
    config = {**run["snapshot"]["models"]["optimizer"], "params": {"temperature": 0.7, "max_tokens": 1234}}
    result = engine.propose_revision(db, config, PromptService(db).get(data["prompt_id"]),
        ProjectsService(db).get(data["pid"]), RubricService(db).get(data["rubric_id"])["schema"],
        {}, [], run["id"], BudgetState(run["budget"]), Ledger(db))
    assert result["ok"]
    assert received == [config["params"]]


def test_gepa_reflection_honors_optimizer_params(client, monkeypatch):
    from .test_gepa_application import setup_search
    import prompt_lib.gepa_search as application
    search, _ = setup_search(client)
    search.snapshot["models"]["optimizer"]["params"] = {"temperature": 0.7, "max_tokens": 1234}
    received = []

    def record(db, role, config, messages, params, *args, **kwargs):
        received.append(params)
        return engine.CallResult("a revised prompt", "stop", {"in": 1, "out": 1})

    monkeypatch.setattr(application, "call_model", record)
    assert search.reflect([{"role": "user", "content": "rewrite from the supplied evidence"}])
    assert received == [{"temperature": 0.7, "max_tokens": 1234}]
