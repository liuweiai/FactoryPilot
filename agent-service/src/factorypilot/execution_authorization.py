"""Per-invocation execution identity and approval checks for side-effecting tools.

HTTP service authentication is separate from this authorization.  Credentials
never enter the model's tool plan and are never installed in a process-global
run-to-lease map by an RPC handler.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator

from .durable_tasks import ExecutionLease, RunLeaseLost


class ActionAuthorizationError(ValueError):
    """An approved action, execution identity, or parameter binding is invalid."""


_current_execution: ContextVar[ExecutionLease | None] = ContextVar("factorypilot_tool_execution", default=None)


@contextmanager
def execution_context(lease: ExecutionLease) -> Iterator[None]:
    token = _current_execution.set(lease)
    try:
        yield
    finally:
        _current_execution.reset(token)


def current_execution() -> ExecutionLease | None:
    return _current_execution.get()


def plan_fingerprint(plan: Any) -> str:
    raw = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActionCredential:
    lease: ExecutionLease
    approval_id: str
    plan_hash: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "owner": self.lease.owner,
            "generation": self.lease.generation,
            "task_id": self.lease.task_id,
            "approval_id": self.approval_id,
            "plan_hash": self.plan_hash,
        }

    @classmethod
    def parse(cls, run_id: str, value: dict[str, Any] | None) -> "ActionCredential":
        if not isinstance(value, dict) or set(value) - {"owner", "generation", "task_id", "approval_id", "plan_hash"}:
            raise ActionAuthorizationError("A valid execution credential is required")
        owner, generation = value.get("owner"), value.get("generation")
        task_id, approval_id, fingerprint = value.get("task_id", ""), value.get("approval_id"), value.get("plan_hash")
        if (not isinstance(owner, str) or not 1 <= len(owner) <= 64
                or not isinstance(generation, int) or isinstance(generation, bool) or generation < 1
                or not isinstance(task_id, str) or len(task_id) > 160
                or not isinstance(approval_id, str) or not 1 <= len(approval_id) <= 100
                or (fingerprint is not None and (not isinstance(fingerprint, str) or len(fingerprint) != 64))):
            raise ActionAuthorizationError("A valid execution credential is required")
        return cls(ExecutionLease(run_id, task_id, owner, generation), approval_id, fingerprint)


def remote_credential(run_id: str, approval: dict[str, Any]) -> dict[str, Any]:
    lease = current_execution()
    if lease is None or lease.run_id != run_id:
        raise RunLeaseLost("Remote write tools require the current run execution context")
    approval_id = approval.get("approval_id")
    if not isinstance(approval_id, str) or not approval_id:
        raise ActionAuthorizationError("Remote write tools require a durable approval identifier")
    return ActionCredential(lease, approval_id, approval.get("plan_hash")).as_dict()


def _decode_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def verified_action(connection: Any, run_id: str, operation: str, parameters: dict[str, Any],
                    supplied_approval: dict[str, Any] | None, credential: ActionCredential | None,
                    *, require_durable_approval: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    """Call only inside the same fenced SQL transaction as the resource mutation."""
    cursor = connection.execute("SELECT line_id,status,approval_json,state_json FROM runs WHERE id=?", (run_id,))
    row = cursor.fetchone()
    cursor.close()
    if row is None:
        raise ActionAuthorizationError("The action does not reference a known run")
    approval = _decode_object(row["approval_json"])
    state = _decode_object(row["state_json"])
    # Compatibility is limited to direct, explicitly non-strict local test/demo
    # callers with no persisted approval.  Network tools always pass strict=True.
    if not approval and not require_durable_approval and credential is None:
        if not supplied_approval or supplied_approval.get("approved") is not True or not supplied_approval.get("approver"):
            raise ActionAuthorizationError("A valid approval is required")
        return supplied_approval, {"line_id": row["line_id"], "state": state, "legacy_local": True}
    if approval.get("approved") is not True or not approval.get("approver") or not approval.get("approval_id"):
        raise ActionAuthorizationError("No durable approval authorizes this action")
    if supplied_approval is not None and supplied_approval.get("approval_id") != approval["approval_id"]:
        raise ActionAuthorizationError("The supplied approval is not the current durable decision")
    if credential is not None and credential.approval_id != approval["approval_id"]:
        raise ActionAuthorizationError("Execution credential references a different approval")
    plan = state.get("action_plan")
    if not isinstance(plan, list):
        raise ActionAuthorizationError("The approved run has no executable action plan")
    approved_hash = approval.get("plan_hash")
    if approved_hash is not None:
        if not isinstance(approved_hash, str) or approved_hash != plan_fingerprint(plan):
            raise ActionAuthorizationError("The executable plan changed after approval")
        if credential is not None and credential.plan_hash != approved_hash:
            raise ActionAuthorizationError("Execution credential references a different plan")
    expected_tool = f"action-mcp.{operation}"
    candidates = [entry for entry in plan if isinstance(entry, dict) and entry.get("tool") == expected_tool]
    if len(candidates) != 1:
        raise ActionAuthorizationError("The tool is absent or ambiguous in the approved plan")
    action = candidates[0]
    approved_parameters = action.get("parameters")
    if not isinstance(approved_parameters, dict):
        raise ActionAuthorizationError("The approved tool has no parameter binding")
    expected = dict(approved_parameters)
    if operation == "tighten_inspection":
        if set(expected) != {"line_id", "interval_minutes"} or expected != parameters or parameters.get("line_id") != row["line_id"]:
            raise ActionAuthorizationError("Inspection parameters do not match the approved action")
    elif operation == "create_maintenance_order":
        # New plans approve the full request.  Legacy durable decisions had only
        # device/priority bindings; their bounded explanatory text is preserved.
        if approved_hash is not None:
            expected.setdefault("title", action.get("title"))
            expected.setdefault("description", action.get("description"))
            if set(expected) != {"device_id", "priority", "title", "description"} or expected != parameters:
                raise ActionAuthorizationError("Work-order parameters do not match the approved action")
        elif any(key not in {"device_id", "priority", "title", "description"} or parameters.get(key) != value for key, value in expected.items()):
            raise ActionAuthorizationError("Work-order parameters do not match the approved action")
        if (not {"device_id", "priority"}.issubset(expected)
                or parameters.get("device_id") != state.get("device_id")):
            raise ActionAuthorizationError("Work order does not match the approved run device")
    else:
        raise ActionAuthorizationError("The write tool is not allowed")
    if row["status"] != "executing":
        if row["status"] not in {"completed", "failed"} or not _has_committed_effect(connection, run_id, operation, parameters):
            raise ActionAuthorizationError("Only an executing approved run may perform a new tool side effect")
    return approval, {"line_id": row["line_id"], "state": state, "legacy_local": False}


def _has_committed_effect(connection: Any, run_id: str, operation: str, parameters: dict[str, Any]) -> bool:
    if operation == "create_maintenance_order":
        cursor = connection.execute("SELECT priority,title,description FROM work_orders WHERE run_id=? AND device_id=?",
                                    (run_id, parameters["device_id"]))
        row = cursor.fetchone()
        cursor.close()
        if row is not None and all(row[key] == parameters[key] for key in ("priority", "title", "description")):
            return True
    cursor = connection.execute("SELECT parameters_json FROM audit_logs WHERE run_id=? AND tool='action-mcp' "
                                "AND operation=? AND outcome IN ('success','java_core_success') ORDER BY id LIMIT 1",
                                (run_id, operation))
    row = cursor.fetchone()
    cursor.close()
    if row is None:
        return False
    recorded = _decode_object(row["parameters_json"])
    if operation == "tighten_inspection":
        return recorded.get("line_id") == parameters["line_id"] and recorded.get("after") == parameters["interval_minutes"]
    return all(recorded.get(key) == value for key, value in parameters.items())
