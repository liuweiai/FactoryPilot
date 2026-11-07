"""Real MySQL + Java core verification against a fresh, isolated local datadir.

Requires an installed MySQL 8 server binary, JDK 21, built mes-core jar, and
the Agent Python dependencies. Does not connect to any existing MySQL instance,
install services, download packages, or remove user data. Evidence is retained
under .test-tmp/mysql-<unique-id>; only processes started here are terminated.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
import threading
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
# Verification must not inherit online tracing from the interactive environment.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ.pop("LANGSMITH_API_KEY", None)
os.environ.pop("LANGCHAIN_API_KEY", None)
sys.path.insert(0, str(ROOT / "agent-service" / "src"))


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def jwt(subject: str, supervisor: bool, secret: str) -> str:
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).rstrip(b"=").decode()
    now = int(time.time())
    token = encode({"alg": "HS256", "typ": "JWT"}) + "." + encode({
        "sub": subject, "iss": "factorypilot-gateway", "iat": now, "exp": now + 1200,
        "roles": ["OPERATOR", "SUPERVISOR"] if supervisor else ["OPERATOR"],
    })
    signature = base64.urlsafe_b64encode(hmac.new(secret.encode(), token.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    return token + "." + signature


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql-home", default=r"C:\Program Files\MySQL\MySQL Server 8.0")
    parser.add_argument("--java-home", default=r"C:\Program Files\Java\jdk-21")
    parser.add_argument("--output", type=Path, help="Optional isolated evidence directory (ASCII path works with older Windows MySQL binaries)")
    args = parser.parse_args()
    mysqld = Path(args.mysql_home) / "bin" / "mysqld.exe"
    java = Path(args.java_home) / "bin" / "java.exe"
    jars = sorted((ROOT / "mes-core" / "target").glob("mes-core-*.jar"))
    if not mysqld.is_file() or not java.is_file() or not jars:
        raise SystemExit("Installed MySQL/JDK and a built mes-core jar are required")
    import pymysql
    from factorypilot.mysql_database import MySQLDatabase

    work = args.output or ROOT / ".test-tmp" / ("mysql-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3))
    work.mkdir(parents=True)
    datadir = work / "data"
    mysql_port, core_port = available_port(), available_port()
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    mysql_process = core_process = None
    handles = []
    report = {"status": "running", "mysql_port": mysql_port, "core_port": core_port,
              "datadir": str(datadir), "checks": [], "notes": ["Fresh isolated database; no existing MySQL service accessed."]}
    result_path = work / "verification.json"

    def record(name, **detail):
        report["checks"].append({"name": name, "passed": True, **detail})
        print("PASS " + name, flush=True)

    try:
        with (work / "mysql-initialize.log").open("wb") as log:
            subprocess.run([str(mysqld), "--no-defaults", "--initialize-insecure", "--console",
                            "--basedir=" + str(Path(args.mysql_home)), "--datadir=" + str(datadir)],
                           stdout=log, stderr=subprocess.STDOUT, check=True, timeout=90, creationflags=flags)
        mysql_log = (work / "mysql-server.log").open("wb")
        handles.append(mysql_log)
        mysql_process = subprocess.Popen([
            str(mysqld), "--no-defaults", "--console", "--basedir=" + str(Path(args.mysql_home)),
            "--datadir=" + str(datadir), "--bind-address=127.0.0.1", "--port=" + str(mysql_port),
            "--mysqlx=0", "--skip-log-bin", "--innodb-buffer-pool-size=64M", "--max-connections=50",
            "--pid-file=" + str(work / "mysql.pid"),
        ], stdout=mysql_log, stderr=subprocess.STDOUT, creationflags=flags)
        options = {"host": "127.0.0.1", "port": mysql_port, "user": "root", "password": "",
                   "connect_timeout": 2, "read_timeout": 10, "write_timeout": 10, "autocommit": True}
        connection = None
        last_connection_error = "not attempted"
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if mysql_process.poll() is not None:
                raise RuntimeError("Isolated MySQL stopped; inspect mysql-server.log")
            try:
                connection = pymysql.connect(**options)
                break
            except pymysql.MySQLError as error:
                last_connection_error = str(error)
                time.sleep(0.2)
        if connection is None:
            raise RuntimeError("Timed out waiting for isolated MySQL: " + last_connection_error)
        user_password = secrets.token_hex(20)
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT VERSION()")
                report["mysql_version"] = cursor.fetchone()[0]
                cursor.execute("CREATE DATABASE factorypilot_verify CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
                cursor.execute("CREATE USER 'factorypilot_verify'@'127.0.0.1' IDENTIFIED BY %s", (user_password,))
                cursor.execute("GRANT ALL PRIVILEGES ON factorypilot_verify.* TO 'factorypilot_verify'@'127.0.0.1'")
        database = MySQLDatabase(f"mysql://factorypilot_verify:{user_password}@127.0.0.1:{mysql_port}/factorypilot_verify")
        database.initialize()
        counts = {name: database.fetch_one("SELECT COUNT(*) AS n FROM " + name)["n"]
                  for name in ("devices", "alerts", "batches", "knowledge_docs")}
        assert counts["devices"] == 10 and counts["batches"] >= 500
        record("Python MySQL schema and synthetic data initialization", counts=counts)

        run_id = "a" * 32
        database.create_run(run_id, "isolated MySQL verification", "LINE-02")
        event = {"eventId": "mysql-event", "aggregateId": "WO-VERIFY", "eventType": "WORK_ORDER_CREATED",
                 "payload": {"runId": run_id, "status": "CREATED"}, "occurredAt": "2026-11-06T00:00:00Z"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: database.receive_mes_event(event), range(16)))
        assert sum(outcomes) == 1
        assert len(database.get_events(run_id)) == 1
        conflict = {**event, "payload": {"runId": run_id, "status": "CLOSED"}}
        try:
            database.receive_mes_event(conflict)
            raise AssertionError("Conflicting inbox payload was accepted")
        except ValueError:
            pass
        record("MySQL concurrent inbox deduplication and payload conflict", deliveries=len(outcomes), effects=1)

        database.update_run(run_id, status="awaiting_approval")

        def reserve(index):
            decision = {"approval_id": f"APR-{index}", "approved": index % 2 == 0, "approver": f"boss-{index}"}
            return decision, database.reserve_approval(run_id, decision)

        with ThreadPoolExecutor(max_workers=8) as pool:
            decisions = list(pool.map(reserve, range(16)))
        winners = [decision for decision, won in decisions if won]
        assert len(winners) == 1 and database.get_run(run_id)["approval"] == winners[0]
        record("MySQL compare-and-set approval decision", contenders=len(decisions), winners=1)

        overlap_run = "b" * 32
        database.create_run(overlap_run, "synthetic approval/event lock-order verification", "LINE-02")
        execution = database.claim_execution(overlap_run, "START", 30)
        assert execution is not None
        database.execution_guards[overlap_run] = execution
        database.update_run(overlap_run, status="awaiting_approval")
        api_database = MySQLDatabase(f"mysql://factorypilot_verify:{user_password}@127.0.0.1:{mysql_port}/factorypilot_verify")
        barrier = threading.Barrier(8)
        def overlap(index):
            barrier.wait(timeout=10)
            if index == 0:
                return api_database.reserve_approval(overlap_run, {
                    "approval_id": "APR-LOCK-ORDER", "approved": True, "approver": "mysql-supervisor"})
            database.emit_event(overlap_run, "overlap-" + str(index), "Synthetic event", "completed", "Lock ordering")
            return True
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                assert all(pool.map(overlap, range(8)))
            assert len(database.get_events(overlap_run)) == 7
            assert database.finish_execution(execution, None, 4)
            assert database.task(overlap_run, "START")["status"] == "DONE"
            record("MySQL approval and fenced events use consistent lock ordering", concurrent_operations=8)
        finally:
            database.execution_guards.pop(overlap_run, None)
            api_database.close()

        secret = "mysql-verification-jwt-secret-" + secrets.token_hex(16)
        environment = os.environ.copy()
        environment.update({"CORE_PORT": str(core_port), "SERVER_ADDRESS": "127.0.0.1", "CORE_DATABASE_URL":
            f"jdbc:mysql://127.0.0.1:{mysql_port}/factorypilot_verify?useUnicode=true&characterEncoding=UTF-8&serverTimezone=UTC&allowPublicKeyRetrieval=true&useSSL=false",
            "CORE_DATABASE_USER": "factorypilot_verify", "CORE_DATABASE_PASSWORD": user_password,
            "CORE_OUTBOX_ENABLED": "false", "JWT_SECRET": secret,
            "CORE_SHARED_SECRET": "isolated-mysql-core-service-secret", "SPRING_PROFILES_ACTIVE": "mysql"})
        core_log = (work / "mes-core.log").open("wb")
        handles.append(core_log)
        core_process = subprocess.Popen([str(java), "-jar", str(jars[-1])], cwd=ROOT, env=environment,
                                        stdout=core_log, stderr=subprocess.STDOUT, creationflags=flags)
        opener = build_opener(ProxyHandler({}))
        base = f"http://127.0.0.1:{core_port}"
        supervisor = jwt("mysql-supervisor", True, secret)
        technician = jwt("mysql-technician", False, secret)

        def http(method, path, payload=None, token=supervisor, key=None):
            headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
            if key:
                headers["Idempotency-Key"] = key
            request = Request(base + path, data=None if payload is None else json.dumps(payload).encode(),
                              headers=headers, method=method)
            try:
                with opener.open(request, timeout=10) as response:
                    return response.status, json.loads(response.read())
            except HTTPError as error:
                return error.code, json.loads(error.read())

        deadline = time.monotonic() + 55
        ready = False
        while time.monotonic() < deadline:
            if core_process.poll() is not None:
                raise RuntimeError("Java core stopped; inspect mes-core.log")
            try:
                with opener.open(base + "/actuator/health", timeout=1) as response:
                    ready = response.status == 200
                    if ready:
                        break
            except OSError:
                time.sleep(0.25)
        if not ready:
            raise RuntimeError("Java core did not become healthy against MySQL")
        history = database.fetch_all("SELECT version,success FROM flyway_schema_history ORDER BY installed_rank")
        assert any(row["version"] == "0" for row in history)
        assert any(row["version"] == "1" and row["success"] for row in history)
        assert any(row["version"] == "2" and row["success"] for row in history)
        record("Flyway baseline0 and V1/V2 migrations on populated Python MySQL schema", history=history)

        create = {"deviceId": "DEV-L02-LASER", "lineId": "LINE-02", "title": "Isolated MySQL repair",
                  "description": "Inspect optics and record calibration evidence", "priority": "P1"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            creates = list(pool.map(lambda _: http("POST", "/api/work-orders", create, key="mysql-create"), range(12)))
        assert all(code == 200 for code, _ in creates), creates
        order = creates[0][1]
        assert len({body["id"] for _, body in creates}) == 1
        assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_work_orders")["n"] == 1
        code, _ = http("POST", "/api/work-orders", {**create, "priority": "P2"}, key="mysql-create")
        assert code == 409
        record("MySQL concurrent Java idempotent creation and fingerprint conflict", requests=len(creates), orders=1)
        order_id = order["id"]

        def claim(index):
            return http("POST", f"/api/work-orders/{order_id}/transitions",
                        {"version": 0, "action": "CLAIM", "comment": "Claim isolated verification repair"},
                        token=technician, key=f"claim-{index}")

        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(claim, range(12)))
        assert sum(code == 200 for code, _ in claims) == 1, claims
        assert all(code in {200, 409} for code, _ in claims), claims
        record("MySQL optimistic work-order concurrent claim", requests=len(claims), winners=1)

        transitions = [(1, "START", technician), (2, "SUBMIT", technician), (3, "VERIFY", supervisor)]
        for version, action, token in transitions:
            code, order = http("POST", f"/api/work-orders/{order_id}/transitions",
                               {"version": version, "action": action, "comment": "Validated MySQL lifecycle evidence"},
                               token=token, key="mysql-" + action.lower())
            assert code == 200, (code, order)
        assert order["status"] == "CLOSED" and order["version"] == 4
        code, changes = http("GET", f"/api/work-orders/{order_id}/history")
        assert code == 200 and changes["total"] == 5 and len(changes["items"]) == 5
        outbox_count = database.fetch_one("SELECT COUNT(*) AS n FROM mes_outbox")["n"]
        assert outbox_count == 5
        record("MySQL Java claim-start-submit-verify lifecycle with atomic history and outbox", history=len(changes["items"]), outbox=outbox_count)
        upper_code, upper = http("POST", "/api/work-orders", create, key="Create-A")
        lower_code, lower = http("POST", "/api/work-orders", create, key="create-a")
        assert upper_code == lower_code == 200 and upper["id"] != lower["id"]
        record("MySQL opaque idempotency keys remain case-sensitive", distinct_keys=2, distinct_orders=2)
        code, cursor_page = http("GET", "/api/work-orders/cursor?size=2")
        assert code == 200 and len(cursor_page["items"]) == 2 and cursor_page["hasMore"]
        from urllib.parse import quote
        code, cursor_next = http("GET", "/api/work-orders/cursor?size=2&cursor=" + quote(cursor_page["nextCursor"], safe=""))
        assert code == 200 and not ({row["id"] for row in cursor_page["items"]} & {row["id"] for row in cursor_next["items"]})
        record("MySQL cursor API traverses ordered pages without overlap")
        from factorypilot.config import Settings
        from factorypilot.models import ApprovalRequest, RunCreate
        from factorypilot.service import AgentService
        service = AgentService(Settings(
            _env_file=None, data_backend="mysql",
            database_url=f"mysql://factorypilot_verify:{user_password}@127.0.0.1:{mysql_port}/factorypilot_verify",
            database_path=work / "unused-agent.db", checkpoint_path=work / "agent-checkpoints.db",
            redis_enabled=False, task_queue_backend="local", tool_transport="inprocess",
            work_order_backend="local", agent_mode="demo", knowledge_backend="lexical",
            neo4j_enabled=False, a2a_enabled=False, langsmith_tracing=False,
        ))
        try:
            diagnostic = service.create_run(RunCreate(query="2号产线激光打码机良率从98%下降到91%，分析并提出安全处置建议", line_id="LINE-02"))
            from langsmith import tracing_context
            with tracing_context(enabled=False):
                service.start_run(diagnostic["id"])
                assert service.database.get_run_status(diagnostic["id"])["status"] == "awaiting_approval"
                decision = service.approve(diagnostic["id"], ApprovalRequest(approved=True, approver="mysql-supervisor", comment="Synthetic MySQL workflow verification"))
                service.resume_run(diagnostic["id"], decision)
            completed = service.database.get_run(diagnostic["id"])
            assert completed["status"] == "completed", completed.get("error")
            assert completed["state"]["verification"]["write_state_verified"]
            assert service.database.fetch_one("SELECT COUNT(*) AS n FROM work_orders WHERE run_id=?", (diagnostic["id"],))["n"] == 1
            record("MySQL-backed Agent workflow commits fenced checkpoints and local tool audit atomically", work_orders=1)
        finally:
            service.close()
        report["status"] = "passed"
        return 0
    except Exception as error:
        report["status"] = "failed"
        report["error"] = f"{type(error).__name__}: {error}"
        print(report["error"], file=sys.stderr, flush=True)
        return 1
    finally:
        for process in (core_process, mysql_process):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        for handle in handles:
            handle.close()
        result_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Evidence: " + str(result_path), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
