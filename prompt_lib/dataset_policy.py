"""Content identity and immutable search-use history for dataset boundaries."""
import json

from .core import BizError, canonical_hash, now_iso


def material(conn, row):
    """Read protected material without replacing it with the cleared public view."""
    artifact = conn.execute("SELECT * FROM sealed_artifacts WHERE item_id=?", (row["id"],)).fetchone()
    if artifact:
        try:
            payload = json.loads(artifact["sealed_json"])
            expected = canonical_hash({"ri": payload["runtime_input"],
                                       "eo": payload["evaluation_only"], "case": row["case_id"]})
            valid = (artifact["project_id"] == row["project_id"] and
                     expected == artifact["sha256"] == row["content_hash"] and
                     payload.get("source_group_id", row["source_group_id"]) == row["source_group_id"])
        except (ValueError, TypeError, KeyError):
            valid = False
        if not valid:
            raise BizError("SEALED_ARTIFACT_INVALID",
                           "封存原文或来源校验失败，已停止操作且不会覆盖原记录；请从可信备份恢复，或补充新的独立材料。",
                           status=409)
        return payload
    return {"runtime_input": json.loads(row["runtime_input_json"]),
            "evaluation_only": json.loads(row["evaluation_only_json"]),
            "source_group_id": row["source_group_id"]}


def task_identity(conn, pid):
    row = conn.execute("SELECT contract_json FROM projects WHERE id=?", (pid,)).fetchone()
    contract = json.loads(row[0])
    return canonical_hash({"task_type": contract.get("task_type"),
                           "runtime_fields": sorted(f["name"] for f in contract.get("runtime_fields", []))})


def identity(conn, row):
    payload = material(conn, row)
    return {"task_hash": task_identity(conn, row["project_id"]),
            "input_hash": canonical_hash(payload["runtime_input"]),
            "reference_hash": canonical_hash(payload["evaluation_only"]),
            "source_group_id": row["source_group_id"]}


def bind_search_use(conn, pid, item_id, run_id, purpose):
    row = conn.execute("SELECT * FROM dataset_items WHERE project_id=? AND id=?", (pid, item_id)).fetchone()
    if row is None:
        raise BizError("DATA_SNAPSHOT_CHANGED", "案例不存在，请重新准备材料", status=409)
    values = identity(conn, row)
    conn.execute("INSERT OR IGNORE INTO dataset_exposures"
                 "(item_id,project_id,run_id,purpose,task_hash,input_hash,reference_hash,source_group_id,created_at) "
                 "VALUES(?,?,?,?,?,?,?,?,?)",
                 (item_id, pid, run_id, purpose, values["task_hash"], values["input_hash"],
                  values["reference_hash"], values["source_group_id"], now_iso()))


