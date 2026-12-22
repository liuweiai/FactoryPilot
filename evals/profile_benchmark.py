"""Profile synthetic runs. Network access requires explicit --live or --with-milvus."""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent-service" / "src"))

from langsmith import tracing_context

from factorypilot.config import Settings
from factorypilot.models import ApprovalRequest, RunCreate
from factorypilot.service import AgentService


# Expected reads and writes are independent of the router under test.
MES = ("get_line_device", "get_recent_quality")
ALL = MES + ("get_recent_alerts", "get_maintenance_history", "hybrid_search")
ACTIONS = ("create_maintenance_order", "tighten_inspection")
CASES = [
    ("2号产线激光打码良率从98%降到91%，分析原因并处置。", "approved", ALL),
    ("2号线打码模糊且良率下降，请出方案", "rejected", ALL),
    ("设备良率下降，只分析原因，不要派单", "read_only", ALL),
    ("请查询上个月的维修历史", "read_only", ("get_maintenance_history",)),
    ("查询最近告警和维修记录", "read_only", ("get_recent_alerts", "get_maintenance_history")),
    ("2号线查询打码模糊的处置SOP", "read_only", ("hybrid_search",)),
    ("查看最近生产批次良率", "read_only", MES),
    ("LINE-03 激光设备良率下降，创建工单", "scope_requires_split", ()),
    ("网络中断，请给出处置方案", "unsupported_action_family", ALL),
    ("请列出下周旅行路线", "unsupported_request", ()),
]
EXTRA = {"retrieve_policy": "hybrid_search", "expand_alarms": "get_recent_alerts"}


def _case(service, query, expected, reads):
    started = time.perf_counter()
    rid = service.create_run(RunCreate(query=query, line_id="LINE-02"))["id"]
    service.start_run(rid, propagate_transient=True)
    run = service.database.get_run(rid)
    if run["status"] == "awaiting_approval" and expected in {"approved", "rejected"}:
        decision = service.approve(rid, ApprovalRequest(
            approved=expected == "approved", approver="isolated-evaluator", plan_hash=run["state"]["plan_hash"]
        ))
        service.resume_run(rid, decision, propagate_transient=True)
        run = service.database.get_run(rid)
    state = run["state"]
    assessment = state.get("evidence_assessment", {})
    model = assessment.get("model", {})
    planner = state.get("replan", {})
    selected = planner.get("selected", [])
    logs = service.database.list_audit_logs(run_id=rid)
    actual_reads = [r["operation"] for r in logs if r["tool"] in {"mes-mcp", "knowledge-mcp"}]
    writes = [r["operation"] for r in logs if r["tool"] == "action-mcp"]
    proposed = [a["tool"].split(".")[-1] for a in state.get("action_plan", [])]
    allowed = set(planner.get("allowed", [])) & EXTRA.keys()
    tool_ok = (
        len(set(selected)) == len(selected) and set(selected) <= allowed
        and Counter(actual_reads) == Counter(reads) + Counter(EXTRA[k] for k in selected)
        and tuple(proposed) == (ACTIONS if expected in {"approved", "rejected"} else ())
        and Counter(writes) == Counter(ACTIONS if expected == "approved" else ())
    )
    actual = run["status"]
    if actual == "completed":
        if state.get("verification", {}).get("write_state_verified"):
            actual = "approved"
        elif (run.get("report") or {}).get("outcome") == "read_only":
            actual = "read_only"
    elif actual == "needs_evidence":
        actual = next(iter(assessment.get("reasons", [])), actual)
        if assessment.get("status") == "scope_requires_split":
            actual = "scope_requires_split"
    hypotheses = state.get("hypotheses", [])
    ids = {e["id"] for e in state.get("evidence", [])}
    citations = not model.get("invalid_citation_count") and all(
        h["evidence_ids"] and set(h["evidence_ids"]) <= ids for h in hypotheses
    )
    calls = [c for c in (planner, model) if c.get("real_model_called")]
    usages = [(c.get("usage") or {}).get("total_tokens") for c in calls]
    return {
        "query": query, "expected": expected, "actual": actual, "tool_ok": tool_ok,
        "passed": expected == actual and tool_ok and citations,
        "reads": sorted(actual_reads), "supplement": selected, "proposed": proposed, "writes": sorted(writes),
        "citation_ids_valid": citations if hypotheses else None,
        "rca_called": bool(model.get("real_model_called")),
        "rca_direct": bool(model.get("real_model_called") and not model.get("degraded") and hypotheses and citations),
        "planner_called": bool(planner.get("real_model_called")),
        "planner_error": planner.get("error_type"), "rca_error": model.get("degraded_reason"),
        "tokens": sum(usages) if usages and None not in usages else None,
        "elapsed_ms": round((time.perf_counter() - started) * 1000),
    }


