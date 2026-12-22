from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from .fenced_checkpoint import FencedSqliteSaver
from langgraph.types import Command

from .analysis_engine import DemoRcaEngine, OpenAIRcaEngine
from .a2a.client import create_vendor_expert_client
from .config import Settings
from .coordination import RedisCoordinator
from .durable_tasks import ExecutionLease, RunBusy, RunLeaseLost
from .graph import FactoryPilotGraph
from .critic import policies_current
from .mcp_client_tools import create_remote_tools
from .milvus_knowledge import create_knowledge_tools
from .models import ApprovalRequest, RunCreate
from .mysql_database import create_database
from .neo4j_knowledge import create_graph_knowledge_tools
from .tools import KnowledgeTools, MesReadTools, SafeActionTools
from .java_work_orders import create_work_order_client
from .execution_authorization import execution_context


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "value"):
        return value.value
    return str(value)


class AgentService:
    """Owns the durable graph runtime and guards per-run execution concurrency."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.settings.ensure_directories()
        self.database = create_database(settings)
        self.database.initialize()
        self.coordinator = RedisCoordinator(settings)
        self.database.set_event_sink(self.coordinator.publish_run_signal)
        self._checkpoint_connection = sqlite3.connect(
            str(settings.checkpoint_path), check_same_thread=False
        )
        self.checkpointer = FencedSqliteSaver(self._checkpoint_connection, self.database)
        rca_engine = (
            OpenAIRcaEngine(
                settings.openai_model,
                settings.openai_api_key,
                settings.openai_base_url,
                settings.llm_fail_open,
                settings.llm_timeout_seconds,
                settings.llm_max_retries,
                max_output_tokens=settings.llm_max_output_tokens,
                max_context_chars=settings.llm_max_context_chars,
            )
            if settings.agent_mode == "llm"
            else DemoRcaEngine()
        )
        if settings.tool_transport == "mcp":
            mes_tools, knowledge_tools, action_tools = create_remote_tools(settings)
        else:
            mes_tools = MesReadTools(self.database)
            knowledge_tools = create_knowledge_tools(self.database, settings)
            action_tools = SafeActionTools(self.database, create_work_order_client(settings),
                                          require_durable_approval=True,
                                          require_execution_lease=settings.tool_require_execution_lease)
        self.knowledge_tools = knowledge_tools
        self.graph_knowledge = create_graph_knowledge_tools(self.database, settings)
        self.vendor_expert = create_vendor_expert_client(self.database, settings)
        factory = FactoryPilotGraph(
            self.database,
            mes_tools,
            knowledge_tools,
            action_tools,
            rca_engine,
            self.graph_knowledge,
            self.vendor_expert,
        )
        self.graph = factory.build(self.checkpointer)
        self._running: set[str] = set()
        self._leases: dict[str, ExecutionLease] = {}
        self._heartbeats = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        for stop, heartbeat in list(self._heartbeats.values()):
            stop.set()
            heartbeat.join(timeout=20)
        self.graph_knowledge.close()
        close_knowledge = getattr(self.knowledge_tools, "close", None)
        if callable(close_knowledge):
            close_knowledge()
        self.coordinator.close()
        self._checkpoint_connection.close()
        self.database.close()

    def config(self, run_id: str) -> dict[str, Any]:
        values = {"thread_id": run_id}
        lease = self._leases.get(run_id)
        if lease:
            values.update(execution_owner=lease.owner, execution_generation=lease.generation)
        return {"configurable": values, "recursion_limit": 30}

    def create_run(self, request: RunCreate, actor_id: str = "local-demo",
                   idempotency_key: str | None = None) -> dict[str, Any]:
        run_id = uuid.uuid4().hex
        run_id, replayed = self.database.admit_run(
            run_id, request.query, request.line_id, actor_id, idempotency_key if idempotency_key is not None else uuid.uuid4().hex,
            self.settings.admission_max_active, self.settings.admission_max_active_per_user,
            mode=request.mode, follow_up_to=request.follow_up_to,
        )
        if replayed:
            result = self.database.get_run(run_id) or {}
            result["idempotent_replay"] = True
            return result
        self.database.emit_event(
            run_id,
            "request",
            "接收异常请求",
            "completed",
            "已创建持久化诊断任务，等待工作流调度",
            request.model_dump(exclude_none=True),
            fenced=False,
        )
        result = self.database.get_run(run_id) or {}
        result["idempotent_replay"] = replayed
        return result

    def _invoke(self, run_id: str, payload: Any):
        with execution_context(self._leases[run_id]):
            return self.graph.invoke(payload, config=self.config(run_id))

    def start_run(self, run_id: str, propagate_transient: bool = False) -> None:
        if not self._claim(run_id, "START"):
            return
        execution_error = None
        try:
            run = self.database.get_run(run_id)
            if not run:
                return
            if run["status"] not in {"queued", "running"}:
                return
            initial = {
                "run_id": run_id,
                "query": run["query"],
                "requested_at": run["created_at"],
                "line_id": run["line_id"],
                "mode": run["state"].get("mode", "auto"),
                "follow_up_to": run["state"].get("follow_up_to"),
                "evidence": [],
            }
            snapshot = self.graph.get_state(self.config(run_id))
            if snapshot.values and snapshot.next:
                self._invoke(run_id, None)
            elif not snapshot.values:
                self._invoke(run_id, initial)
            state = self._save_graph_state(run_id)
            if state.get("report", {}).get("outcome") == "read_only":
                self.database.update_run(run_id, status="completed", error=None)
        except RunLeaseLost:
            execution_error = RunLeaseLost()
            raise
        except Exception as exc:
            execution_error = exc
            if propagate_transient:
                self.database.emit_event(
                    run_id,
                    "queue_retry",
                    "分布式任务等待重试",
                    "waiting",
                    f"{type(exc).__name__}: 工作进程将按退避策略重试",
                    idempotency_key=f"queue_retry:{type(exc).__name__}",
                )
                raise
            self._mark_failed(run_id, exc)
        finally:
            self._release(run_id, execution_error)

    def approve(self, run_id: str, request: ApprovalRequest) -> dict[str, Any]:
        run = self.database.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        if run["status"] != "awaiting_approval":
            raise RuntimeError(f"当前状态 {run['status']} 不允许审批")
        if request.approved and (
            run.get("state", {}).get("evidence_assessment", {}).get("status") != "ready"
            or not FactoryPilotGraph._has_canonical_plan(run.get("state", {}))
        ):
            raise RuntimeError("该任务缺少当前版本的证据评估或完整动作参数，请补充资料后新建诊断并重新审批")
        if request.approved and not policies_current(self.database):
            raise RuntimeError("适用规范已变化，请拒绝旧计划并重新诊断")
        approval = {
            **({"plan_hash": request.plan_hash} if request.plan_hash else {}),
            "approval_id": f"APR-{uuid.uuid4().hex[:10].upper()}",
            "approved": request.approved,
            "approver": request.approver,
            "comment": request.comment,
        }
        # The conditional update and durable decision share a transaction across processes.
        if not self.database.reserve_approval(run_id, approval):
            raise RuntimeError("当前任务已被其他审批请求处理，请刷新状态")
        return approval

    def resume_run(
        self,
        run_id: str,
        approval: dict[str, Any],
        propagate_transient: bool = False,
    ) -> None:
        if not self._claim(run_id, "RESUME"):
            return
        execution_error = None
        try:
            run = self.database.get_run(run_id)
            if not run or run["status"] not in {"executing", "running"}:
                return
            # The durable decision is authoritative; old/repeated broker messages
            # cannot replace the accepted approval with their serialized payload.
            approval = run["approval"] or approval
            self.database.emit_event(
                run_id,
                "approval_decision",
                "人工审批决定",
                "completed",
                f"{approval['approver']} 已{'批准' if approval['approved'] else '拒绝'}处置方案",
                approval,
            )
            self.database.audit(
                run_id,
                approval["approver"],
                "approval-gate",
                "approve_action_plan",
                {"approved": approval["approved"], "comment": approval["comment"]},
                "approved" if approval["approved"] else "rejected",
                0,
            )
            snapshot = self.graph.get_state(self.config(run_id))
            if snapshot.values and not snapshot.next and snapshot.values.get("report"):
                self._finalize_run(run_id, approval)
                return
            if not snapshot.values:
                raise RuntimeError("Approved run is missing its workflow checkpoint; manual review is required")
            # SQL can accept approval immediately before a killed START worker
            # flushes its interrupt checkpoint. Complete that pending pause,
            # then apply the durable decision to the now-recorded interrupt.
            for attempt in range(2):
                self._invoke(run_id, Command(resume=approval))
                recovered = self.graph.get_state(self.config(run_id))
                if recovered.values.get("report"):
                    break
                paused = any(task.name == "approval" and task.interrupts for task in recovered.tasks)
                if not paused or attempt:
                    raise RuntimeError("Workflow did not reach a verified terminal result after approval recovery")
            self._finalize_run(run_id, approval)
        except RunLeaseLost:
            execution_error = RunLeaseLost()
            raise
        except Exception as exc:
            execution_error = exc
            if propagate_transient:
                self.database.emit_event(
                    run_id,
                    "queue_resume_retry",
                    "审批恢复任务等待重试",
                    "waiting",
                    f"{type(exc).__name__}: 工作进程将按退避策略重试",
                    idempotency_key=f"queue_resume_retry:{type(exc).__name__}",
                )
                raise
            self._mark_failed(run_id, exc)
        finally:
            self._release(run_id, execution_error)

    def _finalize_run(self, run_id: str, approval: dict[str, Any]) -> None:
        # Persist the final state/report before exposing a terminal status to SSE.
        state = self._save_graph_state(run_id)
        if state.get("report", {}).get("outcome") == "needs_evidence":
            self.database.update_run(run_id, status="needs_evidence", error=None)
            return
        verification = state.get("verification", {})
        if not approval["approved"]:
            status, error = "rejected", None
        elif verification.get("write_state_verified") is not True:
            status = "failed"
            error = verification.get("note", "缺少写入验证结果，需人工核查。")
        else:
            status, error = "completed", None
        self.database.update_run(run_id, status=status, error=error)

    def _save_graph_state(self, run_id: str) -> dict[str, Any]:
        snapshot = self.graph.get_state(self.config(run_id))
        serialized = json.dumps(snapshot.values, ensure_ascii=False, default=_json_default)
        self.database.update_run(run_id, state_json=serialized)
        return dict(snapshot.values)

    def _mark_failed(self, run_id: str, exc: Exception) -> None:
        self.database.update_run(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        self.database.emit_event(
            run_id,
            "error",
            "工作流执行失败",
            "failed",
            f"{type(exc).__name__}: {exc}",
            idempotency_key=f"error:{type(exc).__name__}",
        )

    def mark_queue_failed(self, run_id: str, exc: Exception) -> None:
        self._mark_failed(run_id, exc)

    @staticmethod
    def _eligible(run, kind):
        if not run:
            return False
        if kind == "START":
            return run["status"] in {"queued", "running"} and not run["has_approval"]
        return run["status"] in {"running", "executing"} and bool(run["has_approval"])

    def _claim(self, run_id: str, kind: str = "START") -> bool:
        if not self._eligible(self.database.get_run_status(run_id), kind):
            return False
        with self._lock:
            if run_id in self._running:
                raise RunBusy()
            self._running.add(run_id)
        try:
            lease = self.database.claim_execution(run_id, kind, self.settings.task_execution_lease_seconds)
            if lease is None:
                if not self._eligible(self.database.get_run_status(run_id), kind):
                    with self._lock:
                        self._running.discard(run_id)
                    return False
                task = self.database.task(run_id, kind)
                if task and task["status"] == "DONE":
                    with self._lock:
                        self._running.discard(run_id)
                    return False
                raise RunBusy(self.database.execution_retry_after(run_id))
            stop = threading.Event()

            def renew():
                interval = min(self.settings.task_heartbeat_seconds, self.settings.task_execution_lease_seconds / 3)
                while not stop.wait(interval):
                    try:
                        if not self.database.renew_execution(lease, self.settings.task_execution_lease_seconds):
                            return
                    except Exception:
                        # No unsafe local success: fenced repository writes will
                        # reject this worker if the durable lease has expired.
                        return

            heartbeat = threading.Thread(target=renew, name="run-heartbeat", daemon=True)
            self._leases[run_id] = lease
            self._heartbeats[run_id] = (stop, heartbeat)
            self.database.execution_guards[run_id] = lease
            heartbeat.start()
            return True
        except Exception:
            with self._lock:
                self._running.discard(run_id)
            raise

    def _release(self, run_id: str, error: Exception | None = None) -> None:
        stop, heartbeat = self._heartbeats.pop(run_id)
        stop.set()
        heartbeat.join(timeout=20)
        lease = self._leases.pop(run_id)
        self.database.execution_guards.pop(run_id, None)
        try:
            if not isinstance(error, RunLeaseLost):
                self.database.finish_execution(lease, error, self.settings.task_max_failures)
        finally:
            with self._lock:
                self._running.discard(run_id)
