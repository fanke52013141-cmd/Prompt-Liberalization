"""Slot-by-slot GEPA replay. No reference answers or duplicate output bodies.

SDK 0.1.4 re-evaluates its seed *before* loading its state and does not persist
the sampler RNG. Restart the deterministic search from its original seed and
serve all completed slots and proposals from verified application receipts.
This also recovers an interrupted partial batch without buying its prefix again.
"""
import json
from pathlib import Path

from .core import BizError, canonical_hash


def _invalid():
    return BizError("GEPA_RECEIPT_INVALID", "GEPA 评价收据缺失、顺序或内容不一致；未重复派发，请核对原运行。", status=409)


class MetricReceipts:
    def __init__(self, search, seed, limit):
        self.search = search
        self.db, self.rid = search.db, search.run_id
        self.identity = canonical_hash({"snapshot": search.snapshot, "seed": seed, "limit": limit})
        count, first, last = self.db.one(
            "SELECT COUNT(*),MIN(position),MAX(position) FROM gepa_metric_receipts WHERE run_id=?", (self.rid,))
        progress = self.db.one("SELECT COUNT(*) FROM run_events WHERE run_id=? AND type='gepa_evaluation'",
                               (self.rid,))[0]
        if (count and (first != 0 or last != count - 1)) or count > limit or (search.on_receipt and progress != count):
            raise _invalid()
        self.count = count
        if search.run_dir:
            checkpoint = Path(search.run_dir) / "gepa_state.bin"
            if checkpoint.exists():
                if not count:  # do not silently reset an old, unaccounted SDK run
                    raise _invalid()
                # Keep the previous SDK checkpoint available for inspection.
                # The application journal remains authoritative even on a crash
                # between this move and the SDK's next checkpoint.
                checkpoint.replace(checkpoint.with_suffix(".previous.bin"))

    def evaluate(self, position, body, item):
        identity = canonical_hash({"identity": self.identity, "position": position, "body": body, "case": item})
        if position < self.count:
            row = self.db.one("SELECT * FROM gepa_metric_receipts WHERE run_id=? AND position=?",
                              (self.rid, position))
            if not row or row["identity_hash"] != identity:
                raise _invalid()
            result = json.loads(row["result_json"])
            text = ""
            if result["output_id"]:
                stored = self.db.one("SELECT text FROM outputs WHERE id=? AND run_id=? AND item_id=?",
                                     (result["output_id"], self.rid, item["id"]))
                if not stored:
                    raise _invalid()
                text = stored["text"]
            result["output"] = text
            if canonical_hash(result) != row["result_hash"]:
                raise _invalid()
            return result
        if position != self.count:
            raise _invalid()
        result = self.search._evaluate_callback(body, item)
        fields = {k: v for k, v in result.items() if k != "output"}
        with self.db.tx() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self.search.require_running(conn)
            conn.execute("INSERT INTO gepa_metric_receipts(run_id,position,identity_hash,result_json,result_hash)"
                         " VALUES(?,?,?,?,?)", (self.rid, position, identity,
                                                json.dumps(fields, ensure_ascii=False), canonical_hash(result)))
            if self.search.on_receipt:
                self.search.on_receipt(conn, position + 1, self.search.versions.get(body), item, result)
        self.count += 1
        return result
