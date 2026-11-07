"""Failure-path contracts for optional Redis notifications and A2A storage."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from factorypilot import coordination, main
from factorypilot.a2a import vendor_server as vendor
from factorypilot.async_reads import AsyncReadPool
from factorypilot.config import Settings


class SyncRedis:
    def __init__(self):
        self.down = True
        self.attempts = 0
        self.published = []

    def ping(self):
        self.attempts += 1
        if self.down:
            raise RedisConnectionError("injected outage")
        return True

    def publish(self, channel, value):
        self.attempts += 1
        if self.down:
            raise RedisConnectionError("injected outage")
        self.published.append((channel, json.loads(value)))
        return 1


def test_notification_startup_outage_recovers_without_restart_or_strict_failure(monkeypatch):
    clock = [100.0]
    client = SyncRedis()
    construction = {}

    def factory(_url, **kwargs):
        construction.update(kwargs)
        return client

    monkeypatch.setattr(coordination.Redis, "from_url", factory)
    monkeypatch.setattr(coordination.time, "monotonic", lambda: clock[0])
    coordinator = coordination.RedisCoordinator(Settings(_env_file=None, redis_enabled=True, redis_fail_open=False))
    assert not coordinator.available
    assert construction["max_connections"] == 16
    assert construction["socket_connect_timeout"] == 0.5
    assert construction["socket_timeout"] == 0.5
    for _ in range(100):
        coordinator.publish_run_signal({"run_id": "RUN-1", "detail": "business data must stay in SQL"})
    assert client.attempts == 1
    client.down = False
    clock[0] += 2
    coordinator.publish_run_signal({"run_id": "RUN-1", "detail": "business data must stay in SQL"})
    assert coordinator.available
    assert client.published == [("factorypilot:events:RUN-1", {"run_id": "RUN-1"})]


def test_notification_runtime_outage_is_best_effort_and_attempts_are_bounded(monkeypatch):
    clock = [100.0]
    client = SyncRedis()
    client.down = False
    monkeypatch.setattr(coordination.Redis, "from_url", lambda *_a, **_k: client)
    monkeypatch.setattr(coordination.time, "monotonic", lambda: clock[0])
    coordinator = coordination.RedisCoordinator(Settings(_env_file=None, redis_enabled=True, redis_fail_open=False))
    client.down = True
    for _ in range(100):
        coordinator.publish_run_signal({"run_id": "RUN-1"})
    assert client.attempts == 2  # One healthy startup ping, one failing publish.
    assert coordinator.notification_failures == 1
    client.down = False
    clock[0] += 2
    coordinator.publish_run_signal({"run_id": "RUN-1"})
    assert coordinator.available and len(client.published) == 1


def test_sse_redis_disconnect_replays_sql_and_resubscribes_without_closing_stream(monkeypatch):
    async def exercise():
        class Subscription:
            def __init__(self, failing):
                self.failing, self.closed = failing, False

            async def get_message(self, **_kwargs):
                if self.failing:
                    raise RedisConnectionError("injected disconnect")
                return None

            async def aclose(self):
                self.closed = True

        class Coordinator:
            def __init__(self):
                self.subscriptions = []

            async def subscribe_async(self, _run_id):
                subscription = Subscription(not self.subscriptions)
                self.subscriptions.append(subscription)
                return subscription

        class Database:
            calls = 0

            def get_run_status(self, _run_id):
                return {"status": "running"}

            def read_event_page(self, *_args):
                self.calls += 1
                if self.calls == 1:
                    return {"status": "running"}, []
                if self.calls == 2:
                    return {"status": "running"}, [{"id": 7, "title": "durable SQL event"}]
                return {"status": "completed"}, []

        coordinator = Coordinator()
        service = SimpleNamespace(database=Database(), coordinator=coordinator)
        reader = AsyncReadPool(1, 1, 1)
        monkeypatch.setattr(main.app.state, "sse_reads", reader, raising=False)
        monkeypatch.setattr(main.settings, "redis_retry_interval_seconds", 0.05)

        class Request:
            headers = {}
            app = SimpleNamespace(state=SimpleNamespace(agent_service=service))

            async def is_disconnected(self):
                return False

        try:
            response = await main.stream_events("RUN-SSE", Request(), after=0)
            output = [chunk async for chunk in response.body_iterator]
            assert any("id: 7\n" in chunk for chunk in output)
            assert "event: done" in output[-1]
            assert len(coordinator.subscriptions) == 2
            assert all(subscription.closed for subscription in coordinator.subscriptions)
            assert reader.streams.acquire(blocking=False)
            reader.streams.release()
        finally:
            reader.close()

    asyncio.run(exercise())


def test_sse_sql_failure_still_propagates_and_releases_connection_capacity(monkeypatch):
    async def exercise():
        class Database:
            def get_run_status(self, _run_id):
                return {"status": "running"}

            def read_event_page(self, *_args):
                raise RuntimeError("injected SQL read failure")

        service = SimpleNamespace(database=Database(), coordinator=SimpleNamespace())
        reader = AsyncReadPool(1, 1, 1)
        monkeypatch.setattr(main.app.state, "sse_reads", reader, raising=False)

        class Request:
            headers = {}
            app = SimpleNamespace(state=SimpleNamespace(agent_service=service))

            async def is_disconnected(self):
                return False

        try:
            response = await main.stream_events("RUN-SSE", Request(), after=0)
            with pytest.raises(RuntimeError, match="SQL read failure"):
                await response.body_iterator.__anext__()
            assert reader.streams.acquire(blocking=False)
            reader.streams.release()
        finally:
            reader.close()

    asyncio.run(exercise())


class AsyncRedis:
    def __init__(self):
        self.down = False
        self.values = {}
        self.expiries = {}

    async def ping(self):
        if self.down:
            raise RedisConnectionError("injected outage")
        return True

    async def get(self, key):
        if self.down:
            raise RedisConnectionError("injected outage")
        return self.values.get(key)

    async def set(self, key, value, *, ex, nx):
        if self.down:
            raise RedisConnectionError("injected outage")
        await asyncio.sleep(0)
        if nx and key in self.values:
            return False
        self.values[key], self.expiries[key] = value, ex
        return True


def test_vendor_fallback_has_ttl_capacity_and_does_not_share_mutable_results(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(vendor.time, "monotonic", lambda: clock[0])

    async def exercise():
        store = vendor.VendorTaskStore(Settings(_env_file=None, redis_enabled=False,
                                              vendor_task_ttl_seconds=1, vendor_task_max_entries=2))
        await store.put({"id": "a", "value": 1})
        await store.put({"id": "b", "value": 2})
        result = await store.get("a")
        result["value"] = 999
        await store.put({"id": "c", "value": 3})
        assert await store.get("b") is None  # Least recently used.
        assert (await store.get("a"))["value"] == 1
        assert len(store.memory) == 2
        clock[0] += 2
        assert await store.get("a") is None
        assert await store.get("c") is None
        assert not store.memory

    asyncio.run(exercise())


def test_vendor_runtime_fallback_is_explicit_and_redis_recovers(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(vendor.time, "monotonic", lambda: clock[0])

    async def exercise():
        redis = AsyncRedis()
        redis.down = True
        store = vendor.VendorTaskStore(Settings(_env_file=None, redis_enabled=True, redis_fail_open=True))
        store.redis = redis
        assert await store.get("missing") is None
        await store.put({"id": "local", "value": 1})
        assert store.metadata()["degraded"] and store.metadata()["scope"] == "process"
        redis.down = False
        clock[0] += 2
        # A task created during degradation remains readable until its local TTL.
        assert (await store.get("local"))["value"] == 1
        await store.put({"id": "shared", "value": 2})
        assert store.metadata()["mode"] == "redis"
        assert not store.metadata()["degraded"]
        assert redis.expiries["factorypilot:a2a:task:shared"] == 86400

    asyncio.run(exercise())


def test_vendor_redis_latency_does_not_block_other_coroutines(monkeypatch):
    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()

        class SlowRedis:
            async def get(self, _key):
                started.set()
                await release.wait()
                return None

        store = vendor.VendorTaskStore(Settings(_env_file=None, redis_enabled=False))
        store.redis = SlowRedis()
        monkeypatch.setattr(vendor, "store", store)
        operation = asyncio.create_task(vendor.handle_rpc("tasks/get", {"id": "pending"}, "rpc"))
        await asyncio.wait_for(started.wait(), timeout=1)
        await asyncio.sleep(0)  # Other ASGI work continues while Redis is pending.
        assert not operation.done()
        release.set()
        response = await operation
        assert response.status_code == 200 and b"Task not found" in response.body

    asyncio.run(exercise())


def test_vendor_concurrent_redis_replay_preserves_the_first_result_and_ttl():
    async def exercise():
        store = vendor.VendorTaskStore(Settings(_env_file=None, redis_enabled=False))
        store.redis = AsyncRedis()
        first, second = await asyncio.gather(store.put({"id": "shared", "result": 1}),
                                             store.put({"id": "shared", "result": 2}))
        assert first == second == {"id": "shared", "result": 1}
        assert len(store.redis.values) == 1
        assert store.redis.expiries["factorypilot:a2a:task:shared"] == 86400

    asyncio.run(exercise())


def vendor_request(value="original"):
    return {"jsonrpc": "2.0", "id": "rpc", "method": "message/send", "params": {"message": {
        "messageId": "resilience-replay", "role": "user", "parts": [{"kind": "data", "data": {"query": value}}]}}}


def test_vendor_request_and_stored_task_size_budgets_are_enforced(monkeypatch):
    store = vendor.VendorTaskStore(Settings(_env_file=None, redis_enabled=False, vendor_task_max_bytes=1024))
    monkeypatch.setattr(vendor, "store", store)
    monkeypatch.setattr(vendor.settings, "vendor_task_max_bytes", 1024)
    headers = {"Authorization": "Bearer " + vendor.settings.vendor_a2a_token.get_secret_value()}
    with TestClient(vendor.app) as client:
        assert client.post("/a2a", content=b"x" * 1025, headers=headers).status_code == 413
        assert client.post("/a2a", json=[], headers=headers).json()["error"]["code"] == -32600
        assert client.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": []},
                           headers=headers).json()["error"]["code"] == -32602

    async def exercise():
        with pytest.raises(vendor.TaskTooLarge):
            await store.put({"id": "large", "payload": "x" * 1024})
        assert not store.memory

    asyncio.run(exercise())


def test_vendor_strict_outage_returns_structured_503_and_degradation_is_visible(monkeypatch):
    redis = AsyncRedis()
    redis.down = True
    store = vendor.VendorTaskStore(Settings(_env_file=None, redis_enabled=False, redis_fail_open=False))
    store.redis = redis
    monkeypatch.setattr(vendor, "store", store)
    headers = {"Authorization": "Bearer " + vendor.settings.vendor_a2a_token.get_secret_value()}
    # No lifespan here because the injected Redis double has no connection pool.
    client = TestClient(vendor.app)
    response = client.post("/a2a", json=vendor_request(), headers=headers)
    assert response.status_code == 503 and response.json()["error"]["code"] == -32002
    assert client.get("/health").status_code == 503
    assert not store.memory
    client.close()


def test_vendor_replay_rejects_reusing_message_id_with_a_different_request(monkeypatch):
    store = vendor.VendorTaskStore(Settings(_env_file=None, redis_enabled=False))
    monkeypatch.setattr(vendor, "store", store)
    headers = {"Authorization": "Bearer " + vendor.settings.vendor_a2a_token.get_secret_value()}
    with TestClient(vendor.app) as client:
        first = client.post("/a2a", json=vendor_request(), headers=headers)
        replay = client.post("/a2a", json=vendor_request(), headers=headers)
        conflict = client.post("/a2a", json=vendor_request("different"), headers=headers)
    assert first.status_code == replay.status_code == 200
    assert first.json()["result"]["artifacts"] == replay.json()["result"]["artifacts"]
    assert first.json()["result"]["metadata"]["storage"]["mode"] == "memory_local"
    assert conflict.status_code == 409
