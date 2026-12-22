"""Transactional run admission, distinct from executor and broker capacity."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from .models import utc_now

TERMINAL_RUN_STATUSES = ("completed", "rejected", "failed", "needs_evidence")

SQLITE_ADMISSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_admission_gate (id INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO agent_admission_gate(id) VALUES (1);
CREATE TABLE IF NOT EXISTS run_admissions (
    actor_hash TEXT NOT NULL, key_hash TEXT NOT NULL,
    actor_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
    run_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
    PRIMARY KEY(actor_hash,key_hash), FOREIGN KEY(run_id) REFERENCES runs(id)
);
CREATE INDEX IF NOT EXISTS idx_admissions_actor_run ON run_admissions(actor_hash,run_id);
"""

MYSQL_ADMISSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_admission_gate (id INT PRIMARY KEY) ENGINE=InnoDB;
INSERT IGNORE INTO agent_admission_gate(id) VALUES (1);
CREATE TABLE IF NOT EXISTS run_admissions (
    actor_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    key_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    actor_id VARCHAR(128) NOT NULL, payload_hash CHAR(64) NOT NULL,
    run_id CHAR(32) NOT NULL UNIQUE, created_at VARCHAR(40) NOT NULL,
    PRIMARY KEY(actor_hash,key_hash), INDEX idx_admissions_actor_run(actor_hash,run_id),
    FOREIGN KEY(run_id) REFERENCES runs(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""


class AdmissionError(RuntimeError):
    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code, self.status = code, status


def request_fingerprint(query: str, line_id: str, options: dict | None = None) -> str:
    encoded = json.dumps({"query": query, "line_id": line_id, **(options or {})}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class AdmissionRepository:
    def admit_run(self, run_id: str, query: str, line_id: str, actor_id: str,
                  request_key: str, max_active: int, max_per_user: int,
                  *, mode: str = "auto", follow_up_to: str | None = None) -> tuple[str, bool]:
        if not actor_id or len(actor_id) > 128 or any(ord(char) < 32 for char in actor_id):
            raise AdmissionError("INVALID_ACTOR", "创建者标识无效", 400)
        if not request_key or len(request_key) > 128 or any(ord(char) < 33 or ord(char) > 126 for char in request_key):
            raise AdmissionError("INVALID_IDEMPOTENCY_KEY", "Idempotency-Key须为1..128个可打印ASCII字符", 400)
        actor_hash = hashlib.sha256(actor_id.encode("utf-8")).hexdigest()
        key_hash = hashlib.sha256(request_key.encode("ascii")).hexdigest()
        options = {} if mode == "auto" else {"mode": mode}
        if follow_up_to:
            if self.admission_actor(follow_up_to) != actor_id:
                raise AdmissionError("INVALID_FOLLOW_UP", "请从本人已创建的任务发起追问", 400)
            parent = self.fetch_one("SELECT state_json FROM runs WHERE id=?", (follow_up_to,))
            assessment = json.loads(parent["state_json"] or "{}").get("evidence_assessment") or {}
            allowed_lines = {option["line_id"] for option in assessment.get("split_options", [])}
            if allowed_lines and (line_id not in allowed_lines or mode != "read_only"):
                raise AdmissionError("INVALID_SPLIT", "拆分诊断仅限原任务中的单条产线和只读模式", 400)
            options["follow_up_to"] = follow_up_to
        payload_hash = request_fingerprint(query, line_id, options)
        now = utc_now()
        # A single small admission lock serializes only acceptance, never model
        # execution/network I/O. It also makes active-count checks atomic across
        # API processes. Terminal status changes release capacity without counters.
        with self.session() as connection:
            if not self.locking_read_suffix:
                connection.execute("BEGIN IMMEDIATE").close()
            connection.execute("SELECT id FROM agent_admission_gate WHERE id=1" + self.locking_read_suffix).close()
            cursor = connection.execute(
                "SELECT run_id,payload_hash FROM run_admissions WHERE actor_hash=? AND key_hash=?" + self.locking_read_suffix,
                (actor_hash, key_hash),
            )
            existing = cursor.fetchone()
            cursor.close()
            if existing:
                if existing["payload_hash"] != payload_hash:
                    raise AdmissionError("IDEMPOTENCY_CONFLICT", "该请求键已用于不同的诊断内容", 409)
                return existing["run_id"], True
            terminal = "('completed','rejected','failed','needs_evidence')"
            cursor = connection.execute("SELECT COUNT(*) AS count FROM runs WHERE status NOT IN " + terminal)
            active = cursor.fetchone()["count"]
            cursor.close()
            if active >= max_active:
                raise AdmissionError("AGENT_CAPACITY_EXHAUSTED", "诊断任务容量已满，请稍后重试", 503)
            cursor = connection.execute(
                "SELECT COUNT(*) AS count FROM run_admissions a JOIN runs r ON r.id=a.run_id "
                "WHERE a.actor_hash=? AND r.status NOT IN " + terminal, (actor_hash,),
            )
            user_active = cursor.fetchone()["count"]
            cursor.close()
            if user_active >= max_per_user:
                raise AdmissionError("USER_TASK_LIMIT", "当前用户未完成诊断数已达上限", 429)
            connection.execute(
                "INSERT INTO runs(id,query,line_id,status,state_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                (run_id, query, line_id, "queued", json.dumps(options), now, now),
            ).close()
            self._insert_task(connection, run_id, "START")
            connection.execute(
                "INSERT INTO run_admissions(actor_hash,key_hash,actor_id,payload_hash,run_id,created_at) VALUES (?,?,?,?,?,?)",
                (actor_hash, key_hash, actor_id, payload_hash, run_id, now),
            ).close()
        return run_id, False

    def admission_actor(self, run_id: str) -> str | None:
        row = self.fetch_one("SELECT actor_id FROM run_admissions WHERE run_id=?", (run_id,))
        return row["actor_id"] if row else None
