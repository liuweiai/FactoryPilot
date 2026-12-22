from __future__ import annotations

import asyncio
import hmac
import json
import time
from contextlib import suppress
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

from .config import get_settings
from .models import ApprovalRequest, AuditLog, RunCreate, RunDetail, RunSummary
from .service import AgentService
from .recovery import validate_batch_event
from .task_queue import TaskDispatcher
from .async_reads import AsyncReadPool, ReadCapacityExceeded
from .admission import AdmissionError


TERMINAL_STATUSES = {"completed", "rejected", "failed", "needs_evidence"}
MAX_EVENT_CURSOR = 9_007_199_254_740_991  # Largest exact integer shared with JavaScript.


def resolve_event_cursor(after: int, last_event_id: str | None) -> int:
    """Native EventSource reconnect headers may be newer than the initial URL."""
    if not last_event_id:
        return after
    value = last_event_id.strip()
    if not value or not value.isascii() or not value.isdigit() or len(value) > 16:
        raise HTTPException(status_code=400, detail="Last-Event-ID 必须为非负安全整数")
    cursor = int(value)
    if cursor > MAX_EVENT_CURSOR:
        raise HTTPException(status_code=400, detail="Last-Event-ID 超出事件游标范围")
    return max(after, cursor)


@asynccontextmanager
async def lifespan(app: FastAPI):
    service = AgentService(get_settings())
    app.state.agent_service = service
    app.state.task_dispatcher = TaskDispatcher(get_settings())
    configuration = service.settings
    app.state.sse_reads = AsyncReadPool(configuration.sse_read_workers, configuration.sse_max_pending_reads,
                                       configuration.sse_max_connections)
    app.state.task_dispatcher.start(service)
    try:
        yield
    finally:
        await asyncio.to_thread(app.state.task_dispatcher.close)
        await service.coordinator.aclose()
        await asyncio.to_thread(app.state.sse_reads.close)
        service.close()
        del app.state.sse_reads


app = FastAPI(
    title="FactoryPilot Agent Service",
    version="0.1.0",
    description="MES 生产异常诊断与闭环处置 Agent（模拟数据 MVP）",
    lifespan=lifespan,
)
settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def verify_gateway(request: Request, call_next):
    """Prevent direct API bypass when the production gateway profile is enabled."""
    if settings.require_gateway_auth and request.url.path.startswith("/api/"):
        supplied = request.headers.get("x-gateway-secret", "")
        if not hmac.compare_digest(supplied, settings.gateway_shared_secret):
            from fastapi.responses import JSONResponse

            return JSONResponse(status_code=401, content={"detail": "请求必须经过受信任网关"})
    return await call_next(request)


def get_service(request: Request) -> AgentService:
    return request.app.state.agent_service


def get_dispatcher(request: Request) -> TaskDispatcher:
    return request.app.state.task_dispatcher


class MesEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    eventId: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    aggregateId: str = Field(min_length=1, max_length=64)
    eventType: str = Field(min_length=1, max_length=80)
    payload: dict = Field(default_factory=dict)
    occurredAt: str = Field(min_length=1, max_length=80)


@app.post("/api/internal/mes-events")
def receive_mes_event(payload: MesEventRequest, request: Request) -> dict[str, bool]:
    # Always enforce service authentication, including the permissive local demo profile.
    current_settings = get_service(request).settings
    supplied = request.headers.get("x-gateway-secret", "")
    if not supplied or not hmac.compare_digest(supplied, current_settings.gateway_shared_secret):
        raise HTTPException(status_code=401, detail="MES event delivery requires service authentication")
    event = payload.model_dump()
    if len(json.dumps(event, ensure_ascii=False).encode("utf-8")) > 65_536:
        raise HTTPException(status_code=413, detail="MES event payload is too large")
    run_id = event["payload"].get("runId")
    if run_id is not None and (not isinstance(run_id, str) or len(run_id) > 64):
        raise HTTPException(status_code=422, detail="MES event runId is invalid")
    try:
        validate_batch_event(event)
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="质检事件参数或时间格式不正确") from None
    try:
        inserted = get_service(request).database.receive_mes_event(event)
    except KeyError:
        raise HTTPException(status_code=404, detail="MES event references an unknown run") from None
    except ValueError:
        raise HTTPException(status_code=409, detail="MES event ID conflicts with an existing payload") from None
    return {"accepted": True, "duplicate": not inserted}


@app.get("/health")
def health(request: Request) -> dict[str, str | bool]:
    service = get_service(request)
    service.database.fetch_one("SELECT 1 AS ok")
    return {
        "status": "ok",
        "profile": settings.agent_mode,
        "data": settings.data_backend,
        "knowledge": settings.knowledge_backend,
        "tools": settings.tool_transport,
        "redis": service.coordinator.ping() if settings.redis_enabled else "disabled",
        "queue": settings.task_queue_backend,
        "work_orders": service.settings.work_order_backend,
        "neo4j": service.graph_knowledge.health() if settings.neo4j_enabled else "disabled",
        "a2a": service.vendor_expert.health() if settings.a2a_enabled else "disabled",
    }


