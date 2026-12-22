from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .critic import assess, policies_current
from .durable_tasks import RunLeaseLost
from .execution_authorization import plan_fingerprint
from .intent import COLLECTORS, check_scope, normalize, plan_reads
from .planner import choose_reads
from .analysis_engine import RcaEngine, validated_hypotheses
from .a2a.client import DisabledVendorExpertClient, VendorExpertClient
from .database import Database
from .models import utc_now
from .neo4j_knowledge import DisabledGraphKnowledgeTools, Neo4jFaultKnowledgeTools
from .production_analytics import analyze_production_window, evaluate_recovery
from .tools import KnowledgeTools, MesReadTools, SafeActionTools
from .triage import classify_anomaly


def merge_evidence(existing, incoming):
    """A second retrieval must not create duplicate or ambiguous citation IDs."""
    merged = {item["id"]: item for item in existing}
    merged.update({item["id"]: item for item in incoming})
    return list(merged.values())


class AgentState(TypedDict, total=False):
    plan_hash: str
    mode: str
    follow_up_to: str | None
    read_plan: dict[str, Any]
    replan: dict[str, Any]
    execution_failure: dict[str, Any]
    run_id: str
    query: str
    requested_at: str
    line_id: str
    device_id: str
    anomaly_type: str
    severity: str
    risk_level: str
    device_context: dict[str, Any]
    alarms: list[dict[str, Any]]
    quality: list[dict[str, Any]]
    maintenance: list[dict[str, Any]]
    documents: list[dict[str, Any]]
    production_analysis: dict[str, Any]
    graph_context: list[dict[str, Any]]
    vendor_expert: dict[str, Any]
    evidence: Annotated[list[dict[str, Any]], merge_evidence]
    hypotheses: list[dict[str, Any]]
    action_plan: list[dict[str, Any]]
    approval: dict[str, Any]
    action_results: list[dict[str, Any]]
    verification: dict[str, Any]
    report: dict[str, Any]
    evidence_assessment: dict[str, Any]


