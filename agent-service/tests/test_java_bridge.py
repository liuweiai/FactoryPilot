from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from factorypilot.config import Settings
from factorypilot.database import Database
from factorypilot.java_work_orders import JavaWorkOrderClient, JavaWorkOrderError
from factorypilot.main import app
from factorypilot.models import ApprovalRequest, RunCreate
from factorypilot.service import AgentService
from factorypilot.tools import SafeActionTools


@pytest.fixture
def database(tmp_path: Path):
    db = Database(tmp_path / "mes.db")
    db.initialize()
    db.create_run("run-java", "diagnose a device anomaly", "LINE-02")
    return db


def event(event_id: str = "event-1") -> dict:
    return {"eventId": event_id, "aggregateId": "WO-1", "eventType": "WORK_ORDER_CREATED",
            "payload": {"runId": "run-java", "status": "CREATED"}, "occurredAt": "2026-11-06T00:00:00Z"}


def test_inbox_duplicate_and_concurrent_delivery_has_one_timeline_effect(database):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: database.receive_mes_event(event()), range(12)))
    assert sum(results) == 1
    assert len(database.get_events("run-java")) == 1
    assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_event_inbox")["n"] == 1
    changed = event()
    changed["payload"]["status"] = "CLOSED"
    with pytest.raises(ValueError, match="different payload"):
        database.receive_mes_event(changed)


def test_inbox_and_timeline_roll_back_together(database):
    # Force a timeline constraint failure after inbox insertion.
    database.emit_event("run-java", "work_order", "prior", "completed", "prior", idempotency_key="mes:event-1")
    with pytest.raises(Exception):
        database.receive_mes_event(event())
    assert database.fetch_one("SELECT COUNT(*) AS n FROM mes_event_inbox")["n"] == 0


def test_concurrent_approval_reservation_persists_one_decision(database):
    database.update_run("run-java", status="awaiting_approval")

    def reserve(index):
        decision = {"approved": index % 2 == 0, "approver": f"supervisor-{index}",
                    "approval_id": f"approval-{index}"}
        return decision, database.reserve_approval("run-java", decision)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(reserve, range(12)))
    winners = [decision for decision, accepted in results if accepted]
    assert len(winners) == 1
    persisted = database.get_run("run-java")
    assert persisted["approval"] == winners[0]
    assert persisted["status"] == ("executing" if winners[0]["approved"] else "running")


def test_manual_work_order_event_without_run_is_durable(database):
    manual = event()
    manual["payload"]["runId"] = None
    assert database.receive_mes_event(manual)
    assert database.get_events("run-java") == []
    assert not database.receive_mes_event(manual)


def test_java_write_failure_never_writes_local_order(database, monkeypatch):
    client = JavaWorkOrderClient("http://localhost:8082", "test-secret")
    monkeypatch.setattr(client.opener, "open", lambda *_a, **_k: (_ for _ in ()).throw(URLError("offline")))
    tools = SafeActionTools(database, client)
    with pytest.raises(JavaWorkOrderError, match="no local fallback"):
        tools.create_maintenance_order("run-java", "DEV-L02-LASER", "P1", "Repair optical assembly",
                                       "Inspect and clean the protective optical lens.",
                                       {"approved": True, "approver": "supervisor", "approval_id": "approval-1"})
    assert database.fetch_one("SELECT COUNT(*) AS n FROM work_orders")["n"] == 0


def test_java_adapter_rejects_mismatched_readback(monkeypatch):
    client = JavaWorkOrderClient("http://localhost:8082", "test-secret")
    monkeypatch.setattr(client, "_request", lambda *_a: [{"id": "WO-1", "status": "CREATED",
                                                       "runId": "different-run", "deviceId": "DEV-L02-LASER"}])
    with pytest.raises(JavaWorkOrderError, match="run and device"):
        client.get_for_run("run-java", "DEV-L02-LASER")


def test_approved_workflow_uses_java_for_write_and_independent_readback(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, database_path=tmp_path / "mes.db", checkpoint_path=tmp_path / "graph.db",
                        work_order_backend="java", agent_mode="demo", tool_transport="inprocess",
                        redis_enabled=False, a2a_enabled=False, neo4j_enabled=False)
    orders = []
    reads = []

    def fake_request(self, method, path, payload=None):
        if method == "POST":
            order = {"id": "WO-JAVA", "status": "CREATED", **payload}
            orders.append(order)
            return order
        reads.append(path)
        return orders

    monkeypatch.setattr(JavaWorkOrderClient, "_request", fake_request)
    service = AgentService(settings)
    try:
        run = service.create_run(RunCreate(query="2号产线激光打码良率下降到91%", line_id="LINE-02"))
        service.start_run(run["id"])
        decision = service.approve(run["id"], ApprovalRequest(approved=True, approver="supervisor"))
        service.resume_run(run["id"], decision, propagate_transient=True)
        completed = service.database.get_run(run["id"])
        assert completed["status"] == "completed"
        assert completed["state"]["verification"]["write_state_verified"]
        assert completed["state"]["verification"]["readback"]["work_order_id"] == "WO-JAVA"
        assert reads
        assert service.database.fetch_one("SELECT COUNT(*) AS n FROM work_orders")["n"] == 0
    finally:
        service.close()


def test_internal_inbox_authentication_even_with_demo_gateway_bypass(database):
    # Avoid app lifespan so this test cannot accidentally create a database outside tmp_path.
    class Service:
        settings = Settings(_env_file=None, require_gateway_auth=False, gateway_shared_secret="inbox-secret")

    service = Service()
    service.database = database
    previous = getattr(app.state, "agent_service", None)
    app.state.agent_service = service
    try:
        client = TestClient(app)
        assert client.post("/api/internal/mes-events", json=event()).status_code == 401
        headers = {"X-Gateway-Secret": "inbox-secret"}
        first = client.post("/api/internal/mes-events", json=event(), headers=headers)
        assert first.status_code == 200
        assert first.json() == {"accepted": True, "duplicate": False}
        assert client.post("/api/internal/mes-events", json=event(), headers=headers).json()["duplicate"]
        changed = event()
        changed["payload"]["status"] = "CLOSED"
        assert client.post("/api/internal/mes-events", json=changed, headers=headers).status_code == 409
    finally:
        app.state.agent_service = previous
