from __future__ import annotations

import sys
from types import ModuleType

import pytest

from factorypilot.analysis_engine import DemoRcaEngine, OpenAIRcaEngine
from factorypilot.config import Settings
from factorypilot.database import Database
from factorypilot.milvus_knowledge import MilvusKnowledgeTools
from factorypilot.models import RunCreate, ApprovalRequest
from factorypilot.semantic_embedding import SentenceTransformerEmbedding
from factorypilot.service import AgentService
from factorypilot.tools import KnowledgeTools
from factorypilot.graph import FactoryPilotGraph, AgentState
from langgraph.graph import StateGraph, START, END


def new_service(tmp_path):
    return AgentService(Settings(
        _env_file=None, data_backend="sqlite", database_path=tmp_path / "mes.db",
        checkpoint_path=tmp_path / "checkpoint.db", agent_mode="demo",
        knowledge_backend="lexical", tool_transport="inprocess", work_order_backend="local",
        redis_enabled=False, a2a_enabled=False, neo4j_enabled=False, langsmith_tracing=False,
    ))


@pytest.mark.parametrize("query", [
    "2号线和3号线的激光设备同时出现良率下降", "两台设备出现打码质量异常，需要联合排查",
    "LINE-03 laser quality issue", "DEV-L02-LASER and DEV-L03-LASER failed",
])
def test_scope_requires_split_before_collecting_or_writing(tmp_path, query):
    service = new_service(tmp_path)
    try:
        run = service.create_run(RunCreate(query=query, line_id="LINE-02"))
        service.start_run(run["id"])
        final = service.database.get_run(run["id"])
        assert final["status"] == "needs_evidence"
        assert final["state"]["evidence_assessment"]["status"] == "scope_requires_split"
        assert final["state"]["action_plan"] == []
        assert not service.database.fetch_all("SELECT * FROM audit_logs WHERE run_id=?", (run["id"],))
    finally:
        service.close()


def test_empty_rca_finishes_without_approval_or_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(DemoRcaEngine, "analyze", lambda self, state: [])
    service = new_service(tmp_path)
    try:
        run = service.create_run(RunCreate(query="2号线激光打码良率降到91%"))
        service.start_run(run["id"])
        final = service.database.get_run(run["id"])
        assert final["status"] == "needs_evidence"
        assert "empty_or_uncited_hypotheses" in final["state"]["evidence_assessment"]["reasons"]
        assert final["report"]["outcome"] == "needs_evidence"
        assert final["state"]["action_results"] == []
    finally:
        service.close()


def test_missing_knowledge_preserves_diagnosis_but_blocks_parameter_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(KnowledgeTools, "search", lambda *args, **kwargs: [])
    service = new_service(tmp_path)
    try:
        run = service.create_run(RunCreate(query="2号线激光打码良率降到91%"))
        service.start_run(run["id"])
        final = service.database.get_run(run["id"])
        assessment = final["state"]["evidence_assessment"]
        assert final["status"] == "needs_evidence"
        assert assessment["diagnosis_available"] is True
        assert assessment["knowledge_available"] is False
        assert final["state"]["hypotheses"]
        assert final["state"]["action_plan"] == []
    finally:
        service.close()


def test_approval_replay_failure_preserves_recoverable_phase_and_plan_hash(tmp_path, monkeypatch):
    import factorypilot.graph as graph_module

    service = new_service(tmp_path)
    try:
        run = service.create_run(RunCreate(query="2号线激光打码良率降到91%"))
        service.start_run(run["id"])
        approval = service.approve(run["id"], ApprovalRequest(approved=True, approver="test-supervisor"))
        original_interrupt = graph_module.interrupt

        def stop_after_reentering_approval(payload):
            raise RuntimeError("synthetic worker interruption before resume decision")

        monkeypatch.setattr(graph_module, "interrupt", stop_after_reentering_approval)
        with pytest.raises(RuntimeError, match="synthetic worker interruption"):
            service.resume_run(run["id"], approval, propagate_transient=True)
        interrupted = service.database.get_run(run["id"])
        assert interrupted["status"] in {"running", "executing"}
        assert interrupted["approval"]["plan_hash"] == approval["plan_hash"]
        monkeypatch.setattr(graph_module, "interrupt", original_interrupt)
        service.resume_run(run["id"], approval)
        recovered = service.database.get_run(run["id"])
        assert recovered["status"] == "completed"
        assert recovered["approval"]["plan_hash"] == approval["plan_hash"]
    finally:
        service.close()


