"""Import versioned UTF-8 Markdown into a separate reference-only namespace."""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from .config import Settings
from .mysql_database import create_database


def split_markdown(text: str, document: str, version: str, limit: int = 600) -> list[dict]:
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,31}", document):
        raise ValueError("Document key must use uppercase letters, digits and hyphens")
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,32}", version):
        raise ValueError("Invalid version")
    if not 80 <= limit <= 1800 or len(text) > 2_000_000:
        raise ValueError("Invalid chunk size or document too long")
    title = document
    heading = "正文"
    paragraphs, result = [], []

    def flush():
        pending = "\n".join(paragraphs).strip()
        paragraphs.clear()
        while pending:
            boundary = min(len(pending), limit)
            if len(pending) > limit:
                cut = max(pending.rfind(p, 0, limit) for p in ("。", "\n", "！", "？", ". "))
                if cut >= limit // 2:
                    boundary = cut + 1
            index = len(result) + 1
            result.append({"id": f"KB-{document}-{index:05d}", "title": title,
                           "section": f"{heading} · {index:05d}", "content": pending[:boundary].strip(),
                           "tags": "reference,markdown", "version": version})
            pending = pending[boundary:].lstrip()

    for line in text.splitlines():
        match = re.fullmatch(r"(#{1,6})\s+(.+)", line)
        if not match:
            paragraphs.append(line)
            continue
        flush()
        label = match[2].strip()
        if not label or len(label) > 220:
            raise ValueError("Empty or overlong heading")
        if match[1] == "#":
            title, heading = label, "正文"
        else:
            heading = label
    flush()
    if not result:
        raise ValueError("No paragraph text to import")
    return result


def import_markdown(database, text, document, version, limit=600, *, expected_version=None):
    """Replace a document atomically only if the caller saw the current version."""
    docs = split_markdown(text, document, version, limit)
    # Avoid prefix collisions such as KIT versus KIT-A. Hash-free IDs are stable
    # across changes, so the existing index sync can remove deleted chunks.
    prefix = f"KB-{document}-"
    with database.session() as connection:
        if not database.locking_read_suffix:
            connection.execute("BEGIN IMMEDIATE").close()
        cursor = connection.execute("SELECT * FROM knowledge_docs WHERE id LIKE ? ORDER BY id" +
                                    database.locking_read_suffix, (prefix + "%",))
        old = [dict(row) for row in cursor.fetchall() if re.fullmatch(r"[0-9]{5}", row["id"][len(prefix):])]
        cursor.close()
        if old == docs:
            return {"changed": False, "chunks": len(docs)}
        if old and (not expected_version or any(row["version"] != expected_version for row in old)
                    or version == expected_version):
            raise ValueError("Recheck the existing version and specify a new version")
        if not old and expected_version:
            raise ValueError("Document does not exist")
        for row in old:
            connection.execute("DELETE FROM knowledge_docs WHERE id=?", (row["id"],)).close()
        for doc in docs:
            connection.execute(
                "INSERT INTO knowledge_docs (id,title,section,content,tags,version) VALUES (?,?,?,?,?,?)",
                tuple(doc[key] for key in ("id", "title", "section", "content", "tags", "version")),
            ).close()
    return {"changed": True, "chunks": len(docs)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--document", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--expected-version")
    parser.add_argument("--apply", action="store_true", help="Write to the configured database")
    args = parser.parse_args()
    if args.file.stat().st_size > 6_000_000:
        parser.error("File exceeds 6 MB")
    text = args.file.read_text(encoding="utf-8-sig")
    if not args.apply:
        docs = split_markdown(text, args.document, args.version)
        print(f"{len(docs)} chunks, {docs[0]['id']} to {docs[-1]['id']} (preview)")
        return
    database = create_database(Settings())
    try:
        database.initialize()
        print(import_markdown(database, text, args.document, args.version, expected_version=args.expected_version))
    finally:
        database.close()


if __name__ == "__main__":
    main()
