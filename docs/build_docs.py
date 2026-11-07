"""FactoryPilot 文档构建脚本：把 Markdown 源稿排版成正式 Word 文档。

用法：
    python docs/build_docs.py            # 构建全部文档
    python docs/build_docs.py --no-pages # 跳过页码测量（目录不显示页码）

排版流程：
    1. 解析 Markdown，按一级标题切成章节；
    2. 先用占位数字生成一次文档，交给 LibreOffice 渲染取总页数；
    3. 逐章截断重渲染，反推每章起始页；
    4. 用真实页码重新生成最终文档。

约定（Markdown 子集）：
    # / ## / ### / ####  标题（一级标题自动分页）
    - 项目                 无序列表（缩进 2 空格为下一级）
    1. 项目                有序列表（手动编号，避免 Word 编号串号）
    | a | b |              表格（第二行为 --- 分隔行）
    ```...```              代码块
    > 文本                 提示框（浅色底 + 左侧色条）
    [[PAGEBREAK]]          强制分页
    **粗体**、`行内代码`、[文本](链接)
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "docs" / "src"
TMP = ROOT / "docs" / ".build-tmp"

CONTENT_WIDTH_CM = 16.4

# ---------------------------------------------------------------- 配色
NAVY = "0B2545"
NAVY_SOFT = "1B3A5C"
ACCENT = "1F6FEB"
ACCENT_DEEP = "0B4F9C"
TEAL = "0E7C66"
GRAY_TEXT = "2B3440"
GRAY_MUTED = "5B6672"
GRAY_LINE = "D6DEE7"
GRAY_FILL_SOFT = "FAFBFC"
CODE_FILL = "F2F4F7"
CALLOUT_FILL = "EAF3FF"
CALLOUT_BORDER = "1F6FEB"
WHITE = "FFFFFF"

BODY_FONT = "微软雅黑"
LATIN_FONT = "Segoe UI"
CODE_FONT = "Consolas"

BODY_PT = 10.5
BODY_LINE_PT = 19.0


def rgb(hex_color: str) -> RGBColor:
    return RGBColor.from_string(hex_color)


# ---------------------------------------------------------------- 底层 XML 工具
def _shade(element_pr, fill: str) -> None:
    shd = element_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        element_pr.append(shd)
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)


def shade_cell(cell, fill: str) -> None:
    _shade(cell._tc.get_or_add_tcPr(), fill)


def shade_paragraph(paragraph, fill: str) -> None:
    _shade(paragraph._p.get_or_add_pPr(), fill)


def set_cell_borders(cell, edges: dict[str, dict[str, object]]) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for name, spec in edges.items():
        node = borders.find(qn(f"w:{name}"))
        if node is None:
            node = OxmlElement(f"w:{name}")
            borders.append(node)
        for key, value in spec.items():
            node.set(qn(f"w:{key}"), str(value))


def set_table_borders_none(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        node = borders.find(qn(f"w:{edge}"))
        if node is None:
            node = OxmlElement(f"w:{edge}")
            borders.append(node)
        node.set(qn("w:val"), "nil")


def set_cell_margins(cell, top=46, start=86, bottom=46, end=86) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    margins = tc_pr.first_child_found_in("w:tcMar")
    if margins is None:
        margins = OxmlElement("w:tcMar")
        tc_pr.append(margins)
    for name, value in {"top": top, "start": start, "bottom": bottom, "end": end}.items():
        node = margins.find(qn(f"w:{name}"))
        if node is None:
            node = OxmlElement(f"w:{name}")
            margins.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_paragraph_border(paragraph, edge: str, color: str, size: int = 18, space: int = 6) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = p_pr.find(qn("w:pBdr"))
    if borders is None:
        borders = OxmlElement("w:pBdr")
        p_pr.append(borders)
    node = OxmlElement(f"w:{edge}")
    node.set(qn("w:val"), "single")
    node.set(qn("w:sz"), str(size))
    node.set(qn("w:space"), str(space))
    node.set(qn("w:color"), color)
    borders.append(node)


def keep_row_together(row) -> None:
    row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))


def repeat_header_row(row) -> None:
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    row._tr.get_or_add_trPr().append(header)


def apply_widths(table, widths_cm: list[float]) -> None:
    """固定表格布局并逐列写宽度，否则 Word/LO 会按等宽重排。"""
    tbl_pr = table._tbl.tblPr
    layout = tbl_pr.find(qn("w:tblLayout"))
    if layout is None:
        layout = OxmlElement("w:tblLayout")
        tbl_pr.append(layout)
    layout.set(qn("w:type"), "fixed")

    total = sum(widths_cm)
    grid = table._tbl.find(qn("w:tblGrid"))
    if grid is not None:
        for index, column in enumerate(table.columns):
            column.width = Cm(widths_cm[index])
        for index, col in enumerate(grid.findall(qn("w:gridCol"))):
            col.set(qn("w:w"), str(int(widths_cm[index] * 567)))
    for row in table.rows:
        for index, cell in enumerate(row.cells):
            cell.width = Cm(widths_cm[index])

    width = tbl_pr.find(qn("w:tblW"))
    if width is None:
        width = OxmlElement("w:tblW")
        tbl_pr.append(width)
    width.set(qn("w:w"), str(int(total * 567)))
    width.set(qn("w:type"), "dxa")


def display_width(text: str) -> int:
    """按显示宽度估算：中日韩字符占两格，其余占一格。"""
    return sum(2 if ord(char) > 0x2E7F else 1 for char in text)


def compute_widths(rows: list[list[str]]) -> list[float]:
    """按每列最长内容分配宽度，限制在 9%~52%，总宽撑满版心。"""
    columns = len(rows[0])
    weights = []
    for index in range(columns):
        longest = max((display_width(row[index]) for row in rows if index < len(row)), default=2)
        weights.append(max(3.0, math.sqrt(longest)))
    total = sum(weights)
    widths = [CONTENT_WIDTH_CM * weight / total for weight in weights]
    floor = CONTENT_WIDTH_CM * 0.09
    ceiling = CONTENT_WIDTH_CM * 0.52
    widths = [min(ceiling, max(floor, value)) for value in widths]
    scale = CONTENT_WIDTH_CM / sum(widths)
    return [value * scale for value in widths]


# ---------------------------------------------------------------- 字体
def style_run(run, *, size=BODY_PT, bold=False, color=GRAY_TEXT, font=BODY_FONT,
              italic=False, mono=False) -> None:
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = rgb(color)
    run.font.name = CODE_FONT if mono else LATIN_FONT
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:ascii"), CODE_FONT if mono else LATIN_FONT)
    r_fonts.set(qn("w:hAnsi"), CODE_FONT if mono else LATIN_FONT)
    r_fonts.set(qn("w:eastAsia"), CODE_FONT if mono else font)


def run_shading(run, fill: str) -> None:
    _shade(run._element.get_or_add_rPr(), fill)


def exact_spacing(paragraph, points: float, before: float = 0, after: float = 0) -> None:
    paragraph.paragraph_format.line_spacing = Pt(points)
    paragraph.paragraph_format.space_before = Pt(before)
    paragraph.paragraph_format.space_after = Pt(after)


INLINE_RE = re.compile(r"(\*\*.+?\*\*|`.+?`|\[[^\]]+\]\([^)]+\))")
CODE_ONLY_RE = re.compile(r"(`.+?`)")
MARKUP_RE = re.compile(r"(\*\*|`|\[\[PAGEBREAK\]\])")


def strip_markup(text: str) -> str:
    """标题与目录里不保留行内标记，只留纯文本。"""
    return MARKUP_RE.sub("", text).replace("](", " ").strip()


def add_inline(paragraph, text: str, *, size=BODY_PT, color=GRAY_TEXT, bold=False) -> None:
    for piece in INLINE_RE.split(text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            for inner in CODE_ONLY_RE.split(piece[2:-2]):
                if not inner:
                    continue
                if inner.startswith("`") and inner.endswith("`") and len(inner) > 2:
                    run = paragraph.add_run(inner[1:-1])
                    style_run(run, size=size - 0.5, bold=True, color=ACCENT_DEEP, mono=True)
                    run_shading(run, CODE_FILL)
                else:
                    run = paragraph.add_run(inner)
                    style_run(run, size=size, bold=True, color=color)
        elif piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            run = paragraph.add_run(piece[1:-1])
            style_run(run, size=size - 0.5, color=ACCENT_DEEP, mono=True)
            run_shading(run, CODE_FILL)
        elif piece.startswith("[") and "](" in piece:
            label, url = piece[1:-1].split("](", 1)
            run = paragraph.add_run(label)
            style_run(run, size=size, color=ACCENT, bold=bold)
            run.font.underline = True
            if url and url != label:
                tail = paragraph.add_run(f"（{url}）")
                style_run(tail, size=size - 1.5, color=GRAY_MUTED, bold=bold)
        else:
            run = paragraph.add_run(piece)
            style_run(run, size=size, bold=bold, color=color)


# ---------------------------------------------------------------- 样式表
def configure_styles(document: Document) -> None:
    styles = document.styles

    normal = styles["Normal"]
    normal.font.size = Pt(BODY_PT)
    normal.font.name = LATIN_FONT
    normal.font.color.rgb = rgb(GRAY_TEXT)
    r_pr = normal.element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:ascii"), LATIN_FONT)
    r_fonts.set(qn("w:hAnsi"), LATIN_FONT)
    r_fonts.set(qn("w:eastAsia"), BODY_FONT)
    normal.paragraph_format.line_spacing = Pt(BODY_LINE_PT)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(0)

    specs = {
        "Heading 1": (18, NAVY, 0, 26, 12),
        "Heading 2": (13, NAVY_SOFT, 22, 15, 6),
        "Heading 3": (11.5, TEAL, 14, 18, 4),
        "Heading 4": (10.5, GRAY_TEXT, 10, 14, 3),
    }
    for name, (size, color, before, line, after) in specs.items():
        style = styles[name]
        style.font.size = Pt(size)
        style.font.bold = name != "Heading 4"
        style.font.name = LATIN_FONT
        style.font.color.rgb = rgb(color)
        r_pr = style.element.get_or_add_rPr()
        r_fonts = r_pr.find(qn("w:rFonts"))
        if r_fonts is None:
            r_fonts = OxmlElement("w:rFonts")
            r_pr.append(r_fonts)
        r_fonts.set(qn("w:ascii"), LATIN_FONT)
        r_fonts.set(qn("w:hAnsi"), LATIN_FONT)
        r_fonts.set(qn("w:eastAsia"), BODY_FONT)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.line_spacing = Pt(line)
        style.paragraph_format.keep_with_next = True

    for name in ("List Bullet", "List Bullet 2", "List Bullet 3"):
        style = styles[name]
        style.font.size = Pt(BODY_PT)
        style.font.name = LATIN_FONT
        style.font.color.rgb = rgb(GRAY_TEXT)
        r_pr = style.element.get_or_add_rPr()
        r_fonts = r_pr.find(qn("w:rFonts"))
        if r_fonts is None:
            r_fonts = OxmlElement("w:rFonts")
            r_pr.append(r_fonts)
        r_fonts.set(qn("w:eastAsia"), BODY_FONT)
        style.paragraph_format.line_spacing = Pt(18)
        style.paragraph_format.space_after = Pt(0)

    code_style = styles.add_style("Code Block", WD_STYLE_TYPE.PARAGRAPH)
    code_style.base_style = styles["Normal"]
    code_style.font.size = Pt(8.5)
    code_style.font.name = CODE_FONT
    code_style.font.color.rgb = rgb(NAVY_SOFT)
    code_style.paragraph_format.line_spacing = Pt(12.5)


# ---------------------------------------------------------------- 页面组件
def configure_page(section) -> None:
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(2.3)
    section.right_margin = Cm(2.3)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(1.9)
    section.header_distance = Cm(1.1)
    section.footer_distance = Cm(1.0)


def add_page_field(paragraph) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    run._r.append(begin)

    run = paragraph.add_run()
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    run._r.append(instr)

    run = paragraph.add_run()
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    run._r.append(separate)

    run = paragraph.add_run("1")
    style_run(run, size=9, color=GRAY_MUTED)

    run = paragraph.add_run()
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(end)


def configure_header_footer(section, doc_title: str) -> None:
    section.different_first_page_header_footer = True

    paragraph = section.header.paragraphs[0]
    paragraph.text = ""
    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
    exact_spacing(paragraph, 12)
    run = paragraph.add_run(doc_title)
    style_run(run, size=8.5, color=GRAY_MUTED)
    run = paragraph.add_run("　·　FactoryPilot")
    style_run(run, size=8.5, color=ACCENT)
    set_paragraph_border(paragraph, "bottom", GRAY_LINE, size=6, space=4)

    paragraph = section.footer.paragraphs[0]
    paragraph.text = ""
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    exact_spacing(paragraph, 12)
    run = paragraph.add_run("第 ")
    style_run(run, size=9, color=GRAY_MUTED)
    add_page_field(paragraph)
    run = paragraph.add_run(" 页")
    style_run(run, size=9, color=GRAY_MUTED)


# ---------------------------------------------------------------- 内容块
def add_heading(document: Document, level: int, text: str, first: bool = False) -> None:
    if level == 1:
        paragraph = document.add_paragraph(style="Heading 1")
        paragraph.paragraph_format.page_break_before = True
        exact_spacing(paragraph, 26, 0, 12)
        run = paragraph.add_run(strip_markup(text))
        style_run(run, size=18, bold=True, color=NAVY)
        set_paragraph_border(paragraph, "bottom", ACCENT, size=14, space=8)
        return

    style = {2: "Heading 2", 3: "Heading 3", 4: "Heading 4"}[level]
    paragraph = document.add_paragraph(style=style)
    if level == 2:
        exact_spacing(paragraph, 22, 20, 6)
        run = paragraph.add_run(strip_markup(text))
        style_run(run, size=13, bold=True, color=NAVY_SOFT)
        set_paragraph_border(paragraph, "bottom", GRAY_LINE, size=6, space=4)
    elif level == 3:
        exact_spacing(paragraph, 20, 14, 4)
        paragraph.paragraph_format.left_indent = Cm(0.12)
        run = paragraph.add_run(strip_markup(text))
        style_run(run, size=11.5, bold=True, color=TEAL)
        set_paragraph_border(paragraph, "left", TEAL, size=18, space=6)
    else:
        exact_spacing(paragraph, 18, 9, 2)
        run = paragraph.add_run(strip_markup(text))
        style_run(run, size=10.5, bold=True, color=GRAY_TEXT)


def add_paragraph(document: Document, text: str) -> None:
    paragraph = document.add_paragraph()
    exact_spacing(paragraph, BODY_LINE_PT, 0, 6)
    add_inline(paragraph, text)


def add_bullets(document: Document, items: list[tuple[int, str]]) -> None:
    for level, text in items:
        style = {0: "List Bullet", 1: "List Bullet 2", 2: "List Bullet 3"}[min(level, 2)]
        paragraph = document.add_paragraph(style=style)
        exact_spacing(paragraph, 18, 0, 1)
        paragraph.paragraph_format.left_indent = Cm(0.78 + 0.55 * level)
        paragraph.paragraph_format.first_line_indent = Cm(-0.42)
        add_inline(paragraph, text)


def add_numbered(document: Document, items: list[tuple[int, str, str]]) -> None:
    for level, number, text in items:
        paragraph = document.add_paragraph()
        exact_spacing(paragraph, 18, 0, 2)
        paragraph.paragraph_format.left_indent = Cm(0.92 + 0.55 * level)
        paragraph.paragraph_format.first_line_indent = Cm(-0.92)
        run = paragraph.add_run(f"{number}　")
        style_run(run, size=BODY_PT, bold=True, color=ACCENT_DEEP)
        add_inline(paragraph, text)


def add_code(document: Document, lines: list[str]) -> None:
    paragraph = document.add_paragraph(style='Code Block')
    exact_spacing(paragraph, 12.5, 5, 9)
    paragraph.paragraph_format.left_indent = Cm(0.28)
    paragraph.paragraph_format.keep_together = True
    shade_paragraph(paragraph, CODE_FILL)
    set_paragraph_border(paragraph, "left", GRAY_LINE, size=18, space=6)
    for index, line in enumerate(lines):
        run = paragraph.add_run(line)
        style_run(run, size=8.5, color=NAVY_SOFT, mono=True)
        if index < len(lines) - 1:
            run.add_break()


def add_callout(document: Document, lines: list[str]) -> None:
    paragraph = document.add_paragraph()
    exact_spacing(paragraph, 17, 5, 9)
    paragraph.paragraph_format.left_indent = Cm(0.2)
    shade_paragraph(paragraph, CALLOUT_FILL)
    set_paragraph_border(paragraph, "left", CALLOUT_BORDER, size=24, space=6)
    for index, line in enumerate(lines):
        if index:
            paragraph.add_run().add_break()
        add_inline(paragraph, line, size=10)


def add_table(document: Document, rows: list[list[str]]) -> None:
    header, body = rows[0], rows[1:]
    columns = len(header)
    table = document.add_table(rows=1, cols=columns)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    set_table_borders_none(table)

    header_row = table.rows[0]
    repeat_header_row(header_row)
    keep_row_together(header_row)
    for index, text in enumerate(header):
        cell = header_row.cells[index]
        cell.text = ""
        paragraph = cell.paragraphs[0]
        exact_spacing(paragraph, 13, 0, 0)
        add_inline(paragraph, text, size=9, color=WHITE, bold=True)
        shade_cell(cell, NAVY)
        set_cell_margins(cell)

    for row_index, values in enumerate(body):
        row = table.add_row()
        keep_row_together(row)
        for column_index in range(columns):
            text = values[column_index] if column_index < len(values) else ""
            cell = row.cells[column_index]
            cell.text = ""
            paragraph = cell.paragraphs[0]
            exact_spacing(paragraph, 13, 0, 0)
            add_inline(paragraph, text, size=9)
            if row_index % 2 == 1:
                shade_cell(cell, GRAY_FILL_SOFT)
            set_cell_margins(cell)

    apply_widths(table, compute_widths(rows))

    spacer = document.add_paragraph()
    exact_spacing(spacer, 8, 0, 0)


# ---------------------------------------------------------------- Markdown 解析
def parse_blocks(lines: list[str]):
    index = 0
    total = len(lines)
    while index < total:
        raw = lines[index]
        stripped = raw.strip()

        if not stripped:
            index += 1
            continue

        if stripped == "[[PAGEBREAK]]":
            yield ("pagebreak", None)
            index += 1
            continue

        if stripped.startswith("```"):
            index += 1
            code: list[str] = []
            while index < total and not lines[index].strip().startswith("```"):
                code.append(lines[index].rstrip())
                index += 1
            index += 1
            yield ("code", code)
            continue

        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            yield ("heading", (level, stripped[level:].strip()))
            index += 1
            continue

        if stripped.startswith("|") and index + 1 < total and set(lines[index + 1].strip()) <= set("|-: "):
            rows: list[list[str]] = []
            while index < total and lines[index].strip().startswith("|"):
                if not (set(lines[index].strip()) <= set("|-: ")):
                    rows.append([cell.strip() for cell in lines[index].strip().strip("|").split("|")])
                index += 1
            yield ("table", rows)
            continue

        if stripped.startswith(">"):
            block: list[str] = []
            while index < total and lines[index].strip().startswith(">"):
                block.append(lines[index].strip()[1:].strip())
                index += 1
            yield ("callout", block)
            continue

        if re.match(r"^\s*[-*]\s+", raw):
            items: list[tuple[int, str]] = []
            while index < total and re.match(r"^\s*[-*]\s+", lines[index]):
                indent = len(lines[index]) - len(lines[index].lstrip())
                text = re.sub(r"^\s*[-*]\s+", "", lines[index]).strip()
                items.append((min(indent // 2, 2), text))
                index += 1
            yield ("bullets", items)
            continue

        if re.match(r"^\s*\d+\.\s+", raw):
            numbered: list[tuple[int, str, str]] = []
            while index < total and re.match(r"^\s*\d+\.\s+", lines[index]):
                indent = len(lines[index]) - len(lines[index].lstrip())
                match = re.match(r"^\s*(\d+)\.\s+(.*)$", lines[index])
                numbered.append((min(indent // 3, 1), f"{match.group(1)}.", match.group(2).strip()))
                index += 1
            yield ("numbered", numbered)
            continue

        paragraph: list[str] = []
        while index < total:
            candidate = lines[index].strip()
            if (not candidate or candidate.startswith("#") or candidate.startswith("```")
                    or candidate.startswith("|") or candidate.startswith(">")
                    or re.match(r"^\s*[-*]\s+", lines[index])
                    or re.match(r"^\s*\d+\.\s+", lines[index])
                    or candidate == "[[PAGEBREAK]]"):
                break
            paragraph.append(candidate)
            index += 1
        yield ("paragraph", " ".join(paragraph))


def render_blocks(document: Document, lines: list[str]) -> None:
    for kind, payload in parse_blocks(lines):
        if kind == "heading":
            level, text = payload
            add_heading(document, level, text)
        elif kind == "paragraph":
            add_paragraph(document, payload)
        elif kind == "bullets":
            add_bullets(document, payload)
        elif kind == "numbered":
            add_numbered(document, payload)
        elif kind == "table":
            add_table(document, payload)
        elif kind == "code":
            if document.paragraphs:
                document.paragraphs[-1].paragraph_format.keep_with_next = True
            add_code(document, payload)
        elif kind == "callout":
            add_callout(document, payload)
        elif kind == "pagebreak":
            document.add_page_break()


# ---------------------------------------------------------------- 封面与目录
def add_cover(document: Document, meta: dict) -> None:
    bar = document.add_paragraph()
    exact_spacing(bar, 3, 0, 16)
    shade_paragraph(bar, ACCENT)
    bar.add_run(" ").font.size = Pt(2)

    kicker = document.add_paragraph()
    exact_spacing(kicker, 13, 0, 8)
    run = kicker.add_run(meta["kicker"])
    style_run(run, size=10, bold=True, color=ACCENT)

    title = document.add_paragraph()
    exact_spacing(title, 36, 0, 4)
    run = title.add_run(meta["title_line1"])
    style_run(run, size=27, bold=True, color=NAVY)
    for line in meta["title_rest"]:
        run.add_break()
        run = title.add_run(line)
        style_run(run, size=27, bold=True, color=NAVY)

    subtitle = document.add_paragraph()
    exact_spacing(subtitle, 19, 2, 16)
    run = subtitle.add_run(meta["subtitle"])
    style_run(run, size=11.5, color=GRAY_MUTED)

    rule = document.add_paragraph()
    exact_spacing(rule, 6, 0, 14)
    set_paragraph_border(rule, "bottom", ACCENT, size=12, space=2)

    summary = document.add_paragraph()
    exact_spacing(summary, 18, 0, 14)
    add_inline(summary, meta["summary"], size=10)

    table_rows = meta["meta_rows"]
    for label, value in table_rows:
        paragraph = document.add_paragraph()
        exact_spacing(paragraph, 15, 3, 3)
        paragraph.paragraph_format.left_indent = Cm(3.1)
        paragraph.paragraph_format.first_line_indent = Cm(-3.1)
        paragraph.paragraph_format.tab_stops.add_tab_stop(Cm(3.1), WD_TAB_ALIGNMENT.LEFT)
        run = paragraph.add_run(label + "\t")
        style_run(run, size=9, bold=True, color=GRAY_MUTED)
        run = paragraph.add_run(value)
        style_run(run, size=9, color=GRAY_TEXT)
        set_paragraph_border(paragraph, "bottom", GRAY_LINE, size=4, space=3)

    spacer = document.add_paragraph()
    exact_spacing(spacer, 12, 0, 0)

    label = document.add_paragraph()
    exact_spacing(label, 16, 2, 4)
    run = label.add_run(meta["bullets_title"])
    style_run(run, size=10, bold=True, color=NAVY)

    add_bullets(document, [(0, item) for item in meta["bullets"]])


def add_toc(document: Document, chapters: list[dict], pages: dict[str, int] | None) -> None:
    heading = document.add_paragraph()
    heading.paragraph_format.page_break_before = True
    exact_spacing(heading, 26, 0, 18)
    run = heading.add_run("目　录")
    style_run(run, size=18, bold=True, color=NAVY)
    set_paragraph_border(heading, "bottom", ACCENT, size=14, space=8)

    for chapter in chapters:
        paragraph = document.add_paragraph()
        exact_spacing(paragraph, 20, 4, 0)
        paragraph.paragraph_format.tab_stops.add_tab_stop(
            Cm(CONTENT_WIDTH_CM), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS
        )
        run = paragraph.add_run(chapter["title"])
        style_run(run, size=10.5, bold=True, color=NAVY)
        if pages and chapter["title"] in pages:
            run = paragraph.add_run("\t" + str(pages[chapter["title"]]))
            style_run(run, size=10.5, bold=True, color=GRAY_MUTED)

        if chapter["sections"]:
            detail = " · ".join(chapter["sections"])
        elif chapter["questions"]:
            ids = [re.match(r"^(Q\d+)", item) for item in chapter["questions"]]
            numbers = [match.group(1) for match in ids if match]
            if numbers:
                detail = f"{numbers[0]}–{numbers[-1]}　共 {len(numbers)} 题"
            else:
                detail = ""
        else:
            detail = ""

        if detail:
            section_line = document.add_paragraph()
            exact_spacing(section_line, 14, 0, 5)
            section_line.paragraph_format.left_indent = Cm(0.55)
            run = section_line.add_run(detail)
            style_run(run, size=8.5, color=GRAY_MUTED)

    hint = document.add_paragraph()
    exact_spacing(hint, 14, 12, 0)
    run = hint.add_run("提示：目录页码按本机渲染结果生成，Word 中若字体统计略有差异，误差通常不超过 1 页。")
    style_run(run, size=8, color=GRAY_MUTED)


# ---------------------------------------------------------------- 组装
def split_chapters(lines: list[str]) -> list[dict]:
    """返回章节列表；跳过代码块内部以 # 开头的注释行。"""
    chapters: list[dict] = []
    current: dict | None = None
    in_code = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            if current is not None:
                current["lines"].append(line)
            continue
        if in_code:
            if current is not None:
                current["lines"].append(line)
            continue
        if stripped.startswith("# "):
            current = {"title": strip_markup(stripped[2:].strip()), "sections": [], "questions": [], "lines": [line]}
            chapters.append(current)
        elif stripped.startswith("### Q") and current is not None:
            current["questions"].append(strip_markup(stripped[4:].strip()))
            current["lines"].append(line)
        elif stripped.startswith("## ") and current is not None:
            current["sections"].append(strip_markup(stripped[3:].strip()))
            current["lines"].append(line)
        elif current is not None:
            current["lines"].append(line)
    return chapters


