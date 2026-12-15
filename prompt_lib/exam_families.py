"""Persistent conservative task families and irreversible exam-budget slots."""
import math

from .core import now_iso, BizError, canonical_hash, new_id


def root(conn, family):
    seen=set()
    while family not in seen:
        seen.add(family)
        row=conn.execute('SELECT parent_id FROM exam_family_links WHERE child_id=?',(family,)).fetchone()
        if not row:
            return family
        family=row[0]
    raise BizError('EXAM_FAMILY_INVALID','检验族关联出现循环，请核查数据',status=409)


def members(conn, family):
    return {row[0] for row in conn.execute('SELECT family_id FROM exam_family_members') if root(conn,row[0])==family} | {family}


def ceiling(conn,family):
    families=members(conn,family)
    indices=[row[1] for row in conn.execute('SELECT family_id,slot_index FROM exam_family_slots') if row[0] in families]
    floors=[row[1] for row in conn.execute('SELECT child_id,budget_floor FROM exam_family_links') if row[0] in families]
    return max([0,*indices,*floors])


def explicitly_linked_projects(conn,pid):
    """Share source identifiers only after an explicit same-business union."""
    row=conn.execute('SELECT family_id FROM exam_family_members WHERE project_id=?',(pid,)).fetchone()
    if not row:
        return {pid}
    families=members(conn,root(conn,row[0]))
    if not any(row[0] in families for row in conn.execute('SELECT child_id FROM exam_family_links')):
        return {pid}
    return {row[0] for row in conn.execute('SELECT project_id,family_id FROM exam_family_members') if row[1] in families}


def family_for(conn, pid):
    existing=conn.execute('SELECT family_id FROM exam_family_members WHERE project_id=?',(pid,)).fetchone()
    if existing:
        return root(conn,existing[0])
    from .dataset_policy import task_identity
    family='task_'+task_identity(conn,pid)
    conn.execute('INSERT INTO exam_family_members VALUES(?,?,?)',(pid,family,now_iso()))
    return root(conn,family)


def backfill(conn):
    # Do not rewrite historical reports, bindings or thresholds. Old attempts
    # still spend future budget, including cancelled and interrupted jobs.
    for project in conn.execute('SELECT id FROM projects ORDER BY created_at,id').fetchall():
        family_for(conn,project[0])
    for job in conn.execute('SELECT id,project_id,family_index FROM acceptance_jobs ORDER BY created_at,id').fetchall():
        if conn.execute('SELECT 1 FROM exam_family_slots WHERE job_id=?',(job['id'],)).fetchone():
            continue
        family=family_for(conn,job['project_id'])
        last=conn.execute('SELECT COALESCE(MAX(slot_index),0) FROM exam_family_slots WHERE family_id=?',(family,)).fetchone()[0]
        index=max(last+1,job['family_index'])
        conn.execute('INSERT INTO exam_family_slots VALUES(?,?,?,?,?)',(job['id'],family,index,job['project_id'],now_iso()))


def allocate(conn, pid, job_id):
    family=family_for(conn,pid)
    # The merge-time floor already burns each former family's spent budget.
    # Increment it once, without renumbering immutable historical slots.
    index=ceiling(conn,family)+1
    conn.execute('INSERT INTO exam_family_slots VALUES(?,?,?,?,?)',(job_id,family,index,pid,now_iso()))
    return family,index


def _next_sequence(conn, family):
    """Read-only planning estimate using the allocation ceiling, not report count."""
    from prompt_core.statistics import exact_mcnemar
    index = ceiling(conn, family) + 1
    alpha = math.ldexp(0.05, -index)
    minimum = 1 if alpha > 0 else None
    while minimum is not None and exact_mcnemar(minimum, 0) >= alpha:
        minimum += 1
    return {'family_index': index, 'alpha_threshold': alpha, 'min_all_wins': minimum}


def view(db,pid):
    row=db.one('SELECT family_id FROM exam_family_members WHERE project_id=?',(pid,))
    if not row:
        raise BizError('NOT_FOUND','项目检验族不存在',status=404)
    family=root(db._conn,row[0]);all_members=members(db._conn,family)
    slots=[dict(row) for row in db.query('SELECT family_id,slot_index FROM exam_family_slots') if row['family_id'] in all_members]
    return {'family_id':family,'projects':[row[0] for row in db.query('SELECT project_id,family_id FROM exam_family_members') if row[1] in all_members],
            'next_sequence':_next_sequence(db._conn,family),
            'spent_attempts':len(slots),'context_hash':canonical_hash({'family':family,'members':sorted(all_members),'slots':slots}),
            'note':'同一业务的不同字段结构可手动关联；关联不可拆分，不追溯改变旧报告的统计保证。'}


def link(db,pid,body):
    from .domain import ProjectsService
    if body.get('confirm_same_task') is not True or not isinstance(body.get('reason'),str) or not body['reason'].strip() or len(body['reason'])>2000:
        raise BizError('EXAM_FAMILY_CONFIRM_REQUIRED','请确认两个项目属于同一业务并填写关联依据',status=422)
    with db.tx() as conn:
        conn.execute('BEGIN IMMEDIATE')
        ProjectsService(db).ensure_active(pid)
        ProjectsService(db).get(body.get('other_project_id'))
        current=view(db,pid);other=view(db,body['other_project_id'])
        if current['context_hash']!=body.get('context_hash') or other['context_hash']!=body.get('other_context_hash'):
            raise BizError('EXAM_FAMILY_CHANGED','检验族或已用次数已变化，请刷新后确认',status=409)
        if current['family_id']==other['family_id']:
            return {**current,'idempotent':True}
        child,parent=sorted([current['family_id'],other['family_id']],reverse=True)
        floor=ceiling(conn,child)+ceiling(conn,parent)
        conn.execute('INSERT INTO exam_family_links(child_id,parent_id,reason,created_at,budget_floor) VALUES(?,?,?,?,?)',
                     (child,parent,body['reason'].strip(),now_iso(),floor))
        conn.execute('INSERT INTO audit_log VALUES(?,?,?,?,?,?)',(new_id('aud'),'user','exam_family.link',pid,
                     canonical_hash({'child':child,'parent':parent,'reason':body['reason']}),now_iso()))
        return view(db,pid)
