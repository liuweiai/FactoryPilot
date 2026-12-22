from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from factorypilot.admission import AdmissionError
from factorypilot.analysis_engine import DemoRcaEngine, OpenAIRcaEngine
from factorypilot.config import Settings
from factorypilot.intent import check_scope, plan_reads
from factorypilot.models import ApprovalRequest, RunCreate
from factorypilot.planner import choose_reads
from factorypilot.production_analytics import analyze_production_window
from factorypilot.service import AgentService
from factorypilot.tools import KnowledgeTools, MesReadTools, SafeActionTools, ToolValidationError
from factorypilot.triage import classify_anomaly


INCIDENT = "2号产线激光打码良率从98%降到91%，分析原因并给出处置方案"


@pytest.fixture
def service(tmp_path):
    instance = AgentService(Settings(
        _env_file=None, data_backend="sqlite", database_path=tmp_path / "isolated.db",
        checkpoint_path=tmp_path / "graph.db", agent_mode="demo", redis_enabled=False,
        neo4j_enabled=False, a2a_enabled=False, knowledge_backend="lexical", task_queue_backend="local",
        work_order_backend="local", tool_transport="inprocess", langsmith_tracing=False,
    ))
    yield instance
    instance.close()


def run(service, query=INCIDENT, **kwargs):
    rid = service.create_run(RunCreate(query=query, **kwargs))["id"]
    service.start_run(rid, propagate_transient=True)
    return service.database.get_run(rid)


def finish(service, pending):
    rid = pending["id"]
    decision = service.approve(rid, ApprovalRequest(
        approved=True, approver="test-supervisor", plan_hash=pending["state"].get("plan_hash")
    ))
    service.resume_run(rid, decision, propagate_transient=True)
    return service.database.get_run(rid)


def operations(service, result):
    return {row["operation"] for row in service.database.list_audit_logs(run_id=result["id"])}


@pytest.mark.parametrize("query", [
    "LINE-03激光良率下降", "第三号线良率下降", "产线03出现告警", "LINE-003激光设备告警",
    "３号产线设备告警", "两台设备报警", "二、三号线出现异常", "DEV-L03-LASER故障", "LINE-02和3号线",
])
def test_scope_formats(query):
    assert check_scope(query, "LINE-02", "DEV-L02-LASER")["status"] == "scope_requires_split"


@pytest.mark.parametrize("query,expected", [
    ("良率 89.5％", "critical"), ("良率从 91% 恢复到 99%", "major"),
    ("不良率为1%，激光功率90%", "major"), ("良率跌至90%", "critical"),
    ("良率由98%下降至89%", "critical"), ("合格率为95%", "major"),
])
def test_numeric_triage(query, expected):
    assert classify_anomaly(query)[1] == expected


def test_input_disagreement_stops_before_tools(service):
    result = run(service, "LINE-03激光打码设备良率从98%降到91%，帮我分析并处置。")
    assert result["status"] == "needs_evidence"
    assert result["state"]["evidence_assessment"]["detected_lines"] == ["LINE-03"]
    assert not operations(service, result)
    corrected = run(service, result["query"], line_id="LINE-03", follow_up_to=result["id"])
    assert corrected["state"]["follow_up_to"] == result["id"]
    assert corrected["state"]["device_id"] == "DEV-L03-LASER"
    assert corrected["status"] == "needs_evidence"
    assert not corrected["state"]["action_plan"]


@pytest.mark.parametrize("query,tools", [
    ("2号产线激光打码设备良率正常，想查一下上个月的维修历史。", {"get_maintenance_history"}),
    ("帮我查一下最近设备告警和维修记录", {"get_recent_alerts", "get_maintenance_history"}),
    ("查询镜片维护相关SOP", {"hybrid_search"}),
    ("请列出最近批次良率趋势", {"get_line_device", "get_recent_quality"}),
])
def test_dynamic_read_subset_skips_model_and_write_nodes(service, monkeypatch, query, tools):
    monkeypatch.setattr(DemoRcaEngine, "analyze", lambda *args: pytest.fail("RCA is not a lookup"))
    result = run(service, query)
    assert result["status"] == "completed"
    assert result["report"]["outcome"] == "read_only"
    assert not result["state"]["action_plan"]
    assert operations(service, result) == tools
    assert sum(e["step"] == "after_collect" for e in result["events"]) == 1


