"""GEPA boundary: mutable prompt body, explicit data views and owned calls.

The supplied evaluator must perform physical requests through the application's
budget ledger. This adapter never constructs a provider or reads credentials.
"""
from copy import deepcopy
from importlib import metadata
import math

from prompt_core.reflection import observation_state, safe_metric_diagnostics


SUPPORTED_VERSION = "0.1.4"


def load_sdk():
    try:
        installed = metadata.version("gepa")
    except metadata.PackageNotFoundError as exc:
        raise RuntimeError("GEPA扩展未安装；人工比较仍可使用。安装可选requirements-gepa.txt。") from exc
    if installed != SUPPORTED_VERSION:
        raise RuntimeError(f"GEPA版本不兼容：需要{SUPPORTED_VERSION}，当前{installed}。")
    import gepa
    return gepa


_STATUSES = ("ok", "evaluation_unknown", "generation_failure", "human_conflict",
             "candidate_rejected_length", "candidate_rejected_contract")
_DIAGNOSTICS = (
    "missing_reference", "invalid_reference", "invalid_evaluation", "bad_json", "truncated",
    "empty_text", "generation_failure", "severity_evidence_invalid", "severity_context_missing",
    "severity_evidence_inconsistent", "NETWORK", "TIMEOUT", "RATE_LIMIT", "AUTH",
    "AUTH_FAILED", "RATE_LIMITED", "CONFIG_INVALID", "PARAM_UNSUPPORTED", "PROVIDER_HTTP",
    "INVALID_RESPONSE", "UNKNOWN",
)


def _case_view(item):
    """SDK and trajectory fields. References, raw labels and metadata stay local."""
    return {k: deepcopy(item[k]) for k in ("id", "input", "purpose", "source_group") if k in item}


def _status(value):
    return value if value in _STATUSES else "unknown"


def reflection_details(feedback, output, rubric=None, metric_config=None):
    """Construct a new diagnostic, never serialize an evaluator response.

    A deterministic metric needs reference/prediction for local statistics.
    Reflection gets only approved error codes and frozen field names.
    Rebuild content observations from validated rubric scores and output spans;
    do not recursively pass through free text from the judge.
    """
    if not isinstance(feedback, dict):
        return {}
    result = {}
    for key in ("abstain", "severe"):
        if key in feedback and (feedback[key] is None or type(feedback[key]) is bool):
            result[key] = feedback[key]
    for key in ("error", "severity_error"):
        if feedback.get(key) in _DIAGNOSTICS:
            result[key] = feedback[key]
    metric = feedback.get("metric")
    if isinstance(metric, dict):
        status = metric.get("status")
        status = status if status in ("ok", "format_failure") else "unknown"
        usable = metric.get("usable")
        known = type(usable) is bool and status != "unknown"
        result["metric"] = {"status": status, "usable": usable if known else None}
        if metric.get("error") in ("missing_reference", "invalid_reference"):
            result["metric"]["error"] = metric["error"]
        # This projection is applied repeatedly at the application, SDK and
        # outbound reflection boundaries. Never copy arbitrary judge text,
        # reference values, predictions, labels or unknown field names.
        prior = feedback.get("diagnosis")
        source = dict(metric)
        if isinstance(prior, dict):
            for key in ("field_errors", "error_types"):
                if key in prior:
                    source[key] = prior[key]
        diagnostic = safe_metric_diagnostics(source, metric_config)
        if diagnostic:
            result["diagnosis"] = diagnostic
    if rubric is not None:
        from prompt_core.content_protocol import diagnosis
        from prompt_core.evaluation import severity_rules, validate_rubric_result
        dimensions = [d["name"] for d in rubric.get("dimensions", [])]
        # Drop all keys not explicitly authorized by the frozen rubric.
        scores = feedback.get("scores")
        if isinstance(scores, dict):
            result["scores"] = {k: scores[k] for k in dimensions if k in scores
                                and type(scores[k]) is int and 0 <= scores[k] <= 3}
        if "metric" not in result:
            checked = validate_rubric_result(feedback, dimensions, output_text=output,
                                             rules=severity_rules(rubric))
            result["violations"] = checked.get("violations", [])
            result["diagnosis"] = diagnosis(result, output, rubric)
    return result