class FactoryPilotGraph:
    def __init__(
        self,
        database: Database,
        mes_tools: MesReadTools,
        knowledge_tools: KnowledgeTools,
        action_tools: SafeActionTools,
        rca_engine: RcaEngine,
        graph_knowledge: DisabledGraphKnowledgeTools | Neo4jFaultKnowledgeTools,
        vendor_expert: DisabledVendorExpertClient | VendorExpertClient,
    ):
        self.database = database
        self.mes = mes_tools
        self.knowledge = knowledge_tools
        self.actions = action_tools
        self.rca_engine = rca_engine
        self.graph_knowledge = graph_knowledge
        self.vendor_expert = vendor_expert

    def build(self, checkpointer: Any):
        builder = StateGraph(AgentState)
        builder.add_node("triage", self.triage)
        builder.add_node("after_collect", self.after_collect)
        builder.add_node("replan", self.replan)
        builder.add_node("supplement", self.supplement)
        builder.add_node("read_report", self.read_report)
        builder.add_node("inspection", self.execute_inspection)
        builder.add_node("mes_data", self.collect_mes_data)
        builder.add_node("alarm_data", self.collect_alarm_data)
        builder.add_node("maintenance_data", self.collect_maintenance_data)
        builder.add_node("knowledge_data", self.collect_knowledge_data)
        builder.add_node("statistical_analysis", self.analyze_production_data)
        builder.add_node("graph_knowledge", self.collect_graph_knowledge)
        builder.add_node("vendor_expert", self.consult_vendor_expert)
        builder.add_node("rca", self.root_cause_analysis)
        builder.add_node("plan", self.create_action_plan)
        builder.add_node("approval", self.request_approval)
        builder.add_node("execute", self.execute_actions)
        builder.add_node("reject", self.reject_actions)
        builder.add_node("verify", self.verify_result)
        builder.add_node("verification_failed", self.handle_verification_failure)
        builder.add_node("report", self.generate_report)
        builder.add_node("needs_evidence", self.request_more_evidence)

        builder.add_edge(START, "triage")
        builder.add_conditional_edges(
            "triage", lambda state: state["read_plan"]["collectors"] or ["needs_evidence"],
            {node: node for node in (*COLLECTORS, "needs_evidence")},
        )
        # LangGraph coalesces edges in the same superstep. No wait on skipped sources.
        for collector in COLLECTORS:
            builder.add_edge(collector, "after_collect")
        builder.add_conditional_edges(
            "after_collect", lambda state: "read_report" if state["read_plan"]["intent"] == "lookup"
            else "statistical_analysis",
        )
        builder.add_edge("statistical_analysis", "replan")
        builder.add_conditional_edges(
            "replan", lambda state: ["supplement"] if state["replan"]["selected"] else ["graph_knowledge", "vendor_expert"],
        )
        builder.add_edge("supplement", "graph_knowledge")
        builder.add_edge("supplement", "vendor_expert")
        builder.add_edge(["graph_knowledge", "vendor_expert"], "rca")
        builder.add_conditional_edges(
            "rca", lambda state: {"ready": "plan", "read_only": "read_report"}.get(
                state["evidence_assessment"]["status"], "needs_evidence"
            ),
        )
        builder.add_edge("read_report", END)
        builder.add_edge("plan", "approval")
        builder.add_conditional_edges(
            "verify",
            lambda state: "report" if state["verification"]["write_state_verified"] else "verification_failed",
            {"report": "report", "verification_failed": "verification_failed"},
        )
        builder.add_edge("verification_failed", "report")
        builder.add_edge("reject", "report")
        builder.add_edge("report", END)
        builder.add_edge("needs_evidence", END)
        return builder.compile(checkpointer=checkpointer)

    def _event(
        self,
        state: AgentState,
        step: str,
        title: str,
        status: str,
        detail: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.database.emit_event(
            state["run_id"], step, title, status, detail, payload, f"{step}:{status}"
        )

    def triage(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "triage", "异常分诊", "running", "TriageAgent 正在识别异常类型和影响范围")
        query = state["query"]
        anomaly_type, severity = classify_anomaly(query)
        device_id = f"DEV-L{state['line_id'][-2:]}-LASER"
        assessment = check_scope(query, state["line_id"], device_id)
        reads = plan_reads(query, state.get("mode", "auto"))
        if "maintenance_data" in reads["collectors"]:
            text = normalize(query)
            previous = "上个月" in text or "上月" in text
            current = "本月" in text or "这个月" in text or "当月" in text
            if previous and current:
                reads = {"intent": "clarify", "collectors": [], "allow_plan": False,
                         "reason": "请指定一个维修记录查询月份，分开查询上月和本月。"}
            elif previous or current:
                # Freeze the UTC month at submission, even if execution resumes in a later month.
                anchor = datetime.fromisoformat(state.get("requested_at") or utc_now()).astimezone(timezone.utc)
                month = anchor.replace(day=1) - timedelta(days=1) if previous else anchor
                reads["maintenance_month"] = month.strftime("%Y-%m")
        if assessment:
            reads = {"intent": "clarify", "collectors": [], "allow_plan": False, "reason": "请核实产线与设备范围"}
        elif reads["intent"] == "clarify":
            assessment = {"status": "needs_evidence", "reasons": ["unsupported_request"],
                          "next_steps": [reads["reason"]]}
        result = {"anomaly_type": anomaly_type, "severity": severity, "device_id": device_id, "read_plan": reads}
        if assessment:
            result["evidence_assessment"] = assessment
        self.database.update_run(state["run_id"], status="running", severity=severity)
        self._event(
            state,
            "triage",
            "异常分诊",
            "completed",
            f"{reads['reason']} · {state['line_id']} / {device_id}",
            result,
        )
        return result

    def after_collect(self, state: AgentState):
        count = len(state.get("evidence", []))
        self._event(state, "after_collect", "取证汇总", "completed",
                    f"本次选择 {len(state['read_plan']['collectors'])} 个数据源，获得 {count} 条证据。", state["read_plan"])
        return {}

    def replan(self, state: AgentState):
        decision = choose_reads(state, self.rca_engine)
        self._event(state, "replan", "补充取证决策", "completed" if decision["selected"] else "skipped",
                    f"选择 {len(decision['selected'])} 个补查工具，最多一轮。" if decision["allowed"] else "无需补充调用。",
                    decision)
        return {"replan": decision}

    def supplement(self, state: AgentState):
        extra, sources = {}, []
        chosen = state["replan"]["selected"]
        if "retrieve_policy" in chosen:
            found = self.knowledge.search(state["run_id"], "LM-5000 光学镜片 能量衰减 打码模糊 停机隔离 良率 加严抽检 放行", 8)
            docs = {doc["id"]: doc for doc in state.get("documents", [])}
            docs.update({doc["id"]: doc for doc in found})
            extra["documents"] = list(docs.values())
            sources.extend(self._doc_evidence(found))
        if "expand_alarms" in chosen:
            alarms = self.mes.get_recent_alerts(state["run_id"], state["device_id"], 168, 50)
            extra["alarms"] = alarms
            sources.extend(self._alarm_evidence(alarms))
            stats = self.analyze_production_data({**state, "alarms": alarms}, "updated_statistics")
            extra["production_analysis"] = stats["production_analysis"]
            sources.extend(stats["evidence"])
        self._event(state, "supplement", "完成补查", "completed",
                    "已合并同编号证据，后续仅复核，不再循环调用。", {"tools": chosen})
        return {**extra, "evidence": sources}

    def read_report(self, state: AgentState):
        sources = state.get("evidence", [])
        plan = state["read_plan"]
        assessment = state.get("evidence_assessment", {"status": "read_only", "reasons": [], "next_steps": []})
        if plan["intent"] == "lookup":
            scope = []
            if "maintenance_data" in plan["collectors"]:
                records = state["maintenance"]
                if month := plan.get("maintenance_month"):
                    total = int(records[0]["matched_count"]) if records else 0
                    suffix = f"，展示最近 {len(records)} 条" if total > len(records) else ""
                    scope.append(f"{month}（UTC）维修记录共 {total} 条{suffix}")
                else:
                    scope.append(f"最近维修记录 {len(records)} 条（最多 10 条）")
            if "alarm_data" in plan["collectors"]:
                scope.append(f"近 24 小时告警 {len(state['alarms'])} 条")
            if "knowledge_data" in plan["collectors"]:
                scope.append(f"知识片段 {len(state['documents'])} 条")
            if "mes_data" in plan["collectors"]:
                scope.append(f"质量批次 {len(state['quality'])} 个")
            summary = "，".join(scope) + "。"
            if sources:
                summary += f"首条匹配为{sources[0]['title']}，{sources[0]['excerpt'][:150]}"
            else:
                summary += "当前查询窗口未返回记录，请核对范围或时间。"
        elif state.get("hypotheses"):
            summary = "首要假设为" + state["hypotheses"][0]["cause"] + "，需结合引用复核。"
        elif assessment.get("model", {}).get("abstention_reason") == "unsupported_action_family":
            summary = "当前数据源缺少通信链路记录，无法判断网络故障原因。"
        else:
            summary = "当前批次未形成可比较的连续异常窗口，无法确认本次良率下降。"

        report = {
            "report_id": f"IR-{state['run_id'][:8].upper()}", "generated_at": utc_now(),
            "incident": state["query"], "scope": {"line_id": state["line_id"], "device_id": state["device_id"]},
            "outcome": "read_only", "evidence_count": len(sources), "evidence_assessment": assessment,
            "hypotheses": state.get("hypotheses", []), "actions": [], "conclusion": summary + " 本次只读，未生成处置计划。",
            "data_notice": "本报告使用模拟 MES 数据。",
        }
        self.database.update_run(state["run_id"], report_json=json.dumps(report, ensure_ascii=False))
        self._event(state, "report", "只读查询结果" if plan["intent"] == "lookup" else "只读诊断报告",
                    "completed", report["conclusion"])
        return {"report": report, "action_plan": [], "action_results": [], "evidence_assessment": assessment}

    def collect_mes_data(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "mes_data", "MES 生产与质量数据", "running", "调用只读 mes-mcp 白名单查询")
        device = self.mes.get_line_device(state["run_id"], state["line_id"])
        quality = self.mes.get_recent_quality(state["run_id"], state["line_id"], 20)
        evidence = []
        if device:
            evidence.append(
                {
                    "id": "MES-DEVICE-1",
                    "source_type": "mes",
                    "title": f"设备台账：{device['name']}",
                    "excerpt": f"型号 {device['model']}，累计运行 {device['runtime_hours']} 小时，状态 {device['status']}",
                    "source_ref": f"devices/{device['id']}",
                    "score": 0.92,
                }
            )
        if quality:
            rates = [row["yield_rate"] for row in quality]
            defects: dict[str, int] = {}
            for row in quality:
                defects[row["defect_type"]] = defects.get(row["defect_type"], 0) + row["defect_qty"]
            evidence.append(
                {
                    "id": "MES-QUALITY-1",
                    "source_type": "quality",
                    "title": "最近 20 个批次质量与过程参数",
                    "excerpt": f"平均良率 {sum(rates)/len(rates):.2f}%，范围 {min(rates):.2f}%~{max(rates):.2f}%；主要缺陷 {defects}；包含打码速度、激光功率和温度采样",
                    "source_ref": f"quality/{state['line_id']}?batches=20",
                    "score": 0.98,
                }
            )
        self._event(state, "mes_data", "MES 生产与质量数据", "completed", f"获得 {len(quality)} 个批次与设备台账", {"records": len(quality)})
        return {"device_context": device or {}, "quality": quality, "evidence": evidence}

    def collect_alarm_data(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "alarm_data", "设备告警分析", "running", "读取设备近 24 小时告警并提取异常模式")
        alarms = self.mes.get_recent_alerts(state["run_id"], state["device_id"], 24, 20)
        self._event(state, "alarm_data", "设备告警分析", "completed", f"发现 {len(alarms)} 条近期告警", {"records": len(alarms)})
        return {"alarms": alarms, "evidence": self._alarm_evidence(alarms)}

    @staticmethod
    def _alarm_evidence(alarms):
        return [
            {
                "id": f"ALARM-{row['id']}",
                "source_type": "alarm",
                "title": f"设备告警 {row['code']}",
                "excerpt": f"{row['occurred_at']}：{row['message']}",
                "source_ref": f"alerts/{row['id']}",
                "score": 0.97 if row["code"] == "OPT-207" else 0.82,
            }
            for row in alarms
        ]

    def collect_maintenance_data(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "maintenance_data", "维修记录分析", "running", "匹配同设备历史相似故障")
        month = state.get("read_plan", {}).get("maintenance_month")
        records = self.mes.get_maintenance_history(state["run_id"], state["device_id"], 10, month=month)
        evidence = [
            {
                "id": f"MAINT-{row['id']}",
                "source_type": "maintenance",
                "title": f"维修记录 {row['id']}",
                "excerpt": f"{row['description']}；处理：{row['resolution']}；完成时间 {row['completed_at']}",
                "source_ref": f"maintenance/{row['id']}",
                "score": 0.94 if row["id"] == "MR-DEMO-002" else 0.72,
            }
            for row in records
        ]
        window = f"{month}（UTC）" if month else "最近"
        self._event(state, "maintenance_data", "维修记录分析", "completed", f"已读取{window}维修记录 {len(records)} 条")
        return {"maintenance": records, "evidence": evidence}

    def collect_knowledge_data(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "knowledge_data", "SOP / 手册检索", "running", "按当前知识库配置检索可引用段落")
        documents = self.knowledge.search(state["run_id"], state["query"], 4)
        self._event(state, "knowledge_data", "SOP / 手册检索", "completed", f"召回 {len(documents)} 个段落，保留文档版本和章节引用")
        return {"documents": documents, "evidence": self._doc_evidence(documents)}

    @staticmethod
    def _doc_evidence(documents):
        return [
            {
                "id": f"DOC-{doc['id']}",
                "source_type": "knowledge",
                "title": doc["title"],
                "excerpt": doc["content"],
                "source_ref": f"{doc['id']}#{doc['section']} ({doc['version']})",
                "score": doc["score"],
            }
            for doc in documents
        ]

    def analyze_production_data(self, state: AgentState, step: str = "statistical_analysis") -> dict[str, Any]:
        self._event(
            state,
            step,
            "确定性生产统计分析",
            "running",
            "计算20批次基线、异常窗口、参数相关性与告警时间重合",
        )
        analysis = analyze_production_window(
            state.get("quality", []), state.get("alarms", [])
        )
        baseline = analysis["baseline"]
        anomaly = analysis["anomaly"]
        overlap = analysis["alarm_overlap"]
        correlations = analysis["correlations"]

        correlation_text = "；".join(
            f"{item['label']} r={item['coefficient'] if item['coefficient'] is not None else 'N/A'}（{item['interpretation']}）"
            for item in correlations.values()
        )
        evidence = [
            {
                "id": "STAT-WINDOW-1",
                "source_type": "analytics",
                "title": "稳定基线与异常窗口对比",
                "excerpt": (
                    f"稳定窗口 {baseline['count']} 批，平均良率 {baseline['average_yield']}%；"
                    f"异常窗口 {anomaly['count']} 批，平均良率 {anomaly['average_yield']}%；"
                    f"变化 {analysis['yield_change_pp']} 个百分点。"
                ),
                "source_ref": "analytics/contiguous-window-v2",
                "score": 0.99 if analysis["evidence_quality"]["sufficient"] else 0.55,
            },
            {
                "id": "STAT-CORR-1",
                "source_type": "analytics",
                "title": "过程参数与缺陷率相关性",
                "excerpt": correlation_text,
                "source_ref": "analytics/pearson-v1",
                "score": 0.96 if analysis["evidence_quality"]["sufficient"] else 0.52,
            },
            {
                "id": "STAT-TIME-1",
                "source_type": "analytics",
                "title": "告警与异常批次时间重合",
                "excerpt": (
                    f"±{overlap['window_hours']}小时窗口内匹配 {overlap['matched_alarm_count']} 条告警；"
                    f"最近时间差 {overlap['closest_delta_minutes']} 分钟。"
                    if overlap["overlap"]
                    else f"±{overlap['window_hours']}小时窗口内未发现可匹配告警。"
                ),
                "source_ref": "analytics/alarm-overlap-v1",
                "score": 0.95 if overlap["overlap"] else 0.6,
            },
        ]
        if analysis["yield_change_pp"] is None:
            detail = "未形成连续稳定期与末尾异常期，不能计算降幅。"
            evidence[0]["excerpt"] = detail
        else:
            detail = f"基线 {baseline['average_yield']}% → 异常 {anomaly['average_yield']}%，变化 {analysis['yield_change_pp']:+.2f} 个百分点。"
        detail += "告警时间重合" if overlap["overlap"] else "告警时间未重合"
        self._event(
            state,
            step,
            "确定性生产统计分析",
            "completed",
            detail,
            analysis,
        )
        return {"production_analysis": analysis, "evidence": evidence}

    def collect_graph_knowledge(self, state: AgentState) -> dict[str, Any]:
        if not self.graph_knowledge.enabled:
            self._event(
                state,
                "graph_knowledge",
                "Neo4j 故障图谱",
                "skipped",
                "当前运行配置未启用 Neo4j 故障知识图谱",
            )
            return {"graph_context": []}
        self._event(
            state,
            "graph_knowledge",
            "Neo4j 故障图谱",
            "running",
            "沿设备型号、部件、故障模式、症状和处置关系检索故障路径",
        )
        model = str(state.get("device_context", {}).get("model") or "LM-5000")
        paths = self.graph_knowledge.search_fault_paths(
            state["run_id"], model, state["query"], 4
        )
        evidence = [
            {
                "id": f"GRAPH-{path['path_id']}",
                "source_type": "graph",
                "title": f"故障路径：{path['component']} → {path['failure']}",
                "excerpt": (
                    f"症状：{path['symptom']}；建议：{path['remedy']}；"
                    f"风险：{path['risk']}"
                ),
                "source_ref": f"neo4j://{model}/{path['path_id']}#{path['sop_id']}:{path['section']}",
                "score": min(0.96, 0.72 + 0.06 * int(path.get("matches") or 0)),
            }
            for path in paths
        ]
        self._event(
            state,
            "graph_knowledge",
            "Neo4j 故障图谱",
            "completed",
            f"匹配到 {len(paths)} 条可解释的设备故障关系路径",
            {"model": model, "paths": len(paths)},
        )
        return {"graph_context": paths, "evidence": evidence}

    def consult_vendor_expert(self, state: AgentState) -> dict[str, Any]:
        if not self.vendor_expert.enabled:
            self._event(
                state,
                "vendor_expert",
                "设备厂商专家 A2A",
                "skipped",
                "当前运行配置未启用外部设备厂商专家 Agent",
            )
            return {"vendor_expert": {}}
        self._event(
            state,
            "vendor_expert",
            "设备厂商专家 A2A",
            "running",
            "通过 Agent Card 发现独立厂商 Agent，并调用 A2A message/send",
        )
        alarms = state.get("alarms", [])
        context = {
            "query": state["query"],
            "device_id": state.get("device_id"),
            "model": state.get("device_context", {}).get("model", "LM-5000"),
            "alarm_codes": [item.get("code") for item in alarms[:10]],
            "production_analysis": state.get("production_analysis", {}),
        }
        result = self.vendor_expert.consult(state["run_id"], context)
        if not result:
            self._event(
                state,
                "vendor_expert",
                "设备厂商专家 A2A",
                "skipped",
                "厂商 Agent 不可用，已按 fail-open 策略保留本地证据继续诊断",
            )
            return {"vendor_expert": {}}
        causes = result.get("likely_causes", [])
        evidence = [
            {
                "id": "A2A-VENDOR-1",
                "source_type": "a2a",
                "title": f"{result.get('agent_name', '设备厂商专家')}诊断建议",
                "excerpt": (
                    "；".join(
                        f"{item.get('cause')}（置信度 {item.get('confidence')}，依据：{item.get('basis')}）"
                        for item in causes[:3]
                    )
                    + f"；安全约束：{'；'.join(result.get('safety_constraints', []))}"
                ),
                "source_ref": f"{result.get('agent_card')}#task={result.get('task_id')}",
                "score": max(
                    [float(item.get("confidence", 0.0)) for item in causes] or [0.5]
                ),
            }
        ]
        self._event(
            state,
            "vendor_expert",
            "设备厂商专家 A2A",
            "completed",
            f"厂商 Agent 返回 {len(causes)} 个故障模式和安全约束",
            {"task_id": result.get("task_id"), "agent": result.get("agent_name")},
        )
        return {"vendor_expert": result, "evidence": evidence}

    def root_cause_analysis(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "rca", "根因分析", "running", "RCAAgent 正在构建跨数据源证据链并校验置信度")
        result = self.rca_engine.analyze(state)
        hypotheses = validated_hypotheses(result, state.get("evidence", []))
        metadata = getattr(result, "metadata", {})
        assessment = assess(state, hypotheses, metadata)
        if assessment["status"] == "ready" and not policies_current(self.database):
            assessment.update(status="needs_evidence", reasons=["stale_policy"], next_steps=["当前规范与索引不一致，请重新同步知识库。"])
        self._event(state, "critic", "证据与处置条件复核", "completed",
                    "允许生成待审批计划" if assessment["status"] == "ready" else
                    "仅提供只读诊断" if assessment["status"] == "read_only" else "未满足处置条件，停止生成计划",
                    assessment)
        degraded = bool(hypotheses and hypotheses[0].get("degraded"))
        if degraded:
            detail = (
                "外部模型暂时不可用，已降级为确定性证据规则；"
                f"形成 {len(hypotheses)} 个参考假设，不进入写操作审批"
            )
        elif hypotheses:
            detail = (
                f"形成 {len(hypotheses)} 个带有效引用ID的根因假设，"
                f"首要假设置信度 {hypotheses[0]['confidence']:.0%}"
            )
        else:
            detail = "未得到具有有效引用的根因假设，需要补充取证；不会生成写操作计划。"
        self._event(
            state,
            "rca",
            "根因分析",
            "completed",
            detail,
            {"hypotheses": hypotheses, "degraded": degraded, "evidence_assessment": assessment},
        )
        return {"hypotheses": hypotheses, "evidence_assessment": assessment}

    def request_more_evidence(self, state: AgentState) -> dict[str, Any]:
        assessment = state.get("evidence_assessment", {})
        report = {
            "report_id": f"IR-{state['run_id'][:8].upper()}", "generated_at": utc_now(),
            "incident": state["query"], "scope": {"line_id": state["line_id"], "device_id": state.get("device_id")},
            "outcome": "needs_evidence", "evidence_assessment": assessment,
            "hypotheses": state.get("hypotheses", []), "actions": [], "evidence_count": len(state.get("evidence", [])),
            "conclusion": "当前证据或任务范围不足以支持自动处置，请补充取证或拆分任务后重新提交。",
            "data_notice": "本报告由 FactoryPilot 使用模拟 MES 数据生成。",
        }
        self.database.update_run(state["run_id"], status="needs_evidence", report_json=json.dumps(report, ensure_ascii=False),
                                 state_json=json.dumps({**state, "report": report, "action_plan": [], "action_results": []}, ensure_ascii=False, default=str))
        self._event(state, "needs_evidence", "需要补充证据或拆分任务", "completed", report["conclusion"], assessment)
        return {"action_plan": [], "action_results": [], "report": report}

    def create_action_plan(self, state: AgentState) -> dict[str, Any]:
        if state.get("evidence_assessment", {}).get("status") != "ready":
            raise ValueError("Controlled actions require a ready evidence assessment")
        self._event(state, "plan", "处置方案与风险评估", "running", "ActionAgent 正在生成最小权限处置计划")
        plan = [
            {
                "tool": "action-mcp.create_maintenance_order",
                "title": "创建 P1 光学组件检查工单",
                "description": "停机并执行能源隔离后，检查/清洁保护镜片，校准焦距与激光功率。",
                "risk": "medium",
                "parameters": {
                    "device_id": state["device_id"], "priority": "P1",
                    "title": f"检查 {state['line_id']} 激光设备光学组件",
                    "description": "停机并执行能源隔离后，检查并清洁保护镜片，校准焦距与激光功率；使用标准样件验证后记录结果。",
                },
            },
            {
                "tool": "action-mcp.tighten_inspection",
                "title": "将临时抽检周期调整为 10 分钟",
                "description": "仅在模拟 MES 加严抽检。维修验收后需连续三批达标且无关键缺陷，恢复须另行确认。",
                "risk": "high",
                "parameters": {"line_id": state["line_id"], "interval_minutes": 10},
            },
        ]
        risk_level = "high"
        self.database.update_run(state["run_id"], risk_level=risk_level)
        self._event(state, "plan", "处置方案与风险评估", "completed", "包含 2 个受控写操作，综合风险 high，必须人工审批", {"risk_level": risk_level, "actions": plan})
        return {"action_plan": plan, "risk_level": risk_level, "plan_hash": plan_fingerprint(plan)}

    def request_approval(self, state: AgentState) -> Command:
        existing_approval = (self.database.get_run(state["run_id"]) or {}).get("approval")
        phase = "awaiting_approval" if not existing_approval else "executing" if existing_approval.get("approved") else "running"
        self.database.update_run(
            state["run_id"], status=phase,
            state_json=json.dumps(dict(state), ensure_ascii=False, default=str),
        )
        if not existing_approval:
            self._event(state, "approval", "等待人工审批", "waiting", "工作流已持久化暂停；拒绝时不会执行任何写操作", {"risk_level": state["risk_level"], "actions": state["action_plan"]})
        decision = interrupt(
            {
                "run_id": state["run_id"],
                "question": "是否批准执行以下模拟 MES 写操作？",
                "risk_level": state["risk_level"],
                "actions": state["action_plan"],
            }
        )
        durable = (self.database.get_run(state["run_id"]) or {}).get("approval") or {}
        # The SQL approval transaction owns decision identity and the plan hash.
        # The resume payload cannot erase or substitute those persisted fields.
        if durable.get("approval_id") != decision.get("approval_id"):
            raise ValueError("Resume decision does not match the durable approval")
        approval = {
            "approval_id": durable.get("approval_id"),
            "approved": durable.get("approved") is True,
            "approver": durable.get("approver", ""),
            "comment": durable.get("comment", ""),
            "decided_at": durable.get("decided_at") or utc_now(),
            "plan_hash": durable.get("plan_hash"),
            "plan_version": durable.get("plan_version"),
        }
        self.database.update_run(state["run_id"], status="executing" if approval["approved"] else "running",
                                 approval_json=json.dumps(approval, ensure_ascii=False))
        return Command(update={"approval": approval}, goto="execute" if approval["approved"] else "reject")

    @staticmethod
    def _has_canonical_plan(state):
        expected = {
            "action-mcp.create_maintenance_order": {"device_id", "priority", "title", "description"},
            "action-mcp.tighten_inspection": {"line_id", "interval_minutes"},
        }
        plan = state.get("action_plan")
        if (not isinstance(plan, list) or len(plan) != len(expected)
                or state.get("mode") == "read_only"
                or state.get("read_plan", {}).get("allow_plan") is not True
                or state.get("evidence_assessment", {}).get("rule_version") != "optics-v2"
                or state.get("plan_hash") != plan_fingerprint(plan)):
            return False
        found = set()
        for action in plan:
            if not isinstance(action, dict) or action.get("tool") not in expected:
                return False
            parameters = action.get("parameters")
            if not isinstance(parameters, dict) or set(parameters) != expected[action["tool"]]:
                return False
            found.add(action["tool"])
        return (found == set(expected) and [item["tool"] for item in plan] == list(expected)
                and plan[0]["parameters"]["device_id"] == state.get("device_id")
                and plan[0]["parameters"]["priority"] == "P1"
                and plan[1]["parameters"] == {"line_id": state.get("line_id"), "interval_minutes": 10})

    def execute_actions(self, state: AgentState) -> Command:
        if state.get("evidence_assessment", {}).get("status") != "ready" or not self._has_canonical_plan(state):
            assessment = dict(state.get("evidence_assessment", {}))
            assessment.update(status="needs_evidence", reasons=["legacy_or_incomplete_approved_plan"],
                              next_steps=["旧任务缺少完整证据评估或规范动作参数，请新建诊断并重新审批；不会自动修改已审批计划。"])
            return Command(update={"evidence_assessment": assessment}, goto="needs_evidence")
        self.database.update_run(state["run_id"], status="executing")
        self._event(state, "execute", "执行受控业务工具", "running", "审批已验证，action-mcp 按白名单参数执行")
        if not policies_current(self.database):
            return self._uncertain(state, "policy_check", "PolicyChanged")
        parameters = state["action_plan"][0]["parameters"]
        try:
            result = self.actions.create_maintenance_order(
                state["run_id"], parameters["device_id"], parameters["priority"],
                parameters["title"], parameters["description"], state["approval"],
            )
        except RunLeaseLost:
            raise
        except Exception as exc:
            return self._uncertain(state, "create_maintenance_order", type(exc).__name__)
        results = [result]
        self._receipt(state, "maintenance_receipt", "维修工单已返回回执", results)
        return Command(update={"action_results": results}, goto="inspection")

    def _receipt(self, state, step, title, results):
        # Persist a viewer-visible receipt as well as the graph checkpoint.
        # A process death between a tool commit and a checkpoint is covered by
        # the existing resource-side idempotency key, not a new write request.
        self.database.update_run(state["run_id"], state_json=json.dumps(
            {**state, "action_results": results}, ensure_ascii=False, default=str
        ))
        self._event(state, step, title, "completed", f"已收到 {len(results)} 项回执，等待独立读回。", results[-1])

    def _uncertain(self, state, operation, error_type):
        failure = {"operation": operation, "error_type": error_type, "completed_count": len(state.get("action_results", []))}
        self._event(state, "execute", "执行中断，转只读核对", "failed",
                    f"{operation} 未能确认，已停止后续写入。", failure)
        return Command(update={"execution_failure": failure}, goto="verify")

    def execute_inspection(self, state: AgentState) -> Command:
        if not self._has_canonical_plan(state) or not policies_current(self.database):
            return self._uncertain(state, "policy_check", "PlanOrPolicyChanged")
        parameters = state["action_plan"][1]["parameters"]
        try:
            result = self.actions.tighten_inspection(
                state["run_id"], parameters["line_id"], parameters["interval_minutes"], state["approval"],
            )
        except RunLeaseLost:
            raise
        except Exception as exc:
            return self._uncertain(state, "tighten_inspection", type(exc).__name__)
        results = [*state["action_results"], result]
        self._receipt(state, "inspection_receipt", "抽检调整已返回回执", results)
        self._event(state, "execute", "执行受控业务工具", "completed", f"收到 {len(results)} 项经审批的动作回执", {"results": results})
        return Command(update={"action_results": results}, goto="verify")

    def reject_actions(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "execute", "执行受控业务工具", "skipped", "审批被拒绝，未调用任何写工具", {"approval": state["approval"]})
        return {"action_results": []}

    def verify_result(self, state: AgentState) -> dict[str, Any]:
        self._event(state, "verify", "处理结果验证", "running", "独立核对本次工单、抽检参数与审计记录")
        failures = []
        try:
            order = self.actions.get_maintenance_order(state["run_id"], state["device_id"])
        except RunLeaseLost:
            raise
        except Exception as exc:
            order = None
            failures.append(f"工单读回不可用（{type(exc).__name__}）")
        control = self.database.fetch_one("SELECT * FROM line_controls WHERE line_id=?", (state["line_id"],))
        inspection = self.database.fetch_one(
            "SELECT parameters_json FROM audit_logs WHERE run_id=? AND operation='tighten_inspection' "
            "AND tool='action-mcp' AND outcome='success' ORDER BY id LIMIT 1", (state["run_id"],)
        )
        record = json.loads(inspection["parameters_json"]) if inspection else {}
        if not order:
            failures.append("未找到当前任务和设备对应的维修工单")
        elif state.get("action_results") and order["id"] != state["action_results"][0].get("work_order_id"):
            failures.append("工单读回编号与执行回执不一致")
        elif (order.get("lineId", state["line_id"]) != state["line_id"]
              or any(order.get(key) != state["action_plan"][0]["parameters"][key]
                     for key in ("priority", "title", "description"))):
            failures.append("工单读回参数与已审批内容不一致")
        if not control:
            failures.append("未找到当前产线的抽检设置")
        elif control["inspection_interval_minutes"] != 10:
            failures.append(f"抽检周期应为 10 分钟，读回为 {control['inspection_interval_minutes']} 分钟")
        if (record.get("approval_id") != state["approval"]["approval_id"] or record.get("after") != 10
                or record.get("line_id") != state["line_id"]):
            failures.append("缺少与本次审批匹配的抽检变更记录")
        if state.get("execution_failure"):
            failure = state["execution_failure"]
            failures.append(f"{failure['operation']} 未能确认（{failure['error_type']}），已停止后续写入")
        write_verified = not failures
        recovery = evaluate_recovery([])
        recovery["status"] = "awaiting_maintenance" if write_verified else "pending"
        verification = {
            "mode": "simulation", "write_state_verified": write_verified,
            "failure_reasons": failures, "execution_failure": state.get("execution_failure"),
            "readback": {
                "work_order_id": order["id"] if order else None,
                "expected_inspection_interval_minutes": 10,
                "actual_inspection_interval_minutes": control["inspection_interval_minutes"] if control else None,
                "inspection_audit_confirmed": bool(inspection and record.get("approval_id") == state["approval"]["approval_id"]),
            },
            "baseline_yield": state["production_analysis"]["anomaly"]["average_yield"],
            "verification_batches": [], "release_condition_met": False,
            "note": ("处置写入已读回，等待维修验收及后续质检批次。"
                     if write_verified else "写入读回验证失败：" + "；".join(failures) + "。需人工核查。"),
        }
        production_analysis = {**state["production_analysis"], "recovery_validation": recovery}
        self._event(state, "verify", "处理结果验证", "completed" if write_verified else "failed", verification["note"], verification)
        return {"verification": verification, "production_analysis": production_analysis}

    def handle_verification_failure(self, state: AgentState) -> dict[str, Any]:
        verification = dict(state["verification"])
        verification["manual_intervention_required"] = True
        verification["next_steps"] = [
            "人工核对维修工单和当前抽检设置，确认是否存在部分写入或并发修改。",
            "若已有工单，请按原工单号核实并人工补偿，避免重复建单；本次不自动重写。",
        ]
        self._event(
            state, "verification_failed", "写入验证失败，转人工核查", "failed",
            verification["note"], {"failure_reasons": verification["failure_reasons"], "next_steps": verification["next_steps"]},
        )
        return {"verification": verification}

    def generate_report(self, state: AgentState) -> dict[str, Any]:
        rejected = not state.get("approval", {}).get("approved")
        verification = state.get("verification", {})
        write_failed = not rejected and verification.get("write_state_verified") is not True
        if rejected:
            conclusion = "人工拒绝，工作流安全终止，未产生写操作。"
        elif write_failed:
            conclusion = verification.get("note", "缺少写入验证结果，需人工核查。")
        elif verification.get("release_condition_met"):
            conclusion = "模拟验证满足连续三批放行条件；不代表真实设备维修完成或真实产线已恢复。"
        else:
            conclusion = "处置写入已验证，等待维修验收和后续质检数据，尚未满足放行条件。"
        report = {
            "report_id": f"IR-{state['run_id'][:8].upper()}",
            "generated_at": utc_now(),
            "incident": state["query"],
            "scope": {"line_id": state["line_id"], "device_id": state["device_id"]},
            "severity": state["severity"],
            "primary_cause": state.get("hypotheses", [{}])[0],
            "evidence_count": len(state.get("evidence", [])),
            "approval": state.get("approval"),
            "actions": state.get("action_results", []),
            "evidence_assessment": state.get("evidence_assessment"),
            "verification": state.get("verification"),
            "production_analysis": state.get("production_analysis"),
            "outcome": "rejected" if rejected else "failed" if write_failed else "completed",
            "conclusion": conclusion,
            "data_notice": "本报告由 FactoryPilot 使用模拟 MES 数据生成。",
        }
        self.database.update_run(
            state["run_id"],
            report_json=json.dumps(report, ensure_ascii=False),
        )
        self._event(state, "report", "事故报告", "completed", report["conclusion"], {"report_id": report["report_id"]})
        return {"report": report}