@pytest.mark.parametrize("query,mode", [
    ("2号产线激光打码设备良率从98%降到91%，分析原因", "auto"),
    ("2号线激光打码良率下降，只分析原因，不要生成工单或更改抽检周期", "auto"),
    (INCIDENT, "read_only"),
])
def test_never_escalate_read_to_approval(service, query, mode):
    result = run(service, query, mode=mode)
    assert result["status"] == "completed"
    assert result["report"]["outcome"] == "read_only"
    assert result["state"]["hypotheses"] and not result["state"]["action_plan"]
    assert not ({"create_maintenance_order", "tighten_inspection"} & operations(service, result))
    with pytest.raises(RuntimeError):
        finish(service, result)


def test_idempotency_binds_intent_and_followup_actor(service):
    first = service.create_run(RunCreate(query=INCIDENT), actor_id="a", idempotency_key="a1")
    with pytest.raises(AdmissionError):
        service.create_run(RunCreate(query=INCIDENT, mode="read_only"), actor_id="a", idempotency_key="a1")
    with pytest.raises(AdmissionError):
        service.create_run(RunCreate(query=INCIDENT, follow_up_to=first["id"]), actor_id="other")


def test_rising_window_cannot_be_reported_as_drop():
    rates = [92, 93, 98, 98, 99, 99, 100, 100]
    rows = [{"batch_id": str(i), "yield_rate": v, "started_at": f"2026-01-0{i+1}T00:00:00Z"} for i, v in enumerate(rates)]
    report = analyze_production_window(rows[::-1], [])
    assert report["anomaly"]["count"] == 0
    assert report["yield_change_pp"] is None and not report["evidence_quality"]["sufficient"]


@pytest.mark.parametrize("cause,ids,reason", [
    ("已排除镜片污染，实际为视觉定位偏移", ["MES-DEVICE-1"], "conflicting_evidence"),
    ("保护镜片污染", ["MES-DEVICE-1"], "unsubstantiated_primary"),
    ("激光打码机网络故障", ["STAT-WINDOW-1"], "unsupported_action_family"),
])
def test_a_real_id_is_not_sufficient_to_propose(service, monkeypatch, cause, ids, reason):
    monkeypatch.setattr(DemoRcaEngine, "analyze", lambda *args: [{
        "cause": cause, "confidence": 0.99, "reasoning": "待复核", "evidence_ids": ids,
    }])
    result = run(service)
    assert result["status"] == "needs_evidence"
    assert reason in result["state"]["evidence_assessment"]["reasons"]
    assert result["state"]["action_plan"] == []


def test_bounded_supplement_restores_missing_policy(service, monkeypatch):
    original = KnowledgeTools.search
    calls = []

    def missing_first(self, rid, query, top_k):
        calls.append(query)
        return [] if len(calls) == 1 else original(self, rid, query, top_k)

    monkeypatch.setattr(KnowledgeTools, "search", missing_first)
    result = run(service)
    assert result["status"] == "awaiting_approval"
    assert result["state"]["replan"]["selected"] == ["retrieve_policy"]
    assert len(calls) == 2
    refs = [item["id"] for item in result["state"]["evidence"]]
    assert len(set(refs)) == len(refs)


@pytest.mark.parametrize("calls,expected", [
    ([{"name": "retrieve_policy", "args": {}}], ["retrieve_policy"]),
    ([{"name": "retrieve_policy", "args": {"line_id": "LINE-03"}}], []),
    ([{"name": "create_maintenance_order", "args": {}}], []),
    ([{"name": "expand_alarms", "args": {}}] * 2, []),
])
def test_model_can_only_select_approved_read_tools(calls, expected):
    class Model:
        def bind_tools(self, tools):
            assert {t["function"]["name"] for t in tools} == {"retrieve_policy", "expand_alarms"}
            return self

        def invoke(self, prompt):
            return SimpleNamespace(tool_calls=calls)

    state = {"query": INCIDENT, "line_id": "LINE-02", "read_plan": plan_reads(INCIDENT),
             "production_analysis": {"evidence_quality": {"sufficient": True}, "yield_change_pp": -6}}
    result = choose_reads(state, SimpleNamespace(model=Model()))
    assert result["selected"] == expected and result["max_rounds"] == 1


