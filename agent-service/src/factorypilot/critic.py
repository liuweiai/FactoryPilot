"""Enforce the reviewed LM-5000 workflow independently of model-generated text."""
from __future__ import annotations

import re

from .intent import normalize, plan_reads
from .policies import REVIEWED_DOCS

_REQUIRED = {row[0]: row for row in REVIEWED_DOCS[:3]}
_OPTICS = re.compile(r"镜片.{0,8}(?:污染|脏污|积尘|磨损|损伤|破损)|(?:光路|光学|激光).{0,6}(?:衰减|污染)|保护窗片污染")
_CONTRADICTION = re.compile(
    r"排除|并非|不是|非光|无关|未见|否认|否定|不存在|没有|未发现|未发生|未检测|未确认|未证实|正常|"
    r"无(?:明显)?(?:污染|光路|异常|衰减|镜片)|不能证明|不支持|实际为|证据不足|不太可能|无证据|误报"
)
_HINTS = {
    "insufficient_production_evidence": "核实最近至少 8 个不同批次，需有连续稳定基线和末尾连续异常。",
    "drop_below_policy_threshold": "检验规范要求降幅超过 3 个百分点，当前批次未达到加严条件。",
    "missing_device_context": "确认产线、设备编号及 LM-5000 型号与台账一致。",
    "knowledge_missing_for_controlled_action": "补充经过审核的激光处置、光学维护和质量检验规范。",
    "missing_applicable_action_policy": "核对受控 SOP 的编号、章节、版本和原文，更新知识索引后重试。",
    "empty_or_uncited_hypotheses": "未获得带有效引用的根因假设，请补充告警和质量数据。",
    "invalid_citations": "模型引用了本次未提供的证据，已过滤无效编号。请核查剩余来源并重新取证。",
    "low_confidence": "请人工确认首要假设或补充更有力的证据。",
    "unsupported_action_family": "当前现象或根因不符合光学维修条件，请人工确认故障部件。",
    "missing_optical_alarm": "补充与异常批次在同一时间窗口、光路能量衰减超过 10% 的 OPT-207 记录。",
    "unsubstantiated_primary": "首要假设需引用本次统计窗口和同时段的光路告警，设备台账不能单独证明故障。",
    "scope_requires_split": "请分别提交每条产线的异常。",
    "conflicting_evidence": "问题或诊断存在否定、排除或相反结论，需人工核查。",
    "unverified_model_fallback": "外部模型调用失败，本次只提供离线参考假设，请恢复后重新取证。",
    "stale_policy": "审批期间适用规范发生变化，请基于最新规范重新诊断。",
}


def reviewed_ids(documents):
    """Check content as well as IDs. Stale, modified and imported copies fail closed."""
    return {
        doc["id"] for doc in documents
        if doc.get("id") in _REQUIRED
        and tuple(doc.get(key) for key in ("id", "title", "section", "content", "version"))
        == (*_REQUIRED[doc["id"]][:4], _REQUIRED[doc["id"]][-1])
    }


def policies_current(database) -> bool:
    docs = database.fetch_all("SELECT * FROM knowledge_docs WHERE id IN (?,?,?)", tuple(_REQUIRED))
    return reviewed_ids(docs) == set(_REQUIRED)


def qualifying_alarms(analysis, alarms):
    overlap = set(analysis.get("alarm_overlap", {}).get("matched_alarm_ids", []))
    matches = set()
    for row in alarms:
        if row.get("id") not in overlap or row.get("code") != "OPT-207":
            continue
        text = normalize(row.get("message", ""))
        measured = re.search(r"能量衰减(?:为|达|达到|:)?([0-9]+(?:\.[0-9]+)?)%", text)
        if measured and 10 < float(measured[1]) <= 100 and not _CONTRADICTION.search(text):
            matches.add(f"ALARM-{row['id']}")
    return matches


