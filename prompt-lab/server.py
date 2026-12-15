# -*- coding: utf-8 -*-
"""
提示词优化实验室 · 单机版 v0.1
纯 Python 标准库实现，零第三方依赖。仅绑定 127.0.0.1，供本机使用。

启动：python server.py  （或双击 启动.bat）
自检：python server.py --check
"""
import json
import http.client
import hashlib
import math
import os
import re
import sqlite3
import sys
import threading
import time
import random
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(BASE_DIR))
from prompt_core.transport import dispatch_outcome
from prompt_core.instance_lock import acquire_instance_lock
from prompt_core.statistics import binary_rating, summarize_pairs
from prompt_core.migrations import add_column, apply_migrations, sql
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.environ.get("PROMPT_LAB_DATA") or os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "lab.db")

DEFAULT_SETTINGS = {
    "api_base": "",        # 例如 https://api.openai.com/v1
    "api_key": "",
    "model": "",
    "cap_type": "requests",   # requests=次数上限；money=金额上限（需先填单价）
    "cap_value": "40",        # 每轮优化的上限
    "price_in": "",           # 元 / 百万输入token，可留空
    "price_out": "",          # 元 / 百万输出token，可留空
}

WORKER_LOCKS = {}
WORKER_LOCKS_GUARD = threading.Lock()

# ---------------------------------------------------------------- 基础工具

