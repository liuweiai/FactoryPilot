from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .database import Database
from .retrieval import BM25Index, source
from .java_work_orders import JavaWorkOrderClient


class ToolValidationError(ValueError):
    """Raised when a tool request violates the explicit parameter policy."""


@dataclass(frozen=True)
class ToolPolicy:
    timeout_seconds: float = 3.0
    max_attempts: int = 2


class MesReadTools:
    """Read-only MES facade.

    The graph selects a named operation and validated parameters. It never receives
    a generic SQL execution tool, which prevents arbitrary model-generated SQL.
    """

    LINE_PATTERN = re.compile(r"^LINE-\d{2}$")
    DEVICE_PATTERN = re.compile(r"^DEV-L\d{2}-LASER$")

    def __init__(self, database: Database, policy: ToolPolicy | None = None):
        self.database = database
        self.policy = policy or ToolPolicy()

    def _validate_line(self, line_id: str) -> None:
        if not self.LINE_PATTERN.fullmatch(line_id):
            raise ToolValidationError("line_id 不符合 LINE-XX 白名单格式")

    def _validate_device(self, device_id: str) -> None:
        if not self.DEVICE_PATTERN.fullmatch(device_id):
            raise ToolValidationError("device_id 不符合设备白名单格式")

    def get_line_device(self, run_id: str, line_id: str) -> dict[str, Any]:
        self._validate_line(line_id)
        return self._read_with_audit(
            run_id,
            "get_line_device",
            {"line_id": line_id},
            lambda: self.database.fetch_one(
                "SELECT * FROM devices WHERE line_id=?", (line_id,)
            ),
        )

    def get_recent_alerts(
        self, run_id: str, device_id: str, hours: int = 24, limit: int = 20
    ) -> list[dict[str, Any]]:
        self._validate_device(device_id)
        if hours not in {8, 24, 72, 168}:
            raise ToolValidationError("hours 只允许 8/24/72/168")
        if not 1 <= limit <= 50:
            raise ToolValidationError("limit 必须在 1..50")
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        return self._read_with_audit(
            run_id,
            "get_recent_alerts",
            {"device_id": device_id, "hours": hours, "limit": limit},
            lambda: self.database.fetch_all(
                """
                SELECT id,code,level,message,occurred_at,acknowledged
                FROM alerts WHERE device_id=? AND occurred_at>=?
                ORDER BY occurred_at DESC LIMIT ?
                """,
                (device_id, since, limit),
            ),
        )

    def get_recent_quality(
        self, run_id: str, line_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        self._validate_line(line_id)
        if not 3 <= limit <= 30:
            raise ToolValidationError("limit 必须在 3..30")
        return self._read_with_audit(
            run_id,
            "get_recent_quality",
            {"line_id": line_id, "limit": limit},
            lambda: self.database.fetch_all(
                """
                SELECT b.id AS batch_id,b.started_at,b.produced_qty,b.good_qty,
                       ROUND(100.0*b.good_qty/b.produced_qty,2) AS yield_rate,
                       b.marking_speed,b.material_lot,i.defect_type,i.defect_qty,
                       pm.laser_power_percent,pm.temperature_c
                FROM batches b JOIN inspections i ON i.batch_id=b.id
                LEFT JOIN process_metrics pm ON pm.batch_id=b.id
                WHERE b.line_id=? ORDER BY b.started_at DESC LIMIT ?
                """,
                (line_id, limit),
            ),
        )

    def get_maintenance_history(
        self, run_id: str, device_id: str, limit: int = 10, month: str | None = None,
    ) -> list[dict[str, Any]]:
        self._validate_device(device_id)
        if not 1 <= limit <= 20:
            raise ToolValidationError("limit 必须在 1..20")
        if month is not None:
            if not isinstance(month, str) or not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", month):
                raise ToolValidationError("month 必须为 2000 至 2099 年间有效的 YYYY-MM 月份")
            # completed_at is stored as ISO-8601 UTC text in both database backends.
            start = datetime.strptime(month, "%Y-%m").date()
            end = (start + timedelta(days=32)).replace(day=1)
            return self._read_with_audit(
                run_id, "get_maintenance_history", {"device_id": device_id, "limit": limit, "month": month},
                lambda: self.database.fetch_all(
                    """
                    SELECT id,category,description,resolution,completed_at,COUNT(*) OVER () AS matched_count
                    FROM maintenance_records WHERE device_id=? AND completed_at>=? AND completed_at<?
                    ORDER BY completed_at DESC,id DESC LIMIT ?
                    """,
                    (device_id, start.isoformat(), end.isoformat(), limit),
                ),
            )
        return self._read_with_audit(
            run_id,
            "get_maintenance_history",
            {"device_id": device_id, "limit": limit},
            lambda: self.database.fetch_all(
                """
                SELECT id,category,description,resolution,completed_at
                FROM maintenance_records WHERE device_id=?
                ORDER BY completed_at DESC,id DESC LIMIT ?
                """,
                (device_id, limit),
            ),
        )

    def _read_with_audit(
        self,
        run_id: str,
        operation: str,
        parameters: dict[str, Any],
        callback: Callable[[], Any],
    ) -> Any:
        started = time.perf_counter()
        try:
            result = callback()
            outcome = f"success:{len(result) if isinstance(result, list) else int(result is not None)}"
            return result
        except Exception as exc:
            outcome = f"failed:{type(exc).__name__}"
            raise
        finally:
            self.database.audit(
                run_id,
                "DataAgent",
                "mes-mcp",
                operation,
                parameters,
                outcome,
                int((time.perf_counter() - started) * 1000),
            )


class KnowledgeTools:
    """Lexical retrieval over a fresh small-corpus SQL snapshot."""

    def __init__(self, database: Database, min_matches: int = 1):
        self.database = database
        self.min_matches = min_matches

    def search(self, run_id: str, query: str, top_k: int = 4) -> list[dict[str, Any]]:
        if not 1 <= top_k <= 8:
            raise ToolValidationError("top_k 必须在 1..8")
        started = time.perf_counter()
        docs = self.database.fetch_all("SELECT * FROM knowledge_docs")
        by_id = {doc["id"]: doc for doc in docs}
        scores = BM25Index(docs).score(query, self.min_matches)
        maximum = max(scores.values(), default=1)
        result = [source(by_id[key], scores[key] / maximum, {
            "backend": "lexical", "method": "bm25", "semantic": False, "bm25": round(scores[key], 5),
        }) for key in sorted(scores, key=lambda key: (-scores[key], key))[:top_k]]
        self.database.audit(
            run_id,
            "RCAAgent",
            "knowledge-mcp",
            "hybrid_search",
            {"query": query[:200], "top_k": top_k},
            f"success:{len(result)}",
            int((time.perf_counter() - started) * 1000),
        )
        return result

    @staticmethod
    def _keywords(query: str) -> set[str]:
        dictionary = {
            "良率",
            "打码",
            "激光",
            "模糊",
            "偏移",
            "功率",
            "能量",
            "镜片",
            "质量",
            "审批",
            "维护",
            "异常",
            "抽检", "检验", "加严", "批次", "放行", "隔离", "清洁", "光学", "光路",
            "粉尘", "保养", "维修", "审计", "参数", "复核", "确认", "写操作", "关闭",
        }
        # English identifiers and explicit domain terms are query-derived. Do
        # not inject optics/quality/safety into every unrelated request.
        return {word for word in dictionary if word in query} | set(re.findall(r"[a-z][a-z0-9_-]{2,}", query.lower()))



from contextlib import contextmanager
import json as _action_json

from .durable_tasks import RunLeaseLost
from .execution_authorization import ActionCredential, current_execution, verified_action


class SafeActionTools:
    """Resource-side approval and lease checks, sharing the mutation transaction."""

    def __init__(self, database: Database, work_order_client: JavaWorkOrderClient | None = None,
                 *, require_execution_lease: bool = False, require_durable_approval: bool = False):
        self.database = database
        self.work_order_client = work_order_client
        self.require_execution_lease = require_execution_lease
        self.require_durable_approval = require_durable_approval

    def _identity(self, run_id, approval, execution):
        if execution is not None:
            credential = ActionCredential.parse(run_id, execution)
            return credential.lease, credential
        lease = current_execution()
        if lease is not None:
            if lease.run_id != run_id:
                raise RunLeaseLost("Execution context does not match the requested run")
            credential = ActionCredential(lease, approval.get("approval_id", ""), approval.get("plan_hash"))
            return lease, credential
        if self.require_execution_lease:
            raise RunLeaseLost("This tool requires an explicit current execution credential")
        # Existing direct local tests may already hold a repository guard. Read it
        # without ever installing an RPC token in shared process state.
        return self.database.execution_guards.get(run_id), None

    @contextmanager
    def _authorized(self, run_id, operation, parameters, approval, execution=None):
        self.database.assert_execution(run_id)
        lease, credential = self._identity(run_id, approval, execution)
        with self.database.execution_session(run_id, guard_override=lease) as connection:
            durable, run = verified_action(connection, run_id, operation, parameters, approval, credential,
                                           require_durable_approval=self.require_durable_approval)
            yield connection, durable, run, credential

    def get_maintenance_order(self, run_id: str, device_id: str) -> dict[str, Any] | None:
        if not MesReadTools.DEVICE_PATTERN.fullmatch(device_id):
            raise ToolValidationError("device_id is outside the allowed device format")
        if self.work_order_client is not None:
            return self.work_order_client.get_for_run(run_id, device_id)
        return self.database.fetch_one(
            "SELECT * FROM work_orders WHERE run_id=? AND device_id=? ORDER BY created_at DESC", (run_id, device_id))

    def create_maintenance_order(self, run_id: str, device_id: str, priority: str,
                                 title: str, description: str, approval: dict[str, Any],
                                 execution: dict[str, Any] | None = None) -> dict[str, Any]:
        if priority not in {"P1", "P2", "P3"}:
            raise ToolValidationError("priority must be P1/P2/P3")
        if not MesReadTools.DEVICE_PATTERN.fullmatch(device_id):
            raise ToolValidationError("device_id is outside the allowed device format")
        if not 4 <= len(title) <= 80 or not 10 <= len(description) <= 500:
            raise ToolValidationError("Work-order text is outside the allowed lengths")
        requested = {"device_id": device_id, "priority": priority, "title": title, "description": description}
        started = time.perf_counter()
        if self.work_order_client is not None:
            # Release the Python SQL transaction before network I/O. The Java
            # resource must independently validate any supplied execution fence.
            with self._authorized(run_id, "create_maintenance_order", requested, approval, execution) as (_, durable, run, credential):
                line_id, actor = run["line_id"], durable["approver"]
                approval_id = durable.get("approval_id")
                binding = "bound_plan" if durable.get("plan_hash") else "legacy_parameters"
            try:
                if credential is None:
                    order = self.work_order_client.create(run_id, device_id, line_id, priority, title, description)
                else:
                    order = self.work_order_client.create(run_id, device_id, line_id, priority, title, description,
                                                          execution=credential.as_dict())
            except Exception:
                with self._authorized(run_id, "create_maintenance_order", requested, approval, execution) as (connection, _, _, _):
                    self.database.audit_in_session(connection, run_id, actor, "action-mcp", "create_maintenance_order",
                                                   {**requested, "approval_id": approval_id, "authorization_binding": binding}, "java_core_failed",
                                                   int((time.perf_counter() - started) * 1000))
                raise
            with self._authorized(run_id, "create_maintenance_order", requested, approval, execution) as (connection, _, _, _):
                self.database.audit_in_session(connection, run_id, actor, "action-mcp", "create_maintenance_order",
                                               {**requested, "approval_id": approval_id, "authorization_binding": binding}, "java_core_success",
                                               int((time.perf_counter() - started) * 1000))
            return {"work_order_id": order["id"], "status": order["status"], "backend": "java",
                    "device_id": device_id, "priority": priority, "title": title, "approval_id": approval_id}
        with self._authorized(run_id, "create_maintenance_order", requested, approval, execution) as (connection, durable, _, _):
            cursor = connection.execute("SELECT * FROM work_orders WHERE run_id=? AND device_id=? ORDER BY created_at LIMIT 1",
                                        (run_id, device_id))
            existing = cursor.fetchone()
            cursor.close()
            if existing:
                if any(existing[key] != requested[key] for key in ("priority", "title", "description")):
                    raise ToolValidationError("Work-order replay parameters conflict with the original action")
                order_id, order_status, replay = existing["id"], existing["status"], True
            else:
                order_id, order_status, replay = f"WO-{uuid.uuid4().hex[:8].upper()}", "created", False
                connection.execute("INSERT INTO work_orders VALUES (?,?,?,?,?,?,?,?)",
                                   (order_id, run_id, device_id, priority, title, description, order_status,
                                    datetime.now(timezone.utc).isoformat())).close()
            self.database.audit_in_session(connection, run_id, durable["approver"], "action-mcp", "create_maintenance_order",
                                           {**requested, "approval_id": durable.get("approval_id"),
                                            "authorization_binding": "bound_plan" if durable.get("plan_hash") else "legacy_parameters"},
                                           "idempotent_replay" if replay else "success",
                                           int((time.perf_counter() - started) * 1000))
        return {"work_order_id": order_id, "status": order_status, "idempotent": replay,
                "device_id": device_id, "priority": priority, "title": title, "approval_id": durable.get("approval_id")}

    def tighten_inspection(self, run_id: str, line_id: str, interval_minutes: int,
                           approval: dict[str, Any], execution: dict[str, Any] | None = None) -> dict[str, Any]:
        if not MesReadTools.LINE_PATTERN.fullmatch(line_id):
            raise ToolValidationError("line_id is outside the allowed line format")
        if interval_minutes not in {5, 10, 15, 30}:
            raise ToolValidationError("Inspection interval must be 5/10/15/30")
        requested = {"line_id": line_id, "interval_minutes": interval_minutes}
        started = time.perf_counter()
        with self._authorized(run_id, "tighten_inspection", requested, approval, execution) as (connection, durable, _, _):
            cursor = connection.execute("SELECT inspection_interval_minutes FROM line_controls WHERE line_id=?", (line_id,))
            before = cursor.fetchone()
            cursor.close()
            if before is None:
                raise ToolValidationError("The inspection line does not exist")
            cursor = connection.execute("SELECT id,parameters_json FROM audit_logs WHERE run_id=? AND tool='action-mcp' "
                                        "AND operation='tighten_inspection' AND outcome='success' ORDER BY id LIMIT 1", (run_id,))
            existing = cursor.fetchone()
            cursor.close()
            replay = existing is not None
            previous = before["inspection_interval_minutes"]
            if existing:
                original = _action_json.loads(existing["parameters_json"])
                if original.get("line_id") != line_id or original.get("after") != interval_minutes:
                    raise ToolValidationError("Inspection replay parameters conflict with the original action")
            if not replay:
                connection.execute("UPDATE line_controls SET inspection_interval_minutes=?,updated_at=? WHERE line_id=?",
                                   (interval_minutes, datetime.now(timezone.utc).isoformat(), line_id)).close()
            parameters = {"line_id": line_id, "before": previous, "after": previous if replay else interval_minutes,
                          "approval_id": durable.get("approval_id"),
                          "authorization_binding": "bound_plan" if durable.get("plan_hash") else "legacy_parameters"}
            self.database.audit_in_session(connection, run_id, durable["approver"], "action-mcp", "tighten_inspection",
                                           parameters, "idempotent_replay" if replay else "success",
                                           int((time.perf_counter() - started) * 1000))
        return {"status": "unchanged" if replay else "updated", "idempotent": replay, **parameters}
