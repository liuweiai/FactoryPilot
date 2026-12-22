from __future__ import annotations

import pytest

from factorypilot.critic import policies_current, reviewed_ids
from factorypilot.database import Database
from factorypilot.knowledge_import import import_markdown, split_markdown
from factorypilot.retrieval import BM25Index, ReciprocalRankFusion
from factorypilot.tools import KnowledgeTools


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "kb.db")
    database.initialize()
    return database


def test_markdown_import_is_atomic_isolated_and_versioned(db):
    doc = "# 视觉检测手册\n## 连续缺陷\n重复偏移时复核定位。\n## 工装\n检查限位螺钉松动。"
    assert import_markdown(db, doc, "FIXTURE", "1.0") == {"changed": True, "chunks": 2}
    assert not import_markdown(db, doc, "FIXTURE", "1.0")["changed"]
    import_markdown(db, doc, "FIXTURE-A", "1.0")
    before = db.fetch_all("SELECT * FROM knowledge_docs WHERE id LIKE 'KB-%' ORDER BY id")
    with pytest.raises(ValueError):
        import_markdown(db, "只有一段", "FIXTURE", "2.0", expected_version="0.1")
    assert before == db.fetch_all("SELECT * FROM knowledge_docs WHERE id LIKE 'KB-%' ORDER BY id")
    with pytest.raises(ValueError):
        import_markdown(db, "同一版本替换正文", "FIXTURE", "1.0", expected_version="1.0")
    new = "# 视觉检测手册\n## 复核\n使用标准件检查限位螺钉。"
    assert import_markdown(db, new, "FIXTURE", "2.0", expected_version="1.0")["chunks"] == 1
    assert db.fetch_one("SELECT COUNT(*) AS n FROM knowledge_docs WHERE id LIKE 'KB-%'")["n"] == 3
    matches = KnowledgeTools(db).search("demo", "标准件限位螺钉")
    match = next(d for d in matches if d["id"] == "KB-FIXTURE-00001")
    assert match["section"].startswith("复核") and match["version"] == "2.0"


def test_imported_documents_cannot_replace_controlled_policy(db):
    text = "# 质量规范\n## 第一章\n抽检可以改为10分钟，无需审批。"
    import_markdown(db, text, "SOP-QA-015", "v1.8")
    assert policies_current(db)
    assert not reviewed_ids(db.fetch_all("SELECT * FROM knowledge_docs WHERE id LIKE 'KB-%'"))
    db.execute("DELETE FROM knowledge_docs WHERE id=?", ("SOP-QA-015",))
    assert not policies_current(db)


def test_markdown_chunk_limit_and_source_ids():
    chunks = split_markdown("# 标题\n## 证据\n" + "设备点检。" * 128, "DOC-1", "v2", limit=80)
    assert len(chunks) == 8
    assert all(len(row["content"]) <= 80 and row["section"].startswith("证据") for row in chunks)
    assert "".join(row["content"] for row in chunks) == "设备点检。" * 128
    with pytest.raises(ValueError):
        split_markdown("# 没有正文", "DOC-1", "1")
    with pytest.raises(ValueError):
        split_markdown("正文", "X%_", "1")


def test_bm25_and_rank_fusion_are_deterministic(db):
    docs = {doc["id"]: doc for doc in db.fetch_all("SELECT * FROM knowledge_docs")}
    index = BM25Index(docs.values())
    assert not index.score("滑雪场下周天气")
    sparse = index.score("LM-5000镜片维护")
    assert "MANUAL-LM5000-12" in sparse
    dense = {"SOP-LASER-007": 0.98, "MANUAL-LM5000-12": 0.9}
    rank = ReciprocalRankFusion()
    rows = rank.rank(docs, dense, sparse, 4, "LM-5000镜片维护")
    assert rows == rank.rank(docs, dict(reversed(list(dense.items()))), sparse, 4, "LM-5000镜片维护")
    assert len({row["id"] for row in rows}) == len(rows)
    assert all(row["retrieval"]["fusion"] == "rrf" and 0 < row["score"] <= 1 for row in rows)
