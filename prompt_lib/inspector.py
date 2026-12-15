"""Opt-in, locally drafted business rules. No provider or example access.

A draft is not a certification. Its inputs are the user's explicit declarations,
the published rubric and frozen split *metadata*, never held-out material. Every
transition that can expose a case rechecks the same server-side identities.
"""
from __future__ import annotations

import json
from copy import deepcopy
from decimal import Decimal, InvalidOperation

from prompt_core.inspector_rules import assess
from prompt_core.metrics import validate_metric_config

from .core import BizError, canonical_hash, new_id, now_iso
from .dataset_policy import _text, source_assured
from .db import get_db
from .domain import ProjectsService, RubricService
from .execution_settings import ExecutionSettings
from .ledger import BudgetState
from .task_protocol import binding as protocol_binding, require_current_goal


_LIMITS = ("total_limit", "search_limit", "acceptance_limit")
_TYPES = ("classification", "structured", "content_quality")
_FIELDS = {"task_type", "goal", "input_fields", "output_protocol", "hard_constraints",
           "metric", "rule_check", "budget", "dispute_policy", "rubric_id", "manifest_id"}


def _invalid(message):
    raise BizError("inspector_invalid", message)


def _stale():
    raise BizError("inspector_stale", "项目、材料清单、规则或标准已改变。请重新核对并确认新版契约。", status=409)


def _mismatch(message):
    raise BizError("inspector_mismatch", message)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _assert_body(body, *keys):
    if not isinstance(body, dict) or set(body) != set(keys):
        _invalid("请仅提交当前契约和指定的确认字段；不要传入系统结论或样本。")
    try:
        encoded = _dump(body).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        _invalid("契约包含无效值或过深的嵌套。")
    if len(encoded) > 65536:
        _invalid("契约不能超过 64 KiB；不要附带样本或上下文。")


def _parse(contract):
    if not isinstance(contract, dict) or set(contract) != _FIELDS:
        _invalid("请从当前项目模板完整填写契约，不能添加额外字段。")
    c = deepcopy(contract)
    if c["task_type"] not in _TYPES or c["dispute_policy"] != "human_veto":
        _invalid("仅支持分类、结构化、内容质量和人工否决策略。")
    for key in ("goal", "output_protocol"):
        if not isinstance(c[key], str) or len(c[key]) > 4000:
            _invalid("目标和输出协议须为不超过 4000 字的文字。")
        c[key] = c[key].strip()
    for key in ("hard_constraints", "input_fields"):
        if not isinstance(c[key], list) or len(c[key]) > 100 or any(
                not isinstance(x, str) or not x.strip() or len(x) > 1000 for x in c[key]):
            _invalid("输入字段与硬约束须逐项填写非空文字。")
        c[key] = [x.strip() for x in c[key]]
        if len(c[key]) != len(set(c[key])):
            _invalid("输入字段和硬约束不能重复。")
    for key in ("manifest_id", "rubric_id"):
        value = c[key]
        if value is not None and (not isinstance(value, str) or not value or len(value) > 100):
            _invalid("请使用本项目的规范版本编号。")
    if c["task_type"] != "content_quality" and not isinstance(c["metric"], dict):
        _invalid("分类和结构化任务须提供明确的指标对象。")
    if c["task_type"] == "content_quality" and c["metric"] is not None:
        _invalid("内容质量任务须绑定内容标准，不混用确定性指标。")
    if c["metric"] is not None:
        if c["metric"].get("type") != c["task_type"] or c["task_type"] == "content_quality":
            _invalid("指标与当前专业任务类型不一致。")
        if c["task_type"] == "classification":
            if c["metric"].get("average") != "macro" or "positive_class" in c["metric"]:
                _invalid("Inspector 分类任务须采用 macro 平均，不指定单一正类。")
            labels = c["metric"].get("labels")
            if not isinstance(labels, list) or len(labels) > 100:
                _invalid("请提供最多 100 个明确的分类标签。")
        try:
            validate_metric_config(c["metric"])
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            _invalid(f"评价指标配置无效：{exc}")
    if not isinstance(c["budget"], dict) or set(c["budget"]) != {"mode", *_LIMITS}:
        _invalid("请填写预算模式及总额、搜索、独立验收三项额度。")
    state = _limits(c["budget"])
    c["budget"] = {k: state.to_json()[k] for k in c["budget"]}
    spec = c["rule_check"]
    if not isinstance(spec, dict) or not spec:
        _invalid("专业任务不能跳过必要规则，请按任务类型填写澄清问题。")
    if spec.get("family") == "manual" and spec.get("task_type") != c["task_type"]:
        _invalid("人工规则问题与当前任务类型不符。")
    return c


