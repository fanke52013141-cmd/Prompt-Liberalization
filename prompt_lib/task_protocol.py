"""Bind the executable protocol and rubric content to each run."""
import json

from prompt_core.content_protocol import content_protocol, digest
from .core import BizError, canonical_hash


def binding(db, rubric_id, project_id=None):
    row = db.one('SELECT status,schema_json,project_id FROM rubrics WHERE id=?', (rubric_id,))
    if row is None:
        return None
    schema = json.loads(row['schema_json'])
    try:
        protocol = content_protocol(schema)
    except ValueError as exc:
        raise BizError('TASK_PROTOCOL_INVALID', str(exc), status=422) from exc
    if protocol is None:
        return None
    if project_id and row['project_id'] != project_id:
        raise BizError('TASK_PROTOCOL_PROJECT_MISMATCH', '评价协议不属于当前任务项目', status=422)
    if row['status'] != 'published':
        raise BizError('TASK_PROTOCOL_NOT_FROZEN', '请先发布评价协议和标准，再启动运行', status=422)
    return {'protocol': protocol, 'protocol_hash': digest(protocol), 'rubric_hash': digest(schema)}


def verify(db, snapshot):
    current = binding(db, snapshot['rubric_id'], snapshot.get('project_id'))
    if current != snapshot.get('task_protocol_binding'):
        raise BizError('TASK_PROTOCOL_CHANGED', '已冻结评价协议或标准内容发生变化，请恢复原版本或创建新运行', status=409)
    return current['protocol'] if current else None


def goal_requires_confirmation(db, project_id, rubric_id):
    """Only new work must confirm a goal change; frozen runs remain executable."""
    row = db.one('SELECT schema_json FROM rubrics WHERE id=? AND project_id=?', (rubric_id, project_id))
    if not row:
        return False
    schema = json.loads(row['schema_json'])
    if content_protocol(schema) is None:
        return False
    contract = json.loads(db.one('SELECT contract_json FROM projects WHERE id=?', (project_id,))[0])
    revision = contract.get('goal_revision', 0)
    bound = schema.get('goal_binding')
    # Existing protocols predate goal binding. Keep them usable until an actual
    # project-goal change is recorded; never rewrite their historical hash.
    return (revision != 0 if bound is None else
            bound != {'revision': revision, 'goal_hash': canonical_hash(contract.get('goal', ''))})


def require_current_goal(db, project_id, rubric_id):
    if goal_requires_confirmation(db, project_id, rubric_id):
        raise BizError('GOAL_PROTOCOL_CONFIRMATION_REQUIRED',
                       '优化目标已变化，请到第二步确认并发布新协议；旧运行和报告仍保留原目标。', status=409)