def test_changed_sop_or_reviewed_hash_blocks_approval(service):
    pending = run(service)
    with pytest.raises(RuntimeError, match="计划已变化"):
        service.approve(pending["id"], ApprovalRequest(approved=True, approver="operator", plan_hash="0"*64))
    service.database.execute("UPDATE knowledge_docs SET content=? WHERE id=?", ("镜片 停机 隔离 抽检10分钟", "SOP-QA-015"))
    with pytest.raises(RuntimeError, match="规范已变化"):
        finish(service, pending)
    blocked = run(service)
    assert blocked["status"] == "needs_evidence"
    assert "missing_applicable_action_policy" in blocked["state"]["evidence_assessment"]["reasons"]


@pytest.mark.parametrize("after_commit", [False, True])
def test_partial_success_keeps_receipt_and_reads_back_without_replay(service, monkeypatch, after_commit):
    pending = run(service)
    original = SafeActionTools.tighten_inspection
    calls = []

    def lost_response(*args):
        calls.append(1)
        if after_commit:
            original(*args)
        raise TimeoutError("no response")

    monkeypatch.setattr(SafeActionTools, "tighten_inspection", lost_response)
    final = finish(service, pending)
    assert final["status"] == "failed" and len(calls) == 1
    assert final["report"]["outcome"] == "failed"
    verification = final["state"]["verification"]
    assert verification["manual_intervention_required"]
    assert verification["readback"]["inspection_audit_confirmed"] is after_commit
    assert final["report"]["actions"][0]["work_order_id"] == verification["readback"]["work_order_id"]
    assert not verification["release_condition_met"]
    assert len(service.database.fetch_all("SELECT * FROM work_orders")) == 1

def test_post_acceptance_quality_projection_replay_order_and_conflict(service):
    completed = finish(service, run(service))
    rid = completed["id"]
    order = completed["state"]["action_results"][0]["work_order_id"]
    scope = {"runId": rid, "deviceId": "DEV-L02-LASER", "lineId": "LINE-02"}
    now = datetime.now(timezone.utc) - timedelta(milliseconds=5)
    stamp = lambda seq: (now+timedelta(microseconds=seq)).isoformat()

    def send(event_id, seq, rate, defect=False, override=None, order_id=order):
        return service.database.receive_mes_event({
            "eventId": event_id, "eventType": "QUALITY_BATCH_INSPECTED", "aggregateId": order_id,
            "occurredAt": stamp(seq),
            "payload": {**scope, "batchId": f"B-{seq}", "sequence": seq, "yieldRate": rate,
                        "criticalDefect": defect, **(override or {})},
        })

    def recovery():
        return service.database.get_run(rid)["state"]["production_analysis"]["recovery_validation"]

    assert send("pre", 1, 100)
    assert recovery()["status"] == "awaiting_maintenance"
    service.database.receive_mes_event({"eventId": "verified", "aggregateId": order,
        "eventType": "WORK_ORDER_VERIFY", "payload": {**scope, "id": order, "status": "CLOSED"},
        "occurredAt": stamp(2)})
    assert recovery()["status"] == "observing"
    assert send("wrong", 3, 100, override={"lineId": "LINE-01"})
    assert send("wrong-order", 4, 100, order_id="OTHER")
    assert not recovery()["observed_batches"]
    assert send("first", 5, 98)
    assert not send("first", 5, 98)
    assert send("repeat", 5, 98)
    assert recovery()["current_consecutive_batches"] == 1
    assert send("third", 7, 99)
    assert recovery()["current_consecutive_batches"] == 1
    assert send("second", 6, 97)
    assert recovery()["status"] == "passed"
    assert service.database.get_run(rid)["report"]["verification"]["release_condition_met"]
    assert send("critical", 8, 99, True)
    assert recovery()["status"] == "failed"
    assert send("late", 9, 96.9)
    assert not recovery()["release_condition_met"]
    assert send("contradiction", 9, 100)
    assert recovery()["status"] == "conflict"
    assert service.database.fetch_one("SELECT inspection_interval_minutes FROM line_controls WHERE line_id='LINE-02'")["inspection_interval_minutes"] == 10
    with pytest.raises(ValueError):
        send("invalid", 10, 101)