def test_legacy_checkpoint_at_execute_requests_new_diagnosis_without_writes(tmp_path):
    database = Database(tmp_path / "legacy.db")
    database.initialize()
    run_id = "legacy-paused-run"
    database.create_run(run_id, "Legacy optical incident", "LINE-02")
    database.update_run(run_id, status="executing")
    factory = FactoryPilotGraph(database, None, None, None, None, None, None)
    # Start at the execution node, as an old persisted checkpoint would. Any
    # verification or tool execution would be an invalid escape from the gate.
    def unexpected_verification(state):
        raise AssertionError("Legacy plan must not execute or verify writes")

    graph = StateGraph(AgentState)
    graph.add_node("execute", factory.execute_actions)
    graph.add_node("needs_evidence", factory.request_more_evidence)
    graph.add_node("verify", unexpected_verification)
    graph.add_edge(START, "execute")
    graph.add_edge("needs_evidence", END)
    graph.add_edge("verify", END)
    final = graph.compile().invoke({
        "run_id": run_id, "query": "Legacy optical incident", "line_id": "LINE-02", "device_id": "DEV-L02-LASER",
        "approval": {"approved": True, "approval_id": "LEGACY-APPROVAL", "approver": "old-supervisor"},
        "action_plan": [{"tool": "action-mcp.create_maintenance_order", "parameters": {"device_id": "DEV-L02-LASER", "priority": "P1"}}],
    })
    assert database.get_run(run_id)["status"] == "needs_evidence"
    assert final["report"]["outcome"] == "needs_evidence"
    assert final["action_results"] == []
    assert final["evidence_assessment"]["reasons"] == ["legacy_or_incomplete_approved_plan"]
    assert database.fetch_all("SELECT * FROM work_orders WHERE run_id=?", (run_id,)) == []


@pytest.mark.parametrize("approved,expected", [(True, "completed"), (False, "rejected")])
def test_checkpoint_resume_across_three_service_instances(tmp_path, approved, expected):
    first = new_service(tmp_path)
    try:
        run = first.create_run(RunCreate(query="2号线激光打码良率从98%降到91%"))
        first.start_run(run["id"])
        assert first.database.get_run(run["id"])["status"] == "awaiting_approval"
    finally:
        first.close()
    second = new_service(tmp_path)
    try:
        approval = second.approve(run["id"], ApprovalRequest(approved=approved, approver="restart-supervisor"))
    finally:
        second.close()
    third = new_service(tmp_path)
    try:
        third.resume_run(run["id"], approval, propagate_transient=True)
        final = third.database.get_run(run["id"])
        assert final["status"] == expected
        assert final["report"]["outcome"] == expected
        assert final["approval"]["plan_hash"] == approval["plan_hash"]
        assert len(final["state"]["action_results"]) == (2 if approved else 0)
    finally:
        third.close()


class FakeStructuredModel:
    def __init__(self, ids, empty=False):
        self.ids, self.empty = ids, empty

    def with_structured_output(self, schema, **kwargs):
        self.schema = schema
        return self

    def invoke(self, prompt):
        self.prompt = prompt
        return self.schema(hypotheses=[] if self.empty else [
            {"cause": "Fixture hypothesis", "confidence": 0.9, "reasoning": "Fixture reasoning", "evidence_ids": self.ids}
        ])


@pytest.mark.parametrize("empty,ids", [(True, []), (False, ["E-FAKE"])])
def test_llm_abstains_when_empty_or_all_citations_invalid(empty, ids):
    engine = OpenAIRcaEngine.__new__(OpenAIRcaEngine)
    engine.model = FakeStructuredModel(ids, empty)
    engine.model_name, engine.fail_open = "offline-fixture", False
    result = engine.analyze({"query": "Fixture", "evidence": [{"id": "E-VALID", "excerpt": "Source fact"}]})
    assert result == []
    assert result.metadata["abstention_reason"] == "empty_or_uncited_hypotheses"
    assert result.metadata["cost_usd"] is None


def test_prompt_budget_omits_evidence_and_does_not_claim_semantic_faithfulness():
    engine = OpenAIRcaEngine.__new__(OpenAIRcaEngine)
    engine.model = FakeStructuredModel(["E-VALID"])
    engine.model_name, engine.fail_open = "offline-fixture", False
    engine.max_context_chars = 2400
    result = engine.analyze({"query": "Fixture", "evidence": [
        {"id": "E-VALID", "excerpt": "Source fact", "score": 1},
        {"id": "E-LONG", "excerpt": "X" * 20000, "score": 0},
    ]})
    assert len(engine.model.prompt) <= 2400
    assert result.metadata["omitted_evidence_count"] >= 1
    assert result.metadata["faithfulness"] == "not_evaluated"


