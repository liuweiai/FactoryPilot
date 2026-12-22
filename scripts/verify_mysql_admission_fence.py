"""Native MySQL acceptance for SQL admission and Java resource-side fencing."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import uuid

from verification_runtime import ROOT, ProcessGroup, IsolatedMysql, available_port, eventually, isolated_environment
from verify_redis_ai import call

sys.path.insert(0, str(ROOT / "agent-service" / "src"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mysql-home", type=Path, default=Path(r"C:\Program Files\MySQL\MySQL Server 8.0"))
    parser.add_argument("--java", default=r"C:\Program Files\Java\jdk-21\bin\java.exe")
    parser.add_argument("--output", type=Path, required=True, help="Use an ASCII directory with older Windows MySQL binaries")
    args = parser.parse_args()
    from factorypilot.admission import AdmissionError
    from factorypilot.database import Database
    from factorypilot.mysql_database import MySQLDatabase
    from factorypilot.execution_authorization import ActionCredential

    directory = args.output.resolve()
    assert not directory.exists(), "Use a fresh evidence directory"
    group = ProcessGroup(directory)
    server, database = None, None
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "checks": [],
              "scope": "Fresh isolated MySQL, real Java and MCP HTTP, deterministic Agent and synthetic data, no external model"}
    def checked(name, **details):
        report["checks"].append({"name": name, "passed": True, **details})
        print(name, flush=True)
    try:
        mysql = IsolatedMysql(directory, args.mysql_home, group).start()
        report["mysql_version"] = mysql.version
        database = MySQLDatabase(f"mysql://{mysql.user}:{mysql.password}@127.0.0.1:{mysql.port}/{mysql.schema}")
        database.initialize()
        def admit(index):
            return database.admit_run(uuid.uuid4().hex, "分析2号产线设备异常", "LINE-02", "mysql-user", "same-key", 100, 3)
        with ThreadPoolExecutor(max_workers=12) as executor:
            results = list(executor.map(admit, range(20)))
        assert sum(not replayed for _, replayed in results) == 1
        assert len({run_id for run_id, _ in results}) == 1
        checked("mysql_concurrent_admission_is_idempotent", requests=20, created=1)
        def bounded(index):
            try:
                return database.admit_run(uuid.uuid4().hex, "分析2号产线设备异常", "LINE-02", "mysql-user", f"bounded-{index}", 100, 3)
            except AdmissionError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=12) as executor:
            results = list(executor.map(bounded, range(16)))
        assert sum(isinstance(value, tuple) for value in results) == 2
        assert results.count("USER_TASK_LIMIT") == 14
        checked("mysql_user_capacity_is_atomic", extra_created=2, rejected=14)

        # The callback is only the Java preflight. Production fencing must also
        # read and lock the authoritative shared SQL rows in the write transaction.
        gateway_secret, core_secret = "isolated-gateway-service-secret-2026", "isolated-core-service-secret-2026"
        class Callback(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.headers.get("X-Gateway-Secret") != gateway_secret:
                    self.send_error(401)
                    return
                run_id = self.path.rsplit("/", 1)[-1]
                result = database.get_run(run_id)
                if not result:
                    self.send_error(404)
                    return
                encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
            def log_message(self, *_args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", available_port()), Callback)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        core_port = available_port()
        core = f"http://127.0.0.1:{core_port}"
        jar = ROOT / "mes-core/target/mes-core-0.2.0.jar"
        assert jar.is_file(), "Build mes-core first"
        # Copy out the JAR so another local build cannot replace this experiment's input.
        import shutil
        snapshot = directory / "mes-core.jar"
        shutil.copy2(jar, snapshot)
        group.start("core", [args.java, "-Xms64m", "-Xmx256m", "-XX:ActiveProcessorCount=2", "-jar", str(snapshot), "--server.port=" + str(core_port)],
            env=isolated_environment(**mysql.core_environment(), CORE_ENFORCE_EXECUTION_FENCE="true",
                CORE_OUTBOX_ENABLED="false", GATEWAY_SHARED_SECRET=gateway_secret, CORE_SHARED_SECRET=core_secret,
                AGENT_SERVICE_URL=f"http://127.0.0.1:{server.server_port}"))
        eventually(lambda: call(core, "/actuator/health")[0] == 200)

        run_id = uuid.uuid4().hex
        parameters = {"device_id": "DEV-L02-LASER", "priority": "P1", "title": "检查光学组件并记录",
                      "description": "检查保护镜片污染情况并记录校准结果，确保能源隔离。"}
        plan = [{"tool": "action-mcp.create_maintenance_order", "title": parameters["title"],
                 "description": parameters["description"], "parameters": parameters, "risk": "medium"}]
        database.create_run(run_id, "共享MySQL执行代际验证", "LINE-02")
        database.update_run(run_id, status="awaiting_approval", state_json=json.dumps({"device_id": "DEV-L02-LASER", "action_plan": plan}, ensure_ascii=False))
        approval = {"approval_id": "APR-MYSQL-FENCE", "approved": True, "approver": "mysql-supervisor", "comment": "isolated test"}
        assert database.reserve_approval(run_id, approval)
        first = database.claim_execution(run_id, "RESUME", 60)
        database.execute("UPDATE agent_execution_leases SET lease_until=0 WHERE run_id=?", (run_id,))
        current = database.claim_execution(run_id, "RESUME", 60)
        assert first and current and current.generation > first.generation
        body = {"runId": run_id, "deviceId": parameters["device_id"], "lineId": "LINE-02", "priority": "P1",
                "title": parameters["title"], "description": parameters["description"]}
        def write(lease, override=None):
            execution = ActionCredential(lease, approval["approval_id"], approval["plan_hash"]).as_dict()
            return call(core, "/internal/work-orders", method="POST", body={**body, "execution": execution, **(override or {})},
                        headers={"X-Core-Secret": core_secret})
        stale = write(first)
        assert stale[0] == 409 and stale[1]["code"] == "EXECUTION_LEASE_LOST", stale
        assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_work_orders")["n"] == 0
        assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_outbox")["n"] == 0
        checked("mysql_java_rejects_stale_generation_before_any_write", old_generation=first.generation, current_generation=current.generation)
        valid, replay = write(current), write(current)
        assert valid[0] == replay[0] == 200 and valid[1]["id"] == replay[1]["id"], (valid, replay)
        assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_work_orders")["n"] == 1
        assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_outbox")["n"] == 1
        checked("mysql_java_current_generation_writes_once_and_replays", orders=1, outbox=1)
        changed = write(current, {"title": "未经批准的不同维修标题"})
        assert changed[0] == 403, changed
        checked("java_rejects_changed_approved_text", status=403)

        # Real MCP HTTP transports, independent service processes and the actual
        # LangGraph runtime exercise propagation of the worker's execution token.
        from factorypilot.mcp_client_tools import MCPRemoteCaller
        mcp_token = "isolated-mcp-service-token-long-enough-2026"
        ports = {name: available_port() for name in ("mes", "knowledge", "action", "api")}
        runtime_environment = isolated_environment(
            PYTHONPATH=str(ROOT / "agent-service/src"), PYTHONUTF8="1", APP_ENV="test",
            DATA_BACKEND="mysql", DATABASE_URL=f"mysql://{mysql.user}:{mysql.password}@127.0.0.1:{mysql.port}/{mysql.schema}",
            DATABASE_PATH=str(directory / "unused.db"), CHECKPOINT_PATH=str(directory / "runtime-checkpoints.db"),
            AGENT_MODE="demo", KNOWLEDGE_BACKEND="lexical", REDIS_ENABLED="false", TASK_QUEUE_BACKEND="local",
            NEO4J_ENABLED="false", A2A_ENABLED="false", LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false",
            TOOL_TRANSPORT="mcp", MCP_TRANSPORT="streamable-http", MCP_HOST="127.0.0.1",
            MCP_ALLOWED_HOSTS="localhost:*,127.0.0.1:*", MCP_SERVICE_TOKEN=mcp_token,
            MCP_REQUIRE_AUTH="true", TOOL_REQUIRE_EXECUTION_LEASE="true", WORK_ORDER_BACKEND="java",
            MES_CORE_URL=core, CORE_SHARED_SECRET=core_secret, REQUIRE_GATEWAY_AUTH="true", GATEWAY_SHARED_SECRET=gateway_secret,
            MES_MCP_URL=f"http://127.0.0.1:{ports['mes']}/mcp", KNOWLEDGE_MCP_URL=f"http://127.0.0.1:{ports['knowledge']}/mcp",
            ACTION_MCP_URL=f"http://127.0.0.1:{ports['action']}/mcp")
        for name in ("mes", "knowledge", "action"):
            group.start(name + "-mcp", [sys.executable, "-m", f"factorypilot.mcp_servers.{name}_server"],
                        env={**runtime_environment, "MCP_PORT": str(ports[name])})
            caller = MCPRemoteCaller(f"http://127.0.0.1:{ports[name]}/mcp", 3, 1, service_token=mcp_token)
            def ready(caller=caller):
                try:
                    return caller.call("health", {}).get("status") == "ok"
                except Exception:
                    return False
            eventually(ready, timeout=30)
        for method in ("initialize", "tools/list", "tools/call"):
            unauthorized = call(f"http://127.0.0.1:{ports['action']}", "/mcp", method="POST",
                                body={"jsonrpc": "2.0", "id": 1, "method": method, "params": {}})
            assert unauthorized[0] == 401, unauthorized
        checked("real_mcp_http_auth_covers_initialize_list_and_call", rejected_protocol_operations=3)
        api = f"http://127.0.0.1:{ports['api']}"
        group.start("agent-api", [sys.executable, "-m", "uvicorn", "factorypilot.main:app", "--host", "127.0.0.1", "--port", str(ports["api"])], env=runtime_environment)
        eventually(lambda: call(api, "/health")[0] == 200)
        runtime_headers = {"X-Gateway-Secret": gateway_secret, "X-Actor-Id": "mcp-verifier", "Idempotency-Key": "real-mcp-run"}
        accepted = call(api, "/api/runs", method="POST", body={"query": "2号产线激光打码机良率下降到91%，分析并提出安全处置建议", "line_id": "LINE-02"}, headers=runtime_headers)
        assert accepted[0] == 202, accepted
        runtime_run = accepted[1]["id"]
        def at_status(run_id, targets):
            row = database.get_run_status(run_id)
            if row and row["status"] in {"failed", "needs_evidence"}:
                raise AssertionError(database.get_run(run_id).get("error") or row["status"])
            return row and row["status"] in targets
        eventually(lambda: at_status(runtime_run, {"awaiting_approval"}), timeout=45)
        approved = call(api, f"/api/runs/{runtime_run}/approval", method="POST",
                        body={"approved": True, "approver": "mcp-supervisor", "comment": "真实协议故障边界验收",
                              "plan_hash": database.get_run(runtime_run)["state"]["plan_hash"]},
                        headers={"X-Gateway-Secret": gateway_secret})
        assert approved[0] == 202, approved
        eventually(lambda: at_status(runtime_run, {"completed"}), timeout=45)
        final = database.get_run(runtime_run)
        assert final["state"]["verification"]["write_state_verified"] is True
        assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_work_orders WHERE run_id=?", (runtime_run,))["n"] == 1
        assert final["approval"]["plan_hash"]
        checked("real_mcp_langgraph_approval_to_java_mysql_fenced_write_and_readback", orders=1, authenticated_mcp_services=3)
        # Include more than ten newer records. A top-N query followed by a client-side
        # month filter would incorrectly return no evidence for this request.
        month_start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        previous = (month_start - timedelta(days=1)).replace(day=1)
        for i in range(26):
            timestamp = (month_start if i < 13 else previous) + timedelta(microseconds=i)
            database.execute("INSERT INTO maintenance_records VALUES (?,?,?,?,?,?)",
                             (f"MR-CHECK-{i}", "DEV-L02-LASER", "optics", "月度检查", "记录完成", timestamp.isoformat()))
        expected = database.fetch_one(
            "SELECT COUNT(*) AS n FROM maintenance_records WHERE device_id=? AND completed_at LIKE ?",
            ("DEV-L02-LASER", previous.strftime("%Y-%m") + "%"))["n"]
        lookup = call(api, "/api/runs", method="POST",
                      body={"query": "请查上月维修记录", "mode": "read_only", "line_id": "LINE-02"},
                      headers={**runtime_headers, "Idempotency-Key": "real-mcp-calendar"})
        assert lookup[0] == 202, lookup
        read_id = lookup[1]["id"]
        eventually(lambda: at_status(read_id, {"completed"}), timeout=45)
        result = database.get_run(read_id)
        rows = result["state"]["maintenance"]
        assert len(rows) == 10 and expected >= 13 and rows[0]["matched_count"] == expected
        assert all(row["completed_at"].startswith(previous.strftime("%Y-%m")) for row in rows)
        assert result["report"]["outcome"] == "read_only" and result["state"]["action_plan"] == []
        audit = database.list_audit_logs(run_id=read_id)
        assert len(audit) == 1 and audit[0]["parameters"]["month"] == previous.strftime("%Y-%m")
        checked("real_mcp_calendar_filter_before_limit_and_read_only", total=expected, shown=len(rows), writes=0)
        report["passed"] = True
    finally:
        if server:
            server.shutdown()
            server.server_close()
        if database:
            database.close()
        group.close()
        (directory / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(str(directory / "verification.json"), flush=True)


if __name__ == "__main__":
    main()
