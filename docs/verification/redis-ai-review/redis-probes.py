"""Read-only Redis review probes. No model/API calls or existing data writes.

Run with the project virtualenv. All failures are injected at dependency
boundaries; this is not a full Redis process/network or browser fault test.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agent-service" / "src"))


def probe() -> dict:
    # Config imports must not read the user's .env. The cwd exists only for
    # this process and is removed automatically; existing business data is unused.
    original_cwd = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="factorypilot-redis-review-") as scratch:
        os.chdir(scratch)
        os.environ.update({
            "REDIS_ENABLED": "false",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
            "AGENT_MODE": "demo",
            "TASK_QUEUE_BACKEND": "local",
            "DATA_BACKEND": "sqlite",
            "KNOWLEDGE_BACKEND": "lexical",
            "TOOL_TRANSPORT": "inprocess",
            "REQUIRE_GATEWAY_AUTH": "false",
        })
        try:
            from factorypilot.config import Settings
            from factorypilot.coordination import RedisCoordinator

            class StartupDown:
                def ping(self):
                    raise ConnectionError("injected initial disconnect")

            with patch("factorypilot.coordination.Redis.from_url", return_value=StartupDown()) as factory:
                coordinator = RedisCoordinator(Settings(_env_file=None, redis_enabled=True, redis_fail_open=True))
                before = factory.call_count
                coordinator.publish_run_signal({"run_id": "review"})
                after = factory.call_count
                startup = {
                    "client_is_none": coordinator._client is None,
                    "factory_calls_initial": before,
                    "factory_calls_after_publish": after,
                    "health_ping": coordinator.ping(),
                }
                assert startup == {
                    "client_is_none": True,
                    "factory_calls_initial": 1,
                    "factory_calls_after_publish": 1,
                    "health_ping": False,
                }

            from factorypilot.main import app, stream_events
            from factorypilot.async_reads import AsyncReadPool
            from redis.exceptions import ConnectionError as RedisConnectionError

            class Subscription:
                closed = False

                async def get_message(self, **_kwargs):
                    raise RedisConnectionError("injected runtime Redis disconnect")

                async def aclose(self):
                    self.closed = True

            class Coordinator:
                def __init__(self):
                    self.subscription = Subscription()

                async def subscribe_async(self, _run_id):
                    return self.subscription

            class Database:
                def get_run_status(self, _run_id):
                    return {"status": "running"}

                def read_event_page(self, *_args):
                    return {"status": "running"}, []

            class Request:
                headers = {}
                app = SimpleNamespace(state=SimpleNamespace(agent_service=SimpleNamespace(
                    database=Database(), coordinator=Coordinator())))

                async def is_disconnected(self):
                    return False

            async def runtime_disconnect():
                app.state.sse_reads = AsyncReadPool(1, 1, 1)
                response = await stream_events("review", Request(), after=0)
                try:
                    await response.body_iterator.__anext__()
                except RedisConnectionError as exc:
                    return {
                        "generator_exception": type(exc).__name__,
                        "subscription_closed": Request.app.state.agent_service.coordinator.subscription.closed,
                        "fell_back_to_database_polling": False,
                    }
                finally:
                    app.state.sse_reads.close()
                    del app.state.sse_reads
                raise AssertionError("Expected the runtime subscription error to escape")

            sse = asyncio.run(runtime_disconnect())
            assert sse["subscription_closed"]

            # Compose enables strict Redis failure behavior. The SQL rows have
            # already committed when its event notification raises an error.
            from fastapi.testclient import TestClient
            from factorypilot.database import Database as DurableDatabase
            from factorypilot.service import AgentService

            class RuntimeDown:
                def publish(self, *_args):
                    raise RedisConnectionError("injected runtime Redis disconnect")

            database = DurableDatabase(Path(scratch) / "strict-redis.db")
            database.initialize()
            strict = RedisCoordinator(Settings(_env_file=None, redis_enabled=False, redis_fail_open=False))
            strict._client = RuntimeDown()
            database.set_event_sink(strict.publish_run_signal)
            service = SimpleNamespace(database=database)
            service.create_run = lambda payload: AgentService.create_run(service, payload)
            app.state.agent_service = service
            try:
                client = TestClient(app, raise_server_exceptions=False)
                payload = {"query": "检查产线良率下降的原因", "line_id": "LINE-02"}
                first = client.post("/api/runs", json=payload)
                second = client.post("/api/runs", json=payload)
                runs = database.list_runs()
                statuses = [database.task(run["id"], "START")["status"] for run in runs]
                committed_failure = {
                    "redis_fail_open": False,
                    "first_request_http_status": first.status_code,
                    "same_payload_retry_http_status": second.status_code,
                    "persisted_runs_after_client_retry": len(runs),
                    "durable_start_task_statuses": statuses,
                }
                assert first.status_code == second.status_code == 500
                assert len(runs) == 2 and statuses == ["PENDING", "PENDING"]
            finally:
                del app.state.agent_service
                database.close()

            from factorypilot.a2a import vendor_server as vendor

            class SlowRedis:
                def get(self, _key):
                    time.sleep(0.25)
                    return None

            class RpcRequest:
                headers = {"authorization": "Bearer " + vendor.settings.vendor_a2a_token.get_secret_value()}

                async def json(self):
                    return {"jsonrpc": "2.0", "id": "review", "method": "tasks/get", "params": {"id": "review"}}

            async def event_loop_blocking():
                original_redis = vendor.store.redis
                vendor.store.redis = SlowRedis()
                started = time.perf_counter()

                async def tick():
                    await asyncio.sleep(0.01)
                    return time.perf_counter() - started

                ticker = asyncio.create_task(tick())
                try:
                    await vendor.a2a(RpcRequest())
                    actual = await ticker
                    assert actual >= 0.25
                    return {
                        "injected_redis_get_seconds": 0.25,
                        "heartbeat_target_seconds": 0.01,
                        "heartbeat_actual_seconds": round(actual, 6),
                    }
                finally:
                    vendor.store.redis = original_redis

            a2a = asyncio.run(event_loop_blocking())
            return {
                "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
                "method": "dependency fault injection using actual coordinator/SSE/A2A handler code",
                "limits": "No real Redis server, process kill, browser reconnect or production load was exercised.",
                "startup_disconnect": startup,
                "sse_runtime_disconnect": sse,
                "strict_notification_failure_after_sql_commit": committed_failure,
                "a2a_sync_redis_event_loop": a2a,
                "passed_assertions": True,
            }
        finally:
            os.chdir(original_cwd)


if __name__ == "__main__":
    result = probe()
    output = Path(__file__).with_suffix(".json")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