@app.post("/api/runs", response_model=RunSummary, status_code=status.HTTP_202_ACCEPTED)
def create_run(
    payload: RunCreate, background_tasks: BackgroundTasks, request: Request, response: Response
) -> dict:
    service = get_service(request)
    supplied_actor = request.headers.get("x-actor-id")
    supplied_secret = request.headers.get("x-gateway-secret", "")
    # A caller-controlled identity is accepted only from an authenticated service.
    trusted = bool(supplied_secret) and hmac.compare_digest(supplied_secret, service.settings.gateway_shared_secret)
    if supplied_actor and not trusted:
        raise HTTPException(status_code=401, detail="创建者身份必须由受信任网关提供")
    actor_id = supplied_actor if supplied_actor and trusted else "local-demo"
    try:
        run = service.create_run(payload, actor_id=actor_id,
                                 idempotency_key=request.headers.get("idempotency-key"))
    except AdmissionError as exc:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=exc.status, content={"code": exc.code, "detail": str(exc)},
                            headers={"Retry-After": "5"} if exc.status in {429, 503} else {})
    response.headers["Idempotent-Replay"] = str(run.get("idempotent_replay", False)).lower()
    if run.get("idempotent_replay"):
        return run
    task_id = get_dispatcher(request).enqueue_start(
        run["id"], background_tasks, service
    )
    service.database.emit_event(
        run["id"],
        "queue",
        "诊断任务已持久化，等待调度",
        "completed",
        f"任务 {task_id} 已持久化；调度器会在发布失败后重试",
        {"task_id": task_id, "backend": settings.task_queue_backend},
        fenced=False,
    )
    return run


@app.get("/api/runs", response_model=list[RunSummary])
def list_runs(request: Request, limit: int = Query(default=30, ge=1, le=100)) -> list[dict]:
    return get_service(request).database.list_runs(limit)


@app.get("/api/audit-logs", response_model=list[AuditLog])
def list_audit_logs(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    run_id: str | None = Query(default=None, min_length=1, max_length=64),
) -> list[dict]:
    return get_service(request).database.list_audit_logs(limit=limit, run_id=run_id)


@app.get("/api/runs/{run_id}", response_model=RunDetail)
def get_run(run_id: str, request: Request) -> dict:
    run = get_service(request).database.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="任务不存在")
    return run


@app.post(
    "/api/runs/{run_id}/approval",
    response_model=RunSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
def approve_run(
    run_id: str,
    payload: ApprovalRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict:
    service = get_service(request)
    if payload.approved and not payload.plan_hash:
        raise HTTPException(status_code=422, detail="批准前请刷新任务并提交已核对的计划摘要")
    try:
        approval = service.approve(run_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在") from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    task_id = get_dispatcher(request).enqueue_resume(
        run_id, approval, background_tasks, service
    )
    service.database.emit_event(
        run_id,
        "approval_queue",
        "审批与恢复任务已持久化",
        "completed",
        f"任务 {task_id} 已持久化；调度器会在发布失败后重试",
        {"task_id": task_id, "backend": settings.task_queue_backend},
        fenced=False,
    )
    return service.database.get_run(run_id) or {}


@app.get("/api/runs/{run_id}/events")
async def stream_events(
    run_id: str,
    request: Request,
    after: int = Query(default=0, ge=0, le=MAX_EVENT_CURSOR),
) -> StreamingResponse:
    start_cursor = resolve_event_cursor(after, request.headers.get("last-event-id"))
    service = get_service(request)
    reader = getattr(app.state, "sse_reads", None)
    owned_reader = reader is None
    if owned_reader:
        reader = AsyncReadPool(settings.sse_read_workers, settings.sse_max_pending_reads, settings.sse_max_connections)
    if not reader.streams.acquire(blocking=False):
        if owned_reader:
            reader.close()
        raise HTTPException(status_code=503, detail="SSE connection capacity exhausted", headers={"Retry-After": "1"})
    try:
        if not await reader.call(service.database.get_run_status, run_id):
            raise HTTPException(status_code=404, detail="任务不存在")
    except Exception as exc:
        reader.streams.release()
        if owned_reader:
            reader.close()
        if isinstance(exc, ReadCapacityExceeded):
            raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "1"}) from None
        raise

    async def generator() -> AsyncIterator[str]:
        cursor = start_cursor
        idle_ticks = 0
        subscription = None
        next_subscription_attempt = 0.0
        try:
            while not await request.is_disconnected():
                run, events = await reader.call(service.database.read_event_page, run_id, cursor, settings.sse_event_page_size)
                if events:
                    idle_ticks = 0
                    for event in events:
                        cursor = event["id"]
                        yield f"id: {cursor}\nevent: timeline\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                else:
                    idle_ticks += 1
                if run and run["status"] in TERMINAL_STATUSES and not events:
                    payload = {"run_id": run_id, "status": run["status"]}
                    yield f"event: done\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    break
                if idle_ticks >= 20:
                    yield ": heartbeat\n\n"
                    idle_ticks = 0
                if len(events) >= settings.sse_event_page_size:
                    await asyncio.sleep(0)
                    continue
                if subscription is None and time.monotonic() >= next_subscription_attempt:
                    next_subscription_attempt = time.monotonic() + settings.redis_retry_interval_seconds
                    if hasattr(service.coordinator, "subscribe_async"):
                        # A notification channel is an optional latency hint.
                        # Database failures above still propagate normally.
                        try:
                            subscription = await service.coordinator.subscribe_async(run_id)
                        except (RedisError, OSError):
                            subscription = None
                if subscription:
                    try:
                        await subscription.get_message(ignore_subscribe_messages=True, timeout=0.5)
                    except (RedisError, OSError):
                        with suppress(RedisError, OSError):
                            await subscription.aclose()
                        subscription = None
                        next_subscription_attempt = time.monotonic() + settings.redis_retry_interval_seconds
                        if hasattr(service.coordinator, "subscription_failed"):
                            service.coordinator.subscription_failed()
                        await asyncio.sleep(0.5)
                else:
                    await asyncio.sleep(0.5)
        finally:
            try:
                if subscription:
                    with suppress(RedisError, OSError):
                        await subscription.aclose()
            finally:
                reader.streams.release()
                if owned_reader:
                    reader.close()

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
