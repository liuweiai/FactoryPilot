"""Real Redis + two Java gateways + Python API; synthetic, isolated fixtures."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
import uuid

from verification_runtime import ROOT, ProcessGroup, available_port, eventually, isolated_environment, token


def call(base, path, *, method="GET", body=None, headers=None):
    request = Request(base + path, method=method,
                      data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json", **(headers or {})})
    try:
        response = build_opener(ProxyHandler({})).open(request, timeout=15)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read()
        try:
            content = json.loads(raw) if raw else None
        except ValueError:
            content = {"non_json_response": raw[:160].decode("utf-8", errors="replace")}
        return response.code, content


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--redis-server", default=r"D:\develop\Redis\Redis\redis-server.exe")
    parser.add_argument("--java", default=r"C:\Program Files\Java\jdk-21\bin\java.exe")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    import redis
    directory = (args.output or ROOT / ".test-tmp" / ("redis-ai-http-" + uuid.uuid4().hex[:10])).resolve()
    group = ProcessGroup(directory)
    redis_port, api_port, gateway_a, gateway_b = [available_port() for _ in range(4)]
    secret, jwt = "isolated-gateway-service-secret", "isolated-jwt-secret-long-enough-for-hmac-2026"
    agent = f"http://127.0.0.1:{api_port}"
    gateways = [f"http://127.0.0.1:{gateway_a}", f"http://127.0.0.1:{gateway_b}"]
    client = redis.Redis(host="127.0.0.1", port=redis_port, socket_connect_timeout=.2, socket_timeout=.2)
    database = directory / "agent.db"
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "checks": []}
    def checked(name, **details):
        report["checks"].append({"name": name, "passed": True, **details})
        print(name, flush=True)
    def start_redis():
        process = group.start("redis", [args.redis_server, "--port", str(redis_port), "--bind", "127.0.0.1",
                               "--save", "", "--appendonly", "no", "--maxmemory", "64mb", "--maxmemory-policy", "noeviction"])
        def ready():
            try:
                return client.ping()
            except redis.RedisError:
                return False
        eventually(ready, timeout=15)
        return process
    try:
        server = start_redis()
        environment = isolated_environment(PYTHONPATH=str(ROOT / "agent-service" / "src"), PYTHONUTF8="1",
            APP_ENV="test", DATABASE_PATH=str(database), CHECKPOINT_PATH=str(directory / "checkpoints.db"),
            DATA_BACKEND="sqlite", AGENT_MODE="demo", TOOL_TRANSPORT="inprocess", WORK_ORDER_BACKEND="local",
            KNOWLEDGE_BACKEND="lexical", REDIS_ENABLED="true", REDIS_FAIL_OPEN="false",
            REDIS_URL=f"redis://127.0.0.1:{redis_port}/0", REDIS_RETRY_INTERVAL_SECONDS="0.1",
            A2A_ENABLED="false", NEO4J_ENABLED="false", LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false",
            TASK_QUEUE_BACKEND="local", REQUIRE_GATEWAY_AUTH="true", GATEWAY_SHARED_SECRET=secret,
            ADMISSION_MAX_ACTIVE="4", ADMISSION_MAX_ACTIVE_PER_USER="2")
        group.start("agent", [sys.executable, "-m", "uvicorn", "factorypilot.main:app", "--host", "127.0.0.1", "--port", str(api_port)], env=environment)
        eventually(lambda: call(agent, "/health")[0] == 200)
        gateway_jar = ROOT / "mes-gateway" / "target" / "mes-gateway-0.1.0.jar"
        assert gateway_jar.is_file(), "Build the gateway JAR first"
        for index, port in enumerate((gateway_a, gateway_b)):
            group.start(f"gateway-{index}", [args.java, "-Xms64m", "-Xmx192m", "-XX:ActiveProcessorCount=2",
                "-Dreactor.netty.ioWorkerCount=2", "-jar", str(gateway_jar), "--server.port=" + str(port)],
                env=isolated_environment(AGENT_SERVICE_URL=agent, GATEWAY_SHARED_SECRET=secret, JWT_SECRET=jwt,
                    AGENT_ADMISSION_ENABLED="true", AGENT_ADMISSION_REQUESTS="4", AGENT_ADMISSION_WINDOW_SECONDS="60",
                    GATEWAY_REDIS_URL=f"redis://127.0.0.1:{redis_port}/3"))
            eventually(lambda index=index: call(gateways[index], "/actuator/health")[0] == 200)

        payload = {"query": "2号线激光打码设备良率降低，分析并给出处置建议", "line_id": "LINE-02"}
        def submit(index):
            return call(gateways[index % 2], "/api/runs", method="POST", body=payload,
                        headers={"Authorization": "Bearer " + token("alice", jwt), "Idempotency-Key": f"parallel-{index}",
                                 "X-Actor-Id": "forged-admin"})
        with ThreadPoolExecutor(max_workers=8) as executor:
            responses = list(executor.map(submit, range(8)))
        labels = Counter("accepted" if code == 202 else body.get("code", str(code)) for code, body in responses)
        assert labels == {"accepted": 2, "USER_TASK_LIMIT": 2, "AGENT_RATE_LIMITED": 4}, labels
        checked("two_gateways_share_atomic_rate_and_sql_user_capacity", results=dict(labels))
        accepted = [body for code, body in responses if code == 202]
        first = accepted[0]
        # Internal service calls isolate SQL semantics from the separate rate limit.
        with sqlite3.connect(database) as connection:
            assert connection.execute("SELECT COUNT(*) FROM run_admissions WHERE actor_id='alice'").fetchone()[0] == 2
            assert connection.execute("SELECT COUNT(*) FROM run_admissions WHERE actor_id='forged-admin'").fetchone()[0] == 0
            first_key = next(f"parallel-{index}" for index in range(8) if responses[index][0] == 202 and responses[index][1]["id"] == first["id"])
        trusted = {"X-Gateway-Secret": secret, "X-Actor-Id": "alice", "Idempotency-Key": first_key}
        replay = call(agent, "/api/runs", method="POST", body=payload, headers=trusted)
        assert replay[0] == 202 and replay[1]["id"] == first["id"], replay
        conflict = call(agent, "/api/runs", method="POST", body={**payload, "query": "不同的诊断内容不得复用原请求键"}, headers=trusted)
        assert conflict[0] == 409 and conflict[1]["code"] == "IDEMPOTENCY_CONFLICT", conflict
        checked("sql_replay_at_capacity_and_payload_conflict", replay_run=first["id"], conflict_status=409)
        for index in range(2):
            response = call(gateways[index], "/api/runs", method="POST", body=payload,
                headers={"Authorization": "Bearer " + token("bob", jwt), "Idempotency-Key": f"bob-{index}"})
            assert response[0] == 202, response
        full = call(gateways[0], "/api/runs", method="POST", body=payload,
            headers={"Authorization": "Bearer " + token("carol", jwt), "Idempotency-Key": "capacity"})
        assert full[0] == 503 and full[1]["code"] == "AGENT_CAPACITY_EXHAUSTED", full
        with sqlite3.connect(database) as connection:
            assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 4
            assert connection.execute("SELECT COUNT(*) FROM agent_tasks").fetchone()[0] == 4
        checked("global_capacity_rejection_creates_no_extra_records", persisted_runs=4, tasks=4)

        # Release one synthetic fixture slot, then interrupt the entire Redis process.
        eventually(lambda: call(agent, "/api/runs/" + first["id"], headers={"X-Gateway-Secret": secret})[1]["status"] == "awaiting_approval")
        with sqlite3.connect(database) as connection:
            connection.execute("UPDATE runs SET status='failed' WHERE id=?", (first["id"],))
        group.stop(server, force=True)
        unavailable = call(gateways[1], "/api/runs", method="POST", body=payload,
            headers={"Authorization": "Bearer " + token("offline", jwt), "Idempotency-Key": "offline"})
        assert unavailable[0] == 503 and unavailable[1]["code"] == "AGENT_ADMISSION_UNAVAILABLE", unavailable
        assert call(gateways[0], "/api/runs", headers={"Authorization": "Bearer " + token("alice", jwt)})[0] == 200
        checked("redis_outage_rejects_new_gateway_work_but_preserves_reads", create_status=503, read_status=200)
        offline_headers = {"X-Gateway-Secret": secret, "X-Actor-Id": "offline", "Idempotency-Key": "offline"}
        offline = call(agent, "/api/runs", method="POST", body=payload, headers=offline_headers)
        assert offline[0] == 202, offline
        checked("strict_notification_outage_does_not_change_sql_acceptance", status=202)
        server = start_redis()
        # Keep the original API and gateway processes; reconnect must be automatic.
        recovered = eventually(lambda: (lambda response: response if response[0] == 202 else None)(call(
            gateways[0], "/api/runs", method="POST", body=payload,
            headers={"Authorization": "Bearer " + token("offline", jwt), "Idempotency-Key": "offline"})), timeout=30)
        assert recovered[1]["id"] == offline[1]["id"]
        eventually(lambda: call(agent, "/health")[1]["redis"] is True)
        checked("redis_restart_recovers_without_app_restart_and_reuses_run", same_run=True)
        report["passed"] = True
    finally:
        client.close()
        group.close()
        (directory / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(str(directory / "verification.json"), flush=True)


if __name__ == "__main__":
    main()
