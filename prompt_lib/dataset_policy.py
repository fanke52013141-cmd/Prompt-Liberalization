"""Content identity and immutable search-use history for dataset boundaries."""
import json
import unicodedata

from .core import BizError, canonical_hash, now_iso


UNKNOWN_SOURCE = "__source_unconfirmed__"


def _text(value):
    # Formatting differences, including full-width forms and paste artifacts,
    # must not create new evidence. Keep case, digits and operators significant.
    value = unicodedata.normalize("NFKC", value)
    return " ".join("".join(c for c in value if unicodedata.category(c) != "Cf").split())


def _normalize(value, near=False):
    if isinstance(value, dict):
        return {k: _normalize(v, near) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v, near) for v in value]
    if not isinstance(value, str):
        return value
    value = _text(value)
    if not near:
        return value
    # This is a review signal, NOT permission to silently merge e.g. code or
    # decimal numbers. Do not erase the whole value for punctuation-only tasks.
    return "".join(c for c in value.casefold()
                   if not c.isspace() and not unicodedata.category(c).startswith("P")) or value


def source_name_value(value):
    """Return a cleaned user label, '' for missing, or None for an invalid declaration."""
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    normalized = _text(text).casefold()
    if normalized in ("", "unknown", "unknown_source", "未确认", "未核对", "未知来源", "来源未知", "未知", "null"):
        return ""
    if normalized == UNKNOWN_SOURCE:
        return None
    return text


def source_assured(row):
    """An explicit source declaration, not a claim of real-world authenticity."""
    source = source_name_value(row["source_group_id"])
    if not source:
        return False
    status = row["source_assurance"] if "source_assurance" in row.keys() else "legacy"
    if status == "legacy":
        # The old importer silently copied the case ID for missing sources.
        return _text(source).casefold() != _text(row["case_id"]).casefold()
    return status == "declared"


def _source_hash(name):
    return canonical_hash(_text(name).casefold())


def _content_keys(payload):
    runtime = payload["runtime_input"]
    return {"normalized_hash": canonical_hash(_normalize(runtime)),
            "near_hash": canonical_hash(_normalize(runtime, near=True)),
            "label_hash": canonical_hash(_normalize(payload["evaluation_only"]))}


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
                     all(payload.get(key, row[key]) == row[key]
                         for key in ("source_group_id", "origin", "source_assurance", "origin_declared")))
        except (ValueError, TypeError, KeyError):
            valid = False
        if not valid:
            raise BizError("SEALED_ARTIFACT_INVALID",
                           "封存原文或来源校验失败，已停止操作且不会覆盖原记录；请从可信备份恢复，或补充新的独立材料。",
                           status=409)
        return payload
    return {"runtime_input": json.loads(row["runtime_input_json"]),
            "evaluation_only": json.loads(row["evaluation_only_json"]),
            "source_group_id": row["source_group_id"], "origin": row["origin"],
            "source_assurance": row["source_assurance"], "origin_declared": row["origin_declared"]}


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
            "source_group_id": row["source_group_id"], **_content_keys(payload)}


def _index_input(conn, values):
    conn.execute("INSERT OR IGNORE INTO dataset_input_keys VALUES(?,?,?)",
                 (values["input_hash"], values["normalized_hash"], values["near_hash"]))


def _index_source(conn, source):
    conn.execute("INSERT OR IGNORE INTO dataset_source_keys VALUES(?,?)",
                 (source, _source_hash(source)))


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
    _index_input(conn, values)
    _index_source(conn, values["source_group_id"])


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


    # Backfill keys for pre-upgrade observations. Never replace a historical
    # input hash using a different (possibly changed) current value.
    for entry in conn.execute(
            "SELECT DISTINCT e.source_group_id FROM dataset_exposures e LEFT JOIN dataset_source_keys k "
            "ON e.source_group_id=k.source_group_id WHERE k.source_hash IS NULL").fetchall():
        _index_source(conn, entry[0])
    old = conn.execute(
        "SELECT DISTINCT e.item_id, e.input_hash FROM dataset_exposures e LEFT JOIN dataset_input_keys k "
        "ON e.input_hash=k.input_hash WHERE k.normalized_hash IS NULL AND e.input_hash<>''").fetchall()
    for entry in old:
        row = conn.execute("SELECT * FROM dataset_items WHERE id=?", (entry["item_id"],)).fetchone()
        if row:
            try:
                values = identity(conn, row)
            except (BizError, ValueError, TypeError):
                continue
            if values["input_hash"] == entry["input_hash"]:
                _index_input(conn, values)