def backfill_search_uses(conn):
    """Old run bindings and trial outputs remain evidence of prior use after upgrade."""
    entries = []
    for run in conn.execute("SELECT id,project_id,snapshot_json FROM runs").fetchall():
        snapshot = json.loads(run["snapshot_json"])
        for purpose in ("dev", "select"):
            for item_id in snapshot.get("data", {}).get(purpose + "_item_ids", []):
                entries.append((run["project_id"], item_id, run["id"], purpose))
    for row in conn.execute("SELECT DISTINCT o.project_id,o.item_id,o.run_id FROM outputs o "
                            "LEFT JOIN runs r ON r.id=o.run_id WHERE r.id IS NULL").fetchall():
        entries.append((row["project_id"], row["item_id"], row["run_id"], "trial"))
    for job in conn.execute("SELECT run_id,project_id,manifest_json FROM acceptance_jobs").fetchall():
        for artifact in json.loads(job["manifest_json"]):
            entries.append((job["project_id"], artifact["item_id"], job["run_id"], "sealed_test"))
    # Old exams consumed every artifact in a source, although only one representative
    # appears in their manifest. Preserve that boundary for the unselected siblings too.
    for artifact in conn.execute("SELECT a.item_id,a.project_id FROM sealed_artifacts a WHERE access_state='consumed' "
                                 "AND NOT EXISTS (SELECT 1 FROM dataset_exposures e WHERE e.item_id=a.item_id "
                                 "AND e.purpose='sealed_test')").fetchall():
        prior = conn.execute("SELECT run_id FROM acceptance_jobs WHERE project_id=? ORDER BY created_at LIMIT 1",
                             (artifact["project_id"],)).fetchone()
        entries.append((artifact["project_id"], artifact["item_id"],
                        prior[0] if prior else "legacy_sealed:" + artifact["project_id"], "sealed_test"))
    for pid, item_id, rid, purpose in entries:
        if conn.execute("SELECT 1 FROM dataset_exposures WHERE item_id=? AND run_id=? AND purpose=?",
                        (item_id, rid, purpose)).fetchone():
            continue
        row = conn.execute("SELECT * FROM dataset_items WHERE project_id=? AND id=?", (pid, item_id)).fetchone()
        if row is None:
            continue
        try:
            bind_search_use(conn, pid, item_id, rid, purpose)
        except BizError:
            # Preserve the fact of use, without inventing the lost original input.
            conn.execute("INSERT OR IGNORE INTO dataset_exposures VALUES(?,?,?,?,?,?,?,?,?)",
                         (item_id, pid, rid, purpose, task_identity(conn, pid), "", "",
                          row["source_group_id"], now_iso()))


def require_independent(conn, pid, rows, purpose="sealed_test"):
    from .exam_families import explicitly_linked_projects
    linked=sorted(explicitly_linked_projects(conn,pid))
    placeholders=','.join('?' for _ in linked)
    for row in rows:
        value = identity(conn, row)
        uses = conn.execute(
            "SELECT purpose FROM dataset_exposures WHERE "
            f"(project_id IN ({placeholders}) AND (item_id=? OR source_group_id=?)) OR (task_hash=? AND input_hash=?)",
            (*linked, row["id"], row["source_group_id"], value["task_hash"], value["input_hash"])).fetchall()
        conflict = any(use["purpose"] != "select" or purpose == "sealed_test" for use in uses)
        if conflict:
            raise BizError("DATA_EXPOSURE_CONFLICT",
                           "这份材料或同源/同内容材料已绑定开发、比较或试运行，不能作为新的独立验证材料；请补充新来源。",
                           field_errors={"case_ids": [row["case_id"]]}, status=409)


def validate_partition(conn, pid, rows):
    groups, inputs = {}, {}
    for row in rows:
        value = identity(conn, row)
        if conn.execute("SELECT 1 FROM sealed_artifacts WHERE item_id=? AND access_state='consumed'",
                        (row['id'],)).fetchone():
            # Closed exam history does not participate in an active partition.
            # It remains hash-checked above and independently disqualifies new exams.
            continue
        groups.setdefault(row["source_group_id"], set()).add(row["split"])
        inputs.setdefault(value["input_hash"], set()).add(row["split"])
    leaked = {key: sorted(value) for key, value in groups.items() if len(value) > 1}
    if leaked:
        raise BizError("DATA_SPLIT_LEAKAGE", "同一来源的例子不能跨找问题、比较和独立验证集合。",
                       field_errors={"leaked_groups": leaked}, status=422)
    if any(len(splits) > 1 for splits in inputs.values()):
        raise BizError("DATA_CONTENT_OVERLAP", "发现相同输入被分到不同用途；修改案例编号或来源名称不能使它成为新证据。",
                       status=409)
    for split in ("select", "sealed_test"):
        eligible = [row for row in rows if row["split"] == split]
        if split == "sealed_test":
            # Previously bound artifacts remain immutable history, not new evidence.
            eligible = [row for row in eligible if not conn.execute(
                "SELECT 1 FROM sealed_artifacts WHERE item_id=? AND access_state='consumed'",
                (row["id"],)).fetchone()]
        require_independent(conn, pid, eligible, split)