def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = db()
    existing = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prompts'").fetchone()
    migrated = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
    current = migrated and conn.execute(
        "SELECT COUNT(*) FROM schema_migrations WHERE version IN "
        "('lite_001_evidence_boundaries','lite_002_dispatch_guard')").fetchone()[0] == 2
    if existing and not current:
        from prompt_core.backup import backup_database, verify_backup
        verify_backup(backup_database(DB_PATH, os.path.join(DATA_DIR, "backups", "evidence-upgrade-" + str(time.time_ns()))))
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings(
          k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS prompts(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL, note TEXT DEFAULT '',
          official_version_id INTEGER, trial_version_id INTEGER,
          use_pref TEXT DEFAULT 'auto',
          created_at TEXT, archived INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS versions(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prompt_id INTEGER NOT NULL, version_no INTEGER NOT NULL,
          content TEXT NOT NULL, label TEXT DEFAULT '',
          origin TEXT DEFAULT 'manual', parent_version_id INTEGER,
          note TEXT DEFAULT '', created_at TEXT,
          UNIQUE(prompt_id, version_no));
        CREATE TABLE IF NOT EXISTS cases(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prompt_id INTEGER NOT NULL,
          input_text TEXT NOT NULL, reference_text TEXT DEFAULT '',
          source TEXT DEFAULT 'pasted', used_in TEXT DEFAULT '[]',
          created_at TEXT);
        CREATE TABLE IF NOT EXISTS runs(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prompt_id INTEGER NOT NULL, kind TEXT NOT NULL,
          base_version_id INTEGER, candidate_version_id INTEGER,
          state TEXT DEFAULT 'ready',
          cap_type TEXT DEFAULT 'requests', cap_value REAL DEFAULT 40,
          spent_requests INTEGER DEFAULT 0, spent_tokens_in INTEGER DEFAULT 0,
          spent_tokens_out INTEGER DEFAULT 0, spent_cost REAL DEFAULT 0,
          problem_summary TEXT DEFAULT '', verdict TEXT, error TEXT,
          case_ids TEXT DEFAULT '[]',
          created_at TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS outputs(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id INTEGER NOT NULL, case_id INTEGER NOT NULL, version_id INTEGER NOT NULL,
          content TEXT, status TEXT DEFAULT 'ok', error TEXT,
          tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
          model TEXT DEFAULT '', usable TEXT, problem_note TEXT DEFAULT '',
          created_at TEXT, UNIQUE(run_id, case_id, version_id));
        CREATE TABLE IF NOT EXISTS pairs(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id INTEGER NOT NULL, case_id INTEGER NOT NULL,
          output_a_id INTEGER NOT NULL, output_b_id INTEGER NOT NULL,
          a_is_candidate INTEGER NOT NULL,
          rating_a TEXT, rating_b TEXT, preference TEXT, judged_at TEXT,
          created_at TEXT);
        CREATE TABLE IF NOT EXISTS ledger(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, run_id INTEGER,
          purpose TEXT, model TEXT DEFAULT '',
          prompt_tokens INTEGER DEFAULT 0, completion_tokens INTEGER DEFAULT 0,
          est_cost REAL, status TEXT DEFAULT 'ok', detail TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS usage_log(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prompt_id INTEGER NOT NULL, version_id INTEGER,
          input_text TEXT NOT NULL, output_text TEXT,
          status TEXT DEFAULT 'ok', error TEXT,
          tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
          feedback TEXT, edited_text TEXT, case_id INTEGER, created_at TEXT);
        """
    )
    apply_migrations(conn, [("lite_001_evidence_boundaries", (
        add_column("cases", "source_group_id", "TEXT NOT NULL DEFAULT ''"),
        sql("CREATE TABLE adoption_events (id INTEGER PRIMARY KEY AUTOINCREMENT, prompt_id INTEGER NOT NULL, "
            "version_id INTEGER NOT NULL, run_id INTEGER, mode TEXT NOT NULL, content_hash TEXT NOT NULL, created_at TEXT NOT NULL)"),
    )), ("lite_002_dispatch_guard", (
        add_column("ledger", "request_hash", "TEXT NOT NULL DEFAULT ''"),
        add_column("ledger", "retry_of", "INTEGER"),
        add_column("ledger", "reserved_estimate", "REAL"),
        sql("CREATE INDEX IF NOT EXISTS lite_dispatch_identity ON ledger(request_hash,id)"),
    ))])
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(k, v) VALUES(?,?)", (k, v))
    conn.commit()
    conn.close()


def get_settings(conn):
    rows = conn.execute("SELECT k, v FROM settings").fetchall()
    s = dict(DEFAULT_SETTINGS)
    for r in rows:
        s[r["k"]] = r["v"]
    return s


def api_ready(s):
    return bool(s.get("api_base") and s.get("api_key") and s.get("model"))


def unit_price(s):
    """返回 (输入单价, 输出单价) 元/百万token；未填返回 None"""
    try:
        pi = float(s["price_in"]) if str(s.get("price_in", "")).strip() else None
        po = float(s["price_out"]) if str(s.get("price_out", "")).strip() else None
        return pi, po
    except (TypeError, ValueError):
        return None, None


def est_cost_of(s, tokens_in, tokens_out):
    pi, po = unit_price(s)
    if pi is None and po is None:
        return None
    cost = 0.0
    if pi is not None:
        cost += tokens_in / 1e6 * pi
    if po is not None:
        cost += tokens_out / 1e6 * po
    return round(cost, 6)

# ---------------------------------------------------------------- LLM 调用

def _post_chat(settings, payload, timeout):
    base = settings["api_base"].strip().rstrip("/")
    url = base + "/chat/completions"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + settings["api_key"].strip()},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


_UNKNOWN = "无法确认这次调用是否已受理，可能已计费。未自动重发。请先到供应商处核对，再决定是否重新提交。"
_ACTIVE_CALLS = set()
_CALL_LOCK = threading.Lock()


def _pause_run(conn, run_id, state, message):
    # A late peer result must not override a stop requested while the call was in flight.
    conn.execute("UPDATE runs SET state=CASE WHEN state IN ('stopping','stopped') THEN 'stopped' "
                 "ELSE ? END,error=?,updated_at=? WHERE id=?", (state, message, now(), run_id))


def recover_interrupted():
    """Invoke once under the OS workspace lock, never from --check or a live worker."""
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row in conn.execute("SELECT id FROM runs WHERE state IN "
                                "('generating_base','generating_candidate','stopping')").fetchall():
            rid = row["id"]
            interrupted = conn.execute("UPDATE outputs SET status='sent_unknown',error=? "
                                       "WHERE run_id=? AND status='dispatching'", (_UNKNOWN, rid)).rowcount
            if interrupted:
                _pause_run(conn, rid, "paused_unknown", _UNKNOWN)
            else:
                _pause_run(conn, rid, "stopped", "上次运行被中断，已保留记录。请核对调用记录后再继续。")
        conn.commit()
    finally:
        conn.close()


def _claim(settings, payload, purpose, run_id, scope, consent):
    """Reserve once before POST. Keep the risk if the process dies before recording a result."""
    key = json.dumps([run_id, scope, purpose, settings["api_base"].strip().rstrip("/"), payload],
                     sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(key.encode()).hexdigest()
    retry_of = consent.get("retry_of")
    conn = db()
    try:
        with _CALL_LOCK:
            conn.execute("BEGIN IMMEDIATE")
            if fingerprint in _ACTIVE_CALLS:
                raise ApiError("相同请求正在执行，请勿重复提交。", 409)
            previous = conn.execute("SELECT id,status FROM ledger WHERE request_hash=? ORDER BY id DESC LIMIT 1",
                                    (fingerprint,)).fetchone()
            unresolved = conn.execute(
                "SELECT status FROM ledger WHERE request_hash=? AND status<>'error' ORDER BY id DESC LIMIT 1",
                (fingerprint,)).fetchone()
            if unresolved and unresolved["status"] == "sent_unknown":
                if (type(retry_of) is not int or retry_of != previous["id"]
                        or consent.get("confirmed_possible_duplicate") is not True):
                    raise ApiError("上次请求 #%s 的结果和费用仍未确认。确认接受重复计费风险，再发送一次？"
                                   % previous["id"], 409, retry_of=previous["id"])
            elif retry_of is not None:
                raise ApiError("重试授权已失效，未派发请求。", 409)
            estimate = est_cost_of(settings, len(json.dumps(payload).encode()) + 512, payload["max_tokens"])
            if run_id is not None:
                run = get_run(conn, run_id)
                if not run or run["state"] in ("stopping", "stopped", "paused_unknown"):
                    raise ApiError("运行已停止或等待人工处理，未派发请求。", 409)
                hit, message = cap_reached(conn, run, settings, estimate)
                if hit:
                    raise ApiError(message, 409)
            attempt = conn.execute(
                "INSERT INTO ledger(ts,run_id,purpose,model,status,detail,request_hash,retry_of,reserved_estimate) "
                "VALUES(?,?,?,?,'sent_unknown',?,?,?,?)",
                (now(), run_id, purpose, settings["model"], "调用中或结果尚未确认", fingerprint, retry_of, estimate))
            if run_id is not None and scope is not None:
                # A batch sample and its budget reservation must survive or roll back together.
                version_id, case_id = scope
                if run["state"] not in ("generating_base", "generating_candidate"):
                    raise ApiError("运行状态已变化，未派发请求。", 409)
                changed = conn.execute(
                    "INSERT OR IGNORE INTO outputs(run_id,case_id,version_id,model,status,created_at) "
                    "VALUES(?,?,?,?,'dispatching',?)", (run_id, case_id, version_id, settings["model"], now()))
                if not changed.rowcount:
                    raise ApiError("该样本已有调用记录，请先刷新。", 409)
            conn.commit()
            _ACTIVE_CALLS.add(fingerprint)
            return attempt.lastrowid, fingerprint
    finally:
        conn.close()


def _send_once(settings, payload, timeout):
    try:
        resp = _post_chat(settings, payload, timeout)
        content = resp["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("missing output")
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError, RecursionError) as exc:
        outcome = dispatch_outcome(error=exc)
        message = _UNKNOWN
        if outcome == "not_sent":
            message = "未能建立连接，没有发送请求。请检查接口地址和网络。"
        elif outcome == "rejected":
            message = {401: "密钥不对或没有权限", 403: "密钥不对或没有权限",
                       404: "接口地址没找到", 429: "接口限流了"}.get(exc.code, "接口明确拒绝了请求")
            message += "（%d），未自动重试。" % exc.code
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        return {"ok": False, "outcome": outcome, "error": message,
                "tokens_in": 0, "tokens_out": 0}
    usage = resp.get("usage")
    known = isinstance(usage, dict) and all(
        type(usage.get(k)) is int and 0 <= usage[k] < 2**62 for k in ("prompt_tokens", "completion_tokens"))
    return {"ok": True, "content": content, "outcome": "ok" if known else "usage_unknown",
            "tokens_in": usage["prompt_tokens"] if known else 0,
            "tokens_out": usage["completion_tokens"] if known else 0}


def _settle_sample(conn, run_id, scope, result):
    version_id, case_id = scope
    args = (run_id, version_id, case_id)
    target = " WHERE run_id=? AND version_id=? AND case_id=? AND status='dispatching'"
    if result["outcome"] in ("not_sent", "rejected"):
        # Remove only the transient placeholder, never the ledger attempt or completed output.
        conn.execute("DELETE FROM outputs" + target, args)
        _pause_run(conn, run_id, "failed", result["error"])
        return
    unknown = result["outcome"] == "sent_unknown"
    empty = result["ok"] and not result["content"].strip()
    status = "sent_unknown" if unknown else "error" if empty else "ok"
    error = "模型返回了空内容。" if empty else result.get("error")
    conn.execute("UPDATE outputs SET content=?,status=?,error=?,tokens_in=?,tokens_out=?" + target,
                 (result.get("content"), status, error, result["tokens_in"], result["tokens_out"]) + args)
    if unknown:
        _pause_run(conn, run_id, "paused_unknown", _UNKNOWN)


def call_llm(settings, messages, max_tokens=2048, temperature=0.5, timeout=180,
             *, purpose="模型调用", run_id=None, scope=None, consent=None):
    payload = {"model": settings["model"], "messages": messages,
               "max_tokens": max_tokens, "temperature": temperature}
    attempt_id, key = _claim(settings, payload, purpose, run_id, scope, consent or {})
    try:
        result = _send_once(settings, payload, timeout)
        result["attempt_id"] = attempt_id
        outcome = result["outcome"]
        status = "error" if outcome in ("not_sent", "rejected") else outcome
        cost = est_cost_of(settings, result["tokens_in"], result["tokens_out"]) if status == "ok" else None
        conn = db()
        try:
            conn.execute("UPDATE ledger SET status=?,prompt_tokens=?,completion_tokens=?,est_cost=?,detail=? "
                         ",reserved_estimate=CASE WHEN ? THEN NULL ELSE reserved_estimate END WHERE id=?",
                         (status, result["tokens_in"], result["tokens_out"], cost,
                          result.get("error", ""), status in ("ok", "error"), attempt_id))
            if run_id is not None and scope is not None:
                _settle_sample(conn, run_id, scope, result)
            conn.commit()
        finally:
            conn.close()
        return result
    finally:
        with _CALL_LOCK:
            _ACTIVE_CALLS.discard(key)


# ---------------------------------------------------------------- 提示词渲染

def render_prompt(content, input_text):
    """{输入} 占位符可选；没有占位符就把输入附在末尾。"""
    if "{输入}" in content:
        return content.replace("{输入}", input_text)
    return content + "\n\n【本次输入】\n" + input_text

# ---------------------------------------------------------------- 账本与上限

def cap_reached(conn, run, settings, estimate=None):
    """检查一轮优化的上限。返回 (是否到顶, 大白话原因)"""
    cap_type = run["cap_type"]
    cap_value = float(run["cap_value"] or 0)
    if cap_type == "requests":
        n = conn.execute("SELECT COUNT(*) FROM ledger WHERE run_id=?", (run["id"],)).fetchone()[0]
        if cap_value > 0 and n >= cap_value:
            return True, "这轮优化的调用次数到了上限（%d 次）。" % int(cap_value)
        return False, ""
    # 金额上限：按已花估算 + 下一次的保守估计
    pi, po = unit_price(settings)
    if pi is None and po is None:
        return True, "本轮启用了金额上限，请先恢复模型单价。"
    held = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN status='ok' THEN est_cost ELSE reserved_estimate END),0) "
        "FROM ledger WHERE run_id=? AND status<>'error'", (run["id"],)).fetchone()[0]
    if cap_value > 0 and held + (estimate or 0) > cap_value:
        return True, "这轮优化的花费估算到了上限（约 %.2f 元）。" % cap_value
    return False, ""

# ---------------------------------------------------------------- 后台生成

def get_run(conn, run_id):
    return conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()


def gen_worker(run_id, version_id):
    lock = WORKER_LOCKS.get(run_id)
    if lock is None:
        with WORKER_LOCKS_GUARD:
            lock = WORKER_LOCKS.setdefault(run_id, threading.Lock())
    if not lock.acquire(blocking=False):
        return
    chain_version = None
    try:
        chain_version = _gen_worker_inner(run_id, version_id)
    finally:
        lock.release()
    if chain_version:  # 锁释放后再衔接下一侧，避免拿不到锁而卡住
        threading.Thread(target=gen_worker, args=(run_id, chain_version),
                         daemon=True).start()


def _gen_worker_inner(run_id, version_id):
    conn = db()
    try:
        run = get_run(conn, run_id)
        if run is None:
            return
        settings = get_settings(conn)
        if not api_ready(settings):
            _pause_run(conn, run_id, "failed", "还没配置 AI 接口。请先到「设置」里填好接口地址、密钥和模型名。")
            conn.commit()
            return
        kind = run["kind"]
        selected_ids = set(json.loads(run["case_ids"] or "[]"))
        side_label = "基线" if version_id == run["base_version_id"] else "新版"
        cases = conn.execute(
            "SELECT * FROM cases WHERE prompt_id=? ORDER BY id", (run["prompt_id"],)).fetchall()
        cases = [c for c in cases if c["id"] in selected_ids] if selected_ids else cases
        version = conn.execute("SELECT * FROM versions WHERE id=?", (version_id,)).fetchone()
        if version is None:
            _pause_run(conn, run_id, "failed", "找不到提示词版本。")
            conn.commit()
            return
        for case in cases:
            conn2 = db()
            run = get_run(conn2, run_id)
            if run["state"] in ("stopping", "stopped"):
                conn2.execute("UPDATE runs SET state='stopped', updated_at=? WHERE id=?",
                              (now(), run_id))
                conn2.commit()
                conn2.close()
                return
            existing = conn2.execute(
                "SELECT id FROM outputs WHERE run_id=? AND case_id=? AND version_id=?",
                (run_id, case["id"], version_id)).fetchone()
            if existing:
                conn2.close()
                continue
            hit, reason = cap_reached(conn2, run, settings)
            if hit:
                _pause_run(conn2, run_id, "paused_cap", reason + " 已完成的部分都保留着。请核对后再决定是否提高本轮上限。")
                conn2.commit()
                conn2.close()
                return
            rendered = render_prompt(version["content"], case["input_text"])
            try:
                result = call_llm(settings, [{"role": "user", "content": rendered}],
                                  purpose="优化·生成（%s）" % side_label, run_id=run_id,
                                  scope=[version_id, case["id"]])
            except ApiError as exc:
                if exc.retry_of:
                    # Upgrade safety: a prior unresolved attempt without a sample placeholder.
                    conn2.execute("INSERT OR IGNORE INTO outputs(run_id,case_id,version_id,model,status,error,created_at) "
                                  "VALUES(?,?,?,?,'sent_unknown',?,?)",
                                  (run_id, case["id"], version_id, settings["model"], _UNKNOWN, now()))
                    _pause_run(conn2, run_id, "paused_unknown", _UNKNOWN)
                else:
                    _pause_run(conn2, run_id, "paused_cap" if "上限" in exc.msg else "failed", exc.msg)
                conn2.commit()
                return
            finally:
                conn2.close()
            if not result["ok"]:
                return
        # 本侧完成：推进状态
        conn3 = db()
        conn3.execute("BEGIN IMMEDIATE")
        run = get_run(conn3, run_id)
        if run["state"] in ("stopping", "stopped"):
            conn3.execute("UPDATE runs SET state='stopped', updated_at=? WHERE id=?",
                          (now(), run_id))
            conn3.commit()
            conn3.close()
            return
        if version_id == run["base_version_id"]:
            if kind == "validate":
                conn3.execute("UPDATE runs SET state='generating_candidate', updated_at=? WHERE id=?",
                              (now(), run_id))
                conn3.commit()
                conn3.close()
                # 返回要衔接的版本，由 gen_worker 在释放锁后再启动
                return run["candidate_version_id"]
            conn3.execute("UPDATE runs SET state='rating_base', updated_at=? WHERE id=?",
                          (now(), run_id))
        else:
            make_pairs(conn3, run_id)
            conn3.execute("UPDATE runs SET state='comparing', updated_at=? WHERE id=?",
                          (now(), run_id))
        conn3.commit()
        conn3.close()
    finally:
        conn.close()


def make_pairs(conn, run_id):
    run = get_run(conn, run_id)
    selected_ids = set(json.loads(run["case_ids"] or "[]"))
    cases = conn.execute(
        "SELECT * FROM cases WHERE prompt_id=? ORDER BY id", (run["prompt_id"],)).fetchall()
    cases = [c for c in cases if c["id"] in selected_ids] if selected_ids else cases
    for case in cases:
        exist = conn.execute("SELECT id FROM pairs WHERE run_id=? AND case_id=?",
                             (run_id, case["id"])).fetchone()
        if exist:
            continue
        base_out = conn.execute(
            "SELECT id, status FROM outputs WHERE run_id=? AND case_id=? AND version_id=?",
            (run_id, case["id"], run["base_version_id"])).fetchone()
        cand_out = conn.execute(
            "SELECT id, status FROM outputs WHERE run_id=? AND case_id=? AND version_id=?",
            (run_id, case["id"], run["candidate_version_id"])).fetchone()
        if not base_out or not cand_out:
            continue
        if base_out["status"] != "ok" or cand_out["status"] != "ok":
            continue
        a_is_cand = random.random() < 0.5
        out_a = cand_out["id"] if a_is_cand else base_out["id"]
        out_b = base_out["id"] if a_is_cand else cand_out["id"]
        conn.execute(
            "INSERT INTO pairs(run_id, case_id, output_a_id, output_b_id, a_is_candidate, created_at)"
            " VALUES(?,?,?,?,?,?)",
            (run_id, case["id"], out_a, out_b, 1 if a_is_cand else 0, now()))

# ---------------------------------------------------------------- 统计与结论

def exact_binom_two_sided(k, n):
    """双侧精确二项检验 p 值；n=0 返回 None"""
    if n <= 0:
        return None
    p_obs = math.comb(n, k) / (2 ** n)
    total = 0.0
    for i in range(n + 1):
        p_i = math.comb(n, i) / (2 ** n)
        if p_i <= p_obs * (1 + 1e-9):
            total += p_i
    return min(1.0, total)


def input_fingerprint(text):
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def exam_exposure(conn, pid):
    """Old explore runs did not update used_in; include durable runs and outputs."""
    used_ids = set()
    for run in conn.execute("SELECT case_ids FROM runs WHERE prompt_id=?", (pid,)):
        used_ids.update(json.loads(run[0] or "[]"))
    used_ids.update(row[0] for row in conn.execute("SELECT DISTINCT o.case_id FROM outputs o JOIN cases c ON c.id=o.case_id WHERE c.prompt_id=?", (pid,)))
    hashes, groups = set(), set()
    for row in conn.execute("SELECT * FROM cases WHERE prompt_id=?", (pid,)):
        if row["id"] in used_ids or json.loads(row["used_in"] or "[]") or row["source"] == "usage":
            hashes.add(input_fingerprint(row["input_text"]))
            if row["source_group_id"]:
                groups.add(row["source_group_id"])
    hashes.update(input_fingerprint(row[0]) for row in conn.execute("SELECT input_text FROM usage_log WHERE prompt_id=?", (pid,)))
    return used_ids, hashes, groups


def compute_verdict(conn, run):
    run_id = run["id"]
    pairs = conn.execute(
        "SELECT p.*, o_a.usable ua, o_b.usable ub FROM pairs p"
        " JOIN outputs o_a ON o_a.id=p.output_a_id"
        " JOIN outputs o_b ON o_b.id=p.output_b_id"
        " WHERE p.run_id=? ORDER BY p.id", (run_id,)).fetchall()
    judged = [p for p in pairs if p["rating_a"] and p["rating_b"]]
    cand_better = base_better = tie = unknown_pref = 0
    base_usable = cand_usable = improved = regressed = 0
    base_minor = cand_minor = 0
    improved_ids, regressed_ids = [], []
    cand_usable = base_usable = 0
    cand_minor = base_minor = 0
    for p in judged:
        ua, ub, is_a_cand = p["ua"], p["ub"], bool(p["a_is_candidate"])
        cand_u = ua == "usable" if is_a_cand else ub == "usable"
        base_u = ub == "usable" if is_a_cand else ua == "usable"
        cand_m = ua == "minor" if is_a_cand else ub == "minor"
        base_m = ub == "minor" if is_a_cand else ua == "minor"
        cand_usable += 1 if cand_u else 0
        base_usable += 1 if base_u else 0
        cand_minor += 1 if cand_m else 0
        base_minor += 1 if base_m else 0
        if cand_u and not base_u:
            improved += 1
            improved_ids.append(p["case_id"])
        if base_u and not cand_u:
            regressed += 1
            regressed_ids.append(p["case_id"])
        pref = p["preference"]
        if pref in ("a", "b"):
            cand_win = (pref == "a") == is_a_cand
            if cand_win:
                cand_better += 1
            else:
                base_better += 1
        elif pref == "tie":
            tie += 1
        else:
            unknown_pref += 1
    selected_ids = list(dict.fromkeys(json.loads(run["case_ids"] or "[]")))
    by_case = {p["case_id"]: p for p in judged}
    outcomes = []
    for case_id in selected_ids:
        pair = by_case.get(case_id)
        if pair:
            a, b = binary_rating(pair["rating_a"]), binary_rating(pair["rating_b"])
            outcomes.append({"baseline": b if pair["a_is_candidate"] else a,
                             "candidate": a if pair["a_is_candidate"] else b})
        else:
            sides = {}
            for name, vid in (("baseline", run["base_version_id"]), ("candidate", run["candidate_version_id"])):
                output = conn.execute("SELECT status FROM outputs WHERE run_id=? AND case_id=? AND version_id=?",
                                      (run_id, case_id, vid)).fetchone()
                sides[name] = False if output and output["status"] not in ("ok", "sent_unknown") else None
            outcomes.append(sides)
    measurement = summarize_pairs(outcomes)
    n = len(judged)
    p_pref = exact_binom_two_sided(cand_better, cand_better + base_better)
    disc = improved + regressed
    p_usable = exact_binom_two_sided(min(improved, regressed), disc) if disc else None

    kind = run["kind"]
    lines = []
    lines.append("一共比较了 %d 份。" % n)
    lines.append("哪边更好：新版 %d 份、原版 %d 份、差不多 %d 份、说不清 %d 份。"
                 % (cand_better, base_better, tie, unknown_pref))
    lines.append("能直接用的份数：原版 %d 份 → 新版 %d 份（修好 %d 份，弄坏 %d 份）。"
                 % (base_usable, cand_usable, improved, regressed))
    if base_minor or cand_minor:
        lines.append("「改改能用」：原版 %d 份、新版 %d 份。" % (base_minor, cand_minor))
    sel_total = len(json.loads(run["case_ids"] or "[]"))
    missing = sel_total - len(pairs)
    if missing > 0:
        lines.append("另有 %d 条没比成，仍保留在总数和未知界限中；不能只用成功结果代表整轮表现。" % missing)

    def level():
        if n < 5:
            return "too_few"
        if cand_better + base_better < 4:
            return "no_diff"
        if p_pref is not None and p_pref < 0.05:
            return "proof" if cand_better > base_better else "worse"
        if cand_better > base_better * 2:
            return "lean_yes"
        if base_better > cand_better * 2:
            return "lean_no"
        return "no_diff"

    lv = level()
    if regressed > improved:
        lv = "worse" if p_usable is not None and p_usable < 0.05 else "lean_no"
    too_ambiguous = n >= 5 and unknown_pref * 2 > n
    if too_ambiguous:
        headline = "很多份都说不上来——先弄清楚「什么样算能用」，比了才有意义。"
        tail = "判断标准立起来之后，攒一批新例子重新比一次，这一轮的记录仍然保留。"
        lines.append("这份判断标准还没立起来：说不上来的份数超过一半。建议回到例子，"
                     "先想清楚一两条明确的「能用/不能用」判断依据，再比较。")
    elif kind == "explore":
        headline = {
            "too_few": "比较的份数太少，只能当参考。",
            "proof": "看起来新版更好——但这只是探索，份数还不够下结论。",
            "lean_yes": "看起来新版更好——但这只是探索，还不能算证明。",
            "lean_no": "看起来新版不占优——这只是探索，仅供参考。",
            "no_diff": "这轮没比出明显差别，仅供参考。",
            "worse": "新版可用性或偏好明显退步，建议保留原版。",
        }[lv]
        tail = ("新版还没考过试，最多当参考。想更有把握，攒够例子后用「考个试」验证。")
    else:
        headline = {
            "too_few": "比较的份数太少（少于 5 份），说明不了问题。",
            "proof": "这批例子上出现偏好差异；还不能据此证明新版更可用。",
            "lean_yes": "新版看起来好一些，但还没到「不太可能是碰运气」的程度。建议再攒些例子。",
            "lean_no": "新版看起来不占优，建议保留原版。",
            "no_diff": "没比出明显差别：新版没有比原版更好。",
            "worse": "新版更差，建议保留原版。",
        }[lv]
        tail = "通过后可以点「转正」；不通过就保留原版，试用版继续改进。" if lv in ("proof", "lean_yes") \
            else "保留原版没有损失，已完成的比较都记录在案。"
    if p_pref is not None and n >= 5:
        pct = ("%.1f" % (p_pref * 100)).rstrip("0").rstrip(".")
        lines.append("偏好分布的描述性双侧检验 p=%s%%；它不代表新版更好的概率，也不替代可用性和独立验证。" % pct)
    # This legacy workflow has no frozen confirmatory/risk protocol. Never
    # upgrade preference evidence to verified adoption, whatever its count.
    can_adopt = False
    sample_warning = ("当前轻量入口尚未绑定完整的事前验证协议和关键错误核验；无论比较多少份，"
                      "本轮都只供探索和试用。需要验证采用时，请使用主版本的独立验证流程。")
    if kind == "validate":
        tail = "可保存试用或保留原版；自行设为使用版本仍标记为未独立验证。"
    verdict = {
        "headline": headline,
        "tail": tail,
        "detail_lines": lines,
        "conclusion_level": lv,
        "counts": {"judged": n, "pairs_total": len(pairs), "missing": missing,
                   "cand_better": cand_better, "base_better": base_better,
                   "tie": tie, "unknown_pref": unknown_pref,
                   "base_usable": base_usable, "cand_usable": cand_usable,
                   "base_minor": base_minor, "cand_minor": cand_minor,
                   "improved": improved, "regressed": regressed},
        "p_pref": p_pref, "p_usable": p_usable,
        "improved_case_ids": improved_ids, "regressed_case_ids": regressed_ids,
        "can_adopt": can_adopt, "sample_warning": sample_warning,
        "measurement": measurement, "verification_status": "unverified",
        "evidence_scope": "case_comparison_without_confirmatory_protocol",
    }
    return verdict

# ---------------------------------------------------------------- 校验辅助

def valid_usable(v):
    return v in ("usable", "minor", "unusable", "unknown")


def valid_pref(v):
    return v in ("a", "b", "tie", "unknown")

# ---------------------------------------------------------------- HTTP 服务

API_ROUTES = []


def route(method, pattern):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        API_ROUTES.append((method, rx, fn))
        return fn
    return deco


class ApiError(Exception):
    def __init__(self, msg, code=400, *, retry_of=None):
        self.msg = msg
        self.code = code
        self.retry_of = retry_of


def jbody(handler):
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length).decode("utf-8", errors="replace")
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        raise ApiError("请求内容不是合法的 JSON。", 400)


# ---- 设置 ----

@route("GET", r"/api/state")
def api_state(handler, m):
    conn = db()
    s = get_settings(conn)
    n_prompts = conn.execute("SELECT COUNT(*) c FROM prompts WHERE archived=0").fetchone()["c"]
    conn.close()
    return {"ok": True, "configured": api_ready(s), "prompts": n_prompts,
            "version": "0.1"}


@route("GET", r"/api/settings")
def api_get_settings(handler, m):
    conn = db()
    s = get_settings(conn)
    s["api_key"] = bool(s["api_key"])  # 不回传密钥本体
    conn.close()
    return {"ok": True, "settings": s}


def check_saved_key(settings, body):
    # A masked key means "keep", not a blank credential. Do not carry it to a different endpoint.
    previous = settings["api_base"].strip().rstrip("/")
    target = str(body.get("api_base", previous)).strip().rstrip("/")
    if settings["api_key"] and previous != target and body.get("api_key", True) is True:
        raise ApiError("更换接口地址时请重新填写该接口的密钥，原密钥不会自动转用。")


@route("POST", r"/api/settings")
def api_set_settings(handler, m):
    b = jbody(handler)
    allowed = set(DEFAULT_SETTINGS) - {"api_key"}
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        check_saved_key(get_settings(conn), b)
        if "api_key" in b and b["api_key"] is not True:
            allowed.add("api_key")
        for k in allowed:
            if k in b:
                conn.execute("INSERT INTO settings(k,v) VALUES(?,?)"
                             " ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(b[k])))
        conn.commit()
    finally:
        conn.close()
    return api_get_settings(handler, m)


@route("POST", r"/api/settings/test")
def api_test_settings(handler, m):
    b = jbody(handler)
    conn = db()
    s = get_settings(conn)
    conn.close()
    check_saved_key(s, b)
    if "api_base" in b:
        s["api_base"] = str(b["api_base"])
    if "api_key" in b and b["api_key"] is not True:
        s["api_key"] = str(b["api_key"])
    if "model" in b:
        s["model"] = str(b["model"])
    if not (s["api_base"] and s["api_key"] and s["model"]):
        return {"ok": False, "message": "请先填全：接口地址、API 密钥、模型名。"}
    t0 = time.time()
    result = call_llm(s, [{"role": "user", "content": "请只回复两个字：正常"}],
                      max_tokens=16, temperature=0, timeout=30, purpose="测试连接", consent=b)
    if result["ok"]:
        return {"ok": True, "message": "连接正常，模型能出字。可以开始用了。（耗时 %.1f 秒）"
                % (time.time() - t0)}
    return {"ok": False, "message": result["error"]}

# ---- 提示词 ----

def prompt_row(conn, pid):
    row = conn.execute("SELECT * FROM prompts WHERE id=? AND archived=0", (pid,)).fetchone()
    if not row:
        raise ApiError("找不到这条提示词。", 404)
    return row


def version_row(conn, vid, pid=None):
    row = conn.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone()
    if not row or (pid is not None and row["prompt_id"] != pid):
        raise ApiError("找不到这个提示词版本。", 404)
    return row


def add_version(conn, pid, content, label, origin, note="", parent=None):
    mx = conn.execute("SELECT COALESCE(MAX(version_no),0) m FROM versions WHERE prompt_id=?",
                      (pid,)).fetchone()["m"]
    cur = conn.execute(
        "INSERT INTO versions(prompt_id, version_no, content, label, origin, parent_version_id,"
        " note, created_at) VALUES(?,?,?,?,?,?,?,?)",
        (pid, mx + 1, content, label, origin, parent, note, now()))
    return cur.lastrowid


@route("GET", r"/api/prompts")
def api_list_prompts(handler, m):
    conn = db()
    rows = conn.execute(
        "SELECT * FROM prompts WHERE archived=0 ORDER BY id DESC").fetchall()
    out = []
    for r in rows:
        n_cases = conn.execute("SELECT COUNT(*) c FROM cases WHERE prompt_id=?",
                               (r["id"],)).fetchone()["c"]
        n_usage = conn.execute("SELECT COUNT(*) c FROM usage_log WHERE prompt_id=?",
                               (r["id"],)).fetchone()["c"]
        pending = conn.execute(
            "SELECT kind, state FROM runs WHERE prompt_id=? AND state IN"
            " ('ready','generating_base','rating_base','candidate_ready',"
            " 'generating_candidate','comparing','paused_cap','paused_unknown','stopping','failed')"
            " ORDER BY id DESC", (r["id"],)).fetchall()
        exams_done = conn.execute(
            "SELECT COUNT(*) c FROM runs WHERE prompt_id=? AND kind='validate' AND state='done'",
            (r["id"],)).fetchone()["c"]
        v_off = v_trial = None
        if r["official_version_id"]:
            v_off = conn.execute("SELECT version_no FROM versions WHERE id=?",
                                 (r["official_version_id"],)).fetchone()
        if r["trial_version_id"]:
            v_trial = conn.execute("SELECT version_no FROM versions WHERE id=?",
                                   (r["trial_version_id"],)).fetchone()
        out.append({"id": r["id"], "name": r["name"], "note": r["note"],
                    "verification_status": "unverified",
                    "cases": n_cases, "usage": n_usage,
                    "official_v": v_off["version_no"] if v_off else None,
                    "trial_v": v_trial["version_no"] if v_trial else None,
                    "pending_runs": [dict(p) for p in pending],
                    "exams_done": exams_done})
    conn.close()
    return {"ok": True, "prompts": out}


@route("POST", r"/api/prompts")
def api_create_prompt(handler, m):
    b = jbody(handler)
    name = str(b.get("name") or "").strip() or "未命名提示词"
    content = str(b.get("content") or "").strip()
    if not content:
        raise ApiError("提示词内容不能为空。把你在用的提示词原样贴进来就行。")
    if len(content) > 20000:
        raise ApiError("提示词太长了（超过 2 万字）。先精简一下，或把固定说明放到例子里。")
    conn = db()
    cur = conn.execute(
        "INSERT INTO prompts(name, note, created_at) VALUES(?,?,?)",
        (name, str(b.get("note") or ""), now()))
    pid = cur.lastrowid
    vid = add_version(conn, pid, content, "原版", "import", "最初贴进来的版本")
    conn.commit()
    conn.close()
    return {"ok": True, "prompt_id": pid, "version_id": vid}


@route("GET", r"/api/prompts/(\d+)")
def api_get_prompt(handler, m):
    pid = int(m.group(1))
    conn = db()
    r = prompt_row(conn, pid)
    versions = conn.execute(
        "SELECT id, version_no, label, origin, note, created_at, LENGTH(content) sz"
        " FROM versions WHERE prompt_id=? ORDER BY version_no", (pid,)).fetchall()
    cases = conn.execute(
        "SELECT id, input_text, reference_text, source, source_group_id, used_in, created_at FROM cases"
        " WHERE prompt_id=? ORDER BY id DESC", (pid,)).fetchall()
    used_ids, used_hashes, used_groups = exam_exposure(conn, pid)
    public_cases = []
    seen_inputs, seen_groups = set(), set()
    for case in cases:
        value = dict(case)
        fingerprint, group = input_fingerprint(case["input_text"]), case["source_group_id"]
        eligible = (case["id"] not in used_ids and fingerprint not in used_hashes and
                    fingerprint not in seen_inputs and (not group or group not in used_groups | seen_groups))
        value["eligible_for_exam"] = eligible
        if eligible:
            seen_inputs.add(fingerprint)
            if group:
                seen_groups.add(group)
        public_cases.append(value)
    runs = conn.execute(
        "SELECT id, kind, state, base_version_id, candidate_version_id, cap_type, cap_value,"
        " spent_requests, error, verdict, created_at, updated_at FROM runs"
        " WHERE prompt_id=? ORDER BY id DESC", (pid,)).fetchall()
    public_runs = []
    for run in runs:
        value = dict(run)
        if value["verdict"]:
            value["verdict"] = json.dumps(compute_verdict(conn, get_run(conn, run["id"])), ensure_ascii=False)
        public_runs.append(value)
    conn.close()
    return {"ok": True,
            "prompt": {"id": r["id"], "name": r["name"], "note": r["note"],
                       "official_version_id": r["official_version_id"],
                       "verification_status": "unverified",
                       "trial_version_id": r["trial_version_id"],
                       "use_pref": r["use_pref"]},
            "versions": [dict(v) for v in versions],
            "cases": public_cases,
            "runs": public_runs}


@route("GET", r"/api/prompts/(\d+)/versions/(\d+)")
def api_get_version(handler, m):
    pid, vid = int(m.group(1)), int(m.group(2))
    conn = db()
    v = version_row(conn, vid, pid)
    conn.close()
    return {"ok": True, "version": dict(v)}


@route("POST", r"/api/prompts/(\d+)/versions")
def api_add_version(handler, m):
    pid = int(m.group(1))
    b = jbody(handler)
    content = str(b.get("content") or "").strip()
    if not content:
        raise ApiError("版本内容不能为空。")
    conn = db()
    prompt_row(conn, pid)
    vid = add_version(conn, pid, content, str(b.get("label") or ""), "manual",
                      str(b.get("note") or ""))
    conn.commit()
    conn.close()
    return {"ok": True, "version_id": vid}


@route("POST", r"/api/prompts/(\d+)/cases")
def api_add_cases(handler, m):
    pid = int(m.group(1))
    b = jbody(handler)
    items = b.get("cases") or []
    if not isinstance(items, list) or not items:
        raise ApiError("没有可保存的例子。")
    conn = db()
    prompt_row(conn, pid)
    saved, skipped = 0, 0
    for it in items:
        text = str(it.get("input") or "").strip()
        if not text:
            skipped += 1
            continue
        if len(text) > 20000:
            conn.close()
            raise ApiError("有一条例子超过 2 万字，先拆小或精简再贴。")
        conn.execute(
            "INSERT INTO cases(prompt_id, input_text, reference_text, source, source_group_id, created_at)"
            " VALUES(?,?,?,?,?,?)",
            (pid, text, str(it.get("reference") or ""), str(it.get("source") or "pasted"),
             str(it.get("source_group_id") or "").strip(), now()))
        saved += 1
    conn.commit()
    conn.close()
    msg = "已保存 %d 条例子。" % saved
    if skipped:
        msg += " 有 %d 条是空的，没保存。" % skipped
    return {"ok": True, "saved": saved, "skipped": skipped, "message": msg}


@route("POST", r"/api/prompts/(\d+)/adopt")
def api_adopt(handler, m):
    pid = int(m.group(1))
    b = jbody(handler)
    vid = b.get("version_id")
    force = b.get("force") is True
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prompt_row(conn, pid)
        v = version_row(conn, vid, pid)
        if b.get("run_id"):
            run = conn.execute("SELECT * FROM runs WHERE id=?", (b["run_id"],)).fetchone()
            if not run or run["prompt_id"] != pid or run["candidate_version_id"] != vid or run["kind"] != "validate":
                raise ApiError("这份比较记录不属于当前提示词和候选版本，不能用于采用。", 409)
        if not force:
            return {"ok": False, "need_force": True,
                    "verification_status": "unverified",
                    "message": "轻量比较尚不构成独立验证。可以自行设为使用版本，但会一直标记为未验证；也可保留试用版。"}
        conn.execute("UPDATE prompts SET official_version_id=? WHERE id=?", (vid, pid))
        conn.execute("UPDATE versions SET label='历史使用版' WHERE prompt_id=? AND label IN ('正式','使用中（未验证）')", (pid,))
        conn.execute("UPDATE versions SET label='使用中（未验证）' WHERE id=?", (vid,))
        conn.execute("INSERT INTO adoption_events(prompt_id,version_id,run_id,mode,content_hash,created_at) VALUES(?,?,?,'manual_unverified',?,?)",
                     (pid, vid, b.get("run_id"), input_fingerprint(v["content"]), now()))
        conn.commit()
        return {"ok": True, "verification_status": "unverified", "mode": "manual_unverified",
                "message": "已把 v%s 设为当前使用版（未独立验证）。原版本和采用记录均已保留。" % v["version_no"]}
    finally:
        conn.close()


@route("POST", r"/api/prompts/(\d+)/set_trial")
def api_set_trial(handler, m):
    pid = int(m.group(1))
    b = jbody(handler)
    conn = db()
    prompt_row(conn, pid)
    v = version_row(conn, b.get("version_id"), pid)
    conn.execute("UPDATE prompts SET trial_version_id=? WHERE id=?", (v["id"], pid))
    conn.execute("UPDATE versions SET label='试用' WHERE prompt_id=? AND label='试用'", (pid,))
    conn.execute("UPDATE versions SET label='试用' WHERE id=?", (v["id"],))
    conn.commit()
    conn.close()
    return {"ok": True, "message": "已把 v%s 设为试用版（未独立验证）。" % v["version_no"]}


@route("POST", r"/api/prompts/(\d+)/use_pref")
def api_use_pref(handler, m):
    pid = int(m.group(1))
    b = jbody(handler)
    pref = b.get("pref")
    if pref not in ("auto", "official", "trial"):
        raise ApiError("取值不对。")
    conn = db()
    prompt_row(conn, pid)
    conn.execute("UPDATE prompts SET use_pref=? WHERE id=?", (pref, pid))
    conn.commit()
    conn.close()
    return {"ok": True}

# ---- 运行 ----

@route("POST", r"/api/runs")
def api_create_run(handler, m):
    b = jbody(handler)
    pid = b.get("prompt_id")
    kind = b.get("kind")
    if kind not in ("explore", "validate"):
        raise ApiError("运行类型不对。")
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prompt_row(conn, pid)
        s = get_settings(conn)
        if not api_ready(s):
            conn.close()
            raise ApiError("还没配置 AI 接口。请先到「设置」里填好接口地址、密钥和模型名。")
        base_vid = b.get("base_version_id")
        base_vid = version_row(conn, base_vid, pid)["id"]
        cand_vid = b.get("candidate_version_id")
        if kind == "validate":
            if not cand_vid:
                conn.close()
                raise ApiError("考试需要指定要检验的试用版。")
            cand_vid = version_row(conn, cand_vid, pid)["id"]
            if cand_vid == base_vid:
                raise ApiError("使用版和试用版是同一版本，请先设置不同的试用版。未占用新例子。", 409)
        case_ids = b.get("case_ids") or []
        if (not isinstance(case_ids, list) or any(type(cid) is not int for cid in case_ids)
                or len(set(case_ids)) != len(case_ids)):
            conn.close()
            raise ApiError("请选择不重复的案例编号；重复提交同一条例子不能增加独立证据。")
        if kind == "explore" and not (2 <= len(case_ids) <= 8):
            conn.close()
            raise ApiError("探索比较贴 2—8 个例子就行，太多会白花钱。")
        if kind == "validate" and len(case_ids) < 5:
            conn.close()
            raise ApiError("考试至少需要 5 份没用过的新例子（建议 20 份以上）。")
        ok_cases = []
        ok_case_ids = []
        for cid in case_ids:
            c = conn.execute("SELECT * FROM cases WHERE id=? AND prompt_id=?",
                             (cid, pid)).fetchone()
            if not c:
                conn.close()
                raise ApiError("有例子不存在，请刷新后重试。")
            ok_cases.append(c)
            ok_case_ids.append(c["id"])
        if kind == "validate":
            used_ids, hashes, groups = exam_exposure(conn, pid)
            selected_hashes, selected_groups = set(), set()
            for c in ok_cases:
                fingerprint = input_fingerprint(c["input_text"])
                group = c["source_group_id"]
                if c["id"] in used_ids or fingerprint in hashes or group and group in groups:
                    conn.close()
                    raise ApiError("有例子已绑定探索、使用反馈或考过试；重新导入或换编号也不算新证据，请补充新来源。")
                if fingerprint in selected_hashes or group and group in selected_groups:
                    conn.close()
                    raise ApiError("这些例子包含相同内容或同一来源，不能按多份独立材料重复计数。")
                selected_hashes.add(fingerprint)
                if group:
                    selected_groups.add(group)
        cap_type = str(b.get("cap_type") or s["cap_type"])
        if cap_type == "money":
            pi, po = unit_price(s)
            if pi is None and po is None:
                cap_type = "requests"
        try:
            cap_value = float(b.get("cap_value") if b.get("cap_value") is not None
                              else s["cap_value"])
        except (TypeError, ValueError):
            conn.close()
            raise ApiError("请输入有效的正数上限。")
        if not math.isfinite(cap_value) or cap_value <= 0 or cap_type not in ("money", "requests"):
            conn.close()
            raise ApiError("上限须为有限正数，类型须为次数或金额。")
        cur = conn.execute(
            "INSERT INTO runs(prompt_id, kind, base_version_id, candidate_version_id, state,"
            " cap_type, cap_value, case_ids, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (pid, kind, base_vid, cand_vid, "ready", cap_type, cap_value,
             json.dumps(ok_case_ids), now(), now()))
        run_id = cur.lastrowid
        for c in ok_cases:
            used = json.loads(c["used_in"] or "[]")
            used.append(run_id)
            conn.execute("UPDATE cases SET used_in=? WHERE id=?", (json.dumps(used), c["id"]))
        conn.commit()
        conn.close()
        return {"ok": True, "run_id": run_id}
    finally:
        conn.close()


@route("GET", r"/api/runs/(\d+)")
def api_get_run(handler, m):
    run_id = int(m.group(1))
    conn = db()
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    total = len(json.loads(run["case_ids"] or "[]"))
    base_done = conn.execute(
        "SELECT COUNT(*) c FROM outputs WHERE run_id=? AND version_id=? AND status<>'dispatching'",
        (run_id, run["base_version_id"])).fetchone()["c"]
    cand_done = None
    if run["candidate_version_id"]:
        cand_done = conn.execute(
            "SELECT COUNT(*) c FROM outputs WHERE run_id=? AND version_id=? AND status<>'dispatching'",
            (run_id, run["candidate_version_id"])).fetchone()["c"]
    pairs_judged = conn.execute(
        "SELECT COUNT(*) c FROM pairs WHERE run_id=? AND rating_a IS NOT NULL",
        (run_id,)).fetchone()["c"]
    pairs_total = conn.execute(
        "SELECT COUNT(*) c FROM pairs WHERE run_id=?", (run_id,)).fetchone()["c"]
    public_run = dict(run)
    if run["state"] == "paused_unknown":
        interrupted = conn.execute("SELECT id,version_id FROM outputs WHERE run_id=? AND status='sent_unknown' "
                                   "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
        if interrupted:
            public_run.update(paused_output=interrupted["id"], paused_version=interrupted["version_id"])
    if public_run["verdict"]:
        public_run["verdict"] = json.dumps(compute_verdict(conn, run), ensure_ascii=False)
    conn.close()
    return {"ok": True, "run": public_run, "cases_total": total,
            "base_done": base_done, "cand_done": cand_done,
            "pairs_total": pairs_total, "pairs_judged": pairs_judged}


@route("POST", r"/api/runs/(\d+)/step/base")
@route("POST", r"/api/runs/(\d+)/step/candidate")
def api_run_step(handler, m):
    run_id = int(m.group(1))
    is_cand = handler.path.endswith("/step/candidate")
    body = jbody(handler)
    conn = db()
    conn.execute("BEGIN IMMEDIATE")
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    if run["kind"] == "validate" and run["candidate_version_id"] == run["base_version_id"]:
        conn.close()
        raise ApiError("这轮考试的两个版本相同，不能继续。请选不同的版本重新建轮。", 409)
    if body.get("skip_unknown") is not None and run["state"] != "paused_unknown":
        conn.close()
        raise ApiError("这条待核对记录已变化，请刷新。", 409)
    if run["state"] == "paused_unknown":
        interrupted = conn.execute("SELECT id,version_id FROM outputs WHERE run_id=? AND status='sent_unknown' "
                                   "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
        if (not interrupted or type(body.get("skip_unknown")) is not int
                or body["skip_unknown"] != interrupted["id"]
                or interrupted["version_id"] != run["candidate_version_id" if is_cand else "base_version_id"]):
            conn.close()
            raise ApiError("该条费用未知。请先核对，再明确选择跳过该条；不会重发。", 409)
    if run["state"] in ("generating_base", "generating_candidate", "stopping"):
        conn.close()
        raise ApiError("这一步已经在进行中，等它跑完就行。", 409)
    if run["state"] in ("comparing", "done"):
        conn.close()
        raise ApiError("这轮已经到比较环节了，不用重新生成。", 409)
    if is_cand:
        if not run["candidate_version_id"]:
            conn.close()
            raise ApiError("还没有要比较的新版本。")
        allowed = {"ready", "rating_base", "candidate_ready", "paused_cap", "paused_unknown", "failed", "stopped"}
        if run["kind"] == "explore" and run["state"] not in allowed:
            conn.close()
            raise ApiError("当前状态不能生成新版（%s）。" % run["state"])
        conn.execute("UPDATE runs SET state='generating_candidate', error=NULL, updated_at=? WHERE id=?",
                     (now(), run_id))
        vid = run["candidate_version_id"]
    else:
        conn.execute("UPDATE runs SET state='generating_base', error=NULL, updated_at=? WHERE id=?",
                     (now(), run_id))
        vid = run["base_version_id"]
    conn.commit()
    conn.close()
    threading.Thread(target=gen_worker, args=(run_id, vid), daemon=True).start()
    return {"ok": True}


@route("POST", r"/api/runs/(\d+)/cap")
def api_run_cap(handler, m):
    run_id = int(m.group(1))
    b = jbody(handler)
    try:
        cap_value = float(b.get("cap_value"))
    except (TypeError, ValueError):
        raise ApiError("上限要填一个数字。")
    if cap_value <= 0 or cap_value > 100000:
        raise ApiError("上限要在 0 到 100000 之间。")
    conn = db()
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    old = float(run["cap_value"] or 0)
    if cap_value <= old:
        conn.close()
        raise ApiError("新上限（%g）不比原来（%g）高，没有意义。" % (cap_value, old))
    conn.execute("UPDATE runs SET cap_value=?, updated_at=? WHERE id=?",
                 (cap_value, now(), run_id))
    conn.commit()
    conn.close()
    return {"ok": True, "message": "这轮的上限已从 %g 提高到 %g。点「继续」就能接着跑。"
            % (old, cap_value)}


@route("POST", r"/api/runs/(\d+)/stop")
def api_run_stop(handler, m):
    run_id = int(m.group(1))
    conn = db()
    conn.execute("UPDATE runs SET state='stopping', updated_at=? WHERE id=? AND state LIKE 'generating%'",
                 (now(), run_id))
    conn.commit()
    conn.close()
    return {"ok": True, "message": "正在停止。已经发出的调用会算进账，不会再有新调用。"}


@route("GET", r"/api/runs/(\d+)/outputs")
def api_run_outputs(handler, m):
    run_id = int(m.group(1))
    conn = db()
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    rows = conn.execute(
        "SELECT o.id, o.case_id, o.content, o.status, o.error, o.usable, o.problem_note,"
        " c.input_text, c.reference_text FROM outputs o JOIN cases c ON c.id=o.case_id"
        " WHERE o.run_id=? AND o.version_id=? ORDER BY c.id",
        (run_id, run["base_version_id"])).fetchall()
    conn.close()
    return {"ok": True, "outputs": [dict(r) for r in rows]}


@route("POST", r"/api/runs/(\d+)/ratings")
def api_run_ratings(handler, m):
    run_id = int(m.group(1))
    b = jbody(handler)
    ratings = b.get("ratings") or []
    conn = db()
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    n = 0
    for r in ratings:
        if not valid_usable(r.get("usable")):
            continue
        conn.execute("UPDATE outputs SET usable=?, problem_note=? WHERE id=? AND run_id=?",
                     (r["usable"], str(r.get("problem_note") or ""), r.get("output_id"), run_id))
        n += 1
    conn.commit()
    conn.close()
    return {"ok": True, "saved": n, "message": "已保存 %d 条评价。" % n}


@route("POST", r"/api/runs/(\d+)/improve")
def api_run_improve(handler, m):
    run_id = int(m.group(1))
    b = jbody(handler)
    problem = str(b.get("problem_summary") or "").strip()
    if not problem:
        raise ApiError("先用一两句话写下你最想解决的问题。")
    conn = db()
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    if not run["candidate_version_id"] is None and run["kind"] == "validate":
        conn.close()
        raise ApiError("考试环节不需要再改写。")
    settings = get_settings(conn)
    if not api_ready(settings):
        conn.close()
        raise ApiError("还没配置 AI 接口，请先到设置里填好。")
    hit, reason = cap_reached(conn, run, settings)
    if hit:
        conn.close()
        raise ApiError(reason)
    base_version = conn.execute("SELECT * FROM versions WHERE id=?",
                                (run["base_version_id"],)).fetchone()
    outs = conn.execute(
        "SELECT o.usable, o.problem_note, o.content, c.input_text FROM outputs o"
        " JOIN cases c ON c.id=o.case_id WHERE o.run_id=? AND o.version_id=? AND o.status='ok' ORDER BY c.id",
        (run_id, run["base_version_id"])).fetchall()
    conn.close()
    examples_txt = []
    for i, o in enumerate(outs, 1):
        verdict_cn = {"usable": "能直接用", "minor": "改改能用", "unusable": "不能用",
                      "unknown": "说不上来", None: "没评"}.get(o["usable"], "没评")
        block = "例子%d：\n输入：%s\n现在的输出：%s\n用户评价：%s" % (
            i, o["input_text"][:1500], (o["content"] or "")[:1500], verdict_cn)
        if o["problem_note"]:
            block += "\n用户指出的问题：" + o["problem_note"][:500]
        examples_txt.append(block)
    sys_prompt = (
        "你是一个提示词优化助手。用户有一个在用的提示词，在一些真实例子上表现不理想。\n"
        "请根据用户指出的问题，改写这个提示词，让它避免这些问题，同时保留原来做得好的地方。\n"
        "要求：\n"
        "1. 只改提示词本身，不要输出任何例子或解释性文字之外的内容。\n"
        "2. 改动要针对用户指出的问题，不要大幅重写无关部分。\n"
        "3. 按下面格式输出：\n"
        "【改动说明】一句话说明改了什么\n"
        "【新提示词】\n"
        "（紧接着输出完整的新提示词，可以直接拿来使用）")
    user_prompt = (
        "【现在的提示词】\n%s\n\n【真实例子与评价】\n%s\n\n【用户最想解决的问题】\n%s"
        % (base_version["content"], "\n\n".join(examples_txt), problem))
    result = call_llm(settings, [{"role": "system", "content": sys_prompt},
                                 {"role": "user", "content": user_prompt}],
                      max_tokens=4000, temperature=0.4, purpose="优化·生成改进版",
                      run_id=run_id, consent=b)
    if not result["ok"]:
        raise ApiError(result["error"], 502)
    conn = db()
    text = result["content"]
    change_note, new_content = "", ""
    m1 = re.search(r"【改动说明】\s*(.+)", text)
    m2 = re.search(r"【新提示词】\s*(.+)\s*$", text, re.S)
    if m1:
        change_note = m1.group(1).strip()
    if m2:
        new_content = m2.group(1).strip()
    else:
        new_content = text.strip()
    if not new_content:
        conn.close()
        raise ApiError("模型没有给出新提示词，可以重试一次。")
    pid = run["prompt_id"]
    if run["candidate_version_id"]:
        vid = run["candidate_version_id"]
        conn.execute("UPDATE versions SET content=?, note=? WHERE id=?",
                     (new_content, change_note, vid))
    else:
        vid = add_version(conn, pid, new_content, "试用", "improve", change_note,
                          parent=run["base_version_id"])
        conn.execute("UPDATE runs SET candidate_version_id=? WHERE id=?", (vid, run_id))
    conn.execute("UPDATE runs SET problem_summary=?, state='candidate_ready', updated_at=? WHERE id=?",
                 (problem, now(), run_id))
    conn.commit()
    conn.close()
    return {"ok": True, "version_id": vid, "change_note": change_note,
            "content": new_content, "spent": {"requests": 1}}


@route("POST", r"/api/runs/(\d+)/candidate")
def api_run_candidate(handler, m):
    run_id = int(m.group(1))
    b = jbody(handler)
    content = str(b.get("content") or "").strip()
    if not content:
        raise ApiError("新版本内容不能为空。")
    conn = db()
    run = get_run(conn, run_id)
    if not run or not run["candidate_version_id"]:
        conn.close()
        raise ApiError("这轮还没有新版本可改。", 404)
    conn.execute("UPDATE versions SET content=? WHERE id=?",
                 (content, run["candidate_version_id"]))
    conn.commit()
    conn.close()
    return {"ok": True}


@route("GET", r"/api/runs/(\d+)/pairs")
def api_run_pairs(handler, m):
    run_id = int(m.group(1))
    conn = db()
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    rows = conn.execute(
        "SELECT p.id, p.case_id, p.rating_a, p.rating_b, p.preference, p.a_is_candidate,"
        " oa.content ca, ob.content cb, c.input_text, c.reference_text"
        " FROM pairs p"
        " JOIN outputs oa ON oa.id=p.output_a_id JOIN outputs ob ON ob.id=p.output_b_id"
        " JOIN cases c ON c.id=p.case_id WHERE p.run_id=? ORDER BY p.id", (run_id,)).fetchall()
    out = []
    for r in rows:
        judged = bool(r["rating_a"] and r["rating_b"])
        out.append({
            "id": r["id"], "case_id": r["case_id"],
            "input": r["input_text"], "reference": r["reference_text"],
            "a": r["ca"], "b": r["cb"],
            "rating_a": r["rating_a"], "rating_b": r["rating_b"],
            "preference": r["preference"], "judged": judged,
            "a_is_candidate": bool(r["a_is_candidate"]) if judged else None,
        })
    conn.close()
    return {"ok": True, "pairs": out}


@route("POST", r"/api/pairs/(\d+)")
def api_rate_pair(handler, m):
    pid = int(m.group(1))
    b = jbody(handler)
    ra, rb, pref = b.get("rating_a"), b.get("rating_b"), b.get("preference")
    if not (valid_usable(ra) and valid_usable(rb) and valid_pref(pref)):
        raise ApiError("评价取值不对。两边都要选，可以说「说不上来」。")
    conn = db()
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute("SELECT run_id, output_a_id, output_b_id, a_is_candidate, rating_a, rating_b, preference "
                       "FROM pairs WHERE id=?", (pid,)).fetchone()
    if not row:
        conn.close()
        raise ApiError("找不到这份比较。", 404)
    # Once identities have been revealed, retries may read the same receipt, never change votes.
    if row["rating_a"] is not None or row["rating_b"] is not None:
        conn.close()
        if (ra, rb, pref) == (row["rating_a"], row["rating_b"], row["preference"]):
            return {"ok": True, "revealed": bool(row["a_is_candidate"])}
        raise ApiError("这份比较已经提交，不能在揭晓身份后改评。请刷新查看。", 409)
    conn.execute("UPDATE pairs SET rating_a=?, rating_b=?, preference=?, judged_at=? WHERE id=?",
                 (ra, rb, pref, now(), pid))
    # 每边的"能不能用"同时落到 outputs 上，供结论统计使用
    conn.execute("UPDATE outputs SET usable=? WHERE id=?", (ra, row["output_a_id"]))
    conn.execute("UPDATE outputs SET usable=? WHERE id=?", (rb, row["output_b_id"]))
    run_id = row["run_id"]
    left = conn.execute("SELECT COUNT(*) c FROM pairs WHERE run_id=? AND rating_a IS NULL",
                        (run_id,)).fetchone()["c"]
    if left == 0:
        run = get_run(conn, run_id)
        verdict = compute_verdict(conn, run)
        conn.execute("UPDATE runs SET state='done', verdict=?, updated_at=? WHERE id=?",
                     (json.dumps(verdict, ensure_ascii=False), now(), run_id))
    conn.commit()
    conn.close()
    return {"ok": True, "revealed": bool(row["a_is_candidate"])}


@route("GET", r"/api/runs/(\d+)/verdict")
def api_run_verdict(handler, m):
    run_id = int(m.group(1))
    conn = db()
    run = get_run(conn, run_id)
    if not run:
        conn.close()
        raise ApiError("找不到这轮运行。", 404)
    if not run["verdict"]:
        conn.close()
        return {"ok": True, "verdict": None}
    verdict = compute_verdict(conn, run)
    conn.close()
    return {"ok": True, "verdict": verdict}


@route("POST", r"/api/runs/(\d+)/save_trial")
def api_save_trial(handler, m):
    run_id = int(m.group(1))
    conn = db()
    run = get_run(conn, run_id)
    if not run or not run["candidate_version_id"]:
        conn.close()
        raise ApiError("这轮没有可保存的新版本。", 404)
    vid = run["candidate_version_id"]
    conn.execute("UPDATE prompts SET trial_version_id=? WHERE id=?", (vid, run["prompt_id"]))
    conn.execute("UPDATE versions SET label='试用' WHERE prompt_id=? AND label='试用'",
                 (run["prompt_id"],))
    conn.execute("UPDATE versions SET label='试用' WHERE id=?", (vid,))
    conn.commit()
    conn.close()
    return {"ok": True, "message": "已存为试用版。日常用过的输入只能用于探索，考试请另备新材料。"}


@route("GET", r"/api/exams")
def api_exams(handler, m):
    conn = db()
    rows = conn.execute(
        "SELECT p.id pid, p.name, p.trial_version_id, p.official_version_id,"
        " tv.version_no trial_v, ov.version_no official_v"
        " FROM prompts p"
        " LEFT JOIN versions tv ON tv.id=p.trial_version_id"
        " LEFT JOIN versions ov ON ov.id=p.official_version_id"
        " WHERE p.archived=0 AND p.trial_version_id IS NOT NULL ORDER BY p.id DESC").fetchall()
    out = []
    for r in rows:
        validated = conn.execute(
            "SELECT COUNT(*) c FROM runs WHERE kind='validate' AND prompt_id=? AND state='done'",
            (r["pid"],)).fetchone()["c"]
        fresh = 0
        if r["trial_version_id"]:
            ids, hashes, groups = exam_exposure(conn, r["pid"])
            for case in conn.execute("SELECT * FROM cases WHERE prompt_id=? ORDER BY id DESC", (r["pid"],)).fetchall():
                fingerprint, group = input_fingerprint(case["input_text"]), case["source_group_id"]
                if case["id"] not in ids and fingerprint not in hashes and (not group or group not in groups):
                    fresh += 1
                    hashes.add(fingerprint)
                    if group:
                        groups.add(group)
        last = conn.execute(
            "SELECT id, verdict FROM runs WHERE kind='validate' AND prompt_id=? AND state='done'"
            " ORDER BY id DESC LIMIT 1", (r["pid"],)).fetchone()
        out.append({"prompt_id": r["pid"], "name": r["name"],
                    "trial_version_id": r["trial_version_id"],
                    "official_version_id": r["official_version_id"],
                    "trial_v": r["trial_v"], "official_v": r["official_v"],
                    "validated": validated, "fresh_cases": fresh,
                    "last_run_id": last["id"] if last else None,
                    "last_verdict": compute_verdict(conn, get_run(conn, last["id"])) if last else None})
    conn.close()
    return {"ok": True, "exams": out}

# ---- 日常使用 ----

def pick_use_version(conn, prompt):
    if prompt["use_pref"] == "trial" and prompt["trial_version_id"]:
        return prompt["trial_version_id"], "试用版（未独立验证）"
    if prompt["use_pref"] == "official" and prompt["official_version_id"]:
        return prompt["official_version_id"], "使用版（未独立验证）"
    if prompt["official_version_id"]:
        return prompt["official_version_id"], "使用版（未独立验证）"
    if prompt["trial_version_id"]:
        return prompt["trial_version_id"], "试用版（未独立验证）"
    row = conn.execute("SELECT id, version_no FROM versions WHERE prompt_id=?"
                       " ORDER BY version_no DESC LIMIT 1", (prompt["id"],)).fetchone()
    return (row["id"], "v%d" % row["version_no"]) if row else (None, "")


@route("GET", r"/api/use/options")
def api_use_options(handler, m):
    conn = db()
    rows = conn.execute("SELECT id, name FROM prompts WHERE archived=0 ORDER BY id").fetchall()
    out = []
    for r in rows:
        p = conn.execute("SELECT * FROM prompts WHERE id=?", (r["id"],)).fetchone()
        vid, vlabel = pick_use_version(conn, p)
        version = version_row(conn, vid, p["id"]) if vid else None
        out.append({"id": r["id"], "name": r["name"], "version_id": vid,
                    "version_no": version["version_no"] if version else None,
                    "version_hash": input_fingerprint(version["content"]) if version else None,
                    "official_version_id": p["official_version_id"], "trial_version_id": p["trial_version_id"],
                    "version_label": vlabel, "use_pref": p["use_pref"]})
    conn.close()
    return {"ok": True, "options": out}


@route("POST", r"/api/use")
def api_use(handler, m):
    b = jbody(handler)
    pid = b.get("prompt_id")
    text = str(b.get("input") or "").strip()
    if not text:
        raise ApiError("先把要处理的输入贴进来。")
    if len(text) > 20000:
        raise ApiError("输入超过 2 万字，先精简一下。")
    conn = db()
    prompt_row(conn, pid)
    s = get_settings(conn)
    if not api_ready(s):
        conn.close()
        raise ApiError("还没配置 AI 接口，请先到设置里填好。")
    vid, vlabel = pick_use_version(conn, conn.execute(
        "SELECT * FROM prompts WHERE id=?", (pid,)).fetchone())
    if not vid:
        conn.close()
        raise ApiError("这条提示词还没有任何版本。")
    version = version_row(conn, vid, pid)
    conn.close()
    # Lightweight clients without a preview keep the old call contract. A displayed version
    # must match both identity and content, even when a draft is edited in another tab.
    if (("expected_version_id" in b and (type(b["expected_version_id"]) is not int
                                         or b["expected_version_id"] != vid))
            or ("expected_version_hash" in b and b["expected_version_hash"] != input_fingerprint(version["content"]))):
        raise ApiError("版本已变化，未发送。请重新选择提示词或版本，核对后再生成。", 409)
    result = call_llm(s, [{"role": "user", "content": render_prompt(version["content"], text)}],
                      max_tokens=2048, temperature=0.5, purpose="日常使用", scope=[pid, vid], consent=b)
    conn = db()
    known = result["outcome"] == "ok"
    est = est_cost_of(s, result["tokens_in"], result["tokens_out"]) if known else None
    cur = conn.execute(
        "INSERT INTO usage_log(prompt_id, version_id, input_text, output_text, status, error,"
        " tokens_in, tokens_out, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (pid, vid, text, result.get("content"), "ok" if result["ok"] else "error",
         result.get("error"), result["tokens_in"], result["tokens_out"], now()))
    uid = cur.lastrowid
    conn.commit()
    conn.close()
    if not result["ok"]:
        return {"ok": False, "use_id": uid, "message": result["error"]}
    return {"ok": True, "use_id": uid, "output": result["content"],
            "prompt_id": pid, "version_id": vid, "version_no": version["version_no"], "version_label": vlabel,
            "cost_note": "已收到输出，用量和费用待核对" if not known else ("本次约消耗 %d+%d tokens%s"
                          % (result["tokens_in"], result["tokens_out"],
                             ("，约 %.4f 元" % est) if est is not None else ""))}


@route("POST", r"/api/use/(\d+)/feedback")
def api_use_feedback(handler, m):
    uid = int(m.group(1))
    b = jbody(handler)
    fb = b.get("result")
    if fb not in ("as_is", "edited", "bad"):
        raise ApiError("反馈取值不对。")
    edited = str(b.get("edited_text") or "").strip()
    if fb == "edited" and not edited:
        raise ApiError("选了「改了改」，把你改后的文本贴进来，方便下次对比。")
    conn = db()
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute("SELECT * FROM usage_log WHERE id=?", (uid,)).fetchone()
    if not row:
        conn.close()
        raise ApiError("找不到这条使用记录。", 404)
    case_id = row["case_id"]
    if b.get("add_to_pool", True) and case_id is None:
        cur = conn.execute(
            "INSERT INTO cases(prompt_id, input_text, reference_text, source, created_at)"
            " VALUES(?,?,?,?,?)",
            (row["prompt_id"], row["input_text"], "", "usage", now()))
        case_id = cur.lastrowid
    conn.execute("UPDATE usage_log SET feedback=?, edited_text=?, case_id=? WHERE id=?",
                 (fb, edited if fb == "edited" else None, case_id, uid))
    conn.commit()
    conn.close()
    pool = "已存入例子池，可用于探索。" if case_id else "未存入例子池。"
    return {"ok": True, "case_id": case_id, "message": pool + "日常用过的输入不作为新考题。"}


@route("GET", r"/api/use/(\d+)")
def api_use_get(handler, m):
    uid = int(m.group(1))
    conn = db()
    row = conn.execute("SELECT * FROM usage_log WHERE id=?", (uid,)).fetchone()
    conn.close()
    if not row:
        raise ApiError("找不到这条使用记录。", 404)
    return {"ok": True, "usage": dict(row)}

# ---- 账本 ----

@route("GET", r"/api/ledger")
def api_ledger(handler, m):
    conn = db()
    rows = conn.execute("SELECT * FROM ledger ORDER BY id DESC LIMIT 200").fetchall()
    agg = conn.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(prompt_tokens),0) ti,"
        " COALESCE(SUM(completion_tokens),0) to_, COALESCE(SUM(est_cost),0) cost"
        " FROM ledger WHERE status='ok'").fetchone()
    month = conn.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(est_cost),0) cost FROM ledger"
        " WHERE status='ok' AND ts LIKE ?", (now()[:7] + "%",)).fetchone()
    pending = conn.execute("SELECT COUNT(*) FROM ledger WHERE status IN "
                           "('sent_unknown', 'usage_unknown')").fetchone()[0]
    conn.close()
    return {"ok": True, "entries": [dict(r) for r in rows], "unconfirmed": pending,
            "total": {"requests": agg["n"], "tokens_in": agg["ti"],
                      "tokens_out": agg["to_"],
                      "cost_est": agg["cost"] if agg["cost"] else None},
            "month": {"requests": month["n"],
                      "cost_est": month["cost"] if month["cost"] else None}}

# ---------------------------------------------------------------- Handler

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
        ".png": "image/png", ".ico": "image/x-icon"}


class Handler(BaseHTTPRequestHandler):
    server_version = "PromptLab/0.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, content_type, body):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass  # 客户端已断开（刷新/关标签页），无处可写，静默即可

    def _json(self, obj, code=200):
        self._send(code, "application/json; charset=utf-8",
                   json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _static(self, path):
        if path in ("/", "/index.html"):
            fp = os.path.join(STATIC_DIR, "index.html")
        else:
            name = os.path.basename(path)
            fp = os.path.join(STATIC_DIR, name)
            if not os.path.isfile(fp):
                self._json({"ok": False, "message": "页面不存在"}, 404)
                return
        try:
            with open(fp, "rb") as f:
                body = f.read()
        except OSError:
            self._json({"ok": False, "message": "文件读取失败"}, 500)
            return
        ext = os.path.splitext(fp)[1]
        self._send(200, MIME.get(ext, "application/octet-stream"), body)

    def _dispatch(self, method):
        path = self.path.split("?")[0]
        if method == "GET" and not path.startswith("/api/"):
            if path in ("/", "/index.html", "/app.js", "/style.css", "/favicon.ico"):
                return self._static(path)
            return self._json({"ok": False, "message": "接口不存在"}, 404)
        for m_, rx, fn in API_ROUTES:
            if m_ != method:
                continue
            match = rx.match(path)
            if match:
                try:
                    result = fn(self, match)
                    self._json(result)
                except (ConnectionResetError, BrokenPipeError):
                    return  # 客户端已断开，无需也不能再回错误响应
                except ApiError as e:
                    self._json({"ok": False, "message": e.msg, "retry_of": e.retry_of}, e.code)
                except Exception as e:  # noqa: BLE001 兜底，避免线程静默
                    self._json({"ok": False,
                                "message": "程序内部出错了：%s" % e}, 500)
                return
        self._json({"ok": False, "message": "接口不存在"}, 404)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

# ---------------------------------------------------------------- 入口

def find_free_port(start=8765):
    import socket
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def doctor():
    print("自检开始……")
    ok = True
    try:
        v = sys.version_info
        print("Python 版本：%d.%d.%d" % (v.major, v.minor, v.micro))
        if v.major < 3 or (v.major == 3 and v.minor < 8):
            print("!! 需要 Python 3.8 以上")
            ok = False
    except Exception as e:  # noqa: BLE001
        print("!! Python 版本读取失败：%s" % e)
        ok = False
    try:
        init_db()
        conn = db()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        print("数据库：正常（%s）" % DB_PATH)
    except Exception as e:  # noqa: BLE001
        print("!! 数据库异常：%s" % e)
        ok = False
    try:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            print("本地端口：可用")
    except OSError as e:
        print("!! 本地端口绑定失败：%s" % e)
        ok = False
    print("自检%s" % ("通过。" if ok else "发现问题，见上面。"))
    return 0 if ok else 1


def main():
    if "--check" in sys.argv:
        sys.exit(doctor())
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    try:
        workspace_lock = acquire_instance_lock(DB_PATH + ".service.lock")
    except OSError:
        sys.exit("无法独占工作区：请关闭其他实例或检查目录权限。")
    init_db()
    recover_interrupted()
    port_arg = None
    if "--port" in sys.argv:
        port_arg = int(sys.argv[sys.argv.index("--port") + 1])
    port = port_arg or find_free_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    url = "http://127.0.0.1:%d" % port
    print("=" * 46)
    print("  提示词优化实验室 · 单机版 v0.1")
    print("  已在本机启动：%s" % url)
    print("  数据保存在本机 data/lab.db，仅本机可访问。")
    print("  关掉这个窗口即退出程序。")
    print("=" * 46)
    threading.Timer(0.8, webbrowser.open, args=(url,)).start() if "--no-browser" not in sys.argv else None
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")
    finally:
        httpd.server_close()
        workspace_lock.close()


if __name__ == "__main__":
    main()
