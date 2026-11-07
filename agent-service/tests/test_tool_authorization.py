from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient
from mcp.server.mcpserver import MCPServer

from factorypilot.config import Settings
from factorypilot.database import Database
from factorypilot.durable_tasks import RunLeaseLost, now_ms
from factorypilot.execution_authorization import (
    ActionAuthorizationError, ActionCredential, current_execution, execution_context,
    plan_fingerprint, remote_credential,
)
from factorypilot.mcp_servers.common import build_http_app
from factorypilot.tools import SafeActionTools


def authorized_fixture(tmp_path, *, legacy=False):
    database = Database(tmp_path / "authorization.db")
    database.initialize()
    run_id = "authorization-run"
    database.create_run(run_id, "Synthetic approved action", "LINE-02")
    lease = database.claim_execution(run_id, "START", 30)
    plan = [{"tool": "action-mcp.tighten_inspection", "parameters": {"line_id": "LINE-02", "interval_minutes": 10}}]
    approval = {"approval_id": "APR-authorized", "approved": True, "approver": "supervisor"}
    if not legacy:
        approval.update(plan_hash=plan_fingerprint(plan), plan_version=1)
    database.update_run(run_id, status="executing", state_json=json.dumps({"action_plan": plan}),
                        approval_json=json.dumps(approval))
    credential = ActionCredential(lease, approval["approval_id"], approval.get("plan_hash")).as_dict()
    return database, run_id, lease, approval, credential


def strict_tools(database):
    return SafeActionTools(database, require_execution_lease=True, require_durable_approval=True)


def interval(database, line="LINE-02"):
    return database.fetch_one("SELECT inspection_interval_minutes FROM line_controls WHERE line_id=?", (line,))["inspection_interval_minutes"]


def test_scope_parameters_approval_and_current_plan_are_checked_before_writes(tmp_path):
    database, run_id, _, approval, credential = authorized_fixture(tmp_path)
    tools = strict_tools(database)
    for line, minutes in [("LINE-03", 10), ("LINE-02", 5)]:
        with pytest.raises(ActionAuthorizationError):
            tools.tighten_inspection(run_id, line, minutes, approval, credential)
    with pytest.raises(ActionAuthorizationError):
        tools.tighten_inspection(run_id, "LINE-02", 10, approval, {**credential, "approval_id": "different"})
    database.update_run(run_id, state_json=json.dumps({"action_plan": [
        {"tool": "action-mcp.tighten_inspection", "parameters": {"line_id": "LINE-02", "interval_minutes": 5}}
    ]}))
    with pytest.raises(ActionAuthorizationError, match="changed after approval"):
        tools.tighten_inspection(run_id, "LINE-02", 5, approval, credential)
    assert interval(database) == interval(database, "LINE-03") == 30


def test_missing_and_stale_execution_credentials_fail_at_resource(tmp_path):
    database, run_id, _, approval, credential = authorized_fixture(tmp_path)
    tools = strict_tools(database)
    with pytest.raises(RunLeaseLost):
        tools.tighten_inspection(run_id, "LINE-02", 10, approval)
    database.execute("UPDATE agent_execution_leases SET owner='successor',generation=generation+1,lease_until=? WHERE run_id=?",
                     (now_ms() + 30000, run_id))
    with pytest.raises(RunLeaseLost):
        tools.tighten_inspection(run_id, "LINE-02", 10, approval, credential)
    assert interval(database) == 30
    assert database.execution_guards == {}


def test_concurrent_legitimate_rpc_replays_have_one_effect_without_guard_injection(tmp_path):
    database, run_id, _, approval, credential = authorized_fixture(tmp_path)
    tools = strict_tools(database)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: tools.tighten_inspection(run_id, "LINE-02", 10, approval, credential), range(4)))
    assert sum(not result["idempotent"] for result in results) == 1
    assert interval(database) == 10
    assert database.fetch_one("SELECT COUNT(*) AS count FROM audit_logs WHERE outcome='success'")["count"] == 1
    assert database.execution_guards == {}


def test_legacy_durable_approval_still_binds_explicit_parameters(tmp_path):
    database, run_id, _, approval, credential = authorized_fixture(tmp_path, legacy=True)
    with pytest.raises(ActionAuthorizationError):
        strict_tools(database).tighten_inspection(run_id, "LINE-03", 5, approval, credential)
    assert strict_tools(database).tighten_inspection(run_id, "LINE-02", 10, approval, credential)["status"] == "updated"


def test_only_executing_runs_create_effects_but_terminal_receipts_can_replay(tmp_path):
    database, run_id, _, approval, credential = authorized_fixture(tmp_path)
    tools = strict_tools(database)
    database.update_run(run_id, status="completed")
    with pytest.raises(ActionAuthorizationError, match="executing"):
        tools.tighten_inspection(run_id, "LINE-02", 10, approval, credential)
    assert interval(database) == 30
    database.update_run(run_id, status="executing")
    tools.tighten_inspection(run_id, "LINE-02", 10, approval, credential)
    database.update_run(run_id, status="completed")
    assert tools.tighten_inspection(run_id, "LINE-02", 10, approval, credential)["idempotent"] is True
    assert database.fetch_one("SELECT COUNT(*) AS count FROM audit_logs WHERE outcome='success'")["count"] == 1


def test_context_is_reset_and_credentials_cannot_be_reused_for_another_run(tmp_path):
    _, run_id, lease, approval, _ = authorized_fixture(tmp_path)
    assert current_execution() is None
    with execution_context(lease):
        assert remote_credential(run_id, approval)["owner"] == lease.owner
        with pytest.raises(RunLeaseLost):
            remote_credential("another-run", approval)
    assert current_execution() is None
    with pytest.raises(RunLeaseLost):
        remote_credential(run_id, approval)
    assert plan_fingerprint({"b": 1, "a": 2}) == plan_fingerprint({"a": 2, "b": 1})


def test_http_initialization_listing_and_calls_all_require_service_bearer():
    server = MCPServer("authorization-http-test")

    @server.tool()
    def health() -> dict:
        return {"status": "ok"}

    token = "test-only-mcp-token-" + "x" * 32
    settings = Settings(_env_file=None, mcp_require_auth=True, mcp_service_token=SecretStr(token))
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "health", "arguments": {}}},
    ]
    with TestClient(build_http_app(server, settings), base_url="http://localhost:8103") as client:
        for message in messages:
            assert client.post("/mcp", headers=headers, json=message).status_code == 401
            assert client.post("/mcp", headers={**headers, "Authorization": "Bearer wrong"}, json=message).status_code == 401
            response = client.post("/mcp", headers={**headers, "Authorization": f"Bearer {token}"}, json=message)
            assert response.status_code == 200, response.text
            assert "result" in response.json() and "error" not in response.json(), response.text


def test_http_server_fails_closed_without_strong_token_or_production_disable():
    with pytest.raises(ValueError, match="MCP_SERVICE_TOKEN"):
        build_http_app(MCPServer("missing-token"), Settings(_env_file=None, mcp_require_auth=True, mcp_service_token=None))
    with pytest.raises(ValueError, match="cannot be disabled"):
        build_http_app(MCPServer("unsafe-production"), Settings(_env_file=None, app_env="production", mcp_require_auth=False))
