"""构建后自检：确认两份文档的结构、内容完整性与残留标记。"""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document

ROOT = Path(__file__).resolve().parents[1]
DOCS = [
    ROOT / "docs" / "FactoryPilot项目梳理.docx",
    ROOT / "docs" / "FactoryPilot面试手册.docx",
]

BAD_PATTERNS = [
    (re.compile(r"\*\*"), "未解析的粗体标记"),
    (re.compile(r"`"), "未解析的行内代码标记"),
    (re.compile(r"^\s*\|"), "未解析的表格行"),
    (re.compile(r"\[\["), "未解析的控制标记"),
]


def iter_text(document: Document):
    for paragraph in document.paragraphs:
        yield paragraph.style.name, paragraph.text
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    yield "TableCell", paragraph.text


def check(path: Path) -> int:
    document = Document(path)
    headings: dict[str, list[str]] = {}
    empty_headings: list[str] = []
    issues: list[str] = []
    total_chars = 0

    for style, text in iter_text(document):
        total_chars += len(text)
        if style.startswith("Heading"):
            headings.setdefault(style, []).append(text)
            if not text.strip():
                empty_headings.append(style)
        if style == "Code Block":
            continue
        if "api/**" in text:
            continue
        for pattern, label in BAD_PATTERNS:
            if pattern.search(text):
                issues.append(f"{label}: {text[:60]}")

    print(f"\n== {path.name} ==")
    print(f"段落总数 {len(document.paragraphs)} | 表格 {len(document.tables)} | "
          f"内嵌图片 {len(document.inline_shapes)} | 正文字符 {total_chars}")
    for style in sorted(headings):
        print(f"{style}: {len(headings[style])}")
    print(f"空标题: {len(empty_headings)}")
    print(f"残留标记: {len(issues)}")
    for issue in issues[:10]:
        print("  !", issue)

    if headings.get("Heading 1"):
        print("章节:", " / ".join(headings["Heading 1"]))
    return len(issues) + len(empty_headings)


def main() -> int:
    problems = 0
    for path in DOCS:
        if not path.exists():
            print(f"缺失: {path}")
            problems += 1
            continue
        problems += check(path)
    print("\n结论:", "通过" if problems == 0 else f"发现 {problems} 个问题")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
