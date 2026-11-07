"""Offline review probes; only mutate a temporary SQLite fixture.

No model constructor, environment file, existing MES database, or network service
is used. This is review evidence, not a production regression test suite.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agent-service" / "src"))
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from factorypilot.analysis_engine import OpenAIRcaEngine
from factorypilot.config import Settings
from factorypilot.graph import FactoryPilotGraph
import factorypilot.config as config_module


class FakeStructuredModel:
    def __init__(self, payload):
        self.payload = payload

    def with_structured_output(self, schema, **kwargs):
        self.schema = schema
        return self

    def invoke(self, prompt):
        return self.schema(**self.payload)


class NoOpDatabase:
    def emit_event(self, *args, **kwargs):
        pass

    def update_run(self, *args, **kwargs):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "Temporary synthetic SQLite; actual MCP handler function; fake LLM; no HTTP or real model",
        "checks": {},
    }
    with tempfile.TemporaryDirectory(prefix="factorypilot-ai-review-") as directory:
        temp = Path(directory)
        settings = Settings(
            _env_file=None,
            data_backend="sqlite",
            database_path=temp / "mes.db",
            checkpoint_path=temp / "checkpoints.db",
            work_order_backend="local",
        )
        config_module.get_settings = lambda: settings
        # The module normally initializes its own configured database on import.
        # Override its settings first, so this is always our isolated fixture.
        from factorypilot.mcp_servers import action_server

        database = action_server.database
        run_id = "approved-line02"
        approval = {"approved": True, "approver": "fixture-supervisor", "approval_id": "APR-FIXTURE"}
        approved_plan = [
            {
                "tool": "action-mcp.tighten_inspection",
                "parameters": {"line_id": "LINE-02", "interval_minutes": 10},
            }
        ]
        database.create_run(run_id, "Synthetic LINE-02 incident", "LINE-02")
        database.update_run(
            run_id,
            status="executing",
            state_json=json.dumps({"line_id": "LINE-02", "device_id": "DEV-L02-LASER", "action_plan": approved_plan}),
            approval_json=json.dumps(approval),
        )
        before = database.fetch_one("SELECT inspection_interval_minutes FROM line_controls WHERE line_id=?", ("LINE-03",))
        result = action_server.tighten_inspection(run_id, "LINE-03", 5)
        after = database.fetch_one("SELECT inspection_interval_minutes FROM line_controls WHERE line_id=?", ("LINE-03",))
        report["checks"]["mcp_approval_scope"] = {
            "approved_run_status": "executing",
            "execution_window": "Approved run, before its first successful inspection action; no prior successful tighten_inspection audit exists.",
            "approved_plan": approved_plan,
            "called_parameters": {"line_id": "LINE-03", "interval_minutes": 5},
            "before": before,
            "handler_result": result,
            "after": after,
            "wrong_scope_write_observed": after["inspection_interval_minutes"] == 5,
            "limitation": "Calls actual handler directly; no HTTP authentication/transport test. Trigger requires access to Action MCP and a known approved run ID before its first successful inspection action. A prior successful inspection audit normally makes later calls idempotent replays, so this is not a claim that every completed run can write again.",
        }
        database.close()

    engine = OpenAIRcaEngine.__new__(OpenAIRcaEngine)
    engine.model_name = "offline-fake"
    engine.fail_open = False
    engine.model = FakeStructuredModel({"hypotheses": []})
    state = {"run_id": "fixture", "line_id": "LINE-02", "device_id": "DEV-L02-LASER", "evidence": [{"id": "E-VALID"}]}
    graph = FactoryPilotGraph.__new__(FactoryPilotGraph)
    graph.database = NoOpDatabase()
    graph.rca_engine = engine
    accepted = engine.analyze(state)
    error = None
    try:
        graph.root_cause_analysis(state)
    except Exception as exc:
        error = type(exc).__name__
    report["checks"]["empty_llm_hypotheses"] = {"schema_accepted": accepted, "graph_error": error}

    engine.model = FakeStructuredModel(
        {"hypotheses": [{"cause": "Unsupported fixture claim", "confidence": 0.99, "reasoning": "Unsupported fixture explanation", "evidence_ids": ["E-NOT-PRESENT"]}]}
    )
    hypotheses = engine.analyze(state)
    plan = graph.create_action_plan({**state, "hypotheses": hypotheses})
    report["checks"]["invalid_citations_continue_to_plan"] = {
        "hypotheses": hypotheses,
        "action_plan": plan,
        "writes_executed": False,
        "limitation": "Human approval is still required; this probe only demonstrates a plan generated without valid supporting citations.",
    }
    encoded = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
