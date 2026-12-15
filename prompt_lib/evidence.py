"""Server-side qualification and evidence scope for one sealed examination.

An observed gain is not proof about business traffic. A model/endpoint name or
an imported case id is never a substitute for a frozen provider/source record.
"""
import json
import math

from .core import BizError, canonical_hash

NOTES = {
    'demo': '使用模拟模型，只能检查流程或试用，不能证明业务改善。',
    'synthetic': '含合成材料，结果仅适用于本次试验，不能证明业务改善。',
    'unconfirmed': '来源、执行配置或历史凭据不完整，不能据此正式采用。',
    'business': '依据显式标记为真实的材料和已冻结的非模拟连接，仅适用于本次验证范围。',
}
ROLES = ('generation', 'optimizer', 'evaluation')


def _rows(db, pid, ids):
    rows = [db.one('SELECT * FROM dataset_items WHERE project_id=? AND id=?', (pid, iid))
            for iid in sorted(set(ids))]
    if any(row is None for row in rows):
        raise BizError('EXAM_BINDING_CHANGED', '材料与考试记录不一致。', status=409)
    return rows


def _development_rows(db, pid, snapshot):
    data = snapshot.get('data') or {}
    return _rows(db, pid, data.get('dev_item_ids', []) + data.get('select_item_ids', []))


def check_judge(db, pid, snapshot):
    """No model requests. Call before spending a slot and before any resumed exam."""
    from .judge_binding import admitted_for, severe_admitted_for
    source = snapshot.get('acceptance', {}).get('evaluation_source', 'model')
    if source == 'human':
        return
    if source != 'model':
        raise BizError('EXAM_SOURCE_INVALID', '请选择人工盲评或已准入的模型评价。', status=422)
    judge = db.one('SELECT * FROM judges WHERE id=? AND project_id=?', (snapshot.get('judge_id'), pid))
    config = snapshot['models']['evaluation']
    if judge and judge['status'] == 'stale':
        raise BizError('JUDGE_STALE', '评价器已失效，请重新校准或改用人工盲评。', status=422)
    if not admitted_for(db, judge, snapshot['rubric_id'], config):
        raise BizError('JUDGE_NOT_ADMITTED', '模型评价未通过当前标准和配置的校准，请先校准或新建人工盲评运行。', status=422)
    if config.get('metric') or not severe_admitted_for(db, judge, snapshot['rubric_id'], config):
        raise BizError('SEVERE_JUDGE_NOT_ADMITTED', '严重风险尚无有效的独立审计，请先完成审计或新建人工盲评运行。', status=422)


def preflight_exam(db, run, items):
    """Invoked *inside* the binding transaction; a rejection exposes no cases."""
    from .engine import get_connection
    snapshot, pid = run['snapshot'], run['project_id']
    source = snapshot.get('acceptance', {}).get('evaluation_source', 'model')
    if source == 'demo':
        rows = _development_rows(db, pid, snapshot) + list(items)
        if (not items or any(row['origin'] != 'synthetic' for row in rows)
                or any(snapshot['models'][role].get('connection_snapshot', {}).get('provider') != 'mock'
                       for role in ROLES)):
            raise BizError('EXAM_DEMO_ONLY', '离线演练仅允许全部使用模拟模型和显式合成材料。', status=422)
    else:
        check_judge(db, pid, snapshot)
    for role in (('generation',) if source == 'human' else ('generation', 'evaluation')):
        config = snapshot['models'][role]
        connection = get_connection(config)
        if (not config.get('connection_snapshot') or connection.get('provider') not in ('mock', 'openai_compat')
                or (connection['provider'] == 'openai_compat' and not connection.get('base_url'))):
            raise BizError('EXAM_CONNECTION_INVALID', '请先核对冻结的生成和评价连接。', status=422)


def prompt_hash(prompt):
    return canonical_hash({'body': prompt['body'], 'frozen': prompt['frozen_segments'],
                           'variables': prompt['variables'], 'params': prompt['params']})


def bound_rows(db, job):
    ids = json.loads(job['binding_json']).get('batch_item_ids', [])
    return _rows(db, job['project_id'], ids)


