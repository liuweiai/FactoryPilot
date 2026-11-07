from __future__ import annotations

import hashlib
import math
import re
import time
import json
from threading import RLock
from typing import Any

from pymilvus import MilvusClient

from .database import Database
from .tools import KnowledgeTools, ToolValidationError
from .semantic_embedding import SentenceTransformerEmbedding


class HashEmbeddingProvider:
    """Deterministic, key-free embedding for infrastructure tests and demo data."""

    def __init__(self, dimension: int):
        self.dimension = dimension
        self.identity = f"hash-demo-v1:{dimension}"
        self.semantic = False

    def embed(self, text: str) -> list[float]:
        normalized = text.lower().strip()
        latin = re.findall(r"[a-z0-9_-]+", normalized)
        chinese = [char for char in normalized if "\u4e00" <= char <= "\u9fff"]
        bigrams = ["".join(chinese[index : index + 2]) for index in range(len(chinese) - 1)]
        tokens = latin + chinese + bigrams
        vector = [0.0] * self.dimension
        for token in tokens or [normalized]:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            vector[index] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]


class HybridReranker:
    """Fuse dense Milvus scores and lexical scores into an explainable final rank."""

    def __init__(self, dense_weight: float = 0.65, lexical_weight: float = 0.35):
        self.dense_weight = dense_weight
        self.lexical_weight = lexical_weight

    def rank(
        self,
        documents: dict[str, dict[str, Any]],
        dense_scores: dict[str, float],
        lexical_scores: dict[str, float],
        top_k: int,
    ) -> list[dict[str, Any]]:
        ranked = []
        for doc_id in set(dense_scores) | set(lexical_scores):
            doc = documents.get(doc_id)
            if not doc:
                continue
            dense = max(0.0, min(1.0, dense_scores.get(doc_id, 0.0)))
            lexical = max(0.0, min(1.0, lexical_scores.get(doc_id, 0.0)))
            score = self.dense_weight * dense + self.lexical_weight * lexical
            ranked.append((score, dense, lexical, doc))
        ranked.sort(key=lambda item: (-item[0], item[3]["id"]))
        return [
            {
                "id": doc["id"],
                "title": doc["title"],
                "section": doc["section"],
                "content": doc["content"],
                "version": doc["version"],
                "score": round(score, 3),
                "retrieval": {
                    "backend": "milvus-hybrid",
                    "dense_score": round(dense, 3),
                    "lexical_score": round(lexical, 3),
                },
            }
            for score, dense, lexical, doc in ranked[:top_k]
        ]


