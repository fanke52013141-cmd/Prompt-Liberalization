"""Atomically bind sealed artifacts before any acceptance model request."""
import json
import math
import random

from .core import BizError, canonical_hash, new_id, now_iso


def bind_exam(db, run, baseline, candidate, contract, batch_item_ids=None):
    if batch_item_ids is not None and (not isinstance(batch_item_ids,list) or not batch_item_ids or
            any(not isinstance(i,str) for i in batch_item_ids) or len(set(batch_item_ids)) != len(batch_item_ids)):
        raise BizError('EXAM_BATCH_INVALID', '请明确选择本批次成员，不能为空或重复', status=422)
    binding = {"snapshot_hash": run["snapshot_hash"], "baseline_hash": baseline["hash"],
               "candidate_hash": candidate["hash"]}
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        from .inspector import Inspector
        existing = conn.execute("SELECT * FROM acceptance_jobs WHERE run_id=? AND candidate_ref=?",
                                (run["id"], candidate["id"])).fetchone()
        # Resuming cannot spend another exposure slot or select any new case.
        # Do not strand an in-progress blind review when the next draft opens.
        _, brief = Inspector(db).bind(
            run["project_id"], run["snapshot"], verify=True, budget=run.get("budget"),
            batch_item_ids=batch_item_ids, resume=existing is not None,
            frozen_exam=json.loads(existing["contract_json"]) if existing else None)
        if brief is not None:
            contract = dict(contract, inspector_brief=brief)
        if existing:
            stored_binding = json.loads(existing['binding_json'])
            if 'batch_item_ids' in stored_binding:
                binding['batch_item_ids'] = stored_binding['batch_item_ids']
            if batch_item_ids is not None and sorted(batch_item_ids) != stored_binding.get('batch_item_ids'):
                raise BizError('EXAM_BATCH_LOCKED', '考试已绑定原批次，恢复时不能更换成员', status=409)
            if existing['family_index']:
                binding['test_sequence'] = {'family_index': existing['family_index'],
                                            'alpha_threshold': math.ldexp(0.05, -existing['family_index']),
                                            'family_alpha': 0.05}
                if 'family_id' in stored_binding.get('test_sequence',{}):
                    slot=conn.execute('SELECT family_id,slot_index FROM exam_family_slots WHERE job_id=?',(existing['id'],)).fetchone()
                    if not slot or slot['slot_index'] != existing['family_index'] or slot['family_id'] != stored_binding['test_sequence']['family_id']:
                        raise BizError('EXAM_BINDING_CHANGED','持久检验族记录与考试绑定不一致',status=409)
                    binding['test_sequence']['family_id']=slot['family_id']
                if existing['alpha_threshold'] != binding['test_sequence']['alpha_threshold']:
                    raise BizError("EXAM_BINDING_CHANGED", "本轮检验阈值与已绑定序号不一致，不能恢复", status=409)
            if json.loads(existing["binding_json"]) != binding:
                raise BizError("EXAM_BINDING_CHANGED", "考试版本或配置改变，不能恢复", status=409)
            manifest = json.loads(existing["manifest_json"])
            if canonical_hash(manifest) != existing["manifest_hash"]:
                raise BizError("EXAM_MANIFEST_INVALID", "考试清单校验失败", status=409)
            from .evidence import bound_rows, preflight_exam
            preflight_exam(db, run, bound_rows(db, existing))
            return dict(existing)
        if batch_item_ids is None:
            raise BizError('EXAM_BATCH_REQUIRED', '新考试必须明确选择来源；请到第五步选择本批次成员', status=422)
        rows = conn.execute("SELECT * FROM sealed_artifacts WHERE project_id=? AND access_state='sealed'",
                            (run["project_id"],)).fetchall()
        if batch_item_ids is not None:
            selected = set(batch_item_ids)
            if not selected <= {row['item_id'] for row in rows}:
                prior = conn.execute('SELECT id,candidate_ref FROM acceptance_reports WHERE project_id=? ORDER BY created_at DESC LIMIT 1',
                                     (run['project_id'],)).fetchone()
                raise BizError('EXAM_BATCH_INVALID', '批次包含非本项目、未封存或已消费的材料',
                               field_errors={'bound_report':prior['id'],'bound_candidate':prior['candidate_ref']} if prior else {}, status=409)
            from .dataset_policy import evidence_partition
            open_items = conn.execute(
                "SELECT i.* FROM dataset_items i JOIN sealed_artifacts a ON a.item_id=i.id "
                "WHERE i.project_id=? AND a.project_id=i.project_id AND a.access_state='sealed'",
                (run["project_id"],)).fetchall()
            if len(open_items) != len(rows) or any(item["split"] != "sealed_test" for item in open_items):
                raise BizError("SEALED_ARTIFACT_INVALID", "封存材料缺少有效来源或用途，请核查数据。", status=409)
            sources = evidence_partition(conn, run["project_id"], open_items)["groups"]
            selected_sources = {sources[i] for i in selected}
            if any(sources[row['item_id']] in selected_sources and row['item_id'] not in selected for row in rows):
                raise BizError('EXAM_BATCH_SOURCE_INCOMPLETE', '同源封存材料必须整体绑定，不能将同一来源留到下一批', status=409)
            rows = [row for row in rows if row['item_id'] in selected]
            binding['batch_item_ids'] = sorted(selected)
        if not rows:
            prior = conn.execute("SELECT id,candidate_ref FROM acceptance_reports WHERE project_id=? "
                                 "ORDER BY created_at DESC LIMIT 1", (run["project_id"],)).fetchone()
            raise BizError("TEST_ALREADY_CONSUMED", "封存考题不存在或已绑定；请补充新来源、冻结后启动下一轮。",
                           field_errors={"bound_report": prior["id"], "bound_candidate": prior["candidate_ref"]}
                           if prior else {}, status=409)
        from .dataset_policy import material, require_independent
        items = [conn.execute("SELECT * FROM dataset_items WHERE id=? AND project_id=?",
                              (row["item_id"], run["project_id"])).fetchone() for row in rows]
        if any(item is None for item in items):
            raise BizError("SEALED_ARTIFACT_INVALID", "封存材料缺少来源记录，请核查数据后继续", status=409)
        require_independent(conn, run["project_id"], items)
        from .evidence import preflight_exam
        preflight_exam(db, run, items)
        groups = {}
        for row, item in zip(rows, items):
            payload = material(conn, item)
            if not payload.get("source_group_id"):
                source = conn.execute("SELECT source_group_id FROM dataset_items WHERE id=?", (row["item_id"],)).fetchone()
                payload["source_group_id"] = source[0] if source else None
            artifact = {**payload, "item_id": row["item_id"], "sha256": row["sha256"]}
            groups.setdefault(sources[row["item_id"]], []).append(artifact)
        rng = random.Random(run["snapshot"].get("seed", 20260927))
        manifest = [rng.choice(sorted(group, key=lambda item: item["item_id"]))
                    for _, group in sorted(groups.items())]
        # Every bound attempt spends a slot, including interrupted or cancelled exams.
        # Historical pre-sequence exams also count; reopening a project cannot reset it.
        from .exam_families import allocate
        job_id = new_id('acc')
        family_id,family_index=allocate(conn,run['project_id'],job_id)
        alpha_threshold = math.ldexp(0.05, -family_index)
        binding['test_sequence'] = {'family_index': family_index, 'alpha_threshold': alpha_threshold,
                                    'family_alpha': 0.05, 'family_id':family_id}
        rubric = conn.execute("SELECT schema_json FROM rubrics WHERE id=? AND project_id=?",
                              (run["snapshot"]["rubric_id"], run["project_id"])).fetchone()
        if rubric is None:
            raise BizError("EXAM_RUBRIC_INVALID", "考试标准不属于当前项目", status=409)
        conn.execute("INSERT INTO acceptance_jobs(id,run_id,project_id,candidate_ref,binding_json,"
                     "manifest_json,manifest_hash,contract_json,artifact_total,created_at,rubric_json,family_index,alpha_threshold) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (job_id, run["id"], run["project_id"], candidate["id"], json.dumps(binding),
                      json.dumps(manifest, ensure_ascii=False), canonical_hash(manifest),
                      json.dumps(contract, ensure_ascii=False), len(rows), now_iso(), rubric[0], family_index, alpha_threshold))
        from .dataset_policy import bind_search_use
        for item in items:
            bind_search_use(conn, run["project_id"], item["id"], run["id"], "sealed_test")
        conn.executemany("UPDATE sealed_artifacts SET access_state='consumed' WHERE item_id=? AND project_id=? AND access_state='sealed'",
                         [(row['item_id'],run['project_id']) for row in rows])
        conn.execute("INSERT INTO audit_log(id,actor,action,target,payload_hash,created_at) VALUES(?,?,?,?,?,?)",
                     (new_id("aud"), "system", "acceptance.bound", job_id, canonical_hash(binding), now_iso()))
        return dict(conn.execute("SELECT * FROM acceptance_jobs WHERE id=?", (job_id,)).fetchone())
