# -*- coding: utf-8 -*-
"""将实验报告.md 转换为带中文字体格式的 Word 文档。"""
import re
from pathlib import Path

from docx import Document
from docx.shared import Pt, RGBColor, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

SRC = Path(__file__).parent / "实验报告.md"
OUT = Path.home() / "Desktop" / "实验报告.docx"

doc = Document()

# 页面基础样式
normal = doc.styles["Normal"]
normal.font.name = "宋体"
normal.font.size = Pt(12)
normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")


def set_run_font(run, name_ascii="Times New Roman", name_east="宋体", size=None,
                 bold=None, color=None, italic=None):
    run.font.name = name_ascii
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name_east)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = RGBColor(*color)
    if italic is not None:
        run.font.italic = italic


def shade_paragraph(paragraph, fill="F2F2F2"):
    pPr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    pPr.append(shd)


def add_inline_runs(paragraph, text, base_size=12, base_bold=False):
    """解析 **bold**、`code`、*italic* 内联标记。"""
    token_re = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\*[^*]+\*)")
    pos = 0
    for m in token_re.finditer(text):
        if m.start() > pos:
            run = paragraph.add_run(text[pos:m.start()])
            set_run_font(run, size=base_size, bold=base_bold)
        token = m.group(0)
        if token.startswith("**") and token.endswith("**"):
            run = paragraph.add_run(token[2:-2])
            set_run_font(run, size=base_size, bold=True)
        elif token.startswith("`") and token.endswith("`"):
            run = paragraph.add_run(token[1:-1])
            set_run_font(run, name_ascii="Consolas", name_east="宋体",
                         size=base_size - 1, bold=base_bold, color=(0xC0, 0x39, 0x2B))
        else:
            run = paragraph.add_run(token[1:-1])
            set_run_font(run, size=base_size, bold=base_bold, italic=True)
        pos = m.end()
    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        set_run_font(run, size=base_size, bold=base_bold)


def add_heading(text, level):
    sizes = {1: 16, 2: 14, 3: 12}
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12 if level == 1 else 8)
    p.paragraph_format.space_after = Pt(6)
    run = p.add_run(text)
    set_run_font(run, name_ascii="Arial", name_east="黑体",
                 size=sizes.get(level, 12), bold=True)
    return p


def add_code_block(code_lines):
    for i, line in enumerate(code_lines):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.left_indent = Inches(0.2)
        shade_paragraph(p, "F2F2F2")
        run = p.add_run(line if line else " ")
        set_run_font(run, name_ascii="Consolas", name_east="宋体", size=9)


def add_table(rows):
    # rows: list of list of cell strings
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for r, row in enumerate(rows):
        for c, cell_text in enumerate(row):
            cell = table.cell(r, c)
            cell.text = ""
            p = cell.paragraphs[0]
            add_inline_runs(p, cell_text.strip(), base_size=10.5,
                            base_bold=(r == 0))
    # 表头底纹
    for c in range(len(rows[0])):
        shade_paragraph(table.rows[0].cells[c].paragraphs[0], "DDEBF7")


lines = SRC.read_text(encoding="utf-8").splitlines()

i = 0
n = len(lines)
first_h1 = True
while i < n:
    line = lines[i]

    # 代码块
    if line.strip().startswith("```"):
        lang = line.strip()[3:].strip()
        i += 1
        block = []
        while i < n and not lines[i].strip().startswith("```"):
            block.append(lines[i])
            i += 1
        i += 1  # skip closing ```
        add_code_block(block)
        continue

    # 水平线
    if re.fullmatch(r"\s*-{3,}\s*", line):
        i += 1
        continue

    # 表格：下一行是 |---| 分隔符
    if i + 1 < n and "|" in line and re.fullmatch(r"\s*\|?[\s:\-|]+\|?\s*", lines[i + 1]) and "-" in lines[i + 1]:
        header = [c.strip() for c in line.strip().strip("|").split("|")]
        i += 2
        rows = [header]
        while i < n and "|" in lines[i] and lines[i].strip():
            rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
            i += 1
        add_table(rows)
        doc.add_paragraph().paragraph_format.space_after = Pt(2)
        continue

    # 标题
    m = re.match(r"^(#{1,4})\s+(.*)$", line)
    if m:
        level = len(m.group(1))
        text = m.group(2).strip()
        if level == 1:
            # 主标题
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(12)
            run = p.add_run(text)
            set_run_font(run, name_ascii="Arial", name_east="黑体",
                         size=22, bold=True)
        else:
            add_heading(text, level)
        i += 1
        continue

    # 引用块
    if line.startswith(">"):
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Inches(0.3)
        add_inline_runs(p, line.lstrip("> "), base_size=11)
        i += 1
        continue

    # 列表
    m = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
    if m:
        text = m.group(3)
        p = doc.add_paragraph(style="List Bullet" if m.group(2) in "-*" else "List Number")
        p.paragraph_format.space_after = Pt(2)
        add_inline_runs(p, text, base_size=12)
        i += 1
        continue

    # 空行
    if not line.strip():
        i += 1
        continue

    # 普通段落
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.first_line_indent = Pt(24)  # 首行缩进两字符
    add_inline_runs(p, line.strip(), base_size=12)
    i += 1

OUT.parent.mkdir(parents=True, exist_ok=True)
doc.save(str(OUT))
print("已导出:", OUT)
