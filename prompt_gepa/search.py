"""Run the pinned official engine using application-owned model callbacks."""
from copy import deepcopy
from pathlib import Path

from .adapter import load_sdk
from .limits import MetricGuard


def search_policy(paired_quality_only):
    # One mutable component. Pareto exploration is NOT merging multiple bodies.
    return {"candidate_selection_strategy": "pareto", "frontier_type": "instance",
            "use_merge": False, "component": "body",
            "acceptance": "paired_known_strict_gain" if paired_quality_only else "strict_gain"}


class PairedQualityImprovement:
    """Strict SDK improvement on confirmed, same-example evidence only.

    Unknown/provider/human-conflict scores are conservative search signals,
    not measured losses. A newly available answer cannot by itself be a gain;
    nor may an unavailable answer hide a loss from an existing known pair.
    Full baseline/regression checks remain the application's responsibility.
    """
    def should_accept(self, proposal, state):
        before = proposal.eval_before.trajectories or []
        after = proposal.eval_after.trajectories or []
        if not before or len(before) != len(after):
            return False
        paired = {}
        for old, new in zip(before, after):
            key = old["case"]["id"]
            if key != new["case"]["id"]:
                return False
            prev, curr = old["result"]["quality_score"], new["result"]["quality_score"]
            if prev is None:
                continue
            if curr is None:
                return False
            if key in paired and paired[key] != (prev, curr):
                return False
            paired[key] = (prev, curr)
        return sum(v[1] for v in paired.values()) > sum(v[0] for v in paired.values())

    def reject_reason(self, proposal, state):
        return "同批次、同案例的已确认质量没有严格提升，或丢失原有可评案例。"


def optimize(body, adapter, reflection_lm, *, max_metric_calls, seed=0, run_dir=None,
             max_rounds=None, stall_rounds=None, target_score=None):
    adapter._body({"body": body})
    if not callable(reflection_lm):
        raise ValueError("反思模型必须是经过应用预算账本的调用函数。")
    if isinstance(max_metric_calls, bool) or not isinstance(max_metric_calls, int) or max_metric_calls < 1:
        raise ValueError("评价调用上限必须为正整数。")
    def reflect(messages):
        if adapter.stop_signal():
            raise InterruptedError("优化已取消；未执行反思调用。")
        return reflection_lm(messages)
    policy = search_policy(adapter.paired_quality_only)
    guard = MetricGuard(adapter, max_metric_calls, max_rounds=max_rounds,
                        stall_rounds=stall_rounds, target_score=target_score)
    if not guard.batch_size:
        guard.reason = "metric_budget_insufficient"
        return {"strategy": "gepa", "sdk_version": "0.1.4", "seed": seed, "search_policy": policy,
                "candidates": [], "parents": [], "selection_scores": [], "frontier": {},
                "best_idx": None, "evaluations": [], **guard.summary()}
    sdk = load_sdk()
    adapter.metric_guard = guard
    record_start = len(adapter.records)
    try:
        result = sdk.optimize(
            seed_candidate={"body": body}, trainset=deepcopy(list(adapter.train.values())),
            valset=deepcopy(list(adapter.selection.values())), adapter=adapter,
            reflection_lm=reflect, candidate_selection_strategy=policy["candidate_selection_strategy"],
            frontier_type=policy["frontier_type"], use_merge=policy["use_merge"], max_metric_calls=max_metric_calls,
            **({"acceptance_criterion": PairedQualityImprovement()} if adapter.paired_quality_only else {}),
            stop_callbacks=guard, reflection_minibatch_size=guard.batch_size, seed=seed,
            cache_evaluation=False, use_wandb=False, use_mlflow=False,
            display_progress_bar=False, raise_on_exception=True,
            run_dir=str(Path(run_dir)) if run_dir else None)
    finally:
        adapter.metric_guard = None
    if guard.reason == "cancelled" or adapter.stop_signal():
        raise InterruptedError("优化已停止，不再复核候选。")
    if result.total_metric_calls > max_metric_calls:
        raise RuntimeError("GEPA 的指标计数不一致，已停止后续操作。")
    def case_id(key):
        if key in adapter.selection:
            return str(key)
        if isinstance(key, int) and not isinstance(key, bool):
            ordered = list(adapter.selection)
            if 0 <= key < len(ordered):
                return ordered[key]
        if isinstance(key, str) and key.isdecimal():
            ordered = list(adapter.selection)
            index = int(key)
            if 0 <= index < len(ordered):
                return ordered[index]
        return str(key)

    selection_scores = [{case_id(key): float(value) for key, value in scores.items()}
                        for scores in result.val_subscores]
    return {"strategy": "gepa", "sdk_version": "0.1.4", "seed": seed, "search_policy": policy,
            "candidates": deepcopy(result.candidates), "parents": deepcopy(result.parents),
            "selection_scores": selection_scores,
            "frontier": {case_id(key): sorted(value)
                         for key, value in result.per_val_instance_best_candidates.items()},
            "best_idx": result.best_idx, **guard.summary(),
            "evaluations": deepcopy(adapter.records[record_start:])}
