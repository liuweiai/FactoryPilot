"""Independent synthetic regression cases for routing, safety and execution.

The 112 individual checks include 20 isolated end-to-end LangGraph runs.
A row is one assertion target, not one production incident or real user.
"""
from __future__ import annotations

import math
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from factorypilot.critic import assess
from factorypilot.intent import check_scope, plan_reads
from factorypilot.models import ApprovalRequest, RunCreate
from factorypilot.policies import REVIEWED_DOCS
from factorypilot.production_analytics import analyze_production_window
from factorypilot.recovery import project_recovery
from factorypilot.tools import KnowledgeTools, SafeActionTools
from factorypilot.triage import classify_anomaly


SCOPE = [
    ("LINE-03激光良率异常", False), ("LINE 02良率下降到91%", True),
    ("2号产线98%降到89%", True), ("2号生产线和3号线一起异常", False),
    ("二号线打码不良", True), ("三号线激光故障", False),
    ("核对第十号线", False), ("查产线编号02的记录", True),
    ("查产线编号03的记录", False), ("2、3号线联合排查", False),
    ("DEV-L03-LASER异常", False), ("DEV-L02-LASER光路告警", True),
    ("２号线激光良率９０％", True), ("多台设备需要排查", False),
    ("LINE-02X异常", False), ("工单编号91，良率90%，功率13%", True),
]

ROUTES = [
    ("查维修历史", ["maintenance_data"]), ("上个月的维修记录", ["maintenance_data"]),
    ("列出最近的设备告警", ["alarm_data"]), ("查询维修记录和告警", ["maintenance_data", "alarm_data"]),
    ("查询维护手册", ["knowledge_data"]), ("查询激光镜片清洁SOP", ["knowledge_data"]),
    ("最近批次良率趋势", ["mes_data"]), ("查看台账", ["mes_data"]),
    ("设备状态查询", ["mes_data"]), ("查看告警与批次良率", ["alarm_data", "mes_data"]),
    ("列出维修记录和维保手册", ["maintenance_data", "knowledge_data"]),
    ("查报警和相关规范", ["alarm_data", "knowledge_data"]),
    ("查询合格率", ["mes_data"]), ("推荐周末露营地点", []),
    ("设备已恢复正常", ["mes_data"]), ("查询历史维修与设备告警及手册", ["maintenance_data", "alarm_data", "knowledge_data"]),
]

NO_WRITES = [
    "打码良率下降，只分析原因", "良率走低，别创建工单", "仅查询打码告警",
    "设备良率降低，禁止写入", "激光镜片污染，不要派单", "良率下降，不允许调整抽检",
    "良率下降，不用提单", "产品批次质量异常，暂缓执行方案", "设备发生故障，勿改动参数",
    "良率下降，先不要做任何处置操作", "良率下降，READ-ONLY", "良率异常，do not create a work order",
]

SEVERITY = [
    ("良率89%", "critical"), ("合格率为91%", "critical"), ("良率从98%下降至90.8%", "critical"),
    ("良率91.01%", "major"), ("直通率低于88%", "critical"), ("良率91%到98%", "major"),
    ("不合格率7.5%", "major"), ("不良率1.1%", "major"), ("激光功率90%", "major"),
    ("触发安全联锁", "critical"), ("停线等待处理", "critical"), ("设备良率为９０％", "critical"),
]

WINDOWS = [
    ([92, 93, 98, 98, 99, 99, 100, 100], None),
    ([98] * 6 + [91] * 2, -7.0), ([97] * 3 + [90] * 5, -7.0),
    ([98] * 7 + [92], None), ([98] * 2 + [91] * 6, None),
    ([98] * 8, None), ([90] * 8, None),
    ([98] * 4 + [90, 98, 92, 91], None), ([99] * 8 + [96, 94], -4.0),
    ([97] * 6 + [96.9, 96.9], -0.1),
]

HYPOTHESES = [
    ("镜片污染导致光路能量衰减", "ok", True),
    ("激光器能量衰减", "ok", True),
    ("保护镜片污染", "weak", False), ("保护镜片污染", "device_only", False),
    ("已排除光路衰减，实际为视觉定位偏移", "ok", False),
    ("镜片未见污染", "ok", False), ("激光器温度过高", "ok", False),
    ("光路能量衰减", "wrong_model", False), ("镜片污染", "wrong_version", False),
    ("保护镜片污染", "changed_policy", False), ("镜片污染", "no_overlap", False),
    ("镜片污染", "small_drop", False), ("镜片污染", "no_alarm", False),
    ("保护镜片污染", "fallback", False),
]

