"""Verify optional Redis outages with isolated native processes and real HTTP/SSE.

No existing Redis/database is used, and no model provider is contacted. A fresh
Redis instance is stopped and restarted while the same SSE connection stays open.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sqlite3
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from verification_runtime import ProcessGroup, available_port, eventually, isolated_environment

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service" / "src"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-server", default=r"D:\develop\Redis\Redis\redis-server.exe")
    args = parser.parse_args()
    binary = Path(args.redis_server)
    if not binary.is_file():
        raise SystemExit("Provide an installed native redis-server; no downloads are performed")
    work = ROOT / ".test-tmp" / ("redis-runtime-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3))
    group = ProcessGroup(work)
    redis_port, api_port, vendor_port = available_port(), available_port(), available_port()
    redis_url = f"redis://127.0.0.1:{redis_port}/0"
    environment = isolated_environment(
        PYTHONPATH=str(ROOT / "agent-service" / "src"), PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1",
        AGENT_MODE="demo", DATA_BACKEND="sqlite", DATABASE_PATH=str(work / "agent.db"),
        CHECKPOINT_PATH=str(work / "checkpoint.db"), TASK_QUEUE_BACKEND="local", LOCAL_TASK_WORKERS="1",
        REDIS_ENABLED="true", REDIS_URL=redis_url, REDIS_FAIL_OPEN="false", REDIS_RETRY_INTERVAL_SECONDS="0.1",
        REDIS_CONNECT_TIMEOUT_SECONDS="0.1", REDIS_SOCKET_TIMEOUT_SECONDS="0.1", A2A_ENABLED="false",
        NEO4J_ENABLED="false", KNOWLEDGE_BACKEND="lexical", TOOL_TRANSPORT="inprocess", WORK_ORDER_BACKEND="local",
        REQUIRE_GATEWAY_AUTH="false", LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false",
        TASK_DISPATCH_POLL_SECONDS="0.1", VENDOR_A2A_TOKEN="synthetic-runtime-token",
    )
    opener = build_opener(ProxyHandler({}))
    report = {"status": "running", "checks": [], "notes": [
        "Native Redis process stop/restart; real HTTP and one continuous SSE connection.",
        "Fresh synthetic SQLite/Redis data only. No Celery, model provider or Docker deployment tested here.",
    ]}
    events, errors, stream_ready = [], [], threading.Event()

    def record(name, **details):
        report["checks"].append({"name": name, "passed": True, **details})
        print("PASS " + name, flush=True)

    def http(port, path, *, body=None, vendor=False):
        headers = {"Content-Type": "application/json"}
        if vendor:
            headers["Authorization"] = "Bearer synthetic-runtime-token"
        request = Request(f"http://127.0.0.1:{port}" + path, headers=headers,
                          data=None if body is None else json.dumps(body).encode())
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def row(sql, params=()):
        with sqlite3.connect(work / "agent.db", timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            value = connection.execute(sql, params).fetchone()
            return dict(value) if value else None

    from redis import Redis
    from factorypilot.database import Database
    client = Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=0.2, socket_timeout=0.2)
    redis_process = None
    stream_thread = None
    fixture_database = None

    def start_redis(name):
        process = group.start(name, [str(binary), "--bind", "127.0.0.1", "--port", str(redis_port),
                                    "--save", "", "--appendonly", "no", "--dir", str(work)], env=environment)
        def ready():
            from redis.exceptions import RedisError
            try:
                return client.ping()
            except RedisError:
                return False
        eventually(ready, timeout=15)
        return process

    def vendor_message(message_id):
        return {"jsonrpc": "2.0", "id": message_id, "method": "message/send", "params": {"message": {
            "messageId": message_id, "role": "user", "parts": [{"kind": "data", "data": {"query": "OPT-207"}}]}}}

    try:
        group.start("agent-api", [sys.executable, "-m", "uvicorn", "factorypilot.main:app", "--host", "127.0.0.1",
                                  "--port", str(api_port)], env=environment)
        vendor_environment = {**environment, "REDIS_FAIL_OPEN": "true"}
        group.start("vendor-api", [sys.executable, "-m", "uvicorn", "factorypilot.a2a.vendor_server:app", "--host",
                                   "127.0.0.1", "--port", str(vendor_port)], env=vendor_environment)
        eventually(lambda: http(api_port, "/health")[0] == 200, timeout=45)
        eventually(lambda: http(vendor_port, "/health")[0] == 200, timeout=45)
        started = time.monotonic()
        status, accepted = http(api_port, "/api/runs", body={"query": "2号产线激光打码良率下降到91%", "line_id": "LINE-02"})
        assert status == 202, (status, accepted)
        run_id = accepted["id"]
        record("Redis-down strict notification configuration still accepts HTTP202",
               response_ms=round((time.monotonic() - started) * 1000, 3))
        eventually(lambda: (item := row("SELECT status FROM runs WHERE id=?", (run_id,)))
                   and item["status"] == "awaiting_approval", timeout=45)
        record("SQL workflow reaches approval while notification Redis remains down")
        cursor = row("SELECT COALESCE(MAX(id),0) AS n FROM run_events WHERE run_id=?", (run_id,))["n"]

        def consume():
            try:
                request = Request(f"http://127.0.0.1:{api_port}/api/runs/{run_id}/events?after={cursor}")
                with opener.open(request, timeout=20) as response:
                    stream_ready.set()
                    for raw in response:
                        line = raw.decode("utf-8").strip()
                        if line.startswith("data: "):
                            events.append(json.loads(line[6:]))
            except Exception as error:
                errors.append(type(error).__name__)

        stream_thread = threading.Thread(target=consume, daemon=True, name="redis-live-sse")
        stream_thread.start()
        assert stream_ready.wait(10)
        redis_process = start_redis("redis-first-start")
        eventually(lambda: http(api_port, "/health")[1]["redis"] is True, timeout=15)
        channel = f"factorypilot:events:{run_id}"
        eventually(lambda: client.pubsub_numsub(channel)[0][1] == 1, timeout=15)
        record("Startup outage recovers without restarting API; active SSE subscribes",
               redis_version=client.info("server")["redis_version"], subscribers=1)
        group.stop(redis_process, force=True)
        fixture_database = Database(work / "agent.db")
        fixture_database.emit_event(run_id, "redis_outage_probe", "durable outage event", "completed", "synthetic evidence")
        eventually(lambda: any(event.get("step") == "redis_outage_probe" for event in events), timeout=15)
        assert not errors and stream_thread.is_alive()
        record("Same HTTP SSE connection receives durable SQL event after actual Redis process kill")
        status, degraded = http(vendor_port, "/a2a", body=vendor_message("during-outage"), vendor=True)
        assert status == 200 and degraded["result"]["metadata"]["storage"]["mode"] == "memory_degraded"
        record("A2A runtime outage returns explicit process-local degradation")
        redis_process = start_redis("redis-after-restart")
        eventually(lambda: client.pubsub_numsub(channel)[0][1] == 1, timeout=15)
        eventually(lambda: http(api_port, "/health")[1]["redis"] is True, timeout=15)
        eventually(lambda: http(vendor_port, "/health")[1]["storage"]["mode"] == "redis", timeout=15)
        status, shared = http(vendor_port, "/a2a", body=vendor_message("after-recovery"), vendor=True)
        assert status == 200 and shared["result"]["metadata"]["storage"]["mode"] == "redis"
        task_key = "factorypilot:a2a:task:" + shared["result"]["id"]
        assert 0 < client.ttl(task_key) <= 86400
        assert len(client.get(task_key).encode()) <= 65536
        assert not client.keys("factorypilot:last-event:*")
        assert not errors and stream_thread.is_alive()
        record("API/SSE/A2A recover after Redis restart without application restart",
               a2a_task_ttl=client.ttl(task_key), sse_connections=1)
        fixture_database.update_run(run_id, status="completed")
        stream_thread.join(timeout=10)
        assert not stream_thread.is_alive() and not errors
        assert any(event.get("status") == "completed" and event.get("run_id") == run_id for event in events)
        report["status"] = "passed"
    except Exception as error:
        report["status"] = "failed"
        report["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        if fixture_database is not None:
            fixture_database.close()
        group.close()
        client.close()
        (work / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("Evidence: " + str(work / "verification.json"), flush=True)


if __name__ == "__main__":
    main()