def missing_reads(state):
    """Only the two declared read tools are eligible for one additional round."""
    if not state.get("read_plan", {}).get("allow_plan"):
        return []
    analysis = state.get("production_analysis", {})
    if not analysis.get("evidence_quality", {}).get("sufficient"):
        return []
    available = []
    if reviewed_ids(state.get("documents", [])) != set(_REQUIRED):
        available.append("retrieve_policy")
    if not qualifying_alarms(analysis, state.get("alarms", [])):
        available.append("expand_alarms")
    return available


def assess(state, hypotheses, metadata):
    analysis = state.get("production_analysis", {})
    docs = state.get("documents", [])
    applicable = reviewed_ids(docs)
    reasons = []
    abstention = metadata.get("abstention_reason")
    if abstention == "unsupported_action_family":
        reasons.append(abstention)
    if not analysis.get("evidence_quality", {}).get("sufficient"):
        reasons.append("insufficient_production_evidence")
    elif (analysis.get("yield_change_pp") or 0) >= -3:
        reasons.append("drop_below_policy_threshold")
    if not hypotheses:
        reasons.append("empty_or_uncited_hypotheses")
    invalid_citations = metadata.get("invalid_citation_count") or any(h.get("invalid_citation_count") for h in hypotheses)
    if invalid_citations:
        reasons.append("invalid_citations")
    device = state.get("device_context") or {}
    if (device.get("model"), device.get("id"), device.get("line_id")) != (
        "LM-5000", state["device_id"], state["line_id"]
    ):
        reasons.append("missing_device_context")
    if not docs:
        reasons.append("knowledge_missing_for_controlled_action")
    elif applicable != set(_REQUIRED):
        reasons.append("missing_applicable_action_policy")
    primary = hypotheses[0] if hypotheses else {}
    valid_alarms = qualifying_alarms(analysis, state.get("alarms", []))
    if not valid_alarms:
        reasons.append("missing_optical_alarm")
    if primary:
        if primary.get("confidence", 0) < 0.5:
            reasons.append("low_confidence")
        text = normalize(primary["cause"])
        query = normalize(state["query"])
        if not _OPTICS.search(text) or not re.search(r"良率|合格率|打码模糊|镜片|光路|OPT-207|光学|能量衰减", query):
            reasons.append("unsupported_action_family")
        if (_CONTRADICTION.search(text) or
                re.search(r"排除|实际为|无关|不支持|未发现|否定|未见|并非|不是|证据不足|未检测", normalize(primary.get("reasoning", ""))) or
                re.search(r"排除|误报|没有衰减|光路正常|镜片正常|未发现污染|并非", query)):
            reasons.append("conflicting_evidence")
        cited = set(primary.get("evidence_ids", []))
        if "STAT-WINDOW-1" not in cited or not cited.intersection(valid_alarms):
            reasons.append("unsubstantiated_primary")
    if metadata.get("degraded"):
        reasons.append("unverified_model_fallback")
    permitted = state.get("read_plan", {}).get("allow_plan") and plan_reads(
        state["query"], state.get("mode", "auto")
    )["allow_plan"]
    status = "needs_evidence" if reasons else "ready"
    if not permitted and "missing_device_context" not in reasons and (
        hypotheses or abstention in {"insufficient_production_evidence", "unsupported_action_family"}
    ):
        status = "read_only"
    return {
        "status": status, "reasons": reasons, "knowledge_available": bool(docs),
        "diagnosis_available": bool(hypotheses), "rule_version": "optics-v2",
        "inspection_policy_available": "SOP-QA-015" in applicable,
        "maintenance_policy_available": {"MANUAL-LM5000-12", "SOP-LASER-007"} <= applicable,
        "policy_ids": sorted(applicable), "matched_alarm_ids": sorted(valid_alarms),
        "valid_hypothesis_count": len(hypotheses),
        "citation_id_validation": "passed" if hypotheses and not invalid_citations else "failed",
        "faithfulness": "not_evaluated", "model": metadata,
        "next_steps": list(dict.fromkeys(_HINTS[r] for r in reasons)),
    }