@pytest.mark.parametrize("text", [
    "2号线和3号线两台激光设备同时发生良率下降",
    "DEV-L02-LASER和DEV-L03-LASER出现设备异常",
])
def test_parent_never_reads_and_split_children_cannot_escalate(service, text):
    parent = run(service, text)
    assert not operations(service, parent)
    parts = parent["state"]["evidence_assessment"]["split_options"]
    assert [part["line_id"] for part in parts] == ["LINE-02", "LINE-03"]
    with pytest.raises(AdmissionError, match="只读"):
        service.create_run(RunCreate(query=INCIDENT, follow_up_to=parent["id"]))
    with pytest.raises(AdmissionError, match="只读"):
        service.create_run(RunCreate(query="请查维修记录", line_id="LINE-10", mode="read_only", follow_up_to=parent["id"]))
    for part in parts:
        child = run(service, **part, mode="read_only", follow_up_to=parent["id"])
        assert child["report"]["outcome"] == "read_only"
        assert child["state"]["device_context"]["line_id"] == part["line_id"]
        assert not child["state"]["action_plan"]


def test_ambiguous_device_scope_does_not_guess_a_mapping():
    for query in ("两台激光打码机报警", "LINE-02、LINE-03 和 DEV-L05-LASER", "LINE-02和LINE-99出现异常"):
        assert check_scope(query, "LINE-02", "DEV-L02-LASER")["split_options"] == []


def test_sop_changes_after_approval_stop_before_action(service):
    pending = run(service)
    decision = service.approve(pending["id"], ApprovalRequest(approved=True, approver="supervisor"))
    service.database.execute("DELETE FROM knowledge_docs WHERE id=?", ("SOP-QA-015",))
    service.resume_run(pending["id"], decision, propagate_transient=True)
    final = service.database.get_run(pending["id"])
    assert final["status"] == "failed"
    assert final["state"]["verification"]["manual_intervention_required"]
    assert final["state"]["execution_failure"]["operation"] == "policy_check"
    assert "create_maintenance_order" not in operations(service, final)


def test_lost_work_order_response_never_proceeds_to_second_write(service, monkeypatch):
    pending = run(service)
    original = SafeActionTools.create_maintenance_order
    def lost_ack(*args):
        original(*args)
        raise TimeoutError("untrusted response")
    monkeypatch.setattr(SafeActionTools, "create_maintenance_order", lost_ack)
    final = finish(service, pending)
    assert final["status"] == "failed"
    assert "tighten_inspection" not in operations(service, final)
    assert final["state"]["verification"]["readback"]["work_order_id"]
    assert "untrusted response" not in str(final["report"])


@pytest.mark.parametrize("text", [
    "LINE-02 SOP 查询", "LINE 02 OPT-207 设备告警", "DEV-L02-LASER OPT-207 记录", "ＬＩＮＥ－０２ SOP",
])
def test_ascii_words_do_not_extend_scope_identifiers(text):
    assert check_scope(text, "LINE-02", "DEV-L02-LASER") is None


def test_chinese_line_list_resolves_each_explicit_number_and_denies_unknown():
    parts = check_scope("二、三、五号产线批次质量异常", "LINE-02", "DEV-L02-LASER")["split_options"]
    assert [row["line_id"] for row in parts] == ["LINE-02", "LINE-03", "LINE-05"]
    assert check_scope("2、3、11号线告警", "LINE-02", "DEV-L02-LASER")["split_options"] == []