class PromptAdapter:
    propose_new_texts = None

    def __init__(self, train_view, selection_view, evaluator, stop_signal, batch_factory=None,
                 *, rubric=None, metric_config=None, development_feedback=()):
        self.rubric = deepcopy(rubric)
        # Do not attach the evaluator config (labels may themselves be gold)
        # or free-form expert text to the SDK's adapter.
        self.metric_projection = {}
        if isinstance(metric_config, dict):
            kind = metric_config.get("type")
            if kind in ("classification", "exact_match", "structured"):
                self.metric_projection = {"type": kind}
                if kind == "structured":
                    fields = metric_config["schema"]["properties"]
                    self.metric_projection["schema"] = {"properties": dict.fromkeys(fields)}
        self._conflicts = {row["item_id"] for row in development_feedback
                           if row.get("status") == "confirmed_error" and row.get("severity") == "severe"}
        self.paired_quality_only = False
        train = self._view(train_view, "dev")
        selection = self._view(selection_view, "select")
        self._evaluation_cases = {**train, **selection}
        self.train = {key: _case_view(item) for key, item in train.items()}
        self.selection = {key: _case_view(item) for key, item in selection.items()}
        self._conflicts.intersection_update(self.train)
        train_groups = {item["source_group"] for item in self.train.values()}
        if train_groups & {item["source_group"] for item in self.selection.values()}:
            raise ValueError("开发和选择数据不能共享来源组。")
        if self.train.keys() & self.selection.keys():
            raise ValueError("开发和选择案例ID不能重叠。")
        self.evaluator = evaluator
        self.stop_signal = stop_signal
        self.batch_factory = batch_factory
        self.records = []
        self.metric_guard = self.metric_evaluator = None
        self._latest_dev = {}

    @staticmethod
    def _view(items, purpose):
        view = {}
        for item in items:
            if (item.get("purpose") != purpose or not item.get("source_group")
                    or not item.get("id") or item["id"] in view):
                raise ValueError("数据用途、来源组或案例ID无效。")
            view[item["id"]] = deepcopy(item)
        if not view:
            raise ValueError("开发和选择数据均不能为空。")
        return view

    @staticmethod
    def _body(candidate):
        if set(candidate) != {"body"} or not isinstance(candidate["body"], str) or not candidate["body"].strip():
            raise ValueError("GEPA只允许修改提示词正文body。")
        return candidate["body"]

    def classify(self, item_id, result):
        """A numeric GEPA search signal is not necessarily a quality label."""
        details = result.get("feedback") or {}
        status = _status(result.get("status"))
        conflict = item_id in self._conflicts
        if status == "human_conflict" and conflict:
            return "human_conflict"
        return observation_state(
            {"item_id": item_id, "gen_status": "error" if status == "generation_failure" else "ok",
             "eval_abstain": status != "ok" or details.get("abstain", False) is not False,
             "eval_error": details.get("error"), "usable": result.get("usable"),
             "severe": result.get("severe") is True or details.get("severe") is True},
            ({"item_id": item_id, "status": "confirmed_error", "severity": "severe"},) if conflict else ())

    def evaluate(self, batch, candidate, capture_traces=False):
        body = self._body(candidate)
        traces, outputs, scores = [], [], []
        batch = list(batch)
        guard = self.metric_guard
        first = guard.admit(len(batch)) if guard else 0
        for index, item in enumerate(batch):
            if self.stop_signal():
                raise InterruptedError("优化已取消；未执行后续调用。")
            stored = self._evaluation_cases.get(item.get("id"))
            if stored is None or item not in (stored, _case_view(stored)):
                raise ValueError("评价案例不属于冻结开发/选择视图。")
            if guard and self.metric_evaluator:
                result = deepcopy(self.metric_evaluator(first + index, body, deepcopy(stored)))
            else:
                result = deepcopy(self.evaluator(body, deepcopy(stored)))
            score = result.get("score")
            if (isinstance(score, bool) or not isinstance(score, (int, float))
                    or not math.isfinite(score) or not 0 <= score <= 1):
                raise ValueError("评价器必须返回0到1的有限分数。")
            output = result.get("output", "")
            if not isinstance(output, str):
                raise ValueError("生成结果必须是文本。")
            public = {"output": output, "score": score, "status": _status(result.get("status")),
                      "feedback": reflection_details(result.get("feedback"), output, self.rubric,
                                                     self.metric_projection)}
            for key in ("usable", "severe"):
                if key in result and (type(result[key]) is bool or result[key] is None):
                    public[key] = result[key]
            state = self.classify(stored["id"], public)
            public["observation_state"] = state
            public["quality_score"] = score if state in ("pass", "fail") else None
            trace = {"case": _case_view(stored), "result": public}
            traces.append(trace)
            outputs.append(result.get("output", ""))
            scores.append(float(score))
            self.records.append({"body": body, **deepcopy(trace)})
            if stored["purpose"] == "dev":
                self._latest_dev[(body, stored["id"])] = self.records[-1]
        if guard:
            guard.observe(body, traces)
        factory = self.batch_factory or load_sdk().EvaluationBatch
        return factory(outputs=outputs, scores=scores,
                       trajectories=traces if capture_traces else None)

    def _reflection_record(self, trace):
        item = trace["case"]
        if self.train.get(item.get("id")) != item:
            raise ValueError("选择或封存数据不能进入反思。")
        result = trace["result"]
        score, output = result.get("score"), result.get("output", "")
        if type(score) not in (float, int) or not 0 <= score <= 1 or not isinstance(output, str):
            raise ValueError("反思轨迹不包含有效的输出或分数。")
        details = reflection_details(result.get("feedback"), output, self.rubric, self.metric_projection)
        state = self.classify(item["id"], {**result, "feedback": details})
        return {"Case ID": item["id"], "Inputs": deepcopy(item["input"]),
                "Generated Outputs": output,
                "Feedback": {"score": score, "status": _status(result.get("status")),
                             "observation_state": state,
                             "quality_score": score if state in ("pass", "fail") else None,
                             "details": details}}

    def verified_record(self, body, record):
        trace = self._latest_dev.get((body, record.get("Case ID")))
        return trace is not None and self._reflection_record(trace) == record

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        self._body(candidate)
        if components_to_update != ["body"] or eval_batch.trajectories is None:
            raise ValueError("反思需要正文组件和完整开发轨迹。")
        return {"body": [self._reflection_record(trace) for trace in eval_batch.trajectories]}
