from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


RunStatus = Literal[
    "queued",
    "running",
    "awaiting_approval",
    "executing",
    "completed",
    "rejected",
    "failed",
    "needs_evidence",
]


class RunCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    query: str = Field(min_length=5, max_length=500)
    line_id: str = Field(default="LINE-02", pattern=r"^LINE-[0-9]{2}$")
    mode: Literal["auto", "read_only"] = "auto"
    follow_up_to: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class ApprovalRequest(BaseModel):
    plan_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    approved: bool
    approver: str = Field(min_length=2, max_length=50)
    comment: str = Field(default="", max_length=500)


class Evidence(BaseModel):
    id: str
    source_type: Literal[
        "mes", "alarm", "quality", "maintenance", "knowledge", "analytics", "graph", "a2a"
    ]
    title: str
    excerpt: str
    source_ref: str
    score: float = Field(ge=0, le=1)


class RootCauseHypothesis(BaseModel):
    cause: str
    confidence: float = Field(ge=0, le=1)
    reasoning: str
    evidence_ids: list[str]


class ActionItem(BaseModel):
    tool: str
    title: str
    description: str
    risk: Literal["low", "medium", "high"]
    parameters: dict[str, Any]


class TimelineEvent(BaseModel):
    id: int
    run_id: str
    step: str
    title: str
    status: Literal["running", "completed", "waiting", "failed", "skipped"]
    detail: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class AuditLog(BaseModel):
    id: int
    run_id: str
    actor: str
    tool: str
    operation: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    outcome: str
    duration_ms: int
    created_at: str


class RunSummary(BaseModel):
    id: str
    query: str
    line_id: str
    status: RunStatus
    severity: str | None = None
    risk_level: str | None = None
    created_at: str
    updated_at: str


class RunDetail(RunSummary):
    state: dict[str, Any] = Field(default_factory=dict)
    events: list[TimelineEvent] = Field(default_factory=list)
    approval: dict[str, Any] | None = None
    report: dict[str, Any] | None = None
