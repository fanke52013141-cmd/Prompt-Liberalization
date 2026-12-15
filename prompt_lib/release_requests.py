"""Project-scoped release receipts. Read and bind only under BEGIN IMMEDIATE."""
from dataclasses import dataclass

from .core import BizError, canonical_hash, now_iso


@dataclass(frozen=True)
class ReleaseRequest:
    project_id: str
    key_hash: str
    request_hash: str
    previous_id: str = ""

    @classmethod
    def lookup(cls, conn, pid, key, **payload):
        if key is None:
            return None  # Legacy API: each explicit POST records a separate event.
        if not isinstance(key, str) or not (1 <= len(key) <= 128) or not all(
                33 <= ord(c) <= 126 for c in key):
            raise BizError("IDEMPOTENCY_KEY_INVALID", "提交标识不正确，请刷新后重新操作。")
        digest = canonical_hash(payload)
        key_hash = canonical_hash(key)
        row = conn.execute("SELECT request_hash,release_id FROM release_requests "
                           "WHERE project_id=? AND key_hash=?", (pid, key_hash)).fetchone()
        if row and row["request_hash"] != digest:
            raise BizError("IDEMPOTENCY_CONFLICT", "这次提交的版本或参数已变化，请核对后重新操作。", status=409)
        # A hit is NOT permission to return the old result: the caller still
        # revalidates project, evidence, model binding and the live pointer.
        return cls(pid, key_hash, digest, row["release_id"] if row else "")

    def bind(self, conn, release_id):
        if not self.previous_id:
            conn.execute("INSERT INTO release_requests(project_id,key_hash,request_hash,release_id,created_at) "
                         "VALUES(?,?,?,?,?)", (self.project_id, self.key_hash, self.request_hash, release_id, now_iso()))
