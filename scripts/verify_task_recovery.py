"""Isolated Redis/Celery fault injection; never uses an existing broker or data.

Starts a temporary Agent API and native Redis on ephemeral localhost ports. A
temporary worker wrapper pauses immediately after it owns the SQL execution
lease, allowing an actual process kill. The normal worker then recovers the run.
Both initial acceptance and approval are also tested with the broker stopped.
All evidence and fixture code remain under ignored .test-tmp/task-recovery-*.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-server", default=r"D:\develop\Redis\Redis\redis-server.exe")
    args = parser.parse_args()
    binary = Path(args.redis_server)
    if not binary.is_file():
        raise SystemExit("An installed Redis server binary is required; no downloads are performed")
    work = ROOT / ".test-tmp" / ("task-recovery-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3))
    work.mkdir(parents=True)
    database = work / "agent.db"
    marker = work / "worker-holds-lease.json"
    broker_port, api_port = port(), port()
    queue = "recovery-" + secrets.token_hex(6)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    environment = os.environ.copy()
    environment.update({
        "PYTHONPATH": str(ROOT / "agent-service" / "src"), "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "AGENT_MODE": "demo", "DATA_BACKEND": "sqlite", "DATABASE_PATH": str(database),
        "CHECKPOINT_PATH": str(work / "checkpoint.db"), "TASK_QUEUE_BACKEND": "celery",
        "CELERY_BROKER_URL": f"redis://127.0.0.1:{broker_port}/1",
        "CELERY_RESULT_BACKEND": f"redis://127.0.0.1:{broker_port}/2", "CELERY_QUEUE": queue,
        "REDIS_ENABLED": "false", "A2A_ENABLED": "false", "NEO4J_ENABLED": "false",
        "KNOWLEDGE_BACKEND": "lexical", "TOOL_TRANSPORT": "inprocess", "WORK_ORDER_BACKEND": "local",
        "REQUIRE_GATEWAY_AUTH": "false", "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
        "TASK_DISPATCH_POLL_SECONDS": "0.1", "TASK_DISPATCH_LEASE_SECONDS": "3",
        "TASK_RECOVERY_SECONDS": "2", "TASK_EXECUTION_LEASE_SECONDS": "4", "TASK_HEARTBEAT_SECONDS": "0.5",
        "FAULT_MARKER": str(marker),
    })
    opener = build_opener(ProxyHandler({}))
    base = f"http://127.0.0.1:{api_port}"
    children, handles = [], []
    report = {"status": "running", "checks": [], "ports": {"redis": broker_port, "agent": api_port},
              "notes": ["Only isolated synthetic Agent data and a fresh temporary Redis instance are used.",
                        "A temporary test wrapper pauses after lease acquisition; production source contains no failure hook."]}

    def record(name, **details):
        report["checks"].append({"name": name, "passed": True, **details})
        print("PASS " + name, flush=True)

    def launch(command, name):
        log = (work / (name + ".log")).open("wb")
        handles.append(log)
        process = subprocess.Popen(command, cwd=work, env=environment, stdout=log,
                                   stderr=subprocess.STDOUT, creationflags=flags)
        children.append(process)
        return process

    def stop(process):
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def await_condition(check, timeout=45, label="condition"):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                result = check()
                if result:
                    return result
            except (OSError, sqlite3.Error):
                pass
            time.sleep(0.1)
        raise AssertionError("Timed out: " + label)

    def http(method, path, payload=None):
        request = Request(base + path, data=None if payload is None else json.dumps(payload).encode(),
                          method=method, headers={"Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def row(sql, parameters=()):
        with sqlite3.connect(database, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            result = connection.execute(sql, parameters).fetchone()
            return dict(result) if result else None

    def redis(name):
        process = launch([str(binary), "--bind", "127.0.0.1", "--port", str(broker_port),
                          "--save", "", "--appendonly", "no", "--dir", str(work)], name)
        def ready():
            if process.poll() is not None:
                raise AssertionError("Temporary Redis stopped; see " + name + ".log")
            with socket.create_connection(("127.0.0.1", broker_port), timeout=1) as connection:
                connection.sendall(b"*1\r\n$4\r\nPING\r\n")
                return b"PONG" in connection.recv(64)
        await_condition(ready, timeout=10, label="isolated Redis startup")
        return process

    worker_args = ["worker", "--pool=solo", "--concurrency=1", "--loglevel=WARNING",
                   "--without-gossip", "--without-mingle", "--without-heartbeat", "--queues=" + queue]
    try:
        api = launch([sys.executable, "-m", "uvicorn", "factorypilot.main:app", "--host", "127.0.0.1",
                      "--port", str(api_port)], "agent-api")
        await_condition(lambda: http("GET", "/health")[0] == 200, label="Agent API startup with broker down")
        started = time.monotonic()
        status, accepted = http("POST", "/api/runs", {"query": "2号产线激光打码良率下降到91%", "line_id": "LINE-02"})
        acceptance_ms = round((time.monotonic() - started) * 1000)
        assert status == 202, (status, accepted)
        run_id = accepted["id"]
        pending = await_condition(lambda: (item if (item := row("SELECT * FROM agent_tasks WHERE run_id=? AND kind='START'", (run_id,)))
                                            and item["publish_attempts"] >= 1 and item["status"] == "PENDING" else None),
                                  label="durable initial dispatch after broker send failure")
        record("API accepts202 and retains retryable initial task while broker is down",
               response_ms=acceptance_ms, publish_attempts=pending["publish_attempts"])

        redis_process = redis("redis-before-crash")
        wrapper = work / "crash_worker.py"
        wrapper.write_text(
            "import json,os,time\nfrom pathlib import Path\n"
            "from factorypilot.service import AgentService\nfrom factorypilot.task_queue import celery_app\n"
            "original=AgentService._claim\n"
            "def claim(self,run_id,kind='START'):\n"
            "    acquired=original(self,run_id,kind)\n"
            "    marker=Path(os.environ['FAULT_MARKER'])\n"
            "    if acquired and not marker.exists():\n"
            "        marker.write_text(json.dumps({'runId':run_id,'kind':kind}),encoding='utf-8')\n"
            "        time.sleep(120)\n"
            "    return acquired\n"
            "AgentService._claim=claim\n"
            "celery_app.worker_main(" + repr(worker_args) + ")\n", encoding="utf-8",
        )
        doomed = launch([sys.executable, str(wrapper)], "worker-killed-after-claim")
        await_condition(marker.exists, label="real Celery worker acquires SQL lease")
        original_lease = row("SELECT * FROM agent_execution_leases WHERE run_id=?", (run_id,))
        assert original_lease["owner"]
        stop(doomed)  # The process, heartbeat thread and its open connections all die.
        record("Real Celery worker forcibly stopped while holding execution lease", generation=original_lease["generation"])
        worker = launch([sys.executable, "-m", "celery", "-A", "factorypilot.task_queue:celery_app", *worker_args],
                        "worker-after-crash")
        paused = await_condition(lambda: (item if (item := row("SELECT status FROM runs WHERE id=?", (run_id,)))
                                         and item["status"] == "awaiting_approval" else None),
                                 timeout=60, label="reconciler and new worker recover killed START task")
        latest_lease = row("SELECT * FROM agent_execution_leases WHERE run_id=?", (run_id,))
        recovered = row("SELECT * FROM agent_tasks WHERE run_id=? AND kind='START'", (run_id,))
        assert latest_lease["generation"] > original_lease["generation"]
        assert recovered["failure_attempts"] == 0
        record("Expired execution lease recovers lost work without consuming business failure budget",
               generation=latest_lease["generation"], failure_attempts=recovered["failure_attempts"])

        stop(worker)
        stop(redis_process)
        status, pending = http("GET", f"/api/runs/{run_id}")
        assert status == 200 and pending["status"] == "awaiting_approval"
        status, approval = http("POST", f"/api/runs/{run_id}/approval",
                                {"approved": True, "approver": "isolated-test-supervisor",
                                 "plan_hash": pending["state"]["plan_hash"], "comment": "Approve synthetic recovery test"})
        assert status == 202, (status, approval)
        resume = await_condition(lambda: (item if (item := row("SELECT * FROM agent_tasks WHERE run_id=? AND kind='RESUME'", (run_id,)))
                                           and item["publish_attempts"] >= 1 and item["status"] == "PENDING" else None),
                                 label="durable approved task while broker is stopped")
        assert row("SELECT approval_json FROM runs WHERE id=?", (run_id,))["approval_json"]
        record("Approval decision and RESUME intent remain durable while broker is down",
               publish_attempts=resume["publish_attempts"])
        redis("redis-after-approval")
        launch([sys.executable, "-m", "celery", "-A", "factorypilot.task_queue:celery_app", *worker_args],
               "worker-after-broker-restart")
        await_condition(lambda: (item := row("SELECT status FROM runs WHERE id=?", (run_id,))) and item["status"] == "completed",
                        timeout=60, label="approved run completes after broker restart")
        order = row("SELECT COUNT(*) AS n FROM work_orders WHERE run_id=?", (run_id,))
        assert order["n"] == 1
        complete = row("SELECT * FROM agent_tasks WHERE run_id=? AND kind='RESUME'", (run_id,))
        record("Broker restart resumes approved workflow and creates one maintenance order", work_orders=order["n"],
               failure_attempts=complete["failure_attempts"])
        report["status"] = "passed"
        return 0
    except Exception as error:
        report["status"] = "failed"
        report["error"] = f"{type(error).__name__}: {error}"
        print(report["error"], file=sys.stderr, flush=True)
        return 1
    finally:
        for child in reversed(children):
            stop(child)
        for handle in handles:
            handle.close()
        evidence = work / "verification.json"
        evidence.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Evidence: " + str(evidence), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