def run_profile(base, backend, directory, *, live=False):
    service = AgentService(Settings(
        _env_file=None, app_env="test", data_backend="sqlite", database_path=directory / f"{backend}.db",
        checkpoint_path=directory / f"{backend}-checkpoints.db", agent_mode="llm" if live else "demo",
        openai_api_key=base.openai_api_key if live else None, openai_base_url=base.openai_base_url,
        openai_model=base.openai_model, llm_fail_open=True, llm_max_retries=0,
        knowledge_backend=backend, embedding_backend=base.embedding_backend,
        embedding_model_path=base.embedding_model_path, milvus_uri=base.milvus_uri,
        milvus_token=base.milvus_token, milvus_collection=f"fp_eval_{uuid.uuid4().hex}",
        milvus_dimension=base.milvus_dimension, milvus_fail_open=False,
        tool_transport="inprocess", work_order_backend="local", redis_enabled=False,
        task_queue_backend="local", neo4j_enabled=False, a2a_enabled=False, langsmith_tracing=False,
    ))
    try:
        with tracing_context(enabled=False):
            rows = [_case(service, *case) for case in CASES]
        collection = getattr(service.knowledge_tools, "collection", None)
    finally:
        service.close()
    cited = [r for r in rows if r["citation_ids_valid"] is not None]
    attempted = [r for r in rows if r["rca_called"]]
    charged = [r for r in rows if r["rca_called"] or r["planner_called"]]
    known = [r["tokens"] for r in charged if r["tokens"] is not None]
    return {
        "backend": backend, "collection": collection, "embedding": base.embedding_backend if collection else None,
        "sample_size": len(rows), "passed": sum(r["passed"] for r in rows),
        "tool_selection_accuracy": sum(r["tool_ok"] for r in rows) / len(rows),
        "citation_sample_size": len(cited),
        "citation_id_valid_rate": sum(r["citation_ids_valid"] for r in cited) / len(cited) if cited else None,
        "rca_attempts": len(attempted), "planner_attempts": sum(r["planner_called"] for r in rows),
        "rca_direct_rate": sum(r["rca_direct"] for r in attempted) / len(attempted) if attempted else None,
        "p95_response_time_ms": sorted(r["elapsed_ms"] for r in rows)[math.ceil(len(rows) * .95) - 1],
        "total_tokens": sum(known) if known and len(known) == len(charged) else None,
        "cost_usd": None, "faithfulness": "not_evaluated", "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Invoke the configured external model on synthetic inputs")
    parser.add_argument("--with-milvus", action="store_true", help="Also index synthetic documents in a unique test collection")
    parser.add_argument("--output", type=Path, help="Optional JSON destination, separate from historical profile_report.json")
    args = parser.parse_args()
    if args.output and args.output.resolve() == Path(__file__).with_name("profile_report.json").resolve():
        parser.error("Choose a new path. profile_report.json holds archived results.")
    base = Settings() if args.live or args.with_milvus else Settings(_env_file=None)
    if args.live and not base.openai_api_key:
        parser.error("--live requires a configured OPENAI_API_KEY")
    with tempfile.TemporaryDirectory(prefix="factorypilot-profiles-") as temp:
        profiles = [run_profile(base, name, Path(temp), live=args.live)
                    for name in (["lexical", "milvus"] if args.with_milvus else ["lexical"])]
    result = {"generated_at": datetime.now(timezone.utc).isoformat(), "model": base.openai_model if args.live else "demo",
              "synthetic": True, "profiles": profiles}
    content = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(content + "\n", encoding="utf-8")
    print(content)
    if any(p["passed"] != p["sample_size"] for p in profiles):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