def _assessment(c):
    try:
        return assess(c["rule_check"])
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        _invalid(f"规则设置无效：{exc}")


def _brief(c, assessment):
    """The only extra fields authorized for reflection and human review."""
    metric = c["metric"] or {}
    return {"output_protocol": c["output_protocol"], "hard_constraints": c["hard_constraints"],
            "rule_text": assessment["rule_text"],
            "output_spec": {k: metric[k] for k in ("type", "labels", "schema", "tolerances",
                                                   "critical_labels", "critical_fields") if k in metric}}


def _digest(row, c, basis):
    return canonical_hash({"id": row["id"], "project_id": row["project_id"],
                           "version": row["version"], "revision": row["revision"],
                           "status": row["status"], "contract": c, "basis": basis})


def _limits(budget):
    if not isinstance(budget, dict) or not {"mode", *_LIMITS} <= budget.keys():
        _invalid("请明确预算模式和各项上限。")
    # Parse bounds before any conversion to integer token units. Neither
    # browser overflow nor a rounded decimal may silently raise the ceiling.
    for key in _LIMITS:
        value = budget[key]
        try:
            n = Decimal(str(value))
            if not n.is_finite() or not -24 <= n.as_tuple().exponent <= 16 or n > 2**53 - 1:
                raise ValueError()
        except (InvalidOperation, TypeError, ValueError):
            _invalid("请填写可精确表示的有限预算。")
    state = BudgetState({k: budget[k] for k in ("mode", *_LIMITS)})
    state.validate()
    return state


def _assert_budget(c, budget):
    ceiling, requested = _limits(c["budget"]), _limits(budget)
    if requested.mode != ceiling.mode or any(getattr(requested, k) > getattr(ceiling, k) for k in _LIMITS):
        _mismatch("预算模式或额度超出已确认契约；请先确认新版契约。")


def _policy(protocol):
    # Search diagnostics (e.g. macro F1) are not the paired adoption outcome.
    p = protocol or {}
    return {"primary_metric": "direct_usable_rate", "min_test_groups": p.get("min_test_groups", 5),
            "min_observed_improvement": p.get("min_gain", 0.05),
            "max_unknown_ratio": p.get("max_unknown_ratio", 0.2),
            "max_regression_fraction": p.get("max_regression_fraction", 0),
            "ci_rule": "lower_bound_gt_zero", "severe_error_gate": True}