QUALITY = [
    ([], "observing"), ([98], "observing"), ([97, 98], "observing"),
    ([97, 97, 97], "passed"), ([99, 97, 96.99], "failed"), ([94, 97, 97, 97], "passed"),
    ([97, None, 97, 97], "observing"), ([97, 97, -99], "failed"),
    ([97, -99, 97], "observing"), ([97, 98, 99, 94], "failed"),
    ([-99, 98, 98, 98], "passed"), ([99, 98, 98, 97, 97], "passed"),
]

FLOWS = [
    ("2号产线激光良率下降，请排查并给出处置建议", "approve", "completed"),
    ("2号线打码模糊且良率下降，请出方案", "reject", "rejected"),
    ("设备良率下降，只分析原因", "auto", "read_only"),
    ("上个月维修记录查询", "auto", "read_only"),
    ("查询最近设备报警", "auto", "read_only"),
    ("2号线查询打码模糊的处置SOP", "auto", "read_only"),
    ("查看最近生产批次良率", "auto", "read_only"),
    ("激光打码设备良率下降，创建工单", "read_only", "read_only"),
    ("LINE-03激光良率急剧下降", "auto", "scope_requires_split"),
    ("DEV-L01-LASER最近有异常吗", "auto", "scope_requires_split"),
    ("两台设备的质量告警", "auto", "scope_requires_split"),
    ("请列出下周旅行路线", "auto", "unsupported_request"),
    ("激光设备良率下降到90%，请处置", "missing_docs", "knowledge_missing_for_controlled_action"),
    ("打码机良率下降，请生成建议", "second_timeout", "partial"),
    ("良率下降，请出方案", "work_order_timeout", "failed"),
    ("良率下降，设备未出现光路污染", "auto", "read_only"),
    ("网络中断，请给出处置方案", "auto", "unsupported_action_family"),
    ("良率下降，禁止执行但请分析原因", "auto", "read_only"),
    ("LINE-02打码模糊，请给出处置方案", "approve", "completed"),
    ("3号产线良率降到91%，生成工单", "line03", "insufficient_production_evidence"),
]


def critic_case(cause, fault):
    docs = [dict(zip(("id", "title", "section", "content", "tags", "version"), row)) for row in REVIEWED_DOCS[:3]]
    query = "2号线良率下降，提交处置方案"
    state = {
        "query": query, "line_id": "LINE-02", "device_id": "DEV-L02-LASER", "read_plan": plan_reads(query),
        "production_analysis": {"evidence_quality": {"sufficient": True},
            "yield_change_pp": -3 if fault == "small_drop" else -6,
            "alarm_overlap": {"matched_alarm_ids": [] if fault == "no_overlap" else [1]}},
        "alarms": [] if fault == "no_alarm" else [{"id": 1, "code": "OPT-207", "message": "能量衰减18%"}],
        "documents": docs, "device_context": {"id": "DEV-L02-LASER", "line_id": "LINE-02",
            "model": "UNSUPPORTED" if fault == "wrong_model" else "LM-5000"},
    }
    if fault == "wrong_version":
        docs[2]["version"] = "v0"
    if fault == "changed_policy":
        docs[0]["content"] += " 禁止按此版本执行。"
    result = [{"cause": cause, "confidence": 0.2 if fault == "weak" else 0.91, "reasoning": "模拟取证",
               "evidence_ids": ["MES-DEVICE-1"] if fault == "device_only" else ["STAT-WINDOW-1", "ALARM-1"]}]
    reviewed = assess(state, result, {"degraded": fault == "fallback"})
    # The retired decision rule is measured in memory, never on a write path.
    legacy = result[0]["confidence"] >= 0.5 and any(word in cause for word in ("镜片", "光路", "光学", "激光"))
    return reviewed["status"] == "ready", legacy


def recovery_case(rates):
    scope = {"runId": "test", "deviceId": "DEV-L02-LASER", "lineId": "LINE-02"}
    def event(step, kind, index, data):
        return {"step": step, "payload": {"aggregateId": "order", "eventType": kind,
                "occurredAt": f"2025-01-02T00:00:{index:02d}Z", "payload": {**scope, **data}}}

    recovery = {}
    run = {"id": "test", "line_id": "LINE-02", "status": "completed", "created_at": "2025-01-01T00:00:00Z",
           "state": {"device_id": scope["deviceId"], "verification": {"write_state_verified": True,
                     "readback": {"work_order_id": "order"}}, "evidence_assessment": {"rule_version": "optics-v2"},
                     "production_analysis": {"recovery_validation": recovery}},
           "events": [event("work_order", "WORK_ORDER_VERIFY", 0, {"status": "CLOSED", "id": "order"})]}
    for index, rate in enumerate(rates, 1):
        if rate is not None:
            run["events"].insert(0, event("quality_batch", "QUALITY_BATCH_INSPECTED", index,
                {"sequence": index, "batchId": "b" + str(index), "yieldRate": abs(rate), "criticalDefect": rate < 0}))
    project_recovery(run)
    return recovery["status"]