def build_document(md_lines: list[str], chapters: list[dict], meta: dict,
                   pages: dict[str, int] | None, out_path: Path) -> Path:
    document = Document()
    configure_styles(document)
    configure_page(document.sections[0])
    configure_header_footer(document.sections[0], meta["kicker"])

    properties = document.core_properties
    properties.title = meta["title_line1"] + " " + "".join(meta["title_rest"])
    properties.subject = meta["subtitle"]
    properties.author = meta["author"]

    add_cover(document, meta)
    add_toc(document, chapters, pages)
    render_blocks(document, md_lines)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(out_path)
    return out_path


# ---------------------------------------------------------------- 页码测量
def measure_pages(md_lines: list[str], chapters: list[dict], meta: dict) -> dict[str, int] | None:
    node = os.getenv("FP_NODE", r"D:\deepseek\resources\runtime\primary-runtime\dependencies\node\bin\node.exe")
    cli = os.getenv(
        "FP_LO_CLI",
        r"D:\deepseek\resources\app.asar.unpacked\dsh\node_modules\@deepseek-ai\libreoffice-kit\lib\cli.js",
    )
    if not Path(node).exists() or not Path(cli).exists():
        print("  · 未找到 LibreOffice Kit，目录将不显示页码")
        return None

    TMP.mkdir(parents=True, exist_ok=True)
    pages: dict[str, int] = {}
    previous_count = 0

    for index in range(len(chapters) + 1):
        body: list[str] = []
        for chapter in chapters[:index]:
            body.extend(chapter["lines"])
        candidate = TMP / f"probe-{index:02d}.docx"
        build_document(body, chapters, meta, None, candidate)

        out_dir = TMP / f"probe-{index:02d}"
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        completed = subprocess.run(
            [node, cli, "render", "--input", str(candidate), "--output-dir", str(out_dir), "--pages", "1"],
            capture_output=True, text=True, encoding="utf-8",
        )
        if completed.returncode != 0:
            print("  · 渲染失败，目录将不显示页码")
            return None
        try:
            payload = json.loads(completed.stdout.strip().splitlines()[-1])
            count = int(payload["pageCount"])
        except Exception:
            print("  · 无法解析渲染结果，目录将不显示页码")
            return None

        if index > 0:
            pages[chapters[index - 1]["title"]] = previous_count + 1
        previous_count = count

    shutil.rmtree(TMP, ignore_errors=True)
    return pages