class Inspector:
    def __init__(self, db=None):
        self.db = db or get_db()

    def _sources(self, pid, mid):
        """Validate the frozen assignment without reading examples or answer keys."""
        row = self.db.one(
            "SELECT m.*,v.snapshot_json,v.hash AS snapshot_hash FROM split_manifests m "
            "JOIN dataset_versions v ON m.dataset_version_id=v.id AND v.project_id=m.project_id "
            "WHERE m.project_id=? AND m.id=? AND m.state='frozen'", (pid, mid))
        if not row:
            return None, {}
        snapshot = json.loads(row["snapshot_json"])
        if canonical_hash(snapshot) != row["snapshot_hash"] or not snapshot.get("bindings"):
            return None, {}
        bindings = {v["id"]: v for v in snapshot["bindings"]}
        if list(bindings) != snapshot.get("item_ids") or len(bindings) != len(snapshot["bindings"]):
            return None, {}
        metadata = self.db.query(
            "SELECT id,case_id,split,source_group_id,source_assurance,origin,origin_declared,content_hash "
            "FROM dataset_items WHERE project_id=? ORDER BY id", (pid,))
        items = [r for r in metadata if r["id"] in bindings]
        group_hash = canonical_hash({r["case_id"]: r["source_group_id"] for r in items})
        if (len(items) != len(bindings) or group_hash != row["group_map_hash"] or
                any(bindings[r["id"]] != {k: r[k] for k in ("id", "split", "source_group_id", "content_hash")}
                    for r in items)):
            return None, {}
        group_ids = {_text(r["source_group_id"]).casefold() for r in items if source_assured(r)}
        counts = {s: sum(r["split"] == s for r in items) for s in ("dev", "select", "sealed_test")}
        return {"manifest_id": mid, "group_map_hash": group_hash, "counts": counts, "groups": len(group_ids),
                "unconfirmed": sum(not source_assured(r) for r in items),
                "real_declared": sum(bool(r["origin_declared"]) and r["origin"] == "real" for r in items),
                "synthetic_declared": sum(bool(r["origin_declared"]) and r["origin"] == "synthetic" for r in items),
                "origin_unknown": sum(not r["origin_declared"] for r in items),
                "scope": "user_declared_not_verified", "group_basis": "declared_names_only",
                "hash": canonical_hash({"version": row["dataset_version_id"], "snapshot": row["snapshot_hash"],
                                        "seed": row["seed"], "weights": row["weights_json"],
                                        "metadata": [dict(r) for r in items]})}, bindings

    def _latest_manifest(self, pid, mid):
        row = self.db.one("SELECT id FROM split_manifests WHERE project_id=? AND state='frozen' "
                          "ORDER BY created_at DESC,rowid DESC LIMIT 1", (pid,))
        return row is not None and row["id"] == mid

    def _basis(self, pid, project, c, *, confirmed, require_latest=True):
        """Derive all decisions from the current data, never the client."""
        assessment, issues = _assessment(c), []
        if not c["goal"] or c["goal"] != project.get("goal", "").strip():
            issues.append("请先在项目中明确目标，并同步到契约。")
        if not c["input_fields"] or c["input_fields"] != [f["name"] for f in project["runtime_fields"]]:
            issues.append("输入字段必须与项目运行时白名单完全一致。")
        if not c["output_protocol"] or not c["hard_constraints"]:
            issues.append("请明确输出协议和至少一条不可违反的硬约束。")
        if assessment["status"] != "resolved" or not assessment.get("rule_text"):
            issues.append(assessment["summary"] or "请回答必要的规则澄清问题。")
        sources, bindings = self._sources(pid, c["manifest_id"])
        if not sources or not sources["counts"]["dev"]:
            issues.append("请先冻结包含开发材料的有效来源与用途清单。")
        elif require_latest and not self._latest_manifest(pid, c["manifest_id"]):
            issues.append("已生成新的冻结清单，请核对最新分组后重新确认契约。")
        content = c["task_type"] == "content_quality"
        metric = c["metric"]
        if content:
            if metric is not None:
                issues.append("内容质量必须采用已发布的评价协议，不能混用确定性指标。")
        elif not metric or metric.get("type") != c["task_type"]:
            issues.append("请为当前任务设置对应的确定性评价指标。")
        else:
            try:
                validate_metric_config(metric)
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                issues.append(f"评价指标配置无效：{exc}")
            if metric.get("reference_field") not in [f["name"] for f in project["evaluation_fields"]]:
                issues.append("指标参考答案必须来自本项目的评价专用字段。")
        if c["rule_check"]["family"] == "rate_gate":
            if (c["task_type"] != "classification" or
                    not {"通过", "补测", "退回"} <= set((metric or {}).get("labels", []))):
                issues.append("批次阈值规则要求分类且类别必须包含通过、补测、退回。")
        rubric_hash, protocol = None, None
        if content or confirmed:
            r = self.db.one("SELECT * FROM rubrics WHERE id=? AND project_id=? AND status='published'",
                            (c["rubric_id"], pid))
            if r is None or canonical_hash(json.loads(r["schema_json"])) != r["hash"]:
                issues.append("请先确认并发布本项目的评价标准。")
            else:
                rubric_hash = r["hash"]
                if content:
                    try:
                        bound = protocol_binding(self.db, c["rubric_id"], pid)
                        if require_latest:
                            require_current_goal(self.db, pid, c["rubric_id"])
                        protocol = bound and bound["protocol"]
                    except BizError as exc:
                        issues.append(exc.message)
                    if not protocol or protocol["goal"] != c["goal"]:
                        issues.append("请发布与项目目标一致的内容质量协议，不得引用历史均分标准。")
                elif json.loads(r["schema_json"]).get("inspector_metric") != c["task_type"]:
                    issues.append("该确定性任务的单维评价标准已失效。")
        elif c["rubric_id"] is not None:
            issues.append("确定性任务请将标准编号留空，确认时会建立专用单维标准。")
        project_basis = {k: project.get(k) for k in ("task_type", "goal", "goal_revision",
                                                    "runtime_fields", "evaluation_fields")}
        basis = {"version": 1, "project_hash": canonical_hash(project_basis),
                 "sources": sources, "rubric_hash": rubric_hash, "policy": _policy(protocol),
                 "rule_version": assessment["version"], "rule_status": assessment["status"],
                 "rule_hash": canonical_hash(assessment.get("rule_text", ""))}
        return basis, assessment, issues, bindings

    def _record(self, row, project, *, historical=False, require_latest=True):
        c = json.loads(row["contract_json"])
        basis = json.loads(row["basis_json"])
        if _digest(row, c, basis) != row["hash"]:
            _stale()
        if historical:
            assessment, issues, bindings, matches = _assessment(c), [], {}, False
        else:
            current, assessment, issues, bindings = self._basis(
                row["project_id"], project, c, confirmed=row["status"] == "confirmed",
                require_latest=require_latest)
            matches = current == basis
            if not matches:
                issues.append("关联材料、项目目标或规则发生变化，请同步并重新确认。")
        record = {key: row[key] for key in ("id", "version", "status", "hash", "created_at", "confirmed_at")}
        record.update(contract=c, sources=basis["sources"], policy=basis["policy"],
                      assessment=assessment, issues=issues, method="local_template",
                      current=not historical and matches and not issues)
        return record, bindings

    def _latest(self, pid, status):
        return self.db.one("SELECT * FROM inspector_contracts WHERE project_id=? AND status=? "
                           "ORDER BY version DESC LIMIT 1", (pid, status))

    def workflow_context(self, pid, project):
        """Also usable inside the workflow decision's existing transaction."""
        draft = self._latest(pid, "draft")
        row = self._latest(pid, "confirmed")
        active = self._record(row, project)[0] if row else None
        return {"draft_hash": draft["hash"] if draft else None,
                "current": bool(active and active["current"] and not draft),
                "rubric_id": active["contract"]["rubric_id"] if active else None,
                "binding": {k: active[k] for k in ("id", "version", "hash")} if active else None}

    def view(self, pid):
        with self.db.tx() as conn:
            conn.execute("BEGIN")
            return self._view(pid)

    def _view(self, pid):
        project = ProjectsService(self.db).contract(pid)
        row = self.db.one("SELECT id FROM split_manifests WHERE project_id=? AND state='frozen' "
                          "ORDER BY created_at DESC,rowid DESC LIMIT 1", (pid,))
        mid = row["id"] if row else None
        published = self.db.query("SELECT id,schema_json FROM rubrics WHERE project_id=? AND status='published' "
                                  "ORDER BY version_no DESC", (pid,))
        rid = next((r["id"] for r in published if json.loads(r["schema_json"]).get("task_protocol")), None)
        template = {"task_type": "content_quality", "goal": project.get("goal", ""),
                    "input_fields": [f["name"] for f in project["runtime_fields"]],
                    "output_protocol": "输出可直接交付的完整正文，不附带过程说明。",
                    "hard_constraints": ["不编造输入中缺失的事实。"], "metric": None,
                    "rule_check": {"family": "manual", "task_type": "content_quality", "answers": {}},
                    "rubric_id": rid, "manifest_id": mid, "dispute_policy": "human_veto",
                    "budget": ExecutionSettings(self.db).view(pid)["config"]["budget"]}
        rows = self.db.query("SELECT * FROM inspector_contracts WHERE project_id=? ORDER BY version DESC", (pid,))
        draft = active = None
        history = []
        for r in rows:
            if r["status"] == "draft":
                draft = self._record(r, project)[0]
            else:
                record = self._record(r, project, historical=active is not None)[0]
                if active is None:
                    active = record
                history.append(record)
        return {"template": template, "method": "local_template", "sources": self._sources(pid, mid)[0],
                "draft": draft, "active": active, "history": history}

    def _expect(self, pid, body, *, allow_new=False):
        row = self._latest(pid, "draft")
        if ((row and row["hash"] != body["expected_hash"]) or
                (not row and (not allow_new or body["expected_hash"] is not None))):
            raise BizError("inspector_conflict", "草稿已变化或已确认。请刷新后核对当前版本。", status=409)
        return row

    @staticmethod
    def _audit(conn, action, target, digest):
        conn.execute("INSERT INTO audit_log(id,actor,action,target,payload_hash,created_at) VALUES(?,?,?,?,?,?)",
                     (new_id("aud"), "user", "inspector." + action, target, digest, now_iso()))

    def save(self, pid, body):
        _assert_body(body, "contract", "expected_hash")
        c = _parse(body["contract"])
        with self.db.tx() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project = ProjectsService(self.db).ensure_active(pid)["contract"]
            old = self._expect(pid, body, allow_new=True)
            active = self._latest(pid, "confirmed")
            row = {"id": old["id"] if old else new_id("ins"), "project_id": pid,
                   "version": active["version"] + 1 if active else 1,
                   "status": "draft", "revision": new_id("edit")}
            basis, _, _, _ = self._basis(pid, project, c, confirmed=False)
            h = _digest(row, c, basis)
            if old:
                conn.execute("UPDATE inspector_contracts SET contract_json=?,basis_json=?,revision=?,hash=? "
                             "WHERE id=? AND status='draft'", (_dump(c), _dump(basis), row["revision"], h, row["id"]))
            else:
                conn.execute("INSERT INTO inspector_contracts(id,project_id,version,revision,status,contract_json,"
                             "basis_json,hash,created_at) VALUES(?,?,?,?,'draft',?,?,?,?)",
                             (row["id"], pid, row["version"], row["revision"], _dump(c), _dump(basis), h, now_iso()))
            self._audit(conn, "draft", row["id"], h)
            return self._record(self._latest(pid, "draft"), project)[0]

    def discard(self, pid, body):
        _assert_body(body, "expected_hash")
        with self.db.tx() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ProjectsService(self.db).ensure_active(pid)
            row = self._expect(pid, body)
            conn.execute("DELETE FROM inspector_contracts WHERE id=? AND status='draft'", (row["id"],))
            self._audit(conn, "discard", row["id"], row["hash"])
            return self._view(pid)

    def _publish_metric(self, conn, pid, c):
        """No side effects before confirmation; both records commit or neither."""
        rid = new_id("rub")
        version = conn.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM rubrics WHERE project_id=?",
                               (pid,)).fetchone()[0]
        dimension = "类别正确" if c["task_type"] == "classification" else "字段与结构正确"
        schema = {"inspector_metric": c["task_type"], "error_tags": [], "weights": {},
                  "goal": c["goal"], "inspector_brief": _brief(c, _assessment(c)),
                  "hard_rules": c["hard_constraints"], "severity_examples": c["hard_constraints"],
                  "dimensions": [{"name": dimension, "anchors": {
                      "0": "输出不符合已确认的确定性指标", "1": "不使用中间分",
                      "2": "不使用中间分", "3": "完全符合已确认的确定性指标"}}]}
        conn.execute("INSERT INTO rubrics(id,project_id,version_no,status,schema_json,hash,created_at) "
                     "VALUES(?,?,?,'draft',?,?,?)", (rid, pid, version, _dump(schema), canonical_hash(schema), now_iso()))
        return RubricService(self.db)._publish(rid, conn)["id"]

    def confirm(self, pid, body):
        _assert_body(body, "confirm", "expected_hash")
        if body["confirm"] is not True:
            _invalid("需要用户明确确认当前草稿，不能自动发布。")
        with self.db.tx() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project = ProjectsService(self.db).ensure_active(pid)["contract"]
            row = dict(self._expect(pid, body))
            record, _ = self._record(row, project)
            c = _parse(record["contract"])
            if self._basis(pid, project, c, confirmed=False)[0] != json.loads(row["basis_json"]):
                _stale()
            if record["issues"]:
                raise BizError("inspector_pending", "契约尚未明确：" + "；".join(record["issues"]),
                               field_errors={"contract": record["issues"]})
            if c["task_type"] != "content_quality":
                c["rubric_id"] = self._publish_metric(conn, pid, c)
            basis, _, issues, _ = self._basis(pid, project, c, confirmed=True)
            if issues:
                _stale()
            row.update(status="confirmed", revision=row["hash"])  # bind the exact reviewed draft
            h = _digest(row, c, basis)
            conn.execute("UPDATE inspector_contracts SET status='confirmed',revision=?,contract_json=?,"
                         "basis_json=?,hash=?,confirmed_at=? WHERE id=? AND status='draft'",
                         (row["revision"], _dump(c), _dump(basis), h, now_iso(), row["id"]))
            self._audit(conn, "confirm", row["id"], h)
            return self._record(self._latest(pid, "confirmed"), project)[0]

    def bind(self, pid, draft, *, verify=False, resume=False, batch_item_ids=None, budget=None,
             frozen_exam=None):
        """Prepare a new snapshot or verify the immutable fields of an existing one.

        In-flight search and already-bound exams keep their original confirmed
        contract. New runs, exams and formal use require the latest version.
        """
        sid = draft.get("inspector_id")
        if not resume and self._latest(pid, "draft"):
            raise BizError("inspector_pending", "请先确认或明确放弃尚未完成的专业契约草稿。")
        if resume:
            row = self.db.one("SELECT * FROM inspector_contracts WHERE project_id=? AND id=? "
                              "AND status='confirmed'", (pid, sid)) if isinstance(sid, str) else None
        else:
            row = self._latest(pid, "confirmed")
        if not row:
            if sid is not None or draft.get("inspector_binding") is not None:
                _mismatch("没有与本项目匹配的已确认专业契约。")
            return draft, None
        if sid != row["id"]:
            _mismatch("请选择当前项目已确认的专业契约，再创建运行或采用新报告。")
        prompt = draft.get("prompt")
        baseline = prompt.get("baseline_id") if isinstance(prompt, dict) else None
        if not isinstance(baseline, str) or not self.db.one(
                "SELECT 1 FROM prompt_versions WHERE project_id=? AND id=?", (pid, baseline)):
            _mismatch("基线提示词必须属于当前专业任务项目。")
        bound_exam = resume and frozen_exam is not None
        project = frozen_exam if bound_exam else ProjectsService(self.db).contract(pid)
        record, bindings = self._record(row, project, require_latest=not bound_exam)
        if not record["current"]:
            _stale()
        c = record["contract"]
        binding = {k: record[k] for k in ("id", "version", "hash")}
        if (verify or "inspector_binding" in draft) and draft.get("inspector_binding") != binding:
            _mismatch("运行快照中的契约版本或校验值不符。")
        bound = dict(draft, inspector_binding=binding)
        for k in ("manifest_id", "rubric_id"):
            if (verify or k in draft) and draft.get(k) != c[k]:
                _mismatch("运行必须使用契约绑定的标准与来源清单。")
            bound[k] = c[k]
        data = draft.get("data", {})
        if not isinstance(data, dict):
            _mismatch("请提供契约清单中的开发与选择材料。")
        for split in ("dev", "select", "sealed_test"):
            ids = (batch_item_ids or []) if split == "sealed_test" else data.get(f"{split}_item_ids", [])
            if not isinstance(ids, list) or any(
                    not isinstance(i, str) or bindings.get(i, {}).get("split") != split for i in ids):
                _mismatch("材料未列入契约清单，或与已确认用途不符。请重新确认清单。")
        models = draft.get("models", {})
        if not isinstance(models, dict) or not isinstance(models.get("evaluation", {}), dict):
            _mismatch("请提供对应的评价配置。")
        ev = dict(models.get("evaluation", {}))
        if verify or "metric" in ev:
            if canonical_hash(ev.get("metric")) != canonical_hash(c["metric"]):
                _mismatch("运行指标不能覆盖已确认契约。")
        if c["metric"] is not None:
            ev["metric"] = c["metric"]
        bound["models"] = dict(models, evaluation=ev)
        acceptance = draft.get("acceptance", {})
        if not isinstance(acceptance, dict) or set(acceptance) - {"evaluation_source", "policy", "use_sealed_test"}:
            _mismatch("验收只能使用已确认的规则与独立材料。")
        if acceptance.get("use_sealed_test", True) is not True:
            _mismatch("契约验收必须使用独立封存材料。")
        # The optional Inspector includes free-form hard constraints, outside
        # any existing calibrated judge. A model cannot waive human vetoes.
        source = acceptance.get("evaluation_source", "human")
        if source not in ("human", "demo") or (verify and "evaluation_source" not in acceptance):
            _mismatch("专业契约的人工否决规则需独立盲评；纯合成离线演练可选 demo。")
        if source == "demo":
            sources = record["sources"]
            stored = self.db.one("SELECT value_json FROM settings WHERE key='connections'")
            mock_ids = {v["id"] for v in json.loads(stored[0]) if v.get("provider") == "mock"} if stored else set()
            if (sources["synthetic_declared"] != sum(sources["counts"].values()) or
                    any(not isinstance(m, dict) or not isinstance(m.get("connection_id"), str) or
                        m["connection_id"] not in mock_ids for m in models.values())):
                _mismatch("纯演练须使用全合成清单和模拟连接，不能发起真实模型请求。")
        if ((verify or "policy" in acceptance) and
                canonical_hash(acceptance.get("policy")) != canonical_hash(record["policy"])):
            _mismatch("不能更改冻结的验收政策。")
        bound["acceptance"] = {"evaluation_source": source, "policy": record["policy"], "use_sealed_test": True}
        _assert_budget(c, draft.get("budget"))
        if budget is not None:
            _assert_budget(c, budget)
        brief = _brief(c, record["assessment"])
        if bound_exam and frozen_exam.get("inspector_brief") != brief:
            _stale()
        return bound, brief
