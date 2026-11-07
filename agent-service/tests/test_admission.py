from concurrent.futures import ThreadPoolExecutor

import pytest

from factorypilot.admission import AdmissionError
from factorypilot.database import Database


@pytest.fixture
def database(tmp_path):
    instance = Database(tmp_path / "admission.db")
    instance.initialize()
    yield instance
    instance.close()


def admit(database, identifier="run-a", actor="operator", key="retry-A", query="分析2号线设备异常", global_limit=100, user_limit=10):
    return database.admit_run(identifier, query, "LINE-02", actor, key, global_limit, user_limit)


def test_concurrent_same_key_creates_one_run_and_task(database):
    with ThreadPoolExecutor(max_workers=12) as executor:
        results = list(executor.map(lambda index: admit(database, identifier=f"run-{index}"), range(24)))
    assert len({identifier for identifier, _ in results}) == 1
    assert sum(not replay for _, replay in results) == 1
    assert database.fetch_one("SELECT COUNT(*) AS count FROM runs")["count"] == 1
    assert database.fetch_one("SELECT COUNT(*) AS count FROM agent_tasks")["count"] == 1


def test_key_payload_binding_user_scope_and_case_sensitivity(database):
    admit(database)
    with pytest.raises(AdmissionError) as error:
        admit(database, query="分析3号线设备异常")
    assert error.value.status == 409
    assert admit(database, identifier="run-b", actor="supervisor")[1] is False
    assert admit(database, identifier="run-c", key="retry-a")[1] is False


def test_quotas_are_atomic_and_replay_does_not_need_new_capacity(database):
    def attempt(index):
        try:
            return admit(database, identifier=f"run-{index}", key=f"key-{index}", user_limit=3)
        except AdmissionError as error:
            return error.status
    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(attempt, range(20)))
    assert sum(isinstance(result, tuple) for result in results) == 3
    assert results.count(429) == 17
    admitted = database.fetch_one("SELECT id FROM runs ORDER BY id LIMIT 1")["id"]
    index = admitted.removeprefix("run-")
    assert admit(database, identifier="new-id", key=f"key-{index}", user_limit=3) == (admitted, True)
    with pytest.raises(AdmissionError) as error:
        admit(database, identifier="other-user", actor="other", key="other-key", global_limit=3)
    assert error.value.status == 503
    assert database.fetch_one("SELECT COUNT(*) AS count FROM run_admissions")["count"] == 3


@pytest.mark.parametrize("terminal", ["completed", "failed", "rejected", "needs_evidence"])
def test_terminal_status_releases_capacity_without_counter_repair(database, terminal):
    admit(database, user_limit=1)
    database.update_run("run-a", status=terminal)
    assert admit(database, identifier="run-b", key="key-b", user_limit=1)[1] is False


@pytest.mark.parametrize("key", ["", "with space", "中文", "a" * 129, "\n"])
def test_invalid_keys_never_create_records(database, key):
    with pytest.raises(AdmissionError):
        admit(database, key=key)
    assert database.fetch_one("SELECT COUNT(*) AS count FROM runs")["count"] == 0


def test_notification_failure_does_not_change_committed_event(database):
    database.create_run("notify", "分析设备异常", "LINE-02")
    def failed_notification(_payload):
        raise ConnectionError("synthetic Redis outage")
    database.set_event_sink(failed_notification)
    database.emit_event("notify", "created", "受理", "completed", "任务已受理")
    assert len(database.get_events("notify")) == 1


def test_acceptance_event_does_not_borrow_expired_worker_guard(database):
    from factorypilot.durable_tasks import ExecutionLease, RunLeaseLost
    database.create_run("race", "分析设备异常", "LINE-02")
    database.execution_guards["race"] = ExecutionLease("race", "old-task", "old-worker", 999)
    database.emit_event("race", "queue", "受理", "completed", "任务已受理", fenced=False)
    with pytest.raises(RunLeaseLost):
        database.emit_event("race", "rca", "旧worker结果", "completed", "必须拒绝")
    with pytest.raises(ValueError):
        database.emit_event("race", "rca", "不能绕过", "completed", "拒绝", fenced=False)


@pytest.fixture
def service(tmp_path):
    from factorypilot.config import Settings
    from factorypilot.service import AgentService
    instance = AgentService(Settings(_env_file=None, database_path=tmp_path / "service.db",
        checkpoint_path=tmp_path / "checkpoints.db", redis_enabled=False, data_backend="sqlite",
        agent_mode="demo", tool_transport="inprocess", work_order_backend="local",
        knowledge_backend="lexical", neo4j_enabled=False, a2a_enabled=False, task_queue_backend="local"))
    yield instance
    instance.close()


def approved_run(service):
    from factorypilot.models import RunCreate, ApprovalRequest
    run = service.create_run(RunCreate(query="2号产线激光打码机良率下降到91%，分析并处理"))
    service.start_run(run["id"])
    approval = service.approve(run["id"], ApprovalRequest(approved=True, approver="supervisor"))
    return run["id"], approval


def test_legacy_approval_requires_new_diagnosis_without_changing_old_record(service):
    from factorypilot.models import ApprovalRequest
    service.database.create_run("legacy", "旧版本诊断任务", "LINE-02")
    service.database.update_run("legacy", status="awaiting_approval", state_json='{"action_plan": []}')
    with pytest.raises(RuntimeError, match="重新审批"):
        service.approve("legacy", ApprovalRequest(approved=True, approver="supervisor"))
    assert service.database.get_run("legacy")["approval"] is None
    assert service.database.task("legacy", "RESUME") is None


def test_empty_next_without_report_is_not_mistaken_for_finished_workflow(service, monkeypatch):
    run_id, approval = approved_run(service)
    original = service.graph.get_state
    observations = 0
    def read(config, **kwargs):
        nonlocal observations
        observations += 1
        state = original(config, **kwargs)
        return state._replace(next=()) if observations == 1 else state
    monkeypatch.setattr(service.graph, "get_state", read)
    service.resume_run(run_id, approval, propagate_transient=True)
    assert service.database.get_run(run_id)["status"] == "completed"
    assert service.database.fetch_one("SELECT COUNT(*) AS count FROM work_orders")["count"] == 1


def test_durable_approval_can_complete_late_interrupt_before_resuming(service, monkeypatch):
    run_id, approval = approved_run(service)
    invoke = service._invoke
    calls = 0
    def delayed(identifier, payload):
        nonlocal calls
        calls += 1
        return None if calls == 1 else invoke(identifier, payload)
    monkeypatch.setattr(service, "_invoke", delayed)
    service.resume_run(run_id, approval, propagate_transient=True)
    assert calls == 2
    assert service.database.get_run(run_id)["status"] == "completed"


def test_no_resume_progress_is_retryable_and_never_claims_completion(service, monkeypatch):
    run_id, approval = approved_run(service)
    monkeypatch.setattr(service, "_invoke", lambda *_: None)
    with pytest.raises(RuntimeError, match="verified terminal"):
        service.resume_run(run_id, approval, propagate_transient=True)
    assert service.database.get_run(run_id)["status"] == "executing"
    task = service.database.task(run_id, "RESUME")
    assert task["status"] == "PENDING" and task["failure_attempts"] == 1
    assert service.database.fetch_one("SELECT COUNT(*) AS count FROM work_orders")["count"] == 0