DOCS = [
    {
        "md": SRC / "01-项目梳理.md",
        "out": ROOT / "docs" / "FactoryPilot项目梳理.docx",
        "meta": {
            "kicker": "项 目 梳 理",
            "title_line1": "FactoryPilot",
            "title_rest": ["MES 生产异常诊断", "与闭环处置 Agent"],
            "subtitle": "从业务问题到代码实现：架构、链路、取舍与边界",
            "summary": "把项目拆成四层看：业务问题、系统架构、核心执行链路、关键设计取舍。"
                       "每一处结论都对齐到仓库里的真实文件与函数，方便把「我做过」讲成「我知道它为什么这样设计」。",
            "meta_rows": [
                ("项目形态", "多服务 Agent 系统（React + Spring Boot + FastAPI + LangGraph）"),
                ("代码规模", "Python 约 3.6k 行 / Java 约 0.6k 行 / 前端约 1.2k 行"),
                ("核心能力", "并行取证、确定性统计、受控写操作、人工审批、结果验证"),
                ("文档定位", "项目梳理，配合《FactoryPilot 面试手册》使用"),
            ],
            "bullets_title": "本文包含",
            "bullets": [
                "业务背景与问题定义：为什么是「诊断 + 闭环处置」",
                "系统全景：服务边界、端口、部署形态与选型理由",
                "核心链路：16 个图节点逐段拆解与真实代码",
                "专题：LangGraph、MCP、RAG、Neo4j、A2A、Celery、SSE、安全",
                "评测：80 条回归集、真实指标与两处口径说明",
                "工程细节清单、已知限制、面试讲法与演示动线",
            ],
            "author": "Candidate",
        },
    },
    {
        "md": SRC / "02-面试手册.md",
        "out": ROOT / "docs" / "FactoryPilot面试手册.docx",
        "meta": {
            "kicker": "面 试 手 册",
            "title_line1": "FactoryPilot",
            "title_rest": ["面试题库", "与追问链"],
            "subtitle": "每题三件套：一句话回答 · 展开要点 · 追问链与兜底话术",
            "summary": "按面试官的真实提问顺序组织：先问项目是什么，再往架构、代码、取舍和边界里钻。"
                       "每题给出可以直接背的短答案，以及被追问时往哪里展开、答不上来时怎么收场。",
            "meta_rows": [
                ("题目数量", "103 题，覆盖 12 个模块"),
                ("每题结构", "一句话回答 / 展开要点 / 追问链 / 兜底话术"),
                ("使用方式", "先读第 0 章定框架，再按模块刷题，最后用附录速记卡过一遍"),
                ("配套文档", "《FactoryPilot 项目梳理》"),
            ],
            "bullets_title": "使用建议",
            "bullets": [
                "先看第 0 章：三档自我介绍与一条能复述的项目主线",
                "再刷 1–3 章：项目定位、架构、工作流，八成提问落在这里",
                "然后攻 4–9 章：数据、模型、检索、工具、安全、分布式",
                "最后背附录：数字表、反问清单、一页速记卡",
            ],
            "author": "Candidate",
        },
    },
]


def main() -> int:
    if not SRC.exists():
        print(f"缺少源稿目录：{SRC}", file=sys.stderr)
        return 1

    measure = "--no-pages" not in sys.argv
    for spec in DOCS:
        if not spec["md"].exists():
            print(f"跳过（源稿不存在）：{spec['md'].name}")
            continue
        lines = spec["md"].read_text(encoding="utf-8").splitlines()
        chapters = split_chapters(lines)
        pages = measure_pages(lines, chapters, spec["meta"]) if measure else None
        build_document(lines, chapters, spec["meta"], pages, spec["out"])
        size = spec["out"].stat().st_size / 1024
        print(f"OK  {spec['out'].name}  {size:.0f} KB  章节 {len(chapters)}  "
              f"目录页码 {'有' if pages else '无'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