def require_independent(conn, pid, rows, purpose="sealed_test"):
    from .exam_families import explicitly_linked_projects
    linked = sorted(explicitly_linked_projects(conn, pid))
    placeholders = ",".join("?" for _ in linked)
    for row in rows:
        value = identity(conn, row)
        uses = conn.execute(
            "SELECT e.purpose, e.input_hash, k.normalized_hash, k.near_hash FROM dataset_exposures e "
            "LEFT JOIN dataset_input_keys k ON k.input_hash=e.input_hash WHERE "
            f"(e.project_id IN ({placeholders}) AND (e.item_id=? OR e.source_group_id=? OR "
            "e.source_group_id IN (SELECT source_group_id FROM dataset_source_keys WHERE source_hash=?))) "
            "OR (e.task_hash=? AND (e.input_hash=? OR e.input_hash IN "
            "(SELECT input_hash FROM dataset_input_keys WHERE normalized_hash=? OR near_hash=?)))",
            (*linked, row["id"], row["source_group_id"], _source_hash(row["source_group_id"]),
             value["task_hash"], value["input_hash"], value["normalized_hash"], value["near_hash"])).fetchall()
        conflicts = [use for use in uses if use["purpose"] != "select" or purpose == "sealed_test"]
        if conflicts:
            if all(use["near_hash"] == value["near_hash"] and use["normalized_hash"] != value["normalized_hash"]
                   for use in conflicts):
                raise BizError("DATA_NEAR_DUPLICATE_REVIEW",
                               "与已使用材料的输入高度相似，请核对来源，不能直接作为新的独立证据。",
                               field_errors={"case_ids": [row["case_id"]]}, status=409)
            raise BizError("DATA_EXPOSURE_CONFLICT",
                           "这份材料或同源/同内容材料已用于开发、比较、试运行或验收；请补充新来源。",
                           field_errors={"case_ids": [row["case_id"]]}, status=409)


def evidence_partition(conn, pid, rows, *, planning=False):
    """Connected components of shared provenance OR normalized content.

    Component keys are local sampling keys only, never externally claimed
    source IDs. Unknown origins count at most once and are not formal evidence.
    No raw case text or reference leaves this function.
    """
    parents, sources, exact, near = {}, {}, {}, {}
    splits = {}
    unconfirmed = duplicates = 0

    def root(item):
        while parents[item] != item:
            parents[item] = parents[parents[item]]
            item = parents[item]
        return item

    def link(a, b):
        x, y = root(a), root(b)
        if x != y:
            parents[max(x, y)] = min(x, y)

    for row in rows:
        if row is None or row["project_id"] != pid or row["id"] in parents:
            raise BizError("DATA_SNAPSHOT_CHANGED", "案例缺失、重复或不属于当前项目。", status=409)
        iid, split = row["id"], "plan" if planning else row["split"]
        parents[iid] = iid
        assured = source_assured(row)
        unconfirmed += int(not assured)
        declaration = row["source_group_id"] if assured else UNKNOWN_SOURCE
        source = _text(declaration).casefold()
        first_source = sources.setdefault(source, iid)
        link(first_source, iid)
        splits.setdefault(source, set()).add(split)
        key = _content_keys(material(conn, row))
        other = exact.setdefault(key["normalized_hash"], (iid, split, key["label_hash"]))
        if iid != other[0]:
            if split != other[1]:
                raise BizError("DATA_CONTENT_OVERLAP", "发现相同输入被分到不同用途；修改编号或来源不能使它成为新证据。",
                               status=409)
            # Group planning is public metadata. Never disclose whether a proposed
            # input happens to have the same label as a sealed item.
            if not planning and key["label_hash"] != other[2]:
                raise BizError("DATA_LABEL_CONFLICT", "同一输入的参考或标签互相矛盾，请核对后重新导入。",
                               status=409)
            duplicates += 1
            link(other[0], iid)
        near.setdefault(key["near_hash"], []).append((key["normalized_hash"], iid, split, assured))
    # Complete transitive grouping first: a later exact match may connect
    # earlier source aliases. Whether a review is needed must not depend on row order.
    for variants in near.values():
        if len({v[0] for v in variants}) == 1:
            continue
        if len({(root(iid), split) for _, iid, split, _ in variants}) > 1 or not all(v[3] for v in variants):
            raise BizError("DATA_NEAR_DUPLICATE_REVIEW",
                           "发现大小写、标点或间距不同的相似输入，请核对并将同源样本归入同组同用途，或移除重复。",
                           status=409)
    leaked = {key: sorted(value) for key, value in splits.items() if len(value) > 1}
    if leaked:
        raise BizError("DATA_SPLIT_LEAKAGE", "同一来源的例子不能跨找问题、比较和独立验证集合。",
                       field_errors={"leaked_groups": leaked}, status=422)
    groups = {iid: root(iid) for iid in parents}
    return {"groups": groups, "group_n": len(set(groups.values())), "item_n": len(parents),
            "unconfirmed_n": unconfirmed, "duplicate_n": duplicates,
            "all_sources_assured": bool(parents) and not unconfirmed}


