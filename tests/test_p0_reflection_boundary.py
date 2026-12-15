"""References stay in the evaluator, not in SDK views or optimizer requests."""
import json
from types import SimpleNamespace

import pytest

from .conftest import import_items, start_run
from prompt_core.metrics import evaluate_metric, classification_summary
from prompt_gepa.adapter import PromptAdapter
from prompt_lib import engine
from prompt_lib.core import BizError
from prompt_lib.db import get_db
from prompt_lib.domain import DataService, ProjectsService
from prompt_lib.gepa_search import ApplicationSearch
from prompt_lib.ledger import BudgetState, Ledger
from prompt_lib.providers import MockProvider, CallResult


SECRET = "GOLD_DO_NOT_REFLECT_9961"
API = "/workflow-api/v1"


@pytest.mark.parametrize("kind", ["exact_match", "classification"])
def test_sentinels_do_not_reach_model_or_sdk_even_with_deterministic_metrics(client, monkeypatch, kind):
    captured = []

    class Recorder(MockProvider):
        def complete(self, role, model, messages, params, request_key):
            captured.append((role, messages))
            return CallResult("wrong-answer", "stop", {"in": 5, "out": 5})

    monkeypatch.setattr(engine, "_get_provider", Recorder)
    contract = {"label": "分类", "runtime_fields": [{"name":"question"}],
                "evaluation_fields":[{"name":"gold"}], "is_demo":True,
                "dimensions":[{"name":"匹配", "anchors":{"0":"错误","1":"不适用","2":"不适用","3":"正确"}}]}
    project = client.post(f"{API}/projects", json={"name":"隔离", "task_type":"custom",
                          "goal":"检查隔离", "contract":contract}).json()
    pid = project["id"]
    endpoint = f"{API}/projects/{pid}"
    splits = ["dev", "select", "sealed_test"]
    records = [{"case_id":split, "source_group_id":"src-" + split, "origin":"synthetic",
                "runtime_input":{"question":"QUESTION_" + split},
                "evaluation_only":{"gold":SECRET + split}} for split in splits]
    import_items(client, pid, records)
    service, db = DataService(), get_db()
    ids = {row["case_id"]:row["id"] for row in service.list_items(pid)["items"]}
    for split in splits:
        service.assign_split(pid, [ids[split]], split)
    service.freeze_manifest(pid)
    prompt = client.post(endpoint + "/prompts", json={"name":"原版","body":"请判断 {{question}}",
                         "variables":["question"]}).json()
    rubric = client.post(endpoint + "/rubrics").json()
    assert client.post(f"{API}/rubrics/{rubric['id']}/publish").status_code == 200
    run = start_run(client, pid, prompt["id"], rubric["id"], dev_ids=[ids["dev"]], max_candidates=0)
    captured.clear()  # setup used a different, authorized evaluation role
    snapshot = run["snapshot"]
    snapshot["data"]["select_item_ids"] = [ids["select"]]
    metric = {"type":kind, "reference_field":"gold"}
    if kind == "classification":
        metric.update(labels=[SECRET+"dev","other-class"], average="macro")
    snapshot["models"]["evaluation"]["metric"] = metric
    search = ApplicationSearch(db, ProjectsService(db).get(pid), snapshot, run["id"],
                               BudgetState(run["budget"]), Ledger(db), lambda: False)
    adapter = search.adapter
    adapter.batch_factory = SimpleNamespace
    dev = adapter.train[ids["dev"]]
    candidate = {"body":search.baseline["body"] + " 独立检查"}
    batch = adapter.evaluate([dev], candidate, capture_traces=True)
    record = adapter.make_reflective_dataset(candidate, batch, ["body"])["body"][0]
    feedback = record["Feedback"]["details"]
    assert feedback["scores"] == {"匹配":0}
    status = "format_failure" if kind == "classification" else "ok"
    assert feedback["metric"] == {"status":status, "usable":False}
    search.reflect([{"role":"user", "content":json.dumps(record)}])
    assert {role for role, _ in captured} == {"generation", "optimizer"}
    payload = json.dumps([captured, adapter.train, adapter.selection, adapter.records, batch.trajectories])
    assert SECRET not in payload and "evaluation_only" not in payload
    assert "QUESTION_select" not in json.dumps(captured) and "QUESTION_sealed_test" not in payload
    original = service.get_item_full(ids["dev"])["evaluation_only"]
    assert original["gold"] == SECRET + "dev"
    # The evaluator keeps the original gold for local summary statistics.
    result = evaluate_metric("wrong-answer", original["gold"], metric)
    assert result["reference"] == original["gold"]
    if kind == "classification":
        assert classification_summary([result], metric["labels"], average="macro")["total"] == 1
    # The SDK doesn't need the answer to detect label drift before a call.
    db.execute("UPDATE dataset_items SET evaluation_only_json='{}' WHERE id=?", (ids["dev"],))
    count = len(captured)
    with pytest.raises(BizError) as error:
        search.evaluate(candidate["body"], dev)
    assert error.value.code == "GEPA_DATA_CHANGED" and len(captured) == count


def test_nested_extra_fields_and_untrusted_diagnoses_are_not_forwarded():
    dev = {"id":"d", "input":"public", "source_group":"A", "purpose":"dev", "reference":SECRET}
    select = {"id":"s", "input":"selection", "source_group":"B", "purpose":"select"}
    schema = {"dimensions":[{"name":"quality"}], "severity_examples":["基于原文定位错误"]}
    feedback = {"abstain":False, "severe":True, "scores":{"quality":1},
                "violations":[{"rule_id":"severity_1","start":0,"end":2,"quote":"错误","nested":SECRET}],
                "error":SECRET, "diagnosis":{"observations":[{"dimension":SECRET}], "unknown_reason":SECRET},
                "reference":SECRET,"arbitrary":{"more":[SECRET]}}
    def evaluate(body, item):
        assert item["reference"] == SECRET
        return {"score":0.25, "output":"错误输出", "status":"ok", "feedback":feedback, "private":SECRET}
    adapter = PromptAdapter([dev], [select], evaluate, lambda: False, SimpleNamespace, rubric=schema)
    candidate = {"body":"baseline"}
    batch = adapter.evaluate([adapter.train["d"]], candidate, True)
    assert SECRET not in json.dumps([adapter.train, adapter.records, batch.trajectories])
    # Check a second time at the outbound boundary, even after trace mutation.
    batch.trajectories[0]["result"].update(status=SECRET, feedback=feedback)
    record = adapter.make_reflective_dataset(candidate, batch, ["body"])["body"][0]
    assert SECRET not in json.dumps(record)
    assert record["Feedback"]["status"] == "unknown"
    diagnosis = record["Feedback"]["details"]["diagnosis"]
    assert diagnosis["observations"][0] == {"type":"dimension_below_threshold","dimension":"quality",
                                            "observed":1,"required":2}
    assert diagnosis["violations"] == [{"rule_id":"severity_1","start":0,"end":2,"quote":"错误"}]
    feedback["violations"][0]["quote"] = SECRET
    record = adapter.make_reflective_dataset(candidate, batch, ["body"])["body"][0]
    assert not record["Feedback"]["details"]["diagnosis"]["violations"]
    assert SECRET not in json.dumps(record)
