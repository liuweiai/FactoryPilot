from __future__ import annotations

import hmac
import json
import logging
import time
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from ..config import Settings, get_settings


settings = get_settings()


@asynccontextmanager
async def lifespan(_app):
    try:
        yield
    finally:
        await store.aclose()


app = FastAPI(
    title="LM-5000 Equipment Vendor Expert Agent",
    version="1.0.0",
    description="Independent A2A equipment-vendor expert for FactoryPilot",
    lifespan=lifespan,
)


class TaskStoreUnavailable(RuntimeError):
    pass


class TaskTooLarge(ValueError):
    pass


_UNAVAILABLE = object()


class VendorTaskStore:
    """Short-lived read-only diagnostic tasks, with explicit local degradation.

    Local fallback is process-local and capped; it is not a durable business
    ledger. Java/SQL still owns work orders, approvals and execution leases.
    """

    def __init__(self, configuration: Settings | None = None):
        self.settings = configuration or settings
        self.memory: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self.redis: Redis | None = None
        self.mode = "redis_unchecked" if self.settings.redis_enabled else "memory_local"
        self._next_retry = 0.0
        if self.settings.redis_enabled:
            self.redis = Redis.from_url(
                self.settings.redis_url,
                decode_responses=True,
                max_connections=self.settings.redis_max_connections,
                socket_connect_timeout=self.settings.redis_connect_timeout_seconds,
                socket_timeout=self.settings.redis_socket_timeout_seconds,
                retry=Retry(NoBackoff(), 0),
            )

    def _key(self, task_id: str) -> str:
        return f"{self.settings.redis_key_prefix.rstrip(':')}:a2a:task:{task_id}"

    def _decode(self, raw: str) -> dict[str, Any]:
        if len(raw.encode("utf-8")) > self.settings.vendor_task_max_bytes:
            raise TaskStoreUnavailable("Stored vendor task exceeds its size budget")
        try:
            task = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise TaskStoreUnavailable("Stored vendor task is invalid") from exc
        if not isinstance(task, dict) or not isinstance(task.get("id"), str):
            raise TaskStoreUnavailable("Stored vendor task is invalid")
        return task

    async def _call(self, method: str, *args, **kwargs):
        if self.redis is None:
            return _UNAVAILABLE
        if time.monotonic() < self._next_retry:
            if not self.settings.redis_fail_open:
                raise TaskStoreUnavailable("Vendor task store temporarily unavailable")
            self.mode = "memory_degraded"
            return _UNAVAILABLE
        try:
            result = await getattr(self.redis, method)(*args, **kwargs)
            self.mode = "redis"
            return result
        except (RedisError, OSError) as exc:
            self._next_retry = time.monotonic() + self.settings.redis_retry_interval_seconds
            self.mode = "memory_degraded" if self.settings.redis_fail_open else "redis_unavailable"
            logging.getLogger(__name__).warning("Vendor Redis task store unavailable")
            if not self.settings.redis_fail_open:
                raise TaskStoreUnavailable("Vendor task store temporarily unavailable") from exc
            return _UNAVAILABLE

    def _prune(self):
        current = time.monotonic()
        for key, (expires, _value) in list(self.memory.items()):
            if expires <= current:
                del self.memory[key]

    def _memory_get(self, task_id: str) -> dict[str, Any] | None:
        self._prune()
        item = self.memory.get(task_id)
        if item is None:
            return None
        self.memory.move_to_end(task_id)
        return self._decode(item[1])

    async def get(self, task_id: str) -> dict[str, Any] | None:
        raw = await self._call("get", self._key(task_id))
        if raw is not _UNAVAILABLE and raw is not None:
            return self._decode(raw)
        local = self._memory_get(task_id)
        if local is not None and self.settings.redis_enabled:
            self.mode = "memory_degraded"
        return local

    async def put(self, task: dict[str, Any]) -> dict[str, Any]:
        encoded = json.dumps(task, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > self.settings.vendor_task_max_bytes:
            raise TaskTooLarge("Vendor task exceeds its size budget")
        # NX keeps concurrent replays from overwriting the original result or
        # extending its retention window. Return the authoritative winner.
        written = await self._call("set", self._key(task["id"]), encoded,
                                   ex=self.settings.vendor_task_ttl_seconds, nx=True)
        if written is not _UNAVAILABLE:
            if written:
                return self._decode(encoded)
            existing = await self.get(task["id"])
            if existing is None:
                raise TaskStoreUnavailable("Vendor task expired during concurrent replay; retry")
            return existing
        existing = self._memory_get(task["id"])
        if existing is not None:
            return existing
        while len(self.memory) >= self.settings.vendor_task_max_entries:
            self.memory.popitem(last=False)
        self.memory[task["id"]] = (time.monotonic() + self.settings.vendor_task_ttl_seconds, encoded)
        return self._decode(encoded)

    async def check(self):
        await self._call("ping")
        self._prune()

    async def aclose(self):
        if self.redis is not None:
            await self.redis.aclose()

    def metadata(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "degraded": self.mode == "memory_degraded",
            "scope": "process" if self.mode.startswith("memory") else "shared",
            "ttl_seconds": self.settings.vendor_task_ttl_seconds,
        }


store = VendorTaskStore()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def rpc_error(request_id: Any, code: int, message: str, status_code: int = 200):
    return JSONResponse(
        status_code=status_code,
        content={
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        },
    )


def extract_context(message: dict[str, Any]) -> dict[str, Any]:
    for part in message.get("parts", []):
        if part.get("kind") == "data" and isinstance(part.get("data"), dict):
            return part["data"]
    text = " ".join(
        str(part.get("text", ""))
        for part in message.get("parts", [])
        if part.get("kind") == "text"
    )
    return {"query": text, "model": "LM-5000"}


def diagnose(context: dict[str, Any]) -> dict[str, Any]:
    query = str(context.get("query", ""))
    alarm_codes = {str(code) for code in context.get("alarm_codes", [])}
    likely_causes = []
    if "OPT-207" in alarm_codes or any(word in query for word in ("良率", "模糊", "能量", "镜片")):
        likely_causes.append(
            {
                "cause": "保护镜片污染或光路衰减",
                "confidence": 0.91,
                "manufacturer_code": "LM5K-OPTICS-01",
                "basis": "OPT-207 与打码模糊组合符合厂商光路衰减故障模式",
            }
        )
    if "POS-112" in alarm_codes or "偏移" in query:
        likely_causes.append(
            {
                "cause": "视觉定位基准漂移",
                "confidence": 0.78,
                "manufacturer_code": "LM5K-VISION-03",
                "basis": "POS-112 表示定位偏差超过厂商建议阈值",
            }
        )
    if not likely_causes:
        likely_causes.append(
            {
                "cause": "需要补充设备告警码和标准样件结果",
                "confidence": 0.35,
                "manufacturer_code": "LM5K-DATA-REQUIRED",
                "basis": "现有上下文不足以匹配单一厂商故障模式",
            }
        )
    return {
        "vendor": "FactoryPilot Demo Equipment Co.",
        "model": context.get("model", "LM-5000"),
        "firmware_scope": "LM-5000 firmware 4.x",
        "likely_causes": likely_causes[:3],
        "inspection_steps": [
            "执行停机和能源隔离后检查保护镜片污染",
            "记录标准样件打码前后的功率反馈值",
            "复核视觉定位基准并保留校准结果",
        ],
        "safety_constraints": [
            "激光器工作状态下禁止打开光路组件",
            "任何参数修改必须由现场主管审批并记录前后值",
        ],
        "reference": "LM-5000 Vendor Service Bulletin V4.3",
    }


@app.get("/health")
async def health():
    try:
        await store.check()
    except TaskStoreUnavailable:
        return JSONResponse(status_code=503, content={"status": "unavailable", "storage": store.metadata()})
    return {"status": "degraded" if store.mode == "memory_degraded" else "ok",
            "agent": "lm5000-vendor-expert", "protocol": "A2A-0.3.0", "storage": store.metadata()}


@app.get("/.well-known/agent-card.json")
def agent_card() -> dict[str, Any]:
    return {
        "protocolVersion": "0.3.0",
        "name": "LM-5000 Equipment Vendor Expert",
        "description": "Provides manufacturer fault patterns, inspection steps and safety constraints for LM-5000 laser marking equipment.",
        "url": settings.vendor_a2a_public_url,
        "preferredTransport": "JSONRPC",
        "supportedInterfaces": [
            {"url": settings.vendor_a2a_public_url, "transport": "JSONRPC"}
        ],
        "capabilities": {"streaming": False, "pushNotifications": False},
        "securitySchemes": {
            "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "opaque"}
        },
        "security": [{"bearerAuth": []}],
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [
            {
                "id": "lm5000-fault-diagnosis",
                "name": "LM-5000 fault diagnosis",
                "description": "Matches alarm codes and symptoms to manufacturer fault patterns and safe inspection steps.",
                "tags": ["laser-marking", "equipment", "fault-diagnosis", "safety"],
                "examples": ["Analyze OPT-207 energy attenuation with marking blur"],
                "inputModes": ["application/json", "text/plain"],
                "outputModes": ["application/json"],
            }
        ],
    }


@app.post("/a2a")
async def a2a(request: Request):
    token = settings.vendor_a2a_token.get_secret_value()
    supplied = request.headers.get("authorization", "")
    if token and not hmac.compare_digest(supplied, f"Bearer {token}"):
        return rpc_error(None, -32001, "Unauthorized", 401)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > settings.vendor_task_max_bytes:
            return rpc_error(None, -32602, "A2A request exceeds its size budget", 413)
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (TypeError, ValueError):
        return rpc_error(None, -32700, "Parse error")
    if not isinstance(body, dict):
        return rpc_error(None, -32600, "Invalid Request")
    request_id = body.get("id")
    if body.get("jsonrpc") != "2.0" or not body.get("method"):
        return rpc_error(request_id, -32600, "Invalid Request")
    params = body.get("params", {})
    if not isinstance(params, dict):
        return rpc_error(request_id, -32602, "params must be an object")
    try:
        return await handle_rpc(body["method"], params, request_id)
    except TaskStoreUnavailable:
        return rpc_error(request_id, -32002, "Vendor task store temporarily unavailable", 503)
    except TaskTooLarge:
        return rpc_error(request_id, -32602, "Vendor task exceeds its size budget", 413)


def task_response(request_id: Any, task: dict[str, Any]):
    return {"jsonrpc": "2.0", "id": request_id,
            "result": {**task, "metadata": {**task.get("metadata", {}), "storage": store.metadata()}}}


async def handle_rpc(method: str, params: dict[str, Any], request_id: Any):
    if method == "tasks/get":
        task_id = str(params.get("id") or params.get("taskId") or "")
        if not task_id or len(task_id) > 128:
            return rpc_error(request_id, -32602, "A valid task id is required")
        task = await store.get(task_id)
        if not task:
            return rpc_error(request_id, -32001, "Task not found")
        return task_response(request_id, task)

    if method != "message/send":
        return rpc_error(request_id, -32601, "Method not found")
    message = params.get("message", {})
    if not isinstance(message, dict):
        return rpc_error(request_id, -32602, "message must be an object")
    message_id = str(message.get("messageId", ""))
    parts = message.get("parts", [])
    if (not message_id or len(message_id) > 128 or message.get("role") != "user"
            or not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts)):
        return rpc_error(request_id, -32602, "Valid messageId, user role and parts are required")

    task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"factorypilot-vendor:{message_id}"))
    existing = await store.get(task_id)
    if existing:
        if existing.get("history") != [message]:
            return rpc_error(request_id, -32602, "messageId conflicts with an existing request", 409)
        return task_response(request_id, existing)
    context = extract_context(message)
    if not isinstance(context.get("alarm_codes", []), list):
        return rpc_error(request_id, -32602, "alarm_codes must be an array")
    result = diagnose(context)
    task = {
        "id": task_id,
        "contextId": str(message.get("contextId") or uuid.uuid4()),
        "status": {"state": "completed", "timestamp": now()},
        "artifacts": [
            {
                "artifactId": str(uuid.uuid4()),
                "name": "LM-5000 manufacturer diagnosis",
                "parts": [{"kind": "data", "data": result}],
            }
        ],
        "history": [message],
    }
    stored = await store.put(task)
    if stored.get("history") != [message]:
        return rpc_error(request_id, -32602, "messageId conflicts with an existing request", 409)
    return task_response(request_id, stored)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host=settings.app_host, port=8200)