def calibration_groups(conn, pid, output_ids):
    """Return internal grouping keys for judge build vs audit; never count aliases twice."""
    output_to_item, rows = {}, {}
    for oid in output_ids:
        row = conn.execute("SELECT i.*, o.project_id AS owner FROM outputs o "
                           "JOIN dataset_items i ON i.id=o.item_id WHERE o.id=?", (oid,)).fetchone()
        if row is None or not source_assured(row):
            raise BizError("AUDIT_SOURCE_MISSING", "校准输出必须绑定已核对的来源。", status=422)
        if row["owner"] != pid or row["project_id"] != pid:
            raise BizError("AUDIT_PROJECT_MISMATCH", "校准输出必须属于评价器的项目。", status=422)
        if conn.execute("SELECT 1 FROM sealed_artifacts WHERE item_id=? AND access_state='sealed'",
                        (row["id"],)).fetchone():
            raise BizError("GOLD_SEALED_PROTECTED", "未使用的封存案例不能用于评价器校准。", status=409)
        # Build and audit are the boundaries checked by the caller. Project
        # splits are separate and may include already-consumed exam history.
        rows[row["id"]] = {**dict(row), "split": "calibration"}
        output_to_item[oid] = row["id"]
    keys = evidence_partition(conn, pid, rows.values())["groups"]
    return {oid: keys[iid] for oid, iid in output_to_item.items()}


def validate_partition(conn, pid, rows):
    # Run creation may provide only sampled dev/select IDs; a duplicate in
    # another active split must not escape detection simply by omitting its ID.
    requested = {row["id"] for row in rows}
    active = []
    all_rows = conn.execute("SELECT i.*,a.access_state FROM dataset_items i LEFT JOIN sealed_artifacts a "
                            "ON i.id=a.item_id WHERE i.project_id=? AND i.split IN ('dev','select','sealed_test')",
                            (pid,)).fetchall()
    if not requested <= {r["id"] for r in all_rows}:
        raise BizError("DATA_SNAPSHOT_CHANGED", "案例或用途已改变，请重新准备材料。", status=409)
    for row in all_rows:
        if row["access_state"] == "consumed":
            # Check integrity but do not count closed history as active evidence.
            material(conn, row)
        else:
            active.append(row)
    partition = evidence_partition(conn, pid, active)
    for split in ("select", "sealed_test"):
        require_independent(conn, pid, [row for row in active if row["split"] == split
                                        and row["id"] in requested], split)
    return partition
