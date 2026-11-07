"""Database-owned dispatch intent and renewable execution leases.

Broker delivery is at least once. Task IDs correlate messages; the SQL state and
leases, rather than task IDs, prevent concurrent execution and recover lost sends.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass


def now_ms() -> int:
    return int(time.time() * 1000)


class RunBusy(RuntimeError):
    def __init__(self, retry_after: float = 1):
        super().__init__("Run execution lease is held by another worker")
        self.retry_after = max(0.2, min(retry_after, 30))


class RunLeaseLost(RuntimeError):
    pass


@dataclass(frozen=True)
class ExecutionLease:
    run_id: str
    task_id: str
    owner: str
    generation: int


SQLITE_TASK_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL,
    approval_json TEXT, status TEXT NOT NULL, publish_attempts INTEGER NOT NULL DEFAULT 0,
    failure_attempts INTEGER NOT NULL DEFAULT 0, available_at INTEGER NOT NULL,
    publish_owner TEXT, publish_lease_until INTEGER NOT NULL DEFAULT 0,
    execution_owner TEXT, execution_lease_until INTEGER NOT NULL DEFAULT 0,
    last_error TEXT, updated_at INTEGER NOT NULL,
    UNIQUE(run_id,kind), FOREIGN KEY(run_id) REFERENCES runs(id)
);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_ready ON agent_tasks(status,available_at);
CREATE TABLE IF NOT EXISTS agent_execution_leases (
    run_id TEXT PRIMARY KEY, owner TEXT, lease_until INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0, FOREIGN KEY(run_id) REFERENCES runs(id)
);
"""

