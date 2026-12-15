"""A recheck is a reliability check, never three independent gold cases."""
import json

import pytest

from .conftest import setup_project_with_data
from prompt_core.calibration import assess_blind_reliability, calibration_decision
from prompt_lib import engine
from prompt_lib.core import BizError
from prompt_lib.db import get_db
from prompt_lib.evidence import check_judge
from prompt_lib.judge_binding import admitted_for
from prompt_lib.providers import CallResult, MockProvider


API = "/workflow-api/v1"
RECHECK = {"min_repeat_agreement": 1, "min_order_agreement": 1, "min_control_recall": 1}
POLICY = {"min_groups": 5, "min_exact_rate": 1, "max_abstain_rate": 0, "blind_recheck": RECHECK}


def test_recheck_does_not_count_two_unknowns_as_agreement_or_upgrade_a_rounded_rate():
    observations = [{k: {"q": i} for k in ("human", "first", "repeat", "swapped")} for i in (0, 3, 2, 1, 1)]
    observations[2].update(first={}, repeat={}, swapped={})
    result = assess_blind_reliability(observations, ["q"], RECHECK)
    assert result["per_dim"]["q"]["order_agreement"] == result["per_dim"]["q"]["repeat_agreement"] == 0.8
    assert not result["eligible"]
    audit = {"n": 5, "per_dim": {"q": {"n": 5, "abstain": 0, "exact": 5, "exact_rate": 1}}}
    assert "BLIND_RECHECK_MISSING" in calibration_decision(audit, POLICY)["reasons"]
    assert not calibration_decision({**audit, "blind_recheck": {**result, "eligible": True}}, POLICY)["eligible"]
    policy = {"min_groups": 5, "min_exact_rate": 0.6667, "max_abstain_rate": 0}
    audit = {"n": 6, "per_dim": {"q": {"n": 6, "abstain": 0, "exact": 4, "exact_rate": 0.6667}}}
    assert "AGREEMENT_LOW:q" in calibration_decision(audit, policy)["reasons"]


@pytest.mark.parametrize("value", [None, 0, True, -1, 1.1])
def test_invalid_recheck_policy_is_not_treated_as_legacy(value):
    policy = {**POLICY, "blind_recheck": {**RECHECK, "min_order_agreement": value}}
    assert calibration_decision({"n": 0}, policy)["reasons"] == ["POLICY_INVALID"]


@pytest.mark.parametrize("mode", ["stable", "order_bias", "repeat_bias", "no_controls", "changed"])
def test_recheck_from_http_to_separate_receipts_and_live_evidence(client, monkeypatch, mode):
    data = setup_project_with_data(client, demo=True)
    root = f"{API}/projects/{data['pid']}"
    db = get_db()
    rubric = json.loads(db.one("SELECT schema_json FROM rubrics WHERE id=?", (data["rubric_id"],))[0])
    dims = [d["name"] for d in rubric["dimensions"]]
    answers = [f"普通示例-{letter}" for letter in "abcdef"]
    gold = dict(zip(answers, [2, 0, 3, 2, 2, 1] if mode != "no_controls" else [2] * 6))
    generated = iter(answers)
    calls = []
    refs = []

    class Recorder(MockProvider):
        def complete(self, role, model, messages, params, fingerprint):
            if role == "generation":
                return CallResult(next(generated), "stop", {"in": 1, "out": 2})
            assert role == "evaluation"
            payload = messages[1]["content"]
            assert all(oid not in payload for oid in refs)
            assert "human_verified" not in payload and "preference" not in payload
            text = payload.split("<output>\n")[1].split("\n</output>")[0]
            swapped = payload.index("<output>") < payload.index("<reference>")
            repeated = any(c[2] == fingerprint for c in calls)
            calls.append((text, swapped, fingerprint))
            score = gold[text]
            if (mode == "order_bias" and swapped) or (mode == "repeat_bias" and repeated):
                score = (score + 1) % 4
            if mode == "changed" and len(calls) == 6:
                db.execute("UPDATE outputs SET text='中途变动' WHERE id=?", (refs[0],))
            payload = {"scores": dict.fromkeys(dims, score), "severe": False, "abstain": False, "violations": []}
            return CallResult(json.dumps(payload), "stop", {"in": 3, "out": 4})

    monkeypatch.setattr(engine, "_get_provider", Recorder)
    for iid in data["item_ids"][:6]:
        resp = client.post(f"{API}/prompts/{data['prompt_id']}/trial", json={"item_id": iid, "evaluation": False})
        assert resp.status_code == 200, resp.text
        refs.append(resp.json()["generation"]["id"])
    for i, oid in enumerate(refs):
        pair = client.post(root + "/pairs", json={"left_output_id": oid,
                            "right_output_id": refs[(i + 1) % len(refs)]}).json()
        res = client.post(f"{API}/pairs/{pair['public_id']}/annotations", json={
            "preference": "A", "scores": dict.fromkeys(dims, gold[answers[i]])})
        assert res.status_code == 201, res.text
    config = {"connection_id": "conn_mock", "calibration_policy": POLICY}
    body = {"rubric_id": data["rubric_id"], "model_cfg": config}
    response = client.post(root + "/judges", json=body)
    assert response.status_code == 201, response.text
    jid = response.json()["id"]
    endpoint = f"{API}/judges/{jid}/calibrate"
    payload = {"build_refs": refs[:1], "audit_refs": refs[1:]}
    for patch in ({}, {"confirm_recheck_calls": 9}, {"confirm_recheck_calls": True}):
        assert client.post(endpoint, json={**payload, **patch}).status_code == 422
    assert not calls
    response = client.post(endpoint, json={**payload, "confirm_recheck_calls": 10})
    if mode == "no_controls":
        assert response.status_code == 422 and response.json()["code"] == "BLIND_CONTROL_REQUIRED"
        assert not calls
        return
    if mode == "changed":
        assert response.status_code == 409 and response.json()["code"] == "CALIBRATION_CONTEXT_CHANGED"
        assert client.get(f"{API}/judges/{jid}").json()["status"] == "draft"
        return
    assert response.status_code == 200, response.text
    metrics = response.json()["metrics"]
    report = metrics["audit"]["blind_recheck"]
    assert len(calls) == 16 and sum(c[1] for c in calls) == 5
    assert len(set(c[2] for c in calls)) == 11  # repeat uses identical payload, not a cached answer
    assert db.one("SELECT count(DISTINCT logical_id) FROM ledger WHERE role='evaluation'")[0] == 16
    assert metrics["audit"]["n"] == report["n"] == 5 and report["extra_judgments"] == 10
    assert metrics["admission"]["eligible"] is (mode == "stable")
    assert metrics["admission"]["severe_admission"] is False
    judge = db.one("SELECT * FROM judges WHERE id=?", (jid,))
    assert admitted_for(db, judge, data["rubric_id"], config) is (mode == "stable")
    if mode == "stable":
        with pytest.raises(BizError) as error:
            check_judge(db, data["pid"], {"judge_id": jid, "rubric_id": data["rubric_id"],
                        "models": {"evaluation": config}})
        assert error.value.code == "SEVERE_JUDGE_NOT_ADMITTED"
        db.execute("UPDATE outputs SET text='事后变化' WHERE id=?", (refs[1],))
        assert not admitted_for(db, judge, data["rubric_id"], config)
    else:
        key = "order_agreement" if mode == "order_bias" else "repeat_agreement"
        assert all(result[key] == 0 for result in report["per_dim"].values())