@pytest.mark.parametrize("query,line,reason", [
    ("网络中断，请给出处置方案", "LINE-02", "unsupported_action_family"),
    ("3号线打码良率异常，请建单", "LINE-03", "insufficient_production_evidence"),
])
def test_demo_does_not_invent_optical_faults_from_manuals(service, query, line, reason):
    result = run(service, query, line_id=line)
    assert not result["state"]["hypotheses"]
    assert result["state"]["evidence_assessment"]["reasons"][0] == reason
    assert result["status"] == "needs_evidence" and not result["state"]["action_plan"]


@pytest.mark.parametrize("extra,expected", [([], "awaiting_approval"), (["DOES-NOT-EXIST"], "needs_evidence")])
def test_structured_adapter_and_bounded_read_in_single_graph(tmp_path, monkeypatch, extra, expected):
    class Model:
        def bind_tools(self, tools):
            assert [t["function"]["name"] for t in tools] == ["retrieve_policy"]
            self.schema = None
            return self

        def with_structured_output(self, schema, **kwargs):
            self.schema = schema
            return self

        def invoke(self, prompt):
            if self.schema is None:
                return SimpleNamespace(tool_calls=[{"name": "retrieve_policy", "args": {}}],
                                       usage_metadata={"total_tokens": 32})
            assert "ALARM-1001" in prompt and "STAT-WINDOW-1" in prompt and "SOP-QA-015" in prompt
            result = self.schema(hypotheses=[{
                "cause": "保护镜片污染导致光路衰减", "confidence": .93, "reasoning": "统计和同步告警提示需现场核查",
                "evidence_ids": ["STAT-WINDOW-1", "ALARM-1001", *extra],
            }])
            return {"parsed": result, "raw": SimpleNamespace(usage_metadata={"total_tokens": 65})}

    engine = OpenAIRcaEngine.__new__(OpenAIRcaEngine)
    engine.model, engine.model_name, engine.fail_open = Model(), "test-double", False
    monkeypatch.setattr("factorypilot.service.DemoRcaEngine", lambda: engine)
    original = KnowledgeTools.search
    monkeypatch.setattr(KnowledgeTools, "search", lambda self, rid, text, top_k:
                        [] if top_k == 4 else original(self, rid, text, top_k))
    local = AgentService(Settings(
        _env_file=None, data_backend="sqlite", database_path=tmp_path / "agent.db",
        checkpoint_path=tmp_path / "checkpoints.db", agent_mode="demo", redis_enabled=False,
        neo4j_enabled=False, a2a_enabled=False, knowledge_backend="lexical", task_queue_backend="local",
        work_order_backend="local", tool_transport="inprocess", langsmith_tracing=False,
    ))
    try:
        result = run(local)
        assert result["status"] == expected
        state = result["state"]
        assert state["replan"]["selected"] == ["retrieve_policy"]
        assert state["replan"]["usage"]["total_tokens"] == 32
        assert state["evidence_assessment"]["model"]["usage"]["total_tokens"] == 65
        assert bool(state["action_plan"]) is (not extra)
        if extra:
            assert "invalid_citations" in state["evidence_assessment"]["reasons"]
            assert state["evidence_assessment"]["citation_id_validation"] == "failed"
            assert state["hypotheses"][0]["evidence_ids"] == ["STAT-WINDOW-1", "ALARM-1001"]
        assert not state.get("action_results")
    finally:
        local.close()


def test_post_repair_projection_preserves_defect_and_authenticated_source(service):
    completed = finish(service, run(service))
    order_id = completed["state"]["verification"]["readback"]["work_order_id"]
    scope = {"runId": completed["id"], "lineId": "LINE-02", "deviceId": "DEV-L02-LASER"}

    def deliver(event_id, event_type, **details):
        event = {"eventId": event_id, "aggregateId": order_id, "eventType": event_type,
                 "occurredAt": (now + timedelta(microseconds=int(event_id))).isoformat(),
                 "payload": {**scope, **details}}
        return service.database.receive_mes_event(event)

    now = datetime.now(timezone.utc) - timedelta(milliseconds=5)
    assert deliver("0", "WORK_ORDER_VERIFY", id=order_id, status="CLOSED")
    assert deliver("1", "QUALITY_BATCH_INSPECTED", batchId="SIM-001", sequence=1,
                   yieldRate=99.9, criticalDefect=True, reportedBy="supervisor")
    state = service.database.get_run(completed["id"])["state"]
    observation = state["production_analysis"]["recovery_validation"]
    assert observation["status"] == "failed"
    assert observation["latest_sequence"] == 1
    assert observation["recent_batches"] == [{
        "sequence": 1, "batch_id": "SIM-001", "yield_rate": 99.9, "critical_defect": True,
        "reported_by": "supervisor", "occurred_at": (now + timedelta(microseconds=1)).isoformat(),
    }]
    assert state["verification"]["readback"]["actual_inspection_interval_minutes"] == 10