def provenance(db, job, snapshot):
    """Bind the whole selected batch (including non-sampled rows), not just winners."""
    from .dataset_policy import evidence_partition, source_assured
    pid = job['project_id']
    rows = bound_rows(db, job)
    development = _development_rows(db, pid, snapshot)
    all_rows = rows + development
    partition = evidence_partition(db._conn, pid, rows)
    groups = partition['groups']
    manifest = json.loads(job['manifest_json'])
    representatives = [groups.get(entry['item_id']) for entry in manifest]
    if (canonical_hash(manifest) != job['manifest_hash'] or not rows
            or len(rows) != job['artifact_total'] or len(manifest) != partition['group_n']
            or None in representatives or len(set(representatives)) != len(manifest)):
        raise BizError('EXAM_MANIFEST_INVALID', '独立来源与代表题不一致，不能生成或采用报告。', status=409)
    providers = {}
    for role in ROLES:
        config = snapshot['models'].get(role, {})
        connection = config.get('connection_snapshot') or {}
        providers[role] = connection.get('provider') if (
            connection.get('id') == config.get('connection_id') and config.get('model')
            and (connection.get('provider') == 'mock' or connection.get('base_url'))) else None
    source_records = [
        [row['id'], row['content_hash'], row['source_group_id'], source_assured(row),
         row['origin'], bool(dict(row).get('origin_declared')), groups.get(row['id'])]
        for row in all_rows
    ]
    synthetic_n = sum(row['origin'] == 'synthetic' for row in all_rows)
    confirmed = (partition['all_sources_assured'] and bool(development)
                 and all(rec[3] and rec[4] == 'real' and rec[5] for rec in source_records))
    if 'mock' in providers.values():
        grade = 'demo'
    elif synthetic_n:
        grade = 'synthetic'
    elif not confirmed or any(value != 'openai_compat' for value in providers.values()):
        grade = 'unconfirmed'
    else:
        grade = 'business'
    return {'version': 1, 'grade': grade, 'note': NOTES[grade], 'providers': providers,
            'synthetic_n': synthetic_n, 'declared_real_sources': bool(confirmed),
            'unconfirmed_n': partition['unconfirmed_n'], 'duplicate_n': partition['duplicate_n'],
            'group_n': partition['group_n'], 'batch_n': len(rows), 'development_n': len(development),
            'source_hash': canonical_hash(source_records), 'manifest_hash': job['manifest_hash'],
            'snapshot_hash': canonical_hash(snapshot), 'binding_hash': canonical_hash(json.loads(job['binding_json']))}


def grade_for(stats):
    proof = stats.get('provenance') or {}
    grade = proof.get('grade') if isinstance(proof, dict) and proof.get('version') == 1 else None
    return grade if isinstance(grade, str) and grade in NOTES else 'unconfirmed'


def require_business_proof(db, report, execution, candidate):
    """Re-check under the release transaction. Legacy rows are readable, never promoted."""
    stats = json.loads(report['stats_json'])
    job = db.one('SELECT * FROM acceptance_jobs WHERE id=? AND run_id=? AND project_id=?',
                 (report['acceptance_id'], report['run_id'], report['project_id']))
    denied = BizError('REPORT_EVIDENCE_UNVERIFIED', '仅真实来源、非模拟执行且证据完整的独立报告可正式采用。', status=422)
    if (grade_for(stats) != 'business' or not job or job['state'] != 'completed'
            or job['report_id'] != report['id'] or job['candidate_ref'] != report['candidate_ref']
            or report['candidate_hash'] != prompt_hash(candidate)
            or report['candidate_ref'] == report['baseline_ref']
            or execution.get('prompt', {}).get('baseline_id') != report['baseline_ref']):
        raise denied
    binding = json.loads(job['binding_json'])
    evaluator = stats.get('evaluator_evidence') or {}
    expected_outcome = {'decision': report['decision'], 'gates_hash': canonical_hash(json.loads(report['gates_json'])),
                        'policy_hash': report['policy_hash'], 'eligibility': report['eligibility'],
                        'evidence_status': report['evidence_status']}
    baseline = db.one('SELECT * FROM prompt_versions WHERE id=? AND project_id=?',
                      (report['baseline_ref'], report['project_id']))
    from .domain import PromptService
    if (not baseline or prompt_hash(PromptService._row(baseline)) != report['baseline_hash']
            or baseline['hash'] != report['baseline_hash']
            or stats.get('outcome_binding') != expected_outcome
            or binding.get('snapshot_hash') != canonical_hash(execution)
            or binding.get('candidate_hash') != report['candidate_hash']
            or binding.get('baseline_hash') != report['baseline_hash']
            or evaluator.get('source') != execution.get('acceptance', {}).get('evaluation_source', 'model')
            or evaluator.get('score_admitted') is not True or evaluator.get('severe_admitted') is not True
            or stats.get('provenance') != provenance(db, job, execution)
            or not db.one("SELECT 1 FROM audit_log WHERE action='acceptance.complete' AND target=? AND payload_hash=?",
                          (report['id'], canonical_hash(stats)))):
        raise denied


def execution_export(db, report, candidate):
    """Whitelist actual generation keys; never return the raw execution snapshot."""
    row = db.one('SELECT snapshot_json,snapshot_hash FROM runs WHERE id=? AND project_id=?',
                 (report['run_id'], report['project_id']))
    if not row:
        return {'available': False}
    snapshot = json.loads(row['snapshot_json'])
    proof = report['stats'].get('provenance') or {}
    if (not isinstance(proof, dict) or canonical_hash(snapshot) != row['snapshot_hash']
            or proof.get('snapshot_hash') != row['snapshot_hash']
            or candidate['hash'] != prompt_hash(candidate)):
        return {'available': False}
    config = snapshot['models']['generation']
    params = {'max_tokens': 2048, **candidate['params'], **(config.get('params') or {})}
    params = {k: v for k, v in params.items() if k in ('max_tokens', 'seed', 'temperature', 'top_p')
              and (type(v) is int or type(v) is float and math.isfinite(v))}
    return {'available': True, 'model': config.get('model'),
            'provider': config.get('connection_snapshot', {}).get('provider'),
            'params': params, 'snapshot_hash': row['snapshot_hash']}
