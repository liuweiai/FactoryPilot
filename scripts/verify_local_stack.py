"""Run real Java+Python HTTP acceptance checks using isolated synthetic data.

Build both Java JARs first. Run with the Agent virtualenv Python and --java pointing
to a Java21 executable. No Docker, model API key, or third-party test driver needed.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import http.cookiejar
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
import uuid


ROOT = Path(__file__).resolve().parents[1]


class Client:
    def __init__(self, base: str):
        self.base = base
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method: str, path: str, data=None, key=None, expected=(200, 201, 202)):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        req = Request(self.base + path, method=method, headers=headers,
                      data=None if data is None else json.dumps(data).encode("utf-8"))
        try:
            with self.opener.open(req, timeout=15) as response:
                status, body = response.status, response.read()
        except HTTPError as error:
            status, body = error.code, error.read()
        assert status in expected, f"{method} {path}: HTTP {status}: {body[:500]!r}"
        return json.loads(body) if body else None

    def login(self, user: str):
        self.call("POST", "/api/auth/login", {"username": user, "password": user + "123"})


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def eventually(callback, timeout=45):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            result = callback()
            if result:
                return result
        except (AssertionError, URLError, OSError) as error:
            last = error
        time.sleep(.4)
    raise AssertionError(f"Timed out waiting for condition; last error: {last}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default="java")
    args = parser.parse_args()
    for file in ("mes-core/target/mes-core-0.2.0.jar", "mes-gateway/target/mes-gateway-0.1.0.jar"):
        if not (ROOT / file).is_file():
            parser.error(f"Build the missing JAR first: {file}")
    evidence = ROOT / ".test-tmp" / ("acceptance-" + uuid.uuid4().hex[:8])
    evidence.mkdir(parents=True)
    core_port, agent_port, gateway_port = port(), port(), port()
    env = dict(os.environ, CORE_PORT=str(core_port), SERVER_PORT=str(core_port),
               AGENT_SERVICE_URL=f"http://127.0.0.1:{agent_port}",
               MES_CORE_URL=f"http://127.0.0.1:{core_port}",
               CORE_DATABASE_URL=f"jdbc:h2:file:{evidence.as_posix()}/mes-core;MODE=MySQL;DB_CLOSE_ON_EXIT=FALSE;WRITE_DELAY=0",
               CORE_DATABASE_USER="sa", CORE_DATABASE_PASSWORD="", SPRING_PROFILES_ACTIVE="",
               JWT_SECRET="factorypilot-acceptance-jwt-secret-isolated-2026",
               CORE_SHARED_SECRET="factorypilot-acceptance-core-secret-isolated",
               GATEWAY_SHARED_SECRET="factorypilot-acceptance-gateway-secret-isolated",
               CORE_OUTBOX_POLL_MS="250", CORE_OUTBOX_MAX_ATTEMPTS="8",
               WORK_ORDER_BACKEND="java", REQUIRE_GATEWAY_AUTH="true",
               DATA_BACKEND="sqlite", DATABASE_PATH=str(evidence / "agent.db"),
               CHECKPOINT_PATH=str(evidence / "checkpoints.db"),
               REDIS_ENABLED="false", TASK_QUEUE_BACKEND="local", KNOWLEDGE_BACKEND="lexical",
               NEO4J_ENABLED="false", TOOL_TRANSPORT="inprocess", A2A_ENABLED="false",
               AGENT_MODE="demo", OPENAI_API_KEY="", LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false",
               PYTHONPATH=str(ROOT / "agent-service/src"), PYTHONUNBUFFERED="1")
    processes, handles, results = [], [], []

    def record(name):
        results.append(name)
        print("PASS " + name, flush=True)

    def start(name, command, service_env):
        log = (evidence / (name + ".log")).open("ab")
        handles.append(log)
        process = subprocess.Popen(command, cwd=ROOT, env=service_env, stdout=log, stderr=log,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        processes.append(process)
        return process

    def stop(process, force=False):
        if process.poll() is None:
            process.kill() if force else process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    try:
        core_cmd = [args.java, "-jar", str(ROOT / "mes-core/target/mes-core-0.2.0.jar")]
        core = start("core", core_cmd, env)
        gateway_env = dict(env, SERVER_PORT=str(gateway_port))
        start("gateway", [args.java, "-jar", str(ROOT / "mes-gateway/target/mes-gateway-0.1.0.jar")], gateway_env)
        core_http, agent_http = Client(f"http://127.0.0.1:{core_port}"), Client(f"http://127.0.0.1:{agent_port}")
        supervisor, operator = Client(f"http://127.0.0.1:{gateway_port}"), Client(f"http://127.0.0.1:{gateway_port}")
        eventually(lambda: core_http.call("GET", "/actuator/health"))
        eventually(lambda: supervisor.call("GET", "/actuator/health"))
        supervisor.login("supervisor")
        operator.login("operator")
        supervisor.call("POST", "/api/auth/login", {"username": "supervisor"}, expected=(400,))
        supervisor.call("POST", "/api/auth/login", {"username": "supervisor", "password": None}, expected=(400,))
        record("malformed login requests return400 instead of500")
        payload = {"deviceId": "DEV-L02-LASER", "lineId": "LINE-02", "priority": "P1",
                   "title": "Synthetic optical maintenance", "description": "Inspect optical module and record a synthetic maintenance result."}
        operator.call("POST", "/api/work-orders", payload, "unauthorized-create", expected=(403,))
        supervisor.call("POST", "/api/internal/mes-events", {}, expected=(403,))
        record("gateway rejects unauthorized creation and internal event bypass")
        order = supervisor.call("POST", "/api/work-orders", payload, "acceptance-create")
        replay = supervisor.call("POST", "/api/work-orders", payload, "acceptance-create")
        assert order == replay
        supervisor.call("POST", "/api/work-orders", dict(payload, title="Different maintenance"),
                        "acceptance-create", expected=(409,))
        record("manual creation and immutable idempotent response work with Agent offline")
        path = "/api/work-orders/" + order["id"]

        def claim(index):
            return operator.call("POST", path + "/transitions", {"version": 0, "action": "CLAIM", "comment": "Concurrent synthetic claim"},
                                 "claim-" + str(index), expected=(200, 409))

        with ThreadPoolExecutor(max_workers=6) as pool:
            answers = list(pool.map(claim, range(6)))
        assert sum(answer.get("status") == "ASSIGNED" for answer in answers) == 1
        current = operator.call("GET", path)
        assert current["version"] == 1 and current["assignee"] == "operator"
        record("six simultaneous claims yield one winner and one state transition")
        for action in ("START", "SUBMIT"):
            current = operator.call("POST", path + "/transitions", {"version": current["version"], "action": action, "comment": "Synthetic " + action}, "flow-" + action)
        operator.call("POST", path + "/transitions", {"version": current["version"], "action": "VERIFY", "comment": "Unauthorized verification"}, "bad-verify", expected=(403,))
        current = supervisor.call("POST", path + "/transitions", {"version": current["version"], "action": "VERIFY", "comment": "Synthetic supervisor acceptance"}, "flow-VERIFY")
        assert current["status"] == "CLOSED" and current["version"] == 4
        changes = supervisor.call("GET", path + "/history?page=0&size=2")
        assert changes["total"] == 5 and len(changes["items"]) == 2
        next_changes = supervisor.call("GET", path + "/history?page=1&size=2")
        assert not ({item["id"] for item in changes["items"]} & {item["id"] for item in next_changes["items"]})
        record("claim, start, submit, supervisor verification and audit history")
        long_payload = dict(payload, title="Maximum-description synthetic repair", description=chr(0x4e2d) * 2000)
        for index in range(50):
            supervisor.call("POST", "/api/work-orders", long_payload, "long-create-" + str(index))
        summary = supervisor.call("GET", "/api/work-orders?size=50")
        assert len(summary["items"]) == 50 and all("description" not in item for item in summary["items"])
        full = supervisor.call("GET", "/api/work-orders/" + summary["items"][0]["id"])
        assert full["description"] == long_payload["description"]
        record("50 maximum-description records traverse gateway as bounded summaries, details remain complete")
        cursor_page = supervisor.call("GET", "/api/work-orders/cursor?size=20")
        from urllib.parse import quote
        second_page = supervisor.call("GET", "/api/work-orders/cursor?size=20&cursor=" + quote(cursor_page["nextCursor"], safe=""))
        assert not ({item["id"] for item in cursor_page["items"]} & {item["id"] for item in second_page["items"]})
        record("cursor pages do not repeat records with equal timestamps")
        stop(core, force=True)
        core = start("core", core_cmd, env)
        eventually(lambda: core_http.call("GET", "/actuator/health"))
        restored = supervisor.call("GET", path)
        assert restored["status"] == "CLOSED" and restored["version"] == 4, restored
        assert supervisor.call("POST", "/api/work-orders", payload, "acceptance-create") == order
        record("Java restart retains business data and original idempotency response")
        start("agent", [sys.executable, "-m", "uvicorn", "factorypilot.main:app", "--host", "127.0.0.1", "--port", str(agent_port)], env)
        eventually(lambda: agent_http.call("GET", "/health"))
        def all_delivered():
            rows = supervisor.call("GET", "/api/outbox?size=100")["items"]
            return rows and all(row["status"] == "DELIVERED" for row in rows)
        eventually(all_delivered, timeout=50)
        record("outbox survives Agent outage and Java restart, then drains on recovery")
        run = supervisor.call("POST", "/api/runs", {"query": "2号产线激光打码设备良率从98%降到91%，分析原因并给出处置方案", "line_id": "LINE-02"})
        run_path = "/api/runs/" + run["id"]
        def awaiting():
            value = supervisor.call("GET", run_path)
            assert value["status"] != "failed", value.get("error")
            return value if value["status"] == "awaiting_approval" else None
        eventually(awaiting)
        supervisor.call("POST", run_path + "/approval", {"approved": True, "comment": "Synthetic acceptance approval", "approver": "forged-client-name"})
        def completed():
            value = supervisor.call("GET", run_path)
            assert value["status"] != "failed", value.get("error")
            return value if value["status"] == "completed" else None
        completed_run = eventually(completed)
        assert completed_run["approval"]["approver"] == "supervisor"
        assert completed_run["state"]["verification"]["write_state_verified"]
        orders = supervisor.call("GET", "/api/work-orders?size=100")["items"]
        assert len([item for item in orders if item.get("runId") == run["id"]]) == 1
        with sqlite3.connect(evidence / "agent.db") as db:
            assert db.execute("SELECT COUNT(*) FROM work_orders WHERE run_id=?", (run["id"],)).fetchone()[0] == 0
        record("real Agent diagnosis, authenticated approval, Java creation and Java readback")
        eventually(all_delivered)
        with sqlite3.connect(evidence / "agent.db") as db:
            assert db.execute("SELECT COUNT(*) FROM mes_event_inbox").fetchone()[0] >= 6
        record("Java outbox events reach durable Python inbox")
        report = {"status": "passed", "checks": results, "data": "isolated synthetic data", "model": "deterministic demo", "database": "H2 file + SQLite"}
        (evidence / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Evidence: {evidence}", flush=True)
    finally:
        for process in reversed(processes):
            stop(process)
        for handle in handles:
            handle.close()


if __name__ == "__main__":
    main()
