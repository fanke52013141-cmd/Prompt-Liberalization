"""FastAPI 路由层：/workflow-api/v1 前缀 + 静态界面。

默认只绑定 127.0.0.1（本机使用，TC058）；密钥从不出现在响应中（TC051）。
错误体统一 code/message/field_errors/retryable/correlation_id。
"""
import json
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt

from .core import BizError, canonical_hash
from .db import get_db
from .domain import (AnnotationService, DataService, FeedbackService, JudgeService,
                     ProjectsService, PromptService, RatingService, RubricService)
from .runs import AcceptanceService, ReleaseService, RunService
from .ledger import Ledger

API = "/workflow-api/v1"
WEB_DIR = None  # 在 create_app 时设置


def _cid() -> str:
    return uuid.uuid4().hex[:12]


def create_app(web_dir: str) -> FastAPI:
    global WEB_DIR
    WEB_DIR = web_dir
    app = FastAPI(title="提示词优化实验室", version="0.1.0", docs_url=None, redoc_url=None)
    _seed()

    @app.on_event('shutdown')
    def drain_workers():
        from .severity_audits import SeverityAudits
        RunService.drain_workers()
        SeverityAudits.drain_workers()

    @app.exception_handler(BizError)
    async def biz_handler(request: Request, exc: BizError):
        return JSONResponse(status_code=exc.status, content=exc.body(_cid()))

    @app.exception_handler(Exception)
    async def any_handler(request: Request, exc: Exception):
        return JSONResponse(status_code=500, content={
            "code": "INTERNAL", "message": f"内部错误：{exc}", "field_errors": {},
            "retryable": False, "correlation_id": _cid()})

    reg = _routes(app)

    @app.middleware("http")
    async def no_cache_static(request: Request, call_next):
        """界面静态资源走协商缓存：本地更新后刷新页面即可用到新版本，不会被旧缓存卡住。"""
        response = await call_next(request)
        if request.url.path in ("/", "/index.html", "/app.js", "/style.css"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
    return app


def _seed() -> None:
    """首次启动写入默认离线模拟连接。"""
    db = get_db()
    if db.one("SELECT 1 FROM settings WHERE key='connections'") is None:
        conns = [{"id": "conn_mock", "name": "内置离线模拟供应商", "provider": "mock",
                  "model": "mock-gen-1", "base_url": "", "api_key": "",
                  "unsupported_params": []}]
        db.execute("INSERT INTO settings(key,value_json,updated_at) VALUES('connections',?,?)",
                   (json.dumps(conns, ensure_ascii=False), ""))
    if db.one("SELECT 1 FROM settings WHERE key='prices'") is None:
        db.execute("INSERT INTO settings(key,value_json,updated_at) VALUES('prices',?,'')",
                   (json.dumps({}, ensure_ascii=False),))


def _routes(app: FastAPI):
    @app.get(API + "/templates")
    def templates():
        from .core import TASK_TEMPLATES, template_draft
        return {k: template_draft(k) for k in TASK_TEMPLATES}

    # ---------------- 项目 P01/P02
    class ProjectIn(BaseModel):
        name: str
        description: str = ""
        task_type: str = "custom"
        contract: dict | None = None   # 自定义任务契约（模板仅是可选示例，优化1.0 §3.2）
        goal: str = ""                 # 优化目标：自由描述

    @app.post(API + "/projects", status_code=201)
    def create_project(body: ProjectIn):
        return ProjectsService().create(body.name, body.description, body.task_type,
                                        body.contract, body.goal)

    @app.get(API + "/projects")
    def list_projects():
        return {"projects": ProjectsService().list()}

    @app.get(API + "/projects/{pid}")
    def get_project(pid: str):
        return ProjectsService().get(pid)

    class GoalIn(BaseModel):
        goal: str

    @app.put(API + "/projects/{pid}/goal")
    def update_goal(pid: str, body: GoalIn):
        return ProjectsService().update_goal(pid, body.goal)

    @app.get(API + "/projects/{pid}/inspector")
    def inspector_view(pid: str):
        from .inspector import Inspector
        return Inspector().view(pid)

    @app.post(API + "/projects/{pid}/inspector/draft")
    def inspector_draft(pid: str, body: dict):
        from .inspector import Inspector
        return Inspector().save(pid, body)

    @app.post(API + "/projects/{pid}/inspector/confirm")
    def inspector_confirm(pid: str, body: dict):
        from .inspector import Inspector
        return Inspector().confirm(pid, body)

    @app.post(API + "/projects/{pid}/inspector/discard")
    def inspector_discard(pid: str, body: dict):
        from .inspector import Inspector
        return Inspector().discard(pid, body)

    @app.get(API + "/projects/{pid}/progress")
    def progress(pid: str):
        return ProjectsService().progress(pid)

    @app.get(API + '/projects/{pid}/execution-settings')
    def execution_settings_get(pid: str):
        from .execution_settings import ExecutionSettings
        return ExecutionSettings().view(pid)

    @app.put(API + '/projects/{pid}/execution-settings')
    def execution_settings_put(pid: str, body: dict):
        from .execution_settings import ExecutionSettings
        return ExecutionSettings().save(pid, body)

    @app.get(API + '/projects/{pid}/reports/{report_id}/learning')
    def report_learning(pid: str,report_id: str):
        from .learning import LearningService
        return LearningService().view(pid,report_id)

    @app.post(API + '/projects/{pid}/reports/{report_id}/learning')
    def transfer_report_learning(pid: str,report_id: str,body: dict):
        from .learning import LearningService
        return LearningService().transfer(pid,report_id,body)

    @app.post(API + '/projects/{pid}/workflow/decision')
    def workflow_decision(pid: str, body: dict):
        from .workflow import WorkflowService
        return WorkflowService().decide(pid, body)

    @app.delete(API + "/projects/{pid}")
    def delete_project(pid: str):
        """硬删除项目及全部从属数据（测试阶段能力，不可恢复）。"""
        return ProjectsService().delete(pid)

    @app.post(API + "/projects/{pid}/archive")
    def archive(pid: str):
        return ProjectsService().archive(pid, True)

    @app.post(API + "/projects/{pid}/unarchive")
    def unarchive(pid: str):
        return ProjectsService().archive(pid, False)

    @app.post(API + "/demo/seed")
    def demo_seed():
        """生成（或复用）内置示例项目：离线模拟数据完整跑通一次优化流程，供用户浏览学习。"""
        from .demo_seed import seed_demo
        return seed_demo()

    @app.get(API + "/projects/{pid}/readiness")
    def readiness(pid: str):
        return ProjectsService().readiness(pid)

    @app.get(API + "/projects/{pid}/outbound-preview")
    def outbound_preview(pid: str):
        """数据外发范围预览（07 方案 R15/TC078）：各角色收到的字段一目了然。"""
        contract = ProjectsService().get(pid)["contract"]
        runtime = [f.get("label") or f.get("name") for f in contract.get("runtime_fields", [])]
        evalf = [f.get("label") or f.get("name") for f in contract.get("evaluation_fields", [])]
        return {
            "roles": [
                {"role": "生成（执行 AI）", "receives": runtime,
                 "note": "只收到输入字段的案例内容"},
                {"role": "评价器", "receives": ["模型输出正文", "评价标准维度"] + evalf,
                 "note": "评价专用字段（如参考答案）只给评价器，用于判断输出质量"},
                {"role": "优化器（反思）",
                 "receives": ["失败案例的输入与输出摘录", "已验证问题与简短理由"],
                 "note": "只使用开发/选择侧证据；接触不到封存考题"},
            ],
            "never_sent": ["评价专用字段绝不进入生成请求（防止抄答案）",
                           "封存考题原文在解封前不出站",
                           "API 密钥不出现在任何请求与日志"],
        }

    @app.get(API + "/reports/{rep_id}/package")
    def report_package(rep_id: str):
        """导出使用包（07 方案 R13/§19.1/TC076）：文本+manifest，不含密钥与封存原文。"""
        rep = AcceptanceService().get(rep_id)
        cand = PromptService().get(rep["candidate_ref"])
        base = PromptService().get(rep["baseline_ref"])
        proj = ProjectsService().get(rep["project_id"])
        rel = ReleaseService()
        cur = rel.current(rep["project_id"])
        from .evidence import execution_export
        execution = execution_export(get_db(), rep, cand)
        if (cur and cur["prompt_version_id"] == cand["id"] and cur["report_ref"] == rep["id"]
                and rep["formal_eligible"] and execution["available"]):
            status = "正式采用（active）"
        else:
            trials = [h for h in rel.history(rep["project_id"])
                      if h["prompt_version_id"] == cand["id"] and h["status"] == "trial"]
            status = "试用（未验证指针）" if trials else "未采用（仅验证记录）"
        return {
            "package_version": "1.1", "execution": execution,
            "generated_at": rep["created_at"],
            "task": {"name": proj["name"], "type": proj["task_type"],
                     "evaluation_unit": proj["contract"].get("evaluation_unit"),
                     "runtime_fields": proj["contract"].get("runtime_fields")},
            "prompt": {"name": cand["name"], "version_no": cand["version_no"],
                       "body": cand["body"], "variables": cand["variables"],
                       "frozen_segments": [{k: part[k] for k in ("name", "text") if k in part}
                                           for part in cand["frozen_segments"]],
                       "hash": cand["hash"]},
            "baseline": {"name": base["name"], "version_no": base["version_no"],
                         "hash": base["hash"]},
            "verification": {"report_id": rep["id"], "decision": rep["decision"],
                             "evidence_grade": rep["evidence_grade"], "evidence_note": rep["evidence_note"],
                             "formal_eligible": rep["formal_eligible"] and execution["available"],
                             "eligibility": rep["eligibility"] if rep["formal_eligible"] and execution["available"]
                             else "不可据此正式采用，仅作参考",
                             "diff": rep["stats"].get("diff"),
                             "group_n": rep["stats"].get("group_n"),
                             "scope_note": "验证仅针对已记录配置与考题来源范围；"
                                           "更换模型或删改提示词后应重新比较"},
            "adoption_status": status,
            "note": "本使用包不含密钥、封存原文或评价专用资料",
        }

    # ---------------- 数据 P03
    class ImportIn(BaseModel):
        source_name: str = "粘贴导入"
        fmt: str
        content: str
        field_map: dict | None = None

    @app.post(API + "/projects/{pid}/imports/preview")
    def import_preview(pid: str, body: ImportIn):
        return DataService().preview_import(pid, body.source_name, body.fmt, body.content,
                                            body.field_map)

    class CommitIn(BaseModel):
        exclude_case_ids: list[str] = []

    @app.post(API + "/projects/{pid}/imports/{batch_id}/commit")
    def import_commit(pid: str, batch_id: str, body: CommitIn):
        return DataService().commit_import(pid, batch_id, body.exclude_case_ids)

    @app.get(API + "/projects/{pid}/items")
    def items(pid: str, split: str | None = None, page: int = 1, size: int = 50):
        return DataService().list_items(pid, split, page, size)

    @app.get(API + "/projects/{pid}/group-plan")
    def group_plan(pid: str):
        return DataService().group_metadata(pid)

    class GroupsIn(BaseModel):
        assignments: dict

    @app.post(API + "/projects/{pid}/groups")
    def set_groups(pid: str, body: GroupsIn):
        return DataService().set_groups(pid, body.assignments)

    class SplitIn(BaseModel):
        case_ids: list[str]
        split: str

    @app.post(API + "/projects/{pid}/split")
    def assign_split(pid: str, body: SplitIn):
        return DataService().assign_split(pid, body.case_ids, body.split)

    class FreezeIn(BaseModel):
        seed: int = 20260927
        weights: dict = {}

    @app.post(API + "/projects/{pid}/manifests/freeze")
    def freeze(pid: str, body: FreezeIn):
        return DataService().freeze_manifest(pid, body.seed, body.weights)

    @app.get(API + "/projects/{pid}/manifests")
    def manifests(pid: str):
        rows = get_db().query("SELECT * FROM split_manifests WHERE project_id=?", (pid,))
        sealed_n = get_db().one(
            "SELECT COUNT(*) AS c FROM sealed_artifacts WHERE project_id=? AND access_state='sealed'",
            (pid,))["c"]
        return {"manifests": [{"id": r["id"], "dataset_version_id": r["dataset_version_id"],
                               "group_map_hash": r["group_map_hash"], "seed": r["seed"],
                               "state": r["state"], "created_at": r["created_at"]} for r in rows],
                "sealed_count": sealed_n}

    @app.get(API + "/projects/{pid}/dataset_versions")
    def dsvs(pid: str):
        rows = get_db().query(
            "SELECT id,version_no,note,hash,created_at FROM dataset_versions WHERE project_id=?"
            " ORDER BY version_no", (pid,))
        return {"versions": [dict(r) for r in rows]}

    # ---------------- 评价标准 P04
    @app.post(API + "/projects/{pid}/rubrics", status_code=201)
    def rubric_draft(pid: str):
        return RubricService().create_draft(pid)

    @app.get(API + "/projects/{pid}/rubrics")
    def rubrics_list(pid: str):
        return {"rubrics": RubricService().list(pid)}

    @app.get(API + "/rubrics/{rid}")
    def rubric_get(rid: str):
        return RubricService().get(rid)

    @app.put(API + "/rubrics/{rid}")
    def rubric_update(rid: str, body: dict):
        return RubricService().update_draft(rid, body)

    @app.post(API + "/rubrics/{rid}/publish")
    def rubric_publish(rid: str):
        return RubricService().publish(rid)

    # ---------------- 提示词 P08/P09
    class PromptIn(BaseModel):
        name: str
        body: str
        frozen_segments: list[dict] = []
        variables: list[str] = []
        params: dict = {}
        parent_id: str = ""
        origin: str = "manual"
        hypothesis: str = ""

    @app.post(API + "/projects/{pid}/prompts", status_code=201)
    def prompt_create(pid: str, body: PromptIn):
        return PromptService().create_version(pid, body.name, body.body, body.frozen_segments,
                                              body.variables, body.params, body.parent_id,
                                              body.origin, body.hypothesis)

    @app.get(API + "/projects/{pid}/prompts")
    def prompt_list(pid: str):
        return {"prompts": PromptService().list(pid)}

    @app.get(API + "/prompts/{pvid}")
    def prompt_get(pvid: str):
        return PromptService().get(pvid)

    @app.get(API + "/prompts/{a_id}/diff")
    def prompt_diff(a_id: str, b_id: str):
        return PromptService().diff(a_id, b_id)

    class TrialIn(BaseModel):
        item_id: str
        generation_model: dict = {}
        evaluation: bool = True

    @app.post(API + "/prompts/{pvid}/trial")
    def prompt_trial(pvid: str, body: TrialIn):
        """试运行：单条真实请求；所有调用经计量入口（BR09）。"""
        from .ledger import BudgetState, Ledger
        from .engine import generate_once, evaluate_once
        pv = PromptService().get(pvid)
        project = ProjectsService().get(pv["project_id"])
        item = DataService().get_item_runtime(project["id"], body.item_id)
        model_config = body.generation_model or {"connection_id": "conn_mock", "model": "mock-gen-1"}
        budget = BudgetState({"mode": "token", "total_limit": 10 ** 9, "search_limit": 10 ** 9,
                              "acceptance_limit": 10 ** 9})
        run_id = f"trial_{pvid}"
        gen = generate_once(get_db(), project, pv, item, model_config, run_id, "search",
                            budget, Ledger(get_db()))
        out = {"generation": gen}
        if body.evaluation and gen["status"] == "ok":
            rubric = get_db().one("SELECT id FROM rubrics WHERE project_id=? AND status='published'"
                                  " ORDER BY version_no DESC", (project["id"],))
            if rubric:
                text = get_db().one("SELECT text FROM outputs WHERE id=?", (gen["id"],))["text"]
                full_item = DataService().get_item_full(body.item_id)
                out["evaluation"] = evaluate_once(text, rubric["id"], model_config, run_id,
                    task_input=item["runtime_input"], evaluation_reference=full_item["evaluation_only"])
        return out

    # ---------------- 输出与标注 P05/P06
    @app.get(API + "/outputs/{oid}")
    def output_get(oid: str):
        from .human_acceptance import output_is_blinded
        if output_is_blinded(get_db(), oid):
            raise BizError('HUMAN_IDENTITY_BLINDED', '整批人工评审完成前，只能通过考试盲评视图查看此输出', status=409)
        r = get_db().one("SELECT * FROM outputs WHERE id=?", (oid,))
        if r is None:
            raise BizError("NOT_FOUND", "输出不存在", status=404)
        return {"id": r["id"], "item_id": r["item_id"], "prompt_version_id": r["prompt_version_id"],
                "run_id": r["run_id"], "text": r["text"], "status": r["status"],
                "usage": json.loads(r["usage_json"] or "{}")}

    @app.get(API + "/projects/{pid}/outputs")
    def outputs_list(pid: str, run_id: str | None = None, limit: int = 100):
        cond, params = "project_id=?", [pid]
        if run_id:
            cond += " AND run_id=?"
            params.append(run_id)
        rows = get_db().query(f"SELECT * FROM outputs WHERE {cond} ORDER BY created_at DESC LIMIT ?",
                              tuple(params + [limit]))
        from .human_acceptance import output_is_blinded
        return {"outputs": [{"id": r["id"], "item_id": r["item_id"],
                             "prompt_version_id": r["prompt_version_id"], "run_id": r["run_id"],
                             "status": r["status"]} for r in rows if not output_is_blinded(get_db(), r['id'])]}

    class PairIn(BaseModel):
        left_output_id: str
        right_output_id: str
        purpose: str = "blind_ab"

    @app.post(API + "/projects/{pid}/pairs", status_code=201)
    def pair_create(pid: str, body: PairIn):
        return AnnotationService().create_pair(pid, body.left_output_id, body.right_output_id,
                                               body.purpose)

    @app.get(API + "/pairs/{public_id}/blind")
    def pair_blind(public_id: str):
        return AnnotationService().get_pair_blind(public_id)

    @app.post(API + "/pairs/{public_id}/reveal")
    def pair_reveal(public_id: str):
        return AnnotationService().reveal(public_id)

    @app.post(API + "/pairs/{public_id}/annotations", status_code=201)
    def annotate(public_id: str, payload: dict):
        return AnnotationService().submit_annotation(public_id, payload)

    @app.get(API + "/projects/{pid}/annotations")
    def annotations(pid: str, gold_only: bool = False):
        return {"annotations": AnnotationService().list_annotations(pid, gold_only)}

    @app.post(API + "/annotations/{aid}/verify")
    def verify_annotation(aid: str):
        return AnnotationService().verify_annotation(aid)

    @app.get(API + "/projects/{pid}/severity-gold/context")
    def severity_gold_context(pid: str, output_id: str, rubric_id: str):
        from .severity_gold import SeverityGold
        return SeverityGold(get_db()).context(pid, output_id, rubric_id)

    @app.post(API + "/projects/{pid}/severity-gold", status_code=201)
    def severity_gold_submit(pid: str, body: dict):
        from .severity_gold import SeverityGold
        return SeverityGold(get_db()).submit(pid, body)

    @app.get(API + "/projects/{pid}/severity-gold/{aid}/adjudication-context")
    def severity_gold_adjudication_context(pid: str, aid: str):
        from .severity_gold import SeverityGold
        return SeverityGold(get_db()).adjudication_context(pid, aid)

    @app.post(API + "/projects/{pid}/severity-gold/{aid}/adjudicate", status_code=201)
    def severity_gold_adjudicate(pid: str, aid: str, body: dict):
        from .severity_gold import SeverityGold
        return SeverityGold(get_db()).adjudicate(pid, aid, body)

    @app.post(API + "/judges/{jid}/severity-audit/validate")
    def severity_audit_validate(jid: str, body: dict):
        from .severity_gold import SeverityGold
        manifest = SeverityGold(get_db()).audit_manifest(jid, body.get('build_gold_ids'), body.get('audit_gold_ids'))
        return {'valid':True, 'snapshot':manifest, 'snapshot_hash':canonical_hash(manifest),
                'note':'只检查金标及配置，不调用模型，不代表评价器已准入。'}

    @app.post(API + "/judges/{jid}/severity-audits", status_code=201)
    def severity_audit_create(jid: str, body: dict):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).create(jid, body)

    @app.get(API + "/judges/{jid}/severity-audits")
    def severity_audit_list(jid: str):
        from .severity_audits import SeverityAudits
        return {'tasks':SeverityAudits(get_db()).list(jid)}

    @app.get(API + "/severity-audits/{aid}")
    def severity_audit_get(aid: str):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).get(aid)

    @app.post(API + "/severity-audits/{aid}/execute")
    def severity_audit_execute(aid: str):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).execute(aid)

    @app.post(API + "/severity-audits/{aid}/dispatch",status_code=202)
    def severity_audit_dispatch(aid: str):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).dispatch(aid)

    @app.post(API + "/severity-audits/{aid}/budget")
    def severity_audit_budget(aid: str, body: dict):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).update_budget(aid,body)

    @app.post(API + "/severity-audits/{aid}/cancel")
    def severity_audit_cancel(aid: str, body: dict):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).cancel(aid,body)

    @app.post(API + "/severity-audits/{aid}/verify-evidence")
    def severity_audit_verify_evidence(aid: str):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).verify_evidence(aid)

    @app.post(API + "/severity-audits/{aid}/activate")
    def severity_audit_activate(aid: str, body: dict):
        from .severity_audits import SeverityAudits
        return SeverityAudits(get_db()).activate(aid,body)

    @app.get(API + "/severity-audits/{aid}/ledger/attempts")
    def severity_audit_attempts(aid: str):
        severity_audit_get(aid)
        return {'attempts':Ledger(get_db()).public_attempts(aid)}

    @app.post(API + "/severity-audits/{aid}/ledger/{attempt_id}/reconcile-usage")
    def severity_audit_reconcile_usage(aid: str, attempt_id: str, body: dict):
        severity_audit_get(aid)
        return Ledger(get_db()).reconcile_usage(aid,attempt_id,body)

    @app.post(API + "/severity-audits/{aid}/ledger/{attempt_id}/reconcile-response")
    def severity_audit_reconcile_response(aid: str, attempt_id: str, body: dict):
        severity_audit_get(aid)
        return Ledger(get_db()).reconcile_response(aid,attempt_id,body)

    @app.post(API + "/severity-audits/{aid}/ledger/{attempt_id}/confirm-not-accepted")
    def severity_audit_confirm_not_accepted(aid: str, attempt_id: str, body: dict):
        severity_audit_get(aid)
        return Ledger(get_db()).reconcile_not_accepted(aid,attempt_id,body)

    @app.post(API + "/severity-audits/{aid}/ledger/{attempt_id}/authorize-retry")
    def severity_audit_authorize_retry(aid: str, attempt_id: str, body: dict):
        severity_audit_get(aid)
        return Ledger(get_db()).authorize_retry(aid,attempt_id,body)

    # ---------------- 评价器 P07
    class JudgeIn(BaseModel):
        rubric_id: str
        model_cfg: dict

    @app.post(API + "/projects/{pid}/judges", status_code=201)
    def judge_create(pid: str, body: JudgeIn):
        return JudgeService().create(pid, body.rubric_id, body.model_cfg)

    @app.get(API + "/projects/{pid}/judges")
    def judges_list(pid: str):
        return {"judges": JudgeService().list(pid)}

    @app.get(API + "/judges/{jid}")
    def judge_get(jid: str):
        return JudgeService().get(jid)

    class CalibrateIn(BaseModel):
        build_refs: list[str]
        audit_refs: list[str]
        confirm_recheck_calls: StrictInt | None = None

    @app.post(API + "/judges/{jid}/calibrate")
    def judge_calibrate(jid: str, body: CalibrateIn):
        kwargs = {} if body.confirm_recheck_calls is None else {"confirm_recheck_calls": body.confirm_recheck_calls}
        return JudgeService().calibrate(jid, body.build_refs, body.audit_refs, **kwargs)

    # ---------------- 运行 P10/P11
    @app.post(API + "/projects/{pid}/runs/validate")
    def run_validate(pid: str, draft: dict):
        snap = RunService().validate_snapshot(pid, draft)
        return {"valid": True, "snapshot": snap, "estimate": RunService().estimate(draft, pid)}

    @app.post(API + "/projects/{pid}/runs", status_code=202)
    def run_create(pid: str, draft: dict, request: Request):
        key = request.headers.get("Idempotency-Key", "")
        service = RunService()
        snap = service.validate_snapshot(pid, draft)
        run = service.create_run(pid, snap, key)
        if run["state"] == "queued":
            service.start(run["id"])
        return service.get(run["id"])

    @app.get(API + "/runs/{rid}")
    def run_get(rid: str, detail: bool = False):
        return RunService().get(rid, detail=detail)

    def control_revision(body):
        if body is None or body == {}:
            return None  # Compatibility with existing explicit, bodyless requests.
        if set(body) != {"revision"} or type(body["revision"]) is not int or body["revision"] < 0:
            raise BizError("RUN_CONTROL_INVALID", "只可传入当前版本号；新增意见或改配置请新建运行。")
        return body["revision"]

    @app.post(API + "/runs/{rid}/continue")
    def run_continue(rid: str, body: dict | None = None):
        return RunService().continue_run(rid, control_revision(body))

    @app.get(API + "/runs/{rid}/events")
    def run_events(rid: str, cursor: int = 0):
        return {"events": RunService().events(rid, cursor)}

    @app.post(API + "/runs/{rid}/cancel")
    def run_cancel(rid: str, body: dict):
        return RunService().cancel(rid, control_revision(body))

    @app.post(API + "/runs/{rid}/resume")
    def run_resume(rid: str, body: dict | None = None):
        return RunService().resume(rid, control_revision(body))

    @app.patch(API + "/runs/{rid}/budget")
    def run_budget_update(rid: str, body: dict):
        return RunService().update_budget(rid, body.get("limits"), body.get("revision"))

    class LockIn(BaseModel):
        candidate_id: str

    @app.post(API + "/runs/{rid}/lock")
    def run_lock(rid: str, body: LockIn):
        return RunService().lock_candidate(rid, body.candidate_id)

    @app.get(API + "/runs/{rid}/ledger")
    def run_ledger(rid: str):
        return RunService().ledger_view(rid)

    @app.get(API + "/runs/{rid}/ledger/attempts")
    def ledger_attempts(rid: str):
        RunService().get(rid)
        return {"attempts": Ledger(get_db()).public_attempts(rid)}

    @app.post(API + "/runs/{rid}/ledger/{attempt_id}/reconcile-usage")
    def reconcile_usage(rid: str, attempt_id: str, body: dict):
        RunService().get(rid)
        return Ledger(get_db()).reconcile_usage(rid, attempt_id, body)

    @app.post(API + "/runs/{rid}/ledger/{attempt_id}/reconcile-response")
    def reconcile_response(rid: str, attempt_id: str, body: dict):
        RunService().get(rid)
        return Ledger(get_db()).reconcile_response(rid, attempt_id, body)

    @app.post(API + "/runs/{rid}/ledger/{attempt_id}/confirm-not-accepted")
    def confirm_not_accepted(rid: str, attempt_id: str, body: dict):
        RunService().get(rid)
        return Ledger(get_db()).reconcile_not_accepted(rid, attempt_id, body)

    @app.post(API + "/runs/{rid}/ledger/{attempt_id}/authorize-retry")
    def authorize_retry(rid: str, attempt_id: str, body: dict):
        RunService().get(rid)
        return Ledger(get_db()).authorize_retry(rid, attempt_id, body)

    @app.get(API + "/projects/{pid}/runs")
    def runs_list(pid: str):
        return {"runs": RunService().list(pid)}

    # ---------------- 验收与报告 P12
    @app.get(API + "/runs/{rid}/acceptance-job")
    def acceptance_job(rid: str):
        RunService().get(rid)
        return {"job": AcceptanceService().job(rid)}

    @app.post(API + "/runs/{rid}/acceptance-job/cancel")
    def acceptance_cancel(rid: str):
        return {"job": AcceptanceService().cancel(rid)}

    @app.get(API + "/runs/{rid}/acceptance-review")
    def acceptance_review(rid: str):
        from .human_acceptance import HumanAcceptance
        return HumanAcceptance(get_db()).view(rid)

    @app.post(API + "/runs/{rid}/acceptance-review/{public_id}/{side}")
    def acceptance_rate(rid: str, public_id: str, side: str, body: dict):
        from .human_acceptance import HumanAcceptance
        return HumanAcceptance(get_db()).submit(rid, public_id, side, body)

    @app.post(API + "/runs/{rid}/accept", status_code=202)
    def run_accept(rid: str, body: dict | None = None):
        if body is not None and (set(body) != {'batch_item_ids'} or not isinstance(body['batch_item_ids'],list)):
            raise BizError('EXAM_BATCH_INVALID', '请提交明确的批次成员列表', status=422)
        return AcceptanceService().accept(rid, (body or {}).get('batch_item_ids'))

    @app.get(API + '/projects/{pid}/exam-materials')
    def exam_materials(pid: str):
        return DataService().group_metadata(pid, exam=True)

    @app.get(API + '/projects/{pid}/exam-family')
    def exam_family_get(pid: str):
        from .exam_families import view
        return view(get_db(),pid)

    @app.post(API + '/projects/{pid}/exam-family/link')
    def exam_family_link(pid: str,body: dict):
        from .exam_families import link
        return link(get_db(),pid,body)

    @app.get(API + "/reports/{rep_id}")
    def report_get(rep_id: str):
        return AcceptanceService().get(rep_id)

    @app.get(API + "/projects/{pid}/reports")
    def reports_list(pid: str):
        return {"reports": AcceptanceService().list(pid)}

    # ---------------- 发布与反馈 P13
    class ReleaseIn(BaseModel):
        prompt_version_id: str
        report_ref: str = ""
        mode: str = "active"
        expected_revision: StrictInt | None = None
        expected_current_release_id: str | None = None  # "" explicitly means no active version
        model_cfg: dict = Field(default_factory=dict)
        alternate_model: dict | None = Field(None, alias="model_config")
        idempotency_key: str | None = None

    class RollbackIn(BaseModel):
        target_release_id: str
        idempotency_key: str | None = None

    def release_key(request, body):
        keys = request.headers.getlist("Idempotency-Key")
        if len(keys) > 1 or (keys and body.idempotency_key not in (None, keys[0])):
            raise BizError("IDEMPOTENCY_KEY_INVALID", "一次操作只能使用一个提交标识。")
        return keys[0] if keys else body.idempotency_key

    @app.post(API + "/projects/{pid}/releases", status_code=201)
    def release_create(pid: str, body: ReleaseIn, request: Request, response: Response):
        key = release_key(request, body)
        config = body.model_cfg
        # Legacy clients only supported model_cfg; don't silently change their trial model.
        if key is not None and body.alternate_model is not None:
            if "model_cfg" in body.model_fields_set and canonical_hash(config) != canonical_hash(body.alternate_model):
                raise BizError("RELEASE_CONFIG_CONFLICT", "两个模型配置不一致，请只提交一种配置。", status=409)
            config = body.alternate_model
        result = ReleaseService().adopt(
            pid, body.prompt_version_id, body.report_ref, body.mode,
            body.expected_revision, config or None,
            expected_current_release_id=body.expected_current_release_id,
            idempotency_key=key)
        if result.get("idempotent"):
            response.status_code = 200
        return result

    @app.get(API + "/projects/{pid}/releases")
    def release_list(pid: str):
        # Derive both from one SQLite read, even during a concurrent change.
        history = ReleaseService().history(pid)
        return {"current": next((r for r in history if r["status"] == "active"), None), "history": history}

    @app.post(API + "/releases/{rid}/rollback")
    def release_rollback(rid: str, body: RollbackIn, request: Request):
        return ReleaseService().rollback(rid, body.target_release_id, idempotency_key=release_key(request, body))

    @app.post(API + "/releases/{rid}/feedback", status_code=201)
    def release_feedback(rid: str, body: dict):
        return ReleaseService().submit_feedback(rid, body.get("adoption", ""),
                                                body.get("edit_time", ""),
                                                body.get("reason", ""))

    @app.get(API + "/projects/{pid}/feedback")
    def feedback_list(pid: str):
        return {"feedback": ReleaseService().feedback_list(pid)}

    # ---------------- 专家意见与标签（优化1.0 §6.3/§6.4）
    class FeedbackIn(BaseModel):
        item_id: str = ""
        problem: str
        quote: str = ""
        expected: str = ""
        check_method: str = ""
        severity: str = "normal"
        status: str = "pending"
        tags: list[str] = []
        remark: str = ""

    @app.post(API + "/projects/{pid}/expert_feedback", status_code=201)
    def feedback_add(pid: str, body: FeedbackIn):
        return FeedbackService().add(pid, body.item_id, body.problem, body.quote,
                                     body.expected, body.check_method, body.severity,
                                     body.status, body.tags, body.remark)

    @app.get(API + "/projects/{pid}/expert_feedback")
    def feedback_list(pid: str, item_id: str | None = None):
        return {"feedback": FeedbackService().list(pid, item_id=item_id)}

    @app.put(API + "/expert_feedback/{fid}")
    def feedback_update(fid: str, body: dict):
        return FeedbackService().update(fid, body)

    class FeedbackImportIn(BaseModel):
        content: str

    @app.post(API + "/projects/{pid}/expert_feedback/import")
    def feedback_import(pid: str, body: FeedbackImportIn):
        return FeedbackService().import_jsonl(pid, body.content)

    @app.get(API + "/projects/{pid}/expert_feedback/suggestions")
    def feedback_suggestions(pid: str):
        return FeedbackService().suggest_check_aspects(pid)

    class TagIn(BaseModel):
        name: str
        definition: str = ""

    @app.post(API + "/projects/{pid}/tags", status_code=201)
    def tag_add(pid: str, body: TagIn):
        return FeedbackService().add_tag(pid, body.name, body.definition)

    @app.get(API + "/projects/{pid}/tags")
    def tag_list(pid: str):
        return {"tags": FeedbackService().list_tags(pid)}

    class TagMergeIn(BaseModel):
        into_id: str

    @app.post(API + "/tags/{tag_id}/merge")
    def tag_merge(tag_id: str, body: TagMergeIn):
        return FeedbackService().merge_tag(tag_id, body.into_id)

    @app.post(API + "/tags/{tag_id}/retire")
    def tag_retire(tag_id: str):
        return FeedbackService().retire_tag(tag_id)

    # ---------------- 评级规则与案例评级（优化1.0 §6.4/§6.5）
    @app.post(API + "/projects/{pid}/rating_rules", status_code=201)
    def rating_default(pid: str):
        return RatingService().create_default(pid)

    @app.get(API + "/projects/{pid}/rating_rules")
    def rating_list(pid: str):
        return {"rules": RatingService().list(pid)}

    @app.get(API + "/rating_rules/{rid}")
    def rating_get(rid: str):
        return RatingService().get(rid)

    class RatingUpdateIn(BaseModel):
        levels: list[dict]
        note: str = ""

    @app.put(API + "/rating_rules/{rid}")
    def rating_update(rid: str, body: RatingUpdateIn):
        return RatingService().update_draft(rid, body.levels, body.note)

    @app.post(API + "/rating_rules/{rid}/publish")
    def rating_publish(rid: str):
        return RatingService().publish(rid)

    class ReviewIn(BaseModel):
        item_id: str
        rule_id: str
        rating: str
        resolutions: list[dict] = []
        new_problems: list[dict] = []
        regress_note: str = ""
        remark: str = ""
        source: str = "human"

    @app.post(API + "/projects/{pid}/case_reviews", status_code=201)
    def review_submit(pid: str, body: ReviewIn):
        return RatingService().submit_case_review(
            pid, body.item_id, body.rule_id, body.rating, body.resolutions,
            body.new_problems, body.regress_note, body.remark, body.source)

    @app.get(API + "/projects/{pid}/case_reviews")
    def review_list(pid: str, item_id: str | None = None):
        return {"reviews": RatingService().list_reviews(pid, item_id=item_id)}

    class ReviewSuggestIn(BaseModel):
        item_id: str
        rule_id: str
        problem_statuses: dict = {}
        new_problems: list[dict] = []

    @app.post(API + "/projects/{pid}/case_reviews/suggest")
    def review_suggest(pid: str, body: ReviewSuggestIn):
        return RatingService().suggest_review(pid, body.item_id, body.rule_id,
                                              body.problem_statuses, body.new_problems)

    # ---------------- 设置 P14
    @app.get(API + "/settings/connections")
    def conns_get():
        row = get_db().one("SELECT value_json FROM settings WHERE key='connections'")
        conns = json.loads(row["value_json"]) if row else []
        masked = [{**c, "api_key": ("已配置" if c.get("api_key") else "")} for c in conns]
        return {"connections": masked}  # 密钥永不返回（TC051）

    class ConnIn(BaseModel):
        id: str = ""
        name: str
        provider: str
        model: str = ""
        base_url: str = ""
        api_key: str = ""
        unsupported_params: list[str] = []

    @app.put(API + "/settings/connections")
    def conns_put(body: ConnIn):
        db = get_db()
        row = db.one("SELECT value_json FROM settings WHERE key='connections'")
        conns = json.loads(row["value_json"]) if row else []
        entry = body.model_dump()
        if not entry["id"]:
            entry["id"] = "conn_" + uuid.uuid4().hex[:8]
        else:
            # 不传密钥时保留原密钥
            old = next((c for c in conns if c["id"] == entry["id"]), None)
            if old and not entry["api_key"]:
                entry["api_key"] = old.get("api_key", "")
        conns = [c for c in conns if c["id"] != entry["id"]]
        conns.append(entry)
        db.execute("UPDATE settings SET value_json=? WHERE key='connections'",
                   (json.dumps(conns, ensure_ascii=False),))
        return {"saved": True, "id": entry["id"]}

    @app.post(API + "/settings/connections/{cid}/test")
    def conn_test(cid: str):
        from .engine import get_connection, call_model
        from .ledger import BudgetState, Ledger
        mc = {"connection_id": cid}
        try:
            r = call_model(get_db(), "generation", mc,
                           [{"role": "user", "content": "连接测试：请回复OK"}], {},
                           "conn_test", "lrq_test", "search", BudgetState(
                               {"mode": "token", "total_limit": 10 ** 9, "search_limit": 10 ** 9,
                                "acceptance_limit": 10 ** 9}), Ledger(get_db()))
            return {"ok": True, "sample": r.text[:50], "usage": r.usage}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @app.get(API + "/settings/prices")
    def prices_get():
        row = get_db().one("SELECT value_json FROM settings WHERE key='prices'")
        return {"prices": json.loads(row["value_json"]) if row else {}}

    @app.put(API + "/settings/prices")
    def prices_put(prices: dict):
        get_db().execute("UPDATE settings SET value_json=? WHERE key='prices'",
                         (json.dumps(prices, ensure_ascii=False),))
        return {"saved": True}

    @app.get(API + "/settings/diagnostics")
    def diagnostics():
        """脱敏诊断导出：不含密钥与封存原文（TC051/TC060）。"""
        db = get_db()
        return {
            "version": "0.1.0",
            "counts": {t: db.one(f"SELECT COUNT(*) AS c FROM {t}")["c"] for t in
                       ("projects", "dataset_items", "outputs", "runs", "ledger",
                        "acceptance_reports", "releases")},
            "audit_recent": [dict(r) for r in db.query(
                "SELECT action,target,created_at FROM audit_log ORDER BY created_at DESC LIMIT 20")],
        }

    @app.get(API + "/audit")
    def audit():
        rows = get_db().query("SELECT * FROM audit_log ORDER BY created_at DESC LIMIT 100")
        return {"audit": [dict(r) for r in rows]}


# run_server.py 使用：
#   uvicorn.prompt_lab_app:app 由 create_app 生成，见仓库根 run_server.py