def test_lexical_retrieval_does_not_invent_relevance(tmp_path):
    database = Database(tmp_path / "knowledge.db")
    database.initialize()
    assert KnowledgeTools(database).search("RAG-OOD", "quantum potato on mars", 4) == []
    result = KnowledgeTools(database).search("RAG-RELATED", "镜片保养", 4)
    assert any(doc["id"] == "MANUAL-LM5000-12" for doc in result)


class FakeIterator:
    def __init__(self, rows):
        self.rows = rows

    def next(self):
        rows, self.rows = self.rows, []
        return rows

    def close(self):
        pass


class FakeMilvus:
    def __init__(self):
        self.collections, self.upserts, self.deletes = {}, [], []

    def has_collection(self, collection_name):
        return collection_name in self.collections

    def create_collection(self, collection_name, **kwargs):
        self.collections[collection_name] = {}

    def query_iterator(self, collection_name, **kwargs):
        return FakeIterator(list(self.collections[collection_name].values()))

    def upsert(self, collection_name, data):
        self.upserts.extend(data)
        self.collections[collection_name].update({row["id"]: row for row in data})

    def delete(self, collection_name, ids):
        self.deletes.extend(ids)
        for identifier in ids:
            self.collections[collection_name].pop(identifier)

    def search(self, collection_name, **kwargs):
        return [[{"distance": 0.9, "entity": row} for row in self.collections[collection_name].values()]]

    def close(self):
        pass


def test_milvus_initial_outage_degrades_and_recovers_without_restart(tmp_path, monkeypatch):
    database = Database(tmp_path / "knowledge.db")
    database.initialize()
    client, outage = FakeMilvus(), [True]

    def connect(**kwargs):
        if outage[0]:
            raise ConnectionError("Fixture backend unavailable")
        return client

    monkeypatch.setattr("factorypilot.milvus_knowledge.MilvusClient", connect)
    knowledge = MilvusKnowledgeTools(database, "fixture://milvus", "review", sync_seconds=0)
    fallback = knowledge.search("RAG-DOWN", "激光镜片", 4)
    assert fallback and all(doc["retrieval"]["degraded"] for doc in fallback)
    outage[0] = False
    recovered = knowledge.search("RAG-UP", "激光镜片", 4)
    assert recovered and all(doc["retrieval"]["backend"] == "milvus-hybrid" for doc in recovered)
    assert all(doc["retrieval"]["semantic"] is False for doc in recovered)
    assert knowledge.search("RAG-OOD", "quantum potato on mars", 4) == []


def test_milvus_refresh_only_upserts_changed_versions_and_deletes_removed_docs(tmp_path, monkeypatch):
    database = Database(tmp_path / "knowledge.db")
    database.initialize()
    client = FakeMilvus()
    monkeypatch.setattr("factorypilot.milvus_knowledge.MilvusClient", lambda **kwargs: client)
    knowledge = MilvusKnowledgeTools(database, "fixture://milvus", "review", sync_seconds=3600)
    knowledge.search("FIRST", "镜片", 4)
    count = len(client.upserts)
    knowledge.search("CACHED", "镜片", 4)
    assert len(client.upserts) == count
    database.execute("UPDATE knowledge_docs SET content=?,version=? WHERE id=?", ("镜片维护新版本", "v9", "SOP-LASER-007"))
    database.execute("DELETE FROM knowledge_docs WHERE id=?", ("DOC-004",))
    knowledge.sync_index(force=True)
    assert len(client.upserts) == count + 1
    assert len(client.deletes) == 1
    assert knowledge.last_sync["upserted"] == 1
    assert knowledge.last_sync["deleted"] == 1


def test_semantic_adapter_uses_explicit_local_model_without_downloads(tmp_path, monkeypatch):
    model_path = tmp_path / "local-model-v1"
    model_path.mkdir()
    (model_path / "config.json").write_text('{"fixture":true}')
    captured = {}

    class Vector:
        def tolist(self):
            return [0.6, 0.8]

    class LocalModel:
        def __init__(self, path, **kwargs):
            captured.update(path=path, **kwargs)

        def get_sentence_embedding_dimension(self):
            return 2

        def encode(self, text, **kwargs):
            captured.update(kwargs)
            return Vector()

    module = ModuleType("sentence_transformers")
    module.SentenceTransformer = LocalModel
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    provider = SentenceTransformerEmbedding(str(model_path))
    assert provider.dimension == 2
    assert provider.embed("fixture text") == [0.6, 0.8]
    assert captured["local_files_only"] is True
    assert captured["normalize_embeddings"] is True
    assert provider.semantic is True
