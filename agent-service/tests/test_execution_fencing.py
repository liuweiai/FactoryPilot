from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from factorypilot.database import Database
from factorypilot.durable_tasks import RunLeaseLost, now_ms
from factorypilot.mysql_pool import MySQLPool
from factorypilot.tools import SafeActionTools


def leased_database(tmp_path):
    database = Database(tmp_path / "fencing.db")
    database.initialize()
    run_id = "a" * 32
    database.create_run(run_id, "synthetic fencing regression", "LINE-02")
    lease = database.claim_execution(run_id, "START", 30)
    database.execution_guards[run_id] = lease
    return database, run_id


def takeover(database, run_id):
    database.execute(
        "UPDATE agent_execution_leases SET owner=?,generation=generation+1,lease_until=? WHERE run_id=?",
        ("successor", now_ms() + 30000, run_id),
    )


def test_event_transaction_serializes_takeover_until_commit(tmp_path, monkeypatch):
    database, run_id = leased_database(tmp_path)
    original = database.execution_session
    attempting, completed = threading.Event(), threading.Event()

    def successor():
        attempting.set()
        takeover(database, run_id)
        completed.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = None

        @contextmanager
        def fenced(identifier):
            nonlocal future
            with original(identifier) as connection:
                future = pool.submit(successor)
                assert attempting.wait(2)
                assert not completed.wait(0.1)
                yield connection

        monkeypatch.setattr(database, "execution_session", fenced)
        database.emit_event(run_id, "fenced", "synthetic", "completed", "before takeover")
        future.result(3)
    assert database.fetch_one("SELECT COUNT(*) AS count FROM run_events WHERE step='fenced'")["count"] == 1
    monkeypatch.setattr(database, "execution_session", original)
    with pytest.raises(RunLeaseLost):
        database.emit_event(run_id, "stale", "synthetic", "completed", "after takeover")
    with pytest.raises(RunLeaseLost):
        database.audit(run_id, "worker", "test", "stale", {}, "success", 0)


def test_takeover_after_tool_precheck_cannot_update_line(tmp_path, monkeypatch):
    database, run_id = leased_database(tmp_path)
    original = database.assert_execution

    def check_then_takeover(identifier):
        original(identifier)
        takeover(database, identifier)

    monkeypatch.setattr(database, "assert_execution", check_then_takeover)
    with pytest.raises(RunLeaseLost):
        SafeActionTools(database).tighten_inspection(
            run_id, "LINE-02", 10, {"approved": True, "approver": "supervisor"}
        )
    assert database.fetch_one("SELECT inspection_interval_minutes FROM line_controls WHERE line_id='LINE-02'")["inspection_interval_minutes"] == 30


def test_local_tool_update_and_audit_roll_back_together(tmp_path, monkeypatch):
    database, run_id = leased_database(tmp_path)

    def fail_audit(*_args, **_kwargs):
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(database, "audit_in_session", fail_audit)
    with pytest.raises(RuntimeError, match="synthetic"):
        SafeActionTools(database).tighten_inspection(
            run_id, "LINE-02", 10, {"approved": True, "approver": "supervisor"}
        )
    assert database.fetch_one("SELECT inspection_interval_minutes FROM line_controls WHERE line_id='LINE-02'")["inspection_interval_minutes"] == 30
    with pytest.raises(RuntimeError, match="synthetic"):
        SafeActionTools(database).create_maintenance_order(
            run_id, "DEV-L02-LASER", "P1", "Inspect optics", "Inspect and calibrate optical assembly",
            {"approved": True, "approver": "supervisor"},
        )
    assert database.fetch_one("SELECT COUNT(*) AS count FROM work_orders")["count"] == 0


@pytest.mark.parametrize("blocked_operation", ["connect", "ping"])
def test_pool_close_during_connect_or_ping_never_returns_live_connection(blocked_operation):
    entered, release = threading.Event(), threading.Event()

    class Connection:
        closed = False

        def ping(self, reconnect=False):
            if blocked_operation == "ping":
                entered.set()
                assert release.wait(3)

        def rollback(self):
            pass

        def close(self):
            self.closed = True

    connection = Connection()

    def factory():
        if blocked_operation == "connect":
            entered.set()
            assert release.wait(3)
        return connection

    pool = MySQLPool(factory, size=1, wait_seconds=1)
    if blocked_operation == "ping":
        pool.release(pool.acquire())
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(pool.acquire)
        assert entered.wait(2)
        pool.close()
        release.set()
        with pytest.raises(RuntimeError, match="closed"):
            future.result(3)
    assert connection.closed
    assert pool.created == 0
