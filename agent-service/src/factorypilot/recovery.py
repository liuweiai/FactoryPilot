"""Read-time projection of authenticated internal MES events onto an immutable run report."""
from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .production_analytics import QUALITY_RELEASE_THRESHOLD

QUALITY_EVENT = "QUALITY_BATCH_INSPECTED"


class BatchInspection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    runId: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    lineId: str = Field(pattern=r"^LINE-[0-9]{2}$")
    deviceId: str = Field(pattern=r"^DEV-L[0-9]{2}-LASER$")
    batchId: str = Field(min_length=1, max_length=64)
    sequence: int = Field(ge=1, le=2_147_483_647)
    yieldRate: float = Field(ge=0, le=100, allow_inf_nan=False)
    criticalDefect: bool
    reportedBy: str | None = Field(default=None, min_length=1, max_length=100)


def _instant(value: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("MES events require timezone-aware timestamps")
    return stamp.astimezone(timezone.utc)


def validate_batch_event(event):
    if event.get("eventType") == QUALITY_EVENT:
        BatchInspection.model_validate(event["payload"])
        _instant(event["occurredAt"])


def project_recovery(run):
    """Deduplicate by business batch, independent of event ID and delivery order.

    Quality observations are advisory. They never change the inspection
    interval, close a work order, or overwrite an approved graph checkpoint.
    """
    state = run.get("state") or {}
    verification = state.get("verification") or {}
    order_id = (verification.get("readback") or {}).get("work_order_id")
    if (run.get("status") != "completed" or not order_id or not verification.get("write_state_verified")
            or state.get("evidence_assessment", {}).get("rule_version") != "optics-v2"):
        return
    now = datetime.now(timezone.utc)
    accepted = None
    batches = []
    for entry in run.get("events", []):
        if entry["step"] not in {"work_order", "quality_batch"}:
            continue
        event = entry["payload"]
        data = event.get("payload", {})
        if (event.get("aggregateId") != order_id or data.get("runId") != run["id"]
                or data.get("lineId") != run["line_id"] or data.get("deviceId") != state.get("device_id")):
            continue
        try:
            stamp = _instant(event["occurredAt"])
            if stamp > now or stamp < _instant(run["created_at"]):
                continue
            if (event.get("eventType") == "WORK_ORDER_VERIFY" and data.get("status") == "CLOSED"
                    and data.get("id") == order_id):
                accepted = max(accepted, stamp) if accepted else stamp
            elif event.get("eventType") == QUALITY_EVENT:
                batches.append((stamp, BatchInspection.model_validate(data)))
        except (KeyError, ValueError, TypeError, AttributeError, ValidationError):
            continue
    if not accepted:
        return
    by_batch, by_index = {}, {}
    conflict = False
    for stamp, batch in batches:
        if stamp <= accepted:
            continue
        record = (stamp, batch)
        if (by_batch.get(batch.batchId, record) != record or by_index.get(batch.sequence, record) != record):
            conflict = True
            break
        by_batch[batch.batchId] = by_index[batch.sequence] = record

    ordered = [by_index[key] for key in sorted(by_index)]
    streak = 0
    previous = None
    last_time = None
    for stamp, batch in ordered:
        if last_time and stamp < last_time:
            conflict = True
        if previous is not None and batch.sequence != previous + 1:
            streak = 0
        streak = streak + 1 if batch.yieldRate >= QUALITY_RELEASE_THRESHOLD and not batch.criticalDefect else 0
        previous, last_time = batch.sequence, stamp
    if conflict:
        streak = 0
    passed = streak >= 3
    if conflict:
        phase, note = "conflict", "验收后批次编号、顺序或读数冲突，暂停判断，请人工核查。"
    elif passed:
        phase, note = "passed", "连续三批模拟质检达标且无关键缺陷，具备人工复核条件。未自动放行或恢复参数。"
    elif ordered and streak == 0:
        phase, note = "failed", "最新批次未达标或存在关键缺陷，连续计数清零，继续加严观察。"
    else:
        phase, note = "observing", f"维修已验收，最近连续 {streak}/3 批质检达标，等待后续批次。"
    recent = ordered[-20:]
    rates = [batch.yieldRate for _, batch in recent]
    analysis = state["production_analysis"]
    analysis["recovery_validation"].update(
        status=phase, accepted_at=accepted.isoformat(), observed_batches=rates, total_batches=len(ordered),
        batch_ids=[batch.batchId for _, batch in recent], current_consecutive_batches=streak,
        latest_sequence=previous or 0,
        recent_batches=[{
            "sequence": batch.sequence, "batch_id": batch.batchId, "yield_rate": batch.yieldRate,
            "critical_defect": batch.criticalDefect, "occurred_at": stamp.isoformat(),
            "reported_by": batch.reportedBy,
        } for stamp, batch in recent],
        release_condition_met=passed,
    )
    verification.update(verification_batches=rates, release_condition_met=passed, note=note)
    for report in (state.get("report"), run.get("report")):
        if report:
            report.update(verification=verification, production_analysis=analysis, conclusion=note)
