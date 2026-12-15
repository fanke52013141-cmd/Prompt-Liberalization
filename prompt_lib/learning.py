"""Explicit, atomic copies of closed exam evidence into a development workflow."""
import json

from .core import BizError, canonical_hash, new_id, now_iso
from .db import get_db
from .dataset_policy import material, bind_search_use


class LearningService:
    def __init__(self, db=None):
        self.db = db or get_db()

    def context(self, pid, report_id):
        report=self.db.one('SELECT * FROM acceptance_reports WHERE id=? AND project_id=?',(report_id,pid))
        if not report:
            raise BizError('NOT_FOUND','报告不属于当前项目',status=404)
        job=self.db.one('SELECT * FROM acceptance_jobs WHERE id=? AND project_id=?',(report['acceptance_id'],pid))
        if not job or job['state']!='completed' or job['report_id']!=report_id or job['run_id']!=report['run_id']:
            raise BizError('LEARNING_NOT_READY','只有已结束并生成报告的考试才能转入开发；进行中的盲评仍受保护',status=409)
        manifest=json.loads(job['manifest_json'])
        if canonical_hash(manifest)!=job['manifest_hash']:
            raise BizError('EXAM_MANIFEST_INVALID','考试清单校验失败',status=409)
        rows=[]
        for artifact in manifest:
            row=self.db.one('SELECT * FROM dataset_items WHERE id=? AND project_id=?',(artifact['item_id'],pid))
            if not row:
                raise BizError('SEALED_ARTIFACT_INVALID','原材料记录缺失',status=409)
            payload=material(self.db._conn,row)
            if payload['runtime_input']!=artifact['runtime_input'] or row['content_hash']!=artifact['sha256']:
                raise BizError('SEALED_ARTIFACT_INVALID','原材料与已绑定考试不一致',status=409)
            rows.append((row,payload))
        context_hash=canonical_hash({'report':report_id,'job':job['id'],'manifest':job['manifest_hash'],
                                     'binding':json.loads(job['binding_json'])})
        return report,job,rows,context_hash

    def view(self,pid,report_id):
        report,job,rows,context_hash=self.context(pid,report_id)
        items=[]
        for row,payload in rows:
            transfer=self.db.one('SELECT * FROM learning_transfers WHERE report_id=? AND original_item_id=?',
                                  (report_id,row['id']))
            outputs=self.db.query('SELECT id,text,status,prompt_version_id FROM outputs WHERE run_id=? AND item_id=?',
                                  (report['run_id'],row['id']))
            allowed={report['baseline_ref'],report['candidate_ref']}
            items.append({'item_id':row['id'],'case_id':row['case_id'],'source_group_id':row['source_group_id'],
                          'runtime_input':payload['runtime_input'],
                          'outputs':[{'text':out['text'],'status':out['status'],
                                      'role':'candidate' if out['prompt_version_id']==report['candidate_ref'] else 'baseline'}
                                     for out in outputs if out['prompt_version_id'] in allowed],
                          'transfer':dict(transfer) if transfer else None})
        return {'report_id':report_id,'context_hash':context_hash,'items':items,
                'note':'这是已结束考试的学习视图。确认后另建练习副本并保存原意见；原制品和报告不改写，这些来源不能再做新验证。'}

    def transfer(self,pid,report_id,body):
        from .domain import ProjectsService
        ProjectsService(self.db).ensure_active(pid)
        if body.get('confirm_development_use') is not True:
            raise BizError('LEARNING_CONFIRM_REQUIRED','请明确确认用于开发，并保留永久失去新验证资格的标记',status=422)
        problem,expected=body.get('problem'),body.get('expected')
        if any(not isinstance(value,str) or not value.strip() or len(value)>4000 for value in (problem,expected)):
            raise BizError('LEARNING_FEEDBACK_REQUIRED','请填写观察到的问题与期望表现（各不超过4000字）',status=422)
        with self.db.tx() as conn:
            conn.execute('BEGIN IMMEDIATE')
            report,job,rows,context_hash=self.context(pid,report_id)
            if context_hash!=body.get('context_hash'):
                raise BizError('LEARNING_CONTEXT_CHANGED','学习材料已变化，请重新加载后确认',status=409)
            selected=next(((row,payload) for row,payload in rows if row['id']==body.get('item_id')),None)
            if selected is None:
                raise BizError('LEARNING_ITEM_INVALID','该案例不在本报告绑定的考试清单中',status=409)
            original,payload=selected
            fingerprint=canonical_hash({'context':context_hash,'item':original['id'],'problem':problem,'expected':expected})
            existing=conn.execute('SELECT * FROM learning_transfers WHERE report_id=? AND original_item_id=?',
                                  (report_id,original['id'])).fetchone()
            if existing:
                if existing['payload_hash']!=fingerprint:
                    raise BizError('LEARNING_ALREADY_TRANSFERRED','这份材料已转入开发；请在专家意见中另记补充，不覆盖原确认',status=409)
                return {**dict(existing),'idempotent':True}
            iid,vid,fid,tid=new_id('item'),new_id('dsv'),new_id('fbk'),new_id('learn')
            case_id='learn_'+canonical_hash({'report':report_id,'original':original['id']})[:24]
            version=conn.execute('SELECT COALESCE(MAX(version_no),0)+1 FROM dataset_versions WHERE project_id=?',(pid,)).fetchone()[0]
            timestamp=now_iso()
            content_hash=canonical_hash({'ri':payload['runtime_input'],'eo':payload['evaluation_only'],'case':case_id})
            conn.execute('INSERT INTO dataset_versions(id,project_id,version_no,note,snapshot_json,hash,created_at) VALUES(?,?,?,?,?,?,?)',
                         (vid,pid,version,'已结束验收材料转入开发',json.dumps({'item_ids':[iid],'report_id':report_id,'original_item_id':original['id']}),content_hash,timestamp))
            conn.execute("INSERT INTO dataset_items(id,project_id,case_id,source_group_id,origin,runtime_input_json,evaluation_only_json,split,scene_tags,content_hash,version_id,created_at,source_assurance,origin_declared) VALUES(?,?,?,?,?,?,?,'dev',?,?,?,?,?,?)",
                         (iid,pid,case_id,original['source_group_id'],original['origin'],json.dumps(payload['runtime_input'],ensure_ascii=False),
                          json.dumps(payload['evaluation_only'],ensure_ascii=False),original['scene_tags'],content_hash,vid,timestamp,original['source_assurance'],original['origin_declared']))
            conn.execute("INSERT INTO expert_feedback(id,project_id,item_id,problem,expected,severity,status,source,remark,created_at,updated_at) VALUES(?,?,?,?,?,'normal','pending','acceptance_learning',?,?,?)",
                         (fid,pid,iid,problem,expected,'原验收报告 '+report_id+'；原案例 '+original['id']+'；用户确认的观察，不自动证明根因',timestamp,timestamp))
            bind_search_use(conn,pid,iid,'learning:'+report_id,'learning')
            conn.execute('INSERT INTO learning_transfers VALUES(?,?,?,?,?,?,?,?)',
                         (tid,pid,report_id,original['id'],iid,fid,fingerprint,timestamp))
            conn.execute('INSERT INTO audit_log(id,actor,action,target,payload_hash,created_at) VALUES(?,?,?,?,?,?)',
                         (new_id('aud'),'user','acceptance.learning_transfer',tid,fingerprint,timestamp))
            return dict(conn.execute('SELECT * FROM learning_transfers WHERE id=?',(tid,)).fetchone())
