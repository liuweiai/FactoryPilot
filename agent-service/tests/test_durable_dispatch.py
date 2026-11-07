from __future__ import annotations

import asyncio
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from celery.exceptions import Retry

from factorypilot.async_reads import AsyncReadPool, ReadCapacityExceeded
from factorypilot.config import Settings
from factorypilot.database import Database
from factorypilot.durable_tasks import RunBusy, RunLeaseLost, now_ms
from factorypilot.models import ApprovalRequest, RunCreate
from factorypilot.service import AgentService
from factorypilot import task_queue
from factorypilot.task_queue import TaskDispatcher


def verify_mysql_approval_event_serialization(database):
    """Native-MySQL harness hook; called by the isolated verification script.

    Hold the worker's lease lock, start approval, then insert an event whose FK
    reads the run. A run-first approval would deadlock against this exact order.
    """
    run_id = uuid.uuid4().hex
    database.create_run(run_id, "native lock ordering", "LINE-02")
    lease = database.claim_execution(run_id, "START", 30)
    database.execution_guards[run_id] = lease
    database.update_run(run_id, status="awaiting_approval")
    decision = {"approval_id": "APR-LOCK-ORDER", "approved": True, "approver": "lock-test"}
    entered = threading.Event()

    def approve():
        entered.set()
        return database.reserve_approval(run_id, decision)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with database.execution_session(run_id) as connection:
                pending = pool.submit(approve)
                assert entered.wait(2)
                time.sleep(0.1)
                assert not pending.done()
                connection.execute(
                    "INSERT INTO run_events(run_id,step,title,status,detail,payload_json,idempotency_key,created_at) "
                    "VALUES (?,'lock-test','lock-test','completed','lock-test','{}','lock-test',?)",
                    (run_id, "2026-11-06T00:00:00Z"),
                ).close()
            assert pending.result(timeout=5)
        assert len(database.get_events(run_id)) == 1
        assert database.task(run_id, "RESUME")["status"] == "PENDING"
        return {"run_id": run_id, "serialized": True}
    finally:
        database.execution_guards.pop(run_id, None)
        database.finish_execution(lease, None, 4)


@pytest.fixture
def database(tmp_path):
    instance = Database(tmp_path / "dispatch.db")
    instance.initialize()
    yield instance
    instance.close()


@pytest.fixture
def service(tmp_path):
    instance = AgentService(Settings(_env_file=None, database_path=tmp_path / "mes.db",
        checkpoint_path=tmp_path / "graph.db", agent_mode="demo", data_backend="sqlite",
        work_order_backend="local", tool_transport="inprocess", redis_enabled=False,
        neo4j_enabled=False, a2a_enabled=False, task_execution_lease_seconds=6, task_heartbeat_seconds=0.2))
    yield instance
    instance.close()


def test_run_acceptance_and_dispatch_intent_commit_together(database, monkeypatch):
    original = database._insert_task
    monkeypatch.setattr(database, "_insert_task", lambda *_a: (_ for _ in ()).throw(RuntimeError("intent failure")))
    with pytest.raises(RuntimeError):
        database.create_run("atomic-run", "query", "LINE-02")
    assert database.get_run_status("atomic-run") is None
    monkeypatch.setattr(database, "_insert_task", original)
    database.create_run("atomic-run", "query", "LINE-02")
    assert database.task("atomic-run", "START")["status"] == "PENDING"


def test_approval_and_resume_intent_commit_together(database, monkeypatch):
    database.create_run("atomic-approval", "query", "LINE-02")
    database.update_run("atomic-approval", status="awaiting_approval")
    decision = {"approval_id": "APR-1", "approved": True, "approver": "boss"}
    monkeypatch.setattr(database, "_insert_task", lambda *_a: (_ for _ in ()).throw(RuntimeError("intent failure")))
    with pytest.raises(RuntimeError):
        database.reserve_approval("atomic-approval", decision)
    assert database.get_run("atomic-approval")["approval"] is None
    assert database.get_run_status("atomic-approval")["status"] == "awaiting_approval"


def test_broker_failure_keeps_durable_retry_and_recovers(database, monkeypatch):
    database.create_run("broker-failure", "query", "LINE-02")
    dispatcher = TaskDispatcher(Settings(_env_file=None, task_queue_backend="celery"))
    service = SimpleNamespace(database=database)
    calls = []
    monkeypatch.setattr(task_queue.celery_app, "send_task", lambda *_a, **_k: (_ for _ in ()).throw(ConnectionError("offline")))
    dispatcher.dispatch_once(service)
    task = database.task("broker-failure", "START")
    assert task["status"] == "PENDING" and task["publish_attempts"] == 1
    assert task["failure_attempts"] == 0
    monkeypatch.setattr(task_queue.celery_app, "send_task", lambda *a, **kw: calls.append((a, kw)))
    database.execute("UPDATE agent_tasks SET available_at=0")
    dispatcher.dispatch_once(service)
    assert database.task("broker-failure", "START")["status"] == "SENT"
    assert len(calls) == 1
    # A successful publish whose message never executes remains recoverable.
    database.execute("UPDATE agent_tasks SET available_at=0")
    database.recover_tasks(2)
    assert database.task("broker-failure", "START")["status"] == "PENDING"
    dispatcher.close()


def test_stale_publisher_cannot_ack_new_lease(database):
    database.create_run("publisher-cas", "query", "LINE-02")
    first = database.claim_publications(1, 2)[0]
    database.execute("UPDATE agent_tasks SET publish_lease_until=0")
    second = database.claim_publications(1, 2)[0]
    database.publication_result(first, True, 2)
    actual = database.task("publisher-cas", "START")
    assert actual["status"] == "SENDING" and actual["publish_owner"] == second["publish_owner"]


