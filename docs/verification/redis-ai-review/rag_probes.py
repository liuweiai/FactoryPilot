"""Offline review probes; isolated fixtures, no model or Milvus connection."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agent-service" / "src"))
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from factorypilot.database import Database
from factorypilot.milvus_knowledge import MilvusKnowledgeTools
from factorypilot.tools import KnowledgeTools


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="factorypilot-rag-review-") as directory:
        database = Database(Path(directory) / "fixture.db")
        database.initialize()
        try:
            corpus = database.fetch_all("SELECT id FROM knowledge_docs")
            query = "火星基地离子发动机燃料配方"
            results = KnowledgeTools(database).search("RAG-REVIEW", query, top_k=4)
            startup_exception = None
            # Inject failure at client initialization; no network is contacted.
            with patch("factorypilot.milvus_knowledge.MilvusClient", side_effect=ConnectionError("synthetic startup outage")):
                try:
                    MilvusKnowledgeTools(database, "http://127.0.0.1:1", "review", fail_open=True)
                except Exception as exception:
                    startup_exception = type(exception).__name__
            output = {
                "scope": "isolated offline fault probes, not real Milvus acceptance",
                "corpus_document_count": len(corpus),
                "unrelated_query": {
                    "query": query,
                    "returned_count": len(results),
                    "results": [{key: item[key] for key in ("id", "title", "score")} for item in results],
                    "observation": "lexical backend returns domain documents despite no matching business question",
                },
                "milvus_startup_fail_open": {
                    "configured_fail_open": True,
                    "injected_fault": "MilvusClient initialization ConnectionError",
                    "raised_exception": startup_exception,
                    "observation": "constructor fails before search fallback can run",
                },
            }
            target = Path(__file__).with_name("rag-probes.json")
            target.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(output, ensure_ascii=False, indent=2))
        finally:
            database.close()


if __name__ == "__main__":
    main()
