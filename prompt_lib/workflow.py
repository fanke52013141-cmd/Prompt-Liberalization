"""Six user steps derived from current protocol, owned tasks and durable decisions."""
import json

from .core import BizError, canonical_hash, new_id, now_iso
from .db import get_db


def baseline_only(snapshot):
    options = snapshot.get('optimization') or {}
    return options.get('strategy') != 'gepa' and not (options.get('max_rounds') or options.get('max_candidates'))


class WorkflowService:
    def __init__(self, db=None):
        self.db = db or get_db()

    def view(self, pid):
        from .domain import ProjectsService
        from prompt_core.content_protocol import content_protocol
        project = ProjectsService(self.db).get(pid)
        from .inspector import Inspector
        inspector = Inspector(self.db).workflow_context(pid, project["contract"])
        binding = inspector["binding"]
        opted_in = bool(inspector["draft_hash"] or binding)
        if binding:
            rubric = self.db.one("SELECT * FROM rubrics WHERE project_id=? AND id=? AND status='published'",
                                 (pid, inspector["rubric_id"]))
        else:
            rubric = self.db.one("SELECT * FROM rubrics WHERE project_id=? AND status='published' ORDER BY version_no DESC LIMIT 1", (pid,))
        protocol = content_protocol(json.loads(rubric['schema_json'])) if rubric else None
        rubric_id = rubric['id'] if rubric else None
        from .task_protocol import goal_requires_confirmation
        goal_pending = goal_requires_confirmation(self.db, pid, rubric_id)
        prompts = self.db.one('SELECT COUNT(*) FROM prompt_versions WHERE project_id=?', (pid,))[0]
        dev = self.db.one("SELECT COUNT(*) FROM dataset_items WHERE project_id=? AND split='dev'", (pid,))[0]
        manifest = self.db.one('SELECT id FROM split_manifests WHERE project_id=? ORDER BY created_at DESC LIMIT 1', (pid,))
        runs = [dict(row) for row in self.db.query('SELECT * FROM runs WHERE project_id=? ORDER BY created_at DESC,id DESC', (pid,))]
        for run in runs:
            run['snapshot'] = json.loads(run['snapshot_json'])
        relevant = [run for run in runs if run['snapshot'].get('rubric_id') == rubric_id
                    and run['snapshot'].get('inspector_binding') == binding
                    and (not opted_in or inspector["current"])]
        latest = relevant[0] if relevant else None
        # A later baseline measurement is independent of the search cycle. Keep
        # its report/decision reachable until another search or protocol replaces it.
        cycle = next((run for run in relevant if not baseline_only(run['snapshot'])), None)
        report = self.db.one('SELECT id,decision,candidate_ref FROM acceptance_reports WHERE run_id=? ORDER BY created_at DESC LIMIT 1', (cycle['id'],)) if cycle else None
        candidates = json.loads(cycle['candidates_json']) if cycle else []
        eligible = [c for c in candidates if c.get('decision') in ('kept', 'retained_alt')]
        decision = self.db.one('SELECT * FROM workflow_decisions WHERE run_id=?', (cycle['id'],)) if cycle else None
        current = self.db.one("SELECT * FROM releases WHERE project_id=? AND status='active'", (pid,))
        decision_done = bool(decision)
        if cycle and not decision_done:
            version_ids = {candidate['prompt_version_id'] for candidate in candidates} | {cycle['baseline_prompt_id']}
            history = self.db.query('SELECT * FROM releases WHERE project_id=? AND created_at>=?', (pid, cycle['created_at']))
            decision_done = any((report and release['report_ref'] == report['id']) or
                                (release['status'] == 'trial' and release['prompt_version_id'] in version_ids) for release in history)
        tasks = []
        for run in runs:
            job = self.db.one('SELECT id,state,error FROM acceptance_jobs WHERE run_id=?', (run['id'],))
            if job and job['state'] not in ('completed', 'cancelled'):
                tasks.append({'kind': 'exam', 'run_id': run['id'], 'state': job['state'], 'error': job['error'],
                              'step': 'verify', 'page': 'review/' + run['id'] if job['state'] == 'waiting_human' else 'run/' + run['id']})
            if run['state'] not in ('completed', 'cancelled', 'failed'):
                tasks.append({'kind': 'run', 'run_id': run['id'], 'state': run['state'], 'error': run['error'],
                              'step': 'baseline' if baseline_only(run['snapshot']) else 'optimize', 'page': 'run/' + run['id']})
        prepared = bool(prompts and (project['contract'].get('goal') or protocol and protocol['goal']))
        criteria = bool(dev and manifest and not goal_pending and
                        (inspector["current"] if opted_in else protocol))
        if opted_in:
            criteria_note = ("任务草稿待确认或放弃。" if inspector["draft_hash"] else
                             f"专业契约 v{binding['version']} 已冻结，按该版本测评。" if criteria else
                             "专业契约已过期，请核对材料和目标后确认新版。")
        else:
            criteria_note = ("目标已变化，请确认并发布新协议；旧报告保留原目标" if goal_pending else
                             f"练习案例{dev}条；统一内容协议已发布" if criteria else
                             "请准备练习案例、冻结用途并发布统一评价协议；历史均分标准仍可查看")
        baseline_done = bool(criteria and latest and latest['baseline_detail_json'] not in ('', '{}'))
        optimized = bool(cycle and cycle['state'] == 'completed')
        no_candidate = optimized and not eligible
        steps = [
            {'key':'prepare', 'name':'说清要改什么', 'done':prepared, 'page':'materials',
             'why':'确定在用提示词、优化目标与适用场景。', 'then':'到第二步准备例子并确认判断标准。',
             'explain':f'已有{prompts}个提示词版本；目标已填写' if prepared else '需要在用提示词和明确目标', 'action':'填写目标与在用提示词'},
            {'key':'confirm_eval', 'name':'准备例子并确认怎么评', 'done':criteria, 'page':'evaluate',
             'why':'区分练习、比较和新验证来源，并冻结可执行的可用门槛。', 'then':'用相同标准看清原版问题。',
             'explain':criteria_note,
             'action':'准备例子与评价协议'},
            {'key':'baseline', 'name':'看清原版的问题', 'done':baseline_done, 'page':'baseline',
             'why':'按本轮标准测原版，保留实际输入、输出和未知项。', 'then':'确认问题后开始搜索改进版本。',
             'explain':'当前协议下的原版测评已完成' if baseline_done else '当前协议下尚无完整原版测评', 'action':'运行或查看原版测评'},
            {'key':'optimize', 'name':'自动找更好的版本', 'done':optimized, 'page':'optimize',
             'why':'根据开发证据修改并复测，固定比较集帮助选候选。', 'then':'锁定一个候选验证；没有值得保留的修改也可正常结束。',
             'explain':f'本轮搜索已完成，保留{len(eligible)}个候选' if optimized else '尚未完成本轮搜索', 'action':'开始或查看自动优化'},
            {'key':'verify', 'name':'用新例子验证', 'done':bool(report) or no_candidate or decision_done, 'page':'verify',
             'why':'用未参加改写和挑选的新来源检验一个锁定版本。', 'then':'查看证据和底线，决定是否使用。',
             'explain':'已有本轮独立报告' if report else '未独立验证，已另作使用安排' if decision_done else '没有待验证的改写，可直接保留原版' if no_candidate else '锁定候选后使用新的独立来源验证',
             'action':'查看独立报告' if report else '用新来源验证'},
            {'key':'decide', 'name':'决定是否使用', 'done':decision_done, 'page':'decide',
             'why':'区分使用安排与验证状态，明确采用、试用或维持原版。', 'then':'保留决定和证据；实际反馈进入下一轮开发。',
             'explain':'本轮使用决定已保存' if decision_done else '尚未记录本轮使用决定', 'action':'查看或作出使用决定'},
        ]
        current_step = next((step for step in steps if not step['done']), steps[-1])
        primary = tasks[0] if tasks else None
        if primary:
            current_step = next(step for step in steps if step['key'] == primary['step'])
            current_step['done'] = False
        actions = {'paused_budget':'增加额度并继续', 'paused_interrupted':'核对调用并继续',
                   'waiting_human':'进入人工评审' if primary and primary['kind'] == 'exam' else '查看结果并决定是否继续',
                   'running':'查看正在运行的任务', 'queued':'查看等待中的任务', 'stopping':'查看停止进度', 'cancelling':'查看停止进度'}
        context_hash = canonical_hash({'rubric':rubric_id, 'run':cycle['snapshot_hash'] if cycle else None,
                                       **({'inspector': inspector} if opted_in else {}),
                                       'goal_revision':project['contract'].get('goal_revision',0),
                                       'current_release':current['id'] if current else None,
                                       'revision':current['revision'] if current else None})
        return {'project':project, 'steps':steps, 'current':current_step['key'],
                'next_action':actions.get(primary['state'], '查看或继续任务') if primary else current_step['action'],
                'next_page':primary['page'] if primary else current_step['page'], 'active_task':primary,
                'outstanding_tasks':tasks, 'run_id':cycle['id'] if cycle else None,
                'report_id':report['id'] if report else None, 'protocol':protocol, 'rubric_id':rubric_id,
                'inspector_binding':binding, 'goal_confirmation_required':goal_pending,
                'has_eligible_candidates':bool(eligible), 'decision':dict(decision) if decision else None,
                'context_hash':context_hash, 'complete':all(step['done'] for step in steps)}

    def decide(self, pid, body):
        from .runs import RunService, ReleaseService
        from .domain import ProjectsService
        ProjectsService(self.db).ensure_active(pid)
        kind = body.get('decision')
        if kind not in ('keep_original', 'save_trial', 'adopt'):
            raise BizError('WORKFLOW_DECISION_INVALID', '请选择维持原版、保存试用或依据报告采用', status=422)
        with self.db.tx() as conn:
            conn.execute('BEGIN IMMEDIATE')
            run = RunService(self.db).get(body.get('run_id'))
            if run['project_id'] != pid or run['state'] != 'completed' or baseline_only(run['snapshot']):
                raise BizError('WORKFLOW_RUN_INVALID', '请选择本项目已完成的搜索运行', status=409)
            candidate = next((c for c in run['candidates'] if c['candidate_id'] == body.get('candidate_id')), None)
            ref = run['baseline_prompt_id'] if kind == 'keep_original' else candidate['prompt_version_id'] if candidate else ''
            report_ref = body.get('report_id') or '' if kind == 'adopt' else ''
            existing = conn.execute('SELECT * FROM workflow_decisions WHERE run_id=?', (run['id'],)).fetchone()
            if existing:
                if (existing['decision'], existing['candidate_ref'], existing['report_ref']) != (kind, ref, report_ref):
                    raise BizError('WORKFLOW_DECISION_LOCKED', '本轮决定已保存；请查看历史，需改变使用安排可在发布管理中另作记录', status=409)
                return {**dict(existing), 'idempotent':True}
            view = self.view(pid)
            if view['run_id'] != run['id'] or view['context_hash'] != body.get('context_hash'):
                raise BizError('WORKFLOW_CONTEXT_CHANGED', '当前协议、运行或使用版本已变化，请刷新后再决定', status=409)
            if view['goal_confirmation_required'] and kind != 'keep_original':
                raise BizError('GOAL_PROTOCOL_CONFIRMATION_REQUIRED', '目标已变化，请先确认新协议；旧结果仍可从历史查看', status=409)
            if view['active_task']:
                raise BizError('WORKFLOW_TASK_PENDING', '还有运行或独立评审未结束，请先完成或明确停止当前任务', status=409)
            release_ref = ''
            if kind != 'keep_original':
                if not candidate or candidate.get('decision') not in ('kept','retained_alt'):
                    raise BizError('WORKFLOW_CANDIDATE_INVALID', '本轮没有这个可供试用的候选，请保留原版或继续优化', status=422)
                if kind == 'adopt':
                    report = conn.execute('SELECT run_id,candidate_ref FROM acceptance_reports WHERE id=?', (report_ref,)).fetchone()
                    if not report or report['run_id'] != run['id'] or report['candidate_ref'] != ref:
                        raise BizError('REPORT_MISMATCH', '报告必须属于本轮运行和所选候选', status=409)
                release = ReleaseService(self.db)._adopt(pid, ref, report_ref,
                    'active' if kind == 'adopt' else 'trial', model_config=run['snapshot']['models']['generation'],
                    deduplicate=True)
                release_ref = release['id']
            record_id = new_id('choice')
            conn.execute('INSERT INTO workflow_decisions VALUES(?,?,?,?,?,?,?,?,?)',
                (record_id,pid,run['id'],kind,ref,report_ref,release_ref,view['context_hash'],now_iso()))
            return dict(conn.execute('SELECT * FROM workflow_decisions WHERE id=?', (record_id,)).fetchone())