def test_expired_worker_lease_fences_old_state_updates(database):
    database.create_run("execution-cas", "query", "LINE-02")
    first = database.claim_execution("execution-cas", "START", 3)
    database.execute("UPDATE agent_execution_leases SET lease_until=0")
    database.execute("UPDATE agent_tasks SET execution_lease_until=0")
    database.recover_tasks(2)
    second = database.claim_execution("execution-cas", "START", 3)
    assert second.generation > first.generation
    database.execution_guards["execution-cas"] = first
    with pytest.raises(RunLeaseLost):
        database.update_run("execution-cas", status="completed")
    assert not database.finish_execution(first, None, 4)
    assert database.execution_is_current(second)
    database.execution_guards.clear()


def test_busy_celery_task_retries_without_false_success_or_failure_budget(service, monkeypatch):
    run = service.create_run(RunCreate(query="2号产线良率下降"))
    lease = service.database.claim_execution(run["id"], "START", 6)
    assert lease
    monkeypatch.setattr(task_queue, "get_worker_service", lambda: service)
    captured = []

    def retry(**kwargs):
        captured.append(kwargs)
        raise Retry("busy")

    monkeypatch.setattr(task_queue.start_run_task, "retry", retry)
    task_queue.start_run_task.push_request(retries=999)
    try:
        with pytest.raises(Retry):
            task_queue.start_run_task.run(run["id"])
    finally:
        task_queue.start_run_task.pop_request()
    assert isinstance(captured[0]["exc"], RunBusy)
    assert captured[0]["max_retries"] is None
    assert service.database.task(run["id"], "START")["failure_attempts"] == 0
    assert service.database.get_run_status(run["id"])["status"] != "failed"
    service.database.finish_execution(lease, None, 4)


def test_approval_while_start_is_releasing_does_not_requeue_wrong_phase(service, monkeypatch):
    run = service.create_run(RunCreate(query="2号产线激光打码良率下降到91%"))
    paused, release = threading.Event(), threading.Event()
    original = service._release

    def pause_release(run_id, error=None):
        if service.database.task(run_id, "START")["status"] == "RUNNING" and not paused.is_set():
            paused.set()
            assert release.wait(5)
        return original(run_id, error)

    monkeypatch.setattr(service, "_release", pause_release)
    with ThreadPoolExecutor(max_workers=1) as pool:
        starting = pool.submit(service.start_run, run["id"])
        assert paused.wait(5)
        decision = service.approve(run["id"], ApprovalRequest(approved=True, approver="boss"))
        with pytest.raises(RunBusy):
            service.resume_run(run["id"], decision)
        release.set()
        starting.result(timeout=5)
    assert service.database.task(run["id"], "START")["status"] == "DONE"
    service.resume_run(run["id"], decision)
    service.start_run(run["id"])  # stale old START message is a no-op, not endless busy
    assert service.database.get_run_status(run["id"])["status"] == "completed"
    assert service.database.task(run["id"], "RESUME")["failure_attempts"] == 0


def test_terminal_tasks_are_not_resurrected_by_reconciler(database):
    database.create_run("terminal-run", "query", "LINE-02")
    database.update_run("terminal-run", status="failed")
    database.recover_tasks(2)
    assert database.task("terminal-run", "START")["status"] == "DONE"
    assert database.claim_execution("terminal-run", "START", 3) is None


def test_old_worker_cannot_write_checkpoint_after_takeover(service):
    from langgraph.checkpoint.base import empty_checkpoint
    run = service.create_run(RunCreate(query="2号产线良率下降"))
    assert service._claim(run["id"], "START")
    config = service.config(run["id"])
    config["configurable"]["checkpoint_ns"] = ""
    config = service.checkpointer.put(config, empty_checkpoint(), {}, {})
    service.database.execute("UPDATE agent_execution_leases SET lease_until=0 WHERE run_id=?", (run["id"],))
    successor = service.database.claim_execution(run["id"], "START", 6)
    assert successor
    try:
        with pytest.raises(RunLeaseLost):
            service.checkpointer.put_writes(config, [("stale-channel", "stale-result")], "stale-task")
        assert service.checkpointer.get_tuple(config).pending_writes == []
    finally:
        service._release(run["id"], RunLeaseLost())
        service.database.finish_execution(successor, None, 4)


def test_request_path_only_wakes_publisher_without_broker_io(database, monkeypatch):
    database.create_run("pure-wakeup", "query", "LINE-02")
    dispatcher = TaskDispatcher(Settings(_env_file=None, task_queue_backend="celery"))
    monkeypatch.setattr(task_queue.celery_app, "send_task", lambda *_a, **_k: pytest.fail("broker I/O in request"))
    service = SimpleNamespace(database=database)
    assert dispatcher.enqueue_start("pure-wakeup", None, service) == "run-start-pure-wakeup"
    assert dispatcher.wakeup.is_set()
    assert database.task("pure-wakeup", "START")["publish_attempts"] == 0
    dispatcher.close()


@pytest.mark.asyncio
async def test_read_pool_cancellation_retains_capacity_until_query_finishes():
    pool = AsyncReadPool(workers=1, pending=0)
    entered, release = threading.Event(), threading.Event()

    def blocked():
        entered.set()
        release.wait(3)

    task = asyncio.create_task(pool.call(blocked))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ReadCapacityExceeded):
        await pool.call(lambda: None)
    release.set()
    for _ in range(100):
        try:
            assert await pool.call(lambda: "healthy") == "healthy"
            break
        except ReadCapacityExceeded:
            await asyncio.sleep(0.01)
    else:
        pytest.fail("Read capacity was not released after query completion")
    pool.close()
