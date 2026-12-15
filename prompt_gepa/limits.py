"""Preflight complete batches, not just the SDK's after-iteration counter.

Pinned GEPA 0.1.4 runs a complete seed validation, then one parent batch,
possibly a child batch, then possibly another complete validation. No merge,
no evaluation cache. We never trim a selected batch or invent scores.
"""


def minimum_metric_calls(selection_size):
    return 2 * selection_size + 2  # seed, one paired example, full selection


class MetricGuard:
    def __init__(self, adapter, limit, *, max_rounds=None, stall_rounds=None, target_score=None):
        self.adapter = adapter
        self.limit = limit
        self.selection_size = len(adapter.selection)
        # Keep SDK's default 3 whenever a full first round is affordable.
        # A smaller planned first batch is fixed for the entire search.
        self.batch_size = min(3, max(0, (limit - 2 * self.selection_size) // 2))
        self.round_cost = 2 * self.batch_size + self.selection_size
        self.max_rounds, self.stall_rounds, self.target_score = max_rounds, stall_rounds, target_score
        self.used = self.rounds = self.stall = 0
        self.best = None
        self.reason = ""
        self.known_selection = {}

    def admit(self, size):
        # Hard independent guard for seed/parent/child/validation (including
        # unexpected SDK batch sizes). Never start an over-limit batch.
        if self.reason or self.used + size > self.limit:
            self.reason = self.reason or "metric_budget"
            raise RuntimeError(f"GEPA 评价预算不足：已用 {self.used}/{self.limit}，下一批需要 {size}；未开始本批。")
        start = self.used
        self.used += size
        return start

    def observe(self, body, traces):
        # Only complete, known selection observations can identify a target
        # or a gain. An SDK numeric signal for an unknown is NOT a score.
        if (len(traces) == self.selection_size and
                {t["case"]["id"] for t in traces} == self.adapter.selection.keys()):
            quality = [t["result"]["quality_score"] for t in traces]
            if all(value is not None for value in quality) and not any(
                    t["result"].get("severe") for t in traces):
                self.known_selection[body] = sum(quality) / len(quality)

    def __call__(self, state):
        if self.adapter.stop_signal():
            self.reason = "cancelled"
            return True
        # Checkpoint resume may restore more than the just-replayed seed.
        self.used = max(self.used, state.total_num_evals)
        if self.used > self.limit:
            raise RuntimeError("已存 GEPA 计数超出当前上限，拒绝继续。")
        completed = state.i + 1
        best = max(self.known_selection.values(), default=None)
        if completed > self.rounds:
            if best is not None and self.best is not None and best > self.best:
                self.stall = 0
            else:
                self.stall += 1
        self.rounds, self.best = completed, best
        if best is not None and self.target_score is not None and best >= self.target_score:
            self.reason = "selection_target"
        elif self.max_rounds and completed >= self.max_rounds:
            self.reason = "max_rounds"
        elif self.stall_rounds and self.stall >= self.stall_rounds:
            self.reason = "stalled_no_gain"
        elif self.limit - self.used < self.round_cost:
            self.reason = "metric_budget"
        return bool(self.reason)

    def summary(self):
        return {"metric_calls": self.used, "metric_call_limit": self.limit,
                "metric_remaining": self.limit - self.used,
                "reflection_minibatch_size": self.batch_size, "next_round_reserve": self.round_cost,
                "rounds": self.rounds, "stall_count": self.stall,
                "search_stop_reason": self.reason or "sdk_stop"}
