"""Small-corpus Chinese BM25, rank fusion and lexical passage reranking."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter


def tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).lower()
    # Domain synonyms for supervisor approval and inspection terminology.
    normalized = re.sub(r"谁(?:来|进行|负责)?(?:确认|批准|签字|同意)|主管同意|审批权限", "审批", normalized)
    normalized = re.sub(r"抽样间隔|抽查频率|抽检频次", "抽检周期", normalized)
    units = re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*|[\u3400-\u9fff]+", normalized)
    terms = []
    for chunk in units:
        if chunk.isascii():
            if not chunk.isdecimal():
                terms.append(chunk)
        else:
            terms.extend(chunk[i:i+2] for i in range(len(chunk)-1))
    return terms


class BM25Index:
    """An immutable snapshot for a versioned corpus. Headings receive extra weight."""

    def __init__(self, docs):
        self.rows = {}
        frequency = Counter()
        for doc in docs:
            header = f"{doc['title']} {doc['section']}"
            terms = tokens(f"{header} {header} {doc['content']} {doc.get('tags', '')} {doc['id']}")
            counts = Counter(terms)
            frequency.update(counts.keys())
            self.rows[doc["id"]] = (len(terms), counts)
        size = len(self.rows)
        self.average = sum(row[0] for row in self.rows.values()) / max(1, size) or 1
        self.idf = {term: math.log1p((size - count + 0.5) / (count + 0.5))
                    for term, count in frequency.items()}

    def score(self, query, min_matches=1, k1=1.5, b=0.75):
        q = set(tokens(query))
        scores = {}
        for key, (length, counts) in self.rows.items():
            matched = counts.keys() & q
            if len(matched) < min_matches:
                continue
            norm = k1 * (1 - b + b * length / self.average)
            scores[key] = math.fsum(self.idf[t] * counts[t] * (k1+1) / (counts[t]+norm) for t in matched)
        return scores


def source(doc, score, metadata):
    return {**{key: doc[key] for key in ("id", "title", "section", "content", "version")},
            "score": round(min(score, 1.0), 5), "retrieval": metadata}


class ReciprocalRankFusion:
    """Combine BM25 and cosine ranks without assuming comparable raw score scales."""

    def __init__(self, offset=60, rerank=True):
        self.offset = offset
        self.rerank = rerank

    def rank(self, documents, dense_scores, lexical_scores, top_k, query="", backend="milvus-hybrid"):
        def ranks(scores):
            keys = sorted(scores, key=lambda key: (-scores[key], key))
            return {key: rank for rank, key in enumerate(keys[:top_k * 3], 1)}

        dense, lexical = ranks(dense_scores), ranks(lexical_scores)
        ranked = []
        question = set(tokens(query))
        for key in dense.keys() | lexical.keys():
            doc = documents.get(key)
            if not doc:
                continue
            rrf = sum(1/(self.offset + channel[key]) for channel in (dense, lexical) if key in channel)
            normalized = rrf * (self.offset + 1) / 2
            # Explicitly a local feature reranker, not a cross-encoder.
            title = set(tokens(f"{doc['title']} {doc['section']} {key}"))
            body = set(tokens(doc["content"]))
            coverage = (len(question & title) * 2 + len(question & (body - title))) / max(1, 2*len(question))
            score = normalized * 0.84 + coverage * 0.16 if self.rerank else normalized
            ranked.append((score, key, source(doc, score, {
                "backend": backend, "fusion": "rrf", "rrf_k": self.offset,
                "rrf": round(rrf, 6), "dense_rank": dense.get(key), "bm25_rank": lexical.get(key),
                "dense_score": round(dense_scores.get(key, 0), 5),
                "bm25": round(lexical_scores.get(key, 0), 5), "passage_coverage": round(coverage, 5),
                "reranker": "title_body_overlap" if self.rerank else "none",
            })))
        return [item for _, _, item in sorted(ranked, key=lambda item: (-item[0], item[1]))[:top_k]]