class MilvusKnowledgeTools:
    def __init__(
        self,
        database: Database,
        uri: str,
        collection: str,
        dimension: int = 128,
        token: str | None = None,
        fail_open: bool = True,
        embedding=None,
        sync_seconds: float = 30.0,
        min_dense_score: float = 0.35,
        min_lexical_matches: int = 1,
    ):
        self.database = database
        self.collection_prefix = collection
        self.collection = collection
        self.embedding = embedding or HashEmbeddingProvider(dimension)
        self.reranker = HybridReranker()
        self.fallback = KnowledgeTools(database, min_matches=min_lexical_matches)
        self.fail_open = fail_open
        self.sync_seconds = sync_seconds
        self.min_dense_score = min_dense_score
        self.min_lexical_matches = min_lexical_matches
        self.options: dict[str, Any] = {"uri": uri, "timeout": 5.0}
        if token:
            self.options["token"] = token
        self.client = None
        self._documents = {}
        self._next_sync = 0.0
        self._retry_at = 0.0
        self._sync_lock = RLock()
        self.last_sync = {}

    def _ensure_collection(self) -> None:
        dimension = self.embedding.dimension
        fingerprint = hashlib.sha256(f"{self.embedding.identity}:paragraph-v1:{dimension}".encode()).hexdigest()[:12]
        # Keep the demo hash and every semantic model/dimension in independent
        # collections. Changing weights cannot silently query an old index.
        self.collection = f"{self.collection_prefix}_{fingerprint}"
        self.client = MilvusClient(**self.options)
        if not self.client.has_collection(collection_name=self.collection):
            self.client.create_collection(
                collection_name=self.collection,
                dimension=dimension,
                metric_type="COSINE",
                consistency_level="Strong",
            )
    def _indexed_metadata(self):
        iterator = self.client.query_iterator(
            collection_name=self.collection, batch_size=512,
            output_fields=["id", "doc_id", "source_hash"],
        )
        indexed = {}
        try:
            while batch := iterator.next():
                indexed.update({row["doc_id"]: row for row in batch})
        finally:
            iterator.close()
        return indexed

    def sync_index(self, force=False):
        """Refresh a bounded-staleness snapshot and only upsert changed versions.

        The source SQL remains authoritative. A changed/deleted document cannot
        be returned with a vector from another source hash. The periodic scan
        is deliberate for this small corpus; it is not a CDC implementation.
        """
        with self._sync_lock:
            now = time.monotonic()
            if not force and now < self._next_sync:
                return
            if now < self._retry_at:
                raise ConnectionError("knowledge backend reconnect backoff")
            if self.client is None:
                self._ensure_collection()
            documents = {doc["id"]: doc for doc in self.database.fetch_all("SELECT * FROM knowledge_docs")}
            indexed = self._indexed_metadata()
            changed = []
            for doc_id, doc in documents.items():
                source_hash = hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                doc["source_hash"] = source_hash
                if indexed.get(doc_id, {}).get("source_hash") != source_hash:
                    text = f"{doc['title']} {doc['section']} {doc['content']} {doc['tags']}"
                    changed.append({"id": int.from_bytes(hashlib.sha256(doc_id.encode()).digest()[:7], "big"),
                                    "vector": self.embedding.embed(text), "doc_id": doc_id,
                                    "source_hash": source_hash, "version": doc["version"]})
            for start in range(0, len(changed), 128):
                self.client.upsert(collection_name=self.collection, data=changed[start:start + 128])
            removed = [row["id"] for doc_id, row in indexed.items() if doc_id not in documents]
            for start in range(0, len(removed), 128):
                self.client.delete(collection_name=self.collection, ids=removed[start:start + 128])
            self._documents = documents
            self._next_sync = now + self.sync_seconds
            self.last_sync = {"documents": len(documents), "upserted": len(changed), "deleted": len(removed)}

    def search(self, run_id: str, query: str, top_k: int = 4) -> list[dict[str, Any]]:
        if not 1 <= top_k <= 8:
            raise ToolValidationError("top_k 必须在 1..8")
        started = time.perf_counter()
        try:
            self.sync_index()
            documents = dict(self._documents)
            if not documents:
                return []
            response = self.client.search(
                collection_name=self.collection,
                data=[self.embedding.embed(query)],
                limit=min(len(documents), top_k * 3),
                output_fields=["doc_id", "source_hash"],
                search_params={"metric_type": "COSINE", "params": {}},
            )
            dense_scores: dict[str, float] = {}
            for hit in response[0] if response else []:
                entity = hit.get("entity", {})
                doc_id = entity.get("doc_id") or hit.get("doc_id")
                similarity = float(hit.get("distance", 0.0))
                if doc_id in documents and entity.get("source_hash") == documents[doc_id]["source_hash"]:
                    if similarity >= self.min_dense_score:
                        dense_scores[str(doc_id)] = similarity
            keywords = KnowledgeTools._keywords(query)
            lexical_raw = []
            for doc in documents.values():
                haystack = f"{doc['title']} {doc['section']} {doc['content']} {doc['tags']}".lower()
                lexical_raw.append((sum(keyword in haystack for keyword in keywords), doc["id"]))
            maximum = max((score for score, _ in lexical_raw), default=1) or 1
            lexical_scores = {doc_id: score / maximum for score, doc_id in lexical_raw if score >= self.min_lexical_matches}
            if not self.embedding.semantic:
                # Hash collisions are not semantic relevance. Demo vectors may
                # rerank lexical candidates, never conjure unrelated matches.
                dense_scores = {doc_id: score for doc_id, score in dense_scores.items() if doc_id in lexical_scores}
            result = self.reranker.rank(documents, dense_scores, lexical_scores, top_k)
            for item in result:
                item["retrieval"].update({"semantic": self.embedding.semantic,
                                           "embedding": self.embedding.identity,
                                           "source_hash": documents[item["id"]]["source_hash"]})
            self.database.audit(
                run_id, "RCAAgent", "knowledge-mcp", "milvus_hybrid_search",
                {"query": query[:200], "top_k": top_k, "collection": self.collection},
                f"success:{len(result)}", int((time.perf_counter() - started) * 1000),
            )
            return result
        except Exception as exc:
            with self._sync_lock:
                failed_client, self.client = self.client, None
                self._next_sync = 0.0
                self._retry_at = time.monotonic() + max(0.0, min(self.sync_seconds, 5.0))
                if failed_client is not None:
                    try:
                        failed_client.close()
                    except Exception:
                        pass
            if not self.fail_open:
                raise
            self.database.audit(
                run_id, "RCAAgent", "knowledge-mcp", "milvus_hybrid_search",
                {"query": query[:200], "top_k": top_k},
                f"degraded:{type(exc).__name__}", int((time.perf_counter() - started) * 1000),
            )
            result = self.fallback.search(run_id, query, top_k)
            for item in result:
                item["retrieval"].update({"degraded": True, "degraded_reason": type(exc).__name__})
            return result

    def close(self):
        with self._sync_lock:
            client, self.client = self.client, None
            self._next_sync = 0.0
            if client is not None:
                client.close()


def create_knowledge_tools(database: Database, settings: Any):
    if settings.knowledge_backend == "milvus":
        return MilvusKnowledgeTools(
            database=database,
            uri=settings.milvus_uri,
            token=settings.milvus_token,
            collection=settings.milvus_collection,
            dimension=settings.milvus_dimension,
            fail_open=settings.milvus_fail_open,
            embedding=SentenceTransformerEmbedding(getattr(settings, "embedding_model_path", None))
            if getattr(settings, "embedding_backend", "hash_demo") == "sentence_transformers" else HashEmbeddingProvider(settings.milvus_dimension),
            sync_seconds=getattr(settings, "knowledge_sync_seconds", 30.0),
            min_dense_score=getattr(settings, "knowledge_min_dense_score", 0.35),
            min_lexical_matches=getattr(settings, "knowledge_min_lexical_matches", 1),
        )
    return KnowledgeTools(database, min_matches=getattr(settings, "knowledge_min_lexical_matches", 1))