def test_maintenance_calendar_window_filters_before_limiting_and_uses_request_time(service):
    # The worker may run in a different month. The calendar belongs to the request.
    db = service.database
    rows = [("QA-DEC-%02d" % i, "2020-12-%02dT00:00:00+00:00" % i) for i in range(1, 13)]
    rows += [("QA-OLDER", "2020-11-30T23:59:59+00:00"), ("QA-END", "2020-12-31T23:59:59.900000+00:00")]
    rows += [("QA-JAN-%02d" % i, "2021-01-%02dT00:00:00+00:00" % i) for i in range(1, 16)]
    for record_id, timestamp in rows:
        db.execute("INSERT INTO maintenance_records VALUES (?,?,?,?,?,?)",
                   (record_id, "DEV-L02-LASER", "optics", "旧维修", "更换镜片", timestamp))
    db.execute("INSERT INTO maintenance_records VALUES (?,?,?,?,?,?)",
               ("QA-WRONG-LINE", "DEV-L03-LASER", "optics", "其他设备", "隔离", rows[1][1]))

    for phrase, month, total, first in [("上个月", "2020-12", 13, "QA-END"),
                                       ("本月", "2021-01", 15, "QA-JAN-15"),
                                       ("上月", "2020-12", 13, "QA-END")]:
        rid = service.create_run(RunCreate(query=f"查询{phrase}的维修记录"))["id"]
        db.execute("UPDATE runs SET created_at=? WHERE id=?", ("2021-01-19T01:00:00+00:00", rid))
        service.start_run(rid, propagate_transient=True)
        detail = db.get_run(rid)
        assert detail["report"]["outcome"] == "read_only" and not detail["state"]["action_plan"]
        assert operations(service, detail) == {"get_maintenance_history"}
        assert len(detail["state"]["maintenance"]) == 10
        assert detail["state"]["maintenance"][0]["id"] == first
        assert all(row["completed_at"].startswith(month) for row in detail["state"]["maintenance"])
        assert db.list_audit_logs(run_id=rid)[0]["parameters"]["month"] == month
        assert f"{month}（UTC）维修记录共 {total} 条，展示最近 10 条" in detail["report"]["conclusion"]


def test_maintenance_empty_calendar_window_does_not_fall_back_to_another_month(service):
    rid = service.create_run(RunCreate(query="查上月维修记录"))["id"]
    service.database.execute("UPDATE runs SET created_at=? WHERE id=?", ("2020-03-12T00:00:00+00:00", rid))
    service.start_run(rid, propagate_transient=True)
    detail = service.database.get_run(rid)
    assert detail["state"]["maintenance"] == []
    assert "2020-02（UTC）维修记录共 0 条" in detail["report"]["conclusion"]


@pytest.mark.parametrize("month", ["2026-00", "2026-13", "2026-1", "2026-02-01", "2026-02 ", "", 202602])
def test_invalid_calendar_month_rejected_before_query(month):
    with pytest.raises(ToolValidationError):
        MesReadTools(None).get_maintenance_history("run", "DEV-L02-LASER", month=month)


def test_conflicting_months_require_clarification_before_tools(service):
    result = run(service, "请查询上个月和本月的维修记录")
    assert result["status"] == "needs_evidence"
    assert operations(service, result) == set()
    assert "月份" in result["state"]["evidence_assessment"]["next_steps"][0]
