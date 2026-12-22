"""Synthetic retrieval quality comparison with local cosine search.

This deliberately needs neither Milvus nor a provider API key. Supply a local
sentence-transformers model directory to measure actual semantic embeddings.
It is not a Milvus capacity, production traffic, or LLM answer benchmark.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service" / "src"))

from factorypilot.database import Database
from factorypilot.milvus_knowledge import HashEmbeddingProvider
from factorypilot.semantic_embedding import SentenceTransformerEmbedding
from factorypilot.tools import KnowledgeTools
from factorypilot.retrieval import BM25Index, ReciprocalRankFusion, source


def evaluate_retriever(name, search, cases, top_k):
    rows = []
    for case in cases:
        tick = time.perf_counter()
        results = search(case["query"], top_k)
        ids = [item["id"] for item in results]
        relevant = set(case["relevant_ids"])
        matches = relevant.intersection(ids)
        ranks = [rank for rank, identifier in enumerate(ids, 1) if identifier in relevant]
        rows.append({**case, "retrieved_ids": ids, "hit": bool(matches) if relevant else None,
                     "recall": len(matches) / len(relevant) if relevant else None,
                     "reciprocal_rank": 1 / min(ranks) if ranks else 0,
                     "abstained": not ids, "elapsed_ms": (time.perf_counter() - tick) * 1000})
    positives = [row for row in rows if row["relevant_ids"]]
    negatives = [row for row in rows if not row["relevant_ids"]]
    return {"name": name, "status": "completed", "positive_samples": len(positives), "unrelated_samples": len(negatives),
            "hit_at_k": sum(row["hit"] for row in positives) / len(positives),
            "macro_recall_at_k": sum(row["recall"] for row in positives) / len(positives),
            "mrr_at_k": sum(row["reciprocal_rank"] for row in positives) / len(positives),
            "unrelated_abstention_rate": sum(row["abstained"] for row in negatives) / len(negatives),
            "top_k": top_k, "rows": rows}


def dense_searcher(database, provider, min_dense_score):
    documents = {row["id"]: row for row in database.fetch_all("SELECT * FROM knowledge_docs")}
    tick = time.perf_counter()
    vectors = {identifier: provider.embed(f"{doc['title']} {doc['section']} {doc['content']} {doc['tags']}") for identifier, doc in documents.items()}
    embedding_ms = (time.perf_counter() - tick) * 1000

    bm25 = BM25Index(documents.values())

    def search(query, top_k, method="rerank"):
        vector = provider.embed(query)
        dense_scores = {}
        for identifier, embedding in vectors.items():
            similarity = sum(left * right for left, right in zip(vector, embedding))
            if similarity >= min_dense_score:
                dense_scores[identifier] = similarity
        lexical = bm25.score(query)
        if not provider.semantic:
            dense_scores = {identifier: score for identifier, score in dense_scores.items() if identifier in lexical}
        if method == "dense":
            ids = sorted(dense_scores, key=lambda key: (-dense_scores[key], key))
            return [source(documents[key], dense_scores[key], {"backend": "cosine"}) for key in ids[:top_k]]
        return ReciprocalRankFusion(rerank=method == "rerank").rank(
            documents, dense_scores, lexical, top_k, query, "local-cosine"
        )

    return search, {"embedding_identity": provider.identity, "dimension": provider.dimension,
                    "semantic": provider.semantic, "source_documents": len(documents), "index_embedding_ms": embedding_ms}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-path")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("retrieval_benchmark_cases.jsonl"))
    parser.add_argument("--top-k", type=int, default=4)
    parser.add_argument("--min-dense-score", type=float, default=0.35)
    args = parser.parse_args()
    cases = [json.loads(line) for line in args.cases.read_text(encoding="utf-8").splitlines() if line.strip()]
    with tempfile.TemporaryDirectory(prefix="factorypilot-retrieval-benchmark-") as directory:
        database = Database(Path(directory) / "knowledge.db")
        database.initialize()
        docs = database.fetch_all("SELECT * FROM knowledge_docs")
        bm25 = BM25Index(docs)

        def baseline(query, count):
            keys = KnowledgeTools._keywords(query)
            scores = [(sum(key in f"{doc['title']} {doc['section']} {doc['content']} {doc['tags']}".lower()
                           for key in keys), doc) for doc in docs]
            return [doc for score, doc in sorted(scores, key=lambda item: -item[0])[:count] if score]

        def lexical(query, count):
            scores = bm25.score(query)
            return [{"id": key} for key in sorted(scores, key=lambda key: (-scores[key], key))[:count]]

        profiles = [evaluate_retriever("keyword_count_v1", baseline, cases, args.top_k),
                    evaluate_retriever("bm25", lexical, cases, args.top_k)]
        search, metadata = dense_searcher(database, HashEmbeddingProvider(128), args.min_dense_score)
        profiles.append({**evaluate_retriever("hash_demo_hybrid", search, cases, args.top_k), **metadata})
        if args.model_path:
            search, metadata = dense_searcher(database, SentenceTransformerEmbedding(args.model_path), args.min_dense_score)
            for name, mode in (("local_semantic_dense", "dense"), ("bm25_dense_rrf", "rrf"), ("local_semantic_hybrid", "rerank")):
                profile = evaluate_retriever(name, lambda q, k: search(q, k, mode), cases, args.top_k)
                profiles.append({**profile, **metadata})
        else:
            profiles.append({"name": "local_semantic_hybrid", "status": "not_run", "reason": "No local model path supplied"})
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "dataset": args.cases.name,
              "dataset_size": len(cases), "execution": "local_cosine_no_milvus_no_llm",
              "min_dense_score": args.min_dense_score, "profiles": profiles,
              "limitations": ["Synthetic, manually annotated examples over a small demo knowledge corpus; not a held-out production dataset.",
                              "Measures retrieval IDs only, not LLM factual faithfulness or business task success.",
                              "Local cosine search is not Milvus latency or throughput evidence.",
                              "Threshold is configured once for this comparison; no claim of production calibration."]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output.resolve()), "profiles": [{key: value for key, value in profile.items() if key != "rows"} for profile in profiles]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