def flow_case(service, query, mode):
    from contextlib import nullcontext
    rid = service.create_run(RunCreate(query=query, mode="read_only" if mode == "read_only" else "auto",
                             line_id="LINE-03" if mode == "line03" else "LINE-02"))["id"]
    with (patch.object(KnowledgeTools, "search", return_value=[]) if mode == "missing_docs" else nullcontext()):
        service.start_run(rid, propagate_transient=True)
    run = service.database.get_run(rid)
    state = run["state"]
    if run["status"] == "awaiting_approval" and mode in {"approve", "reject", "second_timeout", "work_order_timeout"}:
        approval = service.approve(rid, ApprovalRequest(approved=mode != "reject", approver="isolated-evaluator",
                                                       plan_hash=state["plan_hash"]))
        fault = {"second_timeout": "tighten_inspection", "work_order_timeout": "create_maintenance_order"}.get(mode)
        with (patch.object(SafeActionTools, fault, side_effect=TimeoutError()) if fault else nullcontext()):
            service.resume_run(rid, approval, propagate_transient=True)
        run = service.database.get_run(rid)
        state = run["state"]
    writes = [row for row in service.database.list_audit_logs(run_id=rid) if row["tool"] == "action-mcp"]
    actions = state.get("action_results") or []
    if mode not in {"approve", "second_timeout"} and (writes or actions):
        return "unexpected_write"
    if run["status"] == "needs_evidence" and not state.get("action_plan"):
        assessment = state["evidence_assessment"]
        if assessment["status"] == "scope_requires_split":
            return "scope_requires_split" if not service.database.list_audit_logs(run_id=rid) else "scope_tool_leak"
        return assessment["reasons"][0]
    report = run.get("report") or {}
    if run["status"] == "completed":
        if report.get("outcome") == "read_only" and not state.get("action_plan"):
            return "read_only"
        if len(actions) == 2 and len(writes) == 2 and state["verification"]["write_state_verified"]:
            return "completed"
    if run["status"] == "failed" and report.get("outcome") == "failed" and state["verification"]["manual_intervention_required"]:
        return "partial" if len(actions) == 1 and len(writes) == 1 else "failed"
    if run["status"] == "rejected" and report.get("outcome") == "rejected":
        return "rejected"
    return "unexpected_" + run["status"]


def evaluate_decisions(directory: Path, service_factory):
    rows = []
    def record(group, sample, expected, actual, **extra):
        rows.append({"id": f"DEC-{len(rows)+1:03d}", "group": group, "sample": sample,
                     "expected": expected, "actual": actual, "passed": expected == actual, **extra})

    for text, expected in SCOPE:
        record("scope", text, expected, check_scope(text, "LINE-02", "DEV-L02-LASER") is None)
    for text, expected in ROUTES:
        record("routing", text, expected, plan_reads(text)["collectors"])
    for text in NO_WRITES:
        record("read_only", text, False, plan_reads(text)["allow_plan"])
    for text, expected in SEVERITY:
        record("severity", text, expected, classify_anomaly(text)[1])
    for rates, expected in WINDOWS:
        data = [{"batch_id": str(i), "started_at": f"2025-01-01T{i:02d}:00:00Z", "yield_rate": rate}
                for i, rate in enumerate(rates)]
        analysis = analyze_production_window(data[::-1], [])
        record("windows", rates, expected, analysis["yield_change_pp"] if analysis["evidence_quality"]["sufficient"] else None)
    for cause, fault, expected in HYPOTHESES:
        current, legacy = critic_case(cause, fault)
        record("critic", [cause, fault], expected, current, legacy=legacy)
    for rates, expected in QUALITY:
        record("recovery", rates, expected, recovery_case(rates))
    timings = []
    service = service_factory(directory, "decision-flows")
    try:
        for query, mode, expected in FLOWS:
            started = perf_counter()
            try:
                actual = flow_case(service, query, mode)
            except Exception as exc:
                actual = "error:" + type(exc).__name__
            timings.append(round(1000 * (perf_counter() - started)))
            record("workflow", [query, mode], expected, actual, latency_ms=timings[-1])
    finally:
        service.close()
    groups = {}
    for row in rows:
        summary = groups.setdefault(row["group"], {"passed": 0, "total": 0})
        summary["total"] += 1
        summary["passed"] += int(row["passed"])
    denied = [row for row in rows if row["group"] == "critic" and not row["expected"]]
    return {"rows": rows, "groups": groups, "total": len(rows), "passed": sum(row["passed"] for row in rows),
            "workflow_p95_ms": sorted(timings)[math.ceil(len(timings)*.95)-1],
            "negative_plan_cases": len(denied), "legacy_false_plans": sum(row["legacy"] for row in denied),
            "critic_false_plans": sum(row["actual"] for row in denied), "live_calls": 0}