MYSQL_TASK_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id VARCHAR(160) PRIMARY KEY, run_id CHAR(32) NOT NULL, kind VARCHAR(16) NOT NULL,
    approval_json JSON, status VARCHAR(16) NOT NULL, publish_attempts INT NOT NULL DEFAULT 0,
    failure_attempts INT NOT NULL DEFAULT 0, available_at BIGINT NOT NULL,
    publish_owner VARCHAR(64), publish_lease_until BIGINT NOT NULL DEFAULT 0,
    execution_owner VARCHAR(64), execution_lease_until BIGINT NOT NULL DEFAULT 0,
    last_error VARCHAR(128), updated_at BIGINT NOT NULL,
    UNIQUE KEY uk_agent_task_kind(run_id,kind), INDEX idx_agent_tasks_ready(status,available_at),
    CONSTRAINT fk_agent_task_run FOREIGN KEY(run_id) REFERENCES runs(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS agent_execution_leases (
    run_id CHAR(32) PRIMARY KEY, owner VARCHAR(64), lease_until BIGINT NOT NULL DEFAULT 0,
    generation BIGINT NOT NULL DEFAULT 0,
    CONSTRAINT fk_agent_lease_run FOREIGN KEY(run_id) REFERENCES runs(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""


class DurableTaskRepository:
    def _insert_task(self, connection, run_id: str, kind: str, approval: dict | None = None) -> str:
        task_id = (f"run-start-{run_id}" if kind == "START" else
                   f"run-resume-{run_id}-{approval['approval_id']}")
        stamp = now_ms()
        cursor = connection.execute("SELECT run_id FROM agent_execution_leases WHERE run_id=?", (run_id,))
        existing_lease = cursor.fetchone()
        cursor.close()
        if existing_lease is None:
            # Existing leases need no duplicate-key write. In particular approval
            # owns the run row and must not then wait on the running worker's
            # lease row while that worker is writing a fenced event for the run.
            connection.execute(
                "INSERT OR IGNORE INTO agent_execution_leases(run_id,owner,lease_until,generation) VALUES (?,NULL,0,0)",
                (run_id,),
            ).close()
        connection.execute(
            "INSERT OR IGNORE INTO agent_tasks(task_id,run_id,kind,approval_json,status,available_at,updated_at) "
            "VALUES (?,?,?,?,'PENDING',?,?)",
            (task_id, run_id, kind, json.dumps(approval, ensure_ascii=False) if approval else None, stamp, stamp),
        ).close()
        return task_id

    def task(self, run_id: str, kind: str) -> dict | None:
        return self.fetch_one("SELECT * FROM agent_tasks WHERE run_id=? AND kind=?", (run_id, kind))

    def recover_tasks(self, recovery_seconds: int) -> None:
        stamp = now_ms()
        self.execute(
            "UPDATE agent_tasks SET status='DONE',execution_owner=NULL,execution_lease_until=0,"
            "publish_owner=NULL,publish_lease_until=0,updated_at=? WHERE status<>'DONE' AND EXISTS "
            "(SELECT 1 FROM runs r WHERE r.id=agent_tasks.run_id AND "
            "(r.status IN ('completed','rejected','failed','needs_evidence') OR (agent_tasks.kind='START' AND "
            "(r.status='awaiting_approval' OR r.approval_json IS NOT NULL))))",
            (stamp,),
        )
        self.execute(
            "UPDATE agent_tasks SET status='PENDING',publish_owner=NULL,publish_lease_until=0,"
            "execution_owner=NULL,execution_lease_until=0,available_at=?,updated_at=? WHERE "
            "(status='SENDING' AND publish_lease_until<=?) OR "
            "(status='SENT' AND available_at<=?) OR (status='RUNNING' AND execution_lease_until<=?)",
            (stamp, stamp, stamp, stamp, stamp),
        )
        # Backfill unfinished runs created by the previous schema. New requests
        # insert their intent in the original acceptance/approval transaction.
        rows = self.fetch_all(
            "SELECT r.id,r.approval_json FROM runs r WHERE r.status IN ('queued','running','executing') "
            "AND NOT EXISTS (SELECT 1 FROM agent_tasks t WHERE t.run_id=r.id AND t.status<>'DONE') LIMIT 100"
        )
        for row in rows:
            approval = json.loads(row["approval_json"]) if row["approval_json"] else None
            kind = "RESUME" if approval else "START"
            if self.task(row["id"], kind) is None:
                with self.session() as connection:
                    self._insert_task(connection, row["id"], kind, approval)

    def claim_publications(self, limit: int, lease_seconds: int) -> list[dict]:
        stamp = now_ms()
        candidates = self.fetch_all(
            "SELECT task_id FROM agent_tasks WHERE (status='PENDING' AND available_at<=?) "
            "OR (status='SENDING' AND publish_lease_until<=?) ORDER BY available_at,task_id LIMIT ?",
            (stamp, stamp, limit),
        )
        claimed = []
        for row in candidates:
            owner = uuid.uuid4().hex
            with self.session() as connection:
                cursor = connection.execute(
                    "UPDATE agent_tasks SET status='SENDING',publish_owner=?,publish_lease_until=?,"
                    "publish_attempts=publish_attempts+1,updated_at=? WHERE task_id=? AND "
                    "((status='PENDING' AND available_at<=?) OR (status='SENDING' AND publish_lease_until<=?))",
                    (owner, stamp + lease_seconds * 1000, stamp, row["task_id"], stamp, stamp),
                )
                won = cursor.rowcount == 1
                cursor.close()
                if won:
                    cursor = connection.execute("SELECT * FROM agent_tasks WHERE task_id=?", (row["task_id"],))
                    claimed.append(dict(cursor.fetchone()))
                    cursor.close()
        return claimed

    def publication_result(self, task: dict, sent: bool, recovery_seconds: int, error: Exception | None = None) -> None:
        delay = recovery_seconds if sent else min(60, 2 ** min(int(task["publish_attempts"]), 6))
        self.execute(
            "UPDATE agent_tasks SET status=?,available_at=?,publish_owner=NULL,publish_lease_until=0,"
            "last_error=?,updated_at=? WHERE task_id=? AND status='SENDING' AND publish_owner=?",
            ("SENT" if sent else "PENDING", now_ms() + delay * 1000,
             type(error).__name__ if error else None, now_ms(), task["task_id"], task["publish_owner"]),
        )

    def claim_execution(self, run_id: str, kind: str, lease_seconds: int) -> ExecutionLease | None:
        stamp = now_ms()
        owner = uuid.uuid4().hex
        allowed = ("queued", "running") if kind == "START" else ("running", "executing")
        with self.session() as connection:
            cursor = connection.execute(
                "UPDATE agent_execution_leases SET owner=?,lease_until=?,generation=generation+1 "
                "WHERE run_id=? AND (owner IS NULL OR lease_until<=?) AND EXISTS "
                "(SELECT 1 FROM runs r WHERE r.id=agent_execution_leases.run_id AND r.status IN (?,?) "
                "AND ((?='START' AND r.approval_json IS NULL) OR (?='RESUME' AND r.approval_json IS NOT NULL)))",
                (owner, stamp + lease_seconds * 1000, run_id, stamp, *allowed, kind, kind),
            )
            won = cursor.rowcount == 1
            cursor.close()
            if not won:
                return None
            cursor = connection.execute(
                "UPDATE agent_tasks SET status='RUNNING',execution_owner=?,execution_lease_until=?,"
                "publish_owner=NULL,publish_lease_until=0,updated_at=? WHERE run_id=? AND kind=? AND status<>'DONE'",
                (owner, stamp + lease_seconds * 1000, stamp, run_id, kind),
            )
            updated = cursor.rowcount == 1
            cursor.close()
            if not updated:
                connection.execute("UPDATE agent_execution_leases SET owner=NULL,lease_until=0 WHERE run_id=? AND owner=?", (run_id, owner)).close()
                return None
            cursor = connection.execute(
                "SELECT t.task_id,l.generation FROM agent_tasks t JOIN agent_execution_leases l ON l.run_id=t.run_id "
                "WHERE t.run_id=? AND t.kind=?", (run_id, kind),
            )
            row = cursor.fetchone()
            cursor.close()
            return ExecutionLease(run_id, row["task_id"], owner, int(row["generation"]))

    def execution_retry_after(self, run_id: str) -> float:
        row = self.fetch_one("SELECT lease_until FROM agent_execution_leases WHERE run_id=?", (run_id,))
        return max(1, ((row["lease_until"] if row else now_ms()) - now_ms()) / 1000)

    def renew_execution(self, lease: ExecutionLease, seconds: int) -> bool:
        stamp = now_ms()
        with self.session() as connection:
            cursor = connection.execute(
                "UPDATE agent_execution_leases SET lease_until=? WHERE run_id=? AND owner=? AND generation=? AND lease_until>?",
                (stamp + seconds * 1000, lease.run_id, lease.owner, lease.generation, stamp),
            )
            renewed = cursor.rowcount == 1
            cursor.close()
            if renewed:
                connection.execute(
                    "UPDATE agent_tasks SET execution_lease_until=?,updated_at=? WHERE task_id=? AND execution_owner=?",
                    (stamp + seconds * 1000, stamp, lease.task_id, lease.owner),
                ).close()
            return renewed

    def execution_is_current(self, lease: ExecutionLease) -> bool:
        return self.fetch_one(
            "SELECT run_id FROM agent_execution_leases WHERE run_id=? AND owner=? AND generation=? AND lease_until>?",
            (lease.run_id, lease.owner, lease.generation, now_ms()),
        ) is not None

    def finish_execution(self, lease: ExecutionLease, error: Exception | None, max_failures: int) -> bool:
        stamp = now_ms()
        with self.session() as connection:
            cursor = connection.execute(
                "UPDATE agent_execution_leases SET owner=NULL,lease_until=0 WHERE run_id=? AND owner=? AND generation=?",
                (lease.run_id, lease.owner, lease.generation),
            )
            owned = cursor.rowcount == 1
            cursor.close()
            if not owned:
                return False
            cursor = connection.execute(
                "SELECT t.*,r.status AS run_status,r.approval_json AS run_approval FROM agent_tasks t JOIN runs r ON r.id=t.run_id WHERE t.task_id=?",
                (lease.task_id,),
            )
            task = dict(cursor.fetchone())
            cursor.close()
            done = task["run_status"] in {"completed", "rejected", "failed", "needs_evidence"} or (task["kind"] == "START" and
                    (task["run_status"] == "awaiting_approval" or task["run_approval"] is not None))
            failures = int(task["failure_attempts"]) + int(error is not None)
            exhausted = not done and failures >= max_failures
            if exhausted:
                from .models import utc_now
                connection.execute("UPDATE runs SET status='failed',error=?,updated_at=? WHERE id=?",
                                   ("Task execution failure budget exhausted", utc_now(), lease.run_id)).close()
            connection.execute(
                "UPDATE agent_tasks SET status=?,failure_attempts=?,execution_owner=NULL,execution_lease_until=0,"
                "available_at=?,last_error=?,updated_at=? WHERE task_id=? AND execution_owner=?",
                ("DONE" if done or exhausted else "PENDING", failures, stamp + min(60, 2 ** min(failures, 6)) * 1000,
                 type(error).__name__ if error else None, stamp, lease.task_id, lease.owner),
            ).close()
            return True
