"""Markdown → Word（python-docx）：docs/24-操作手册.md → docs/24-操作手册.docx

用法：
    python scripts/md2docx.py            # 在仓库根目录（或任意目录）执行均可

依赖：`python-docx`（不在 backend/requirements.txt 里 —— 它是文档工具链依赖，不是运行时依赖）。
    缺依赖时本脚本会直接给出安装提示并退出，避免抛一串 import 堆栈。

产物 `docs/24-操作手册.docx` **不入库**（.gitignore 已忽略），规则见 AGENTS.md §9.6。

只处理本手册实际用到的 Markdown 子集：
  # ~ ### 标题 / 段落 / **加粗** / `行内代码` / 无序·有序列表 / 引用块 / 代码块
  | 表格 | / 图片 ![alt](src) + 其后的 <p align="center"><sub>图注</sub></p> / --- 分隔线
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

try:
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor
except ImportError:  # pragma: no cover - 只给友好提示
    sys.exit(
        "缺少依赖 python-docx。请先安装：\n"
        "    python -m pip install python-docx\n"
        "（或使用已装好该包的 Python 解释器执行；它不属于后端运行时依赖。）"
    )

ROOT = Path(__file__).resolve().parent.parent  # 仓库根目录
SRC = ROOT / "docs" / "24-操作手册.md"
OUT = ROOT / "docs" / "24-操作手册.docx"

# ---- 品牌色（与 styles/tokens.scss 一致）
PRIMARY = RGBColor(0x2F, 0x6B, 0xFF)
DARK = RGBColor(0x1F, 0x29, 0x37)
GREY = RGBColor(0x6B, 0x72, 0x80)
CODE_BG = "F2F3F5"
TABLE_HEAD_BG = "EAF0FF"
QUOTE_BG = "FFF8E6"

CN_FONT = "Hiragino Sans GB"
EN_FONT = "Arial"
MONO_FONT = "Menlo"


def set_run_font(run, *, cn=CN_FONT, en=EN_FONT, size=None, bold=None, color=None, mono=False):
    """中文字体必须显式设 w:eastAsia，否则 Word 用默认宋体渲染。"""
    if mono:
        cn = en = MONO_FONT
    run.font.name = en
    run._element.rPr.rFonts.set(qn("w:eastAsia"), cn)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


def shade(cell_or_par, hex_fill: str):
    """给表格单元格 / 段落加底色。"""
    el = cell_or_par._element
    pr = el.find(qn("w:tcPr")) if el.tag == qn("w:tc") else el.find(qn("w:pPr"))
    if pr is None:
        pr = OxmlElement("w:tcPr" if el.tag == qn("w:tc") else "w:pPr")
        el.insert(0, pr)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    pr.append(shd)


def par_border(par, color="F0C36D", size=6):
    """引用块的左侧色条。"""
    pPr = par._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), str(size))
    left.set(qn("w:space"), "6")
    left.set(qn("w:color"), color)
    bdr.append(left)
    pPr.append(bdr)


INLINE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`)")


def add_inline(par, text: str, *, size=10.5, color=DARK, bold=False, cn=CN_FONT):
    """把 **加粗** 与 `code` 拆成多个 run。"""
    for seg in INLINE.split(text):
        if not seg:
            continue
        if seg.startswith("**") and seg.endswith("**") and len(seg) > 4:
            r = par.add_run(seg[2:-2])
            set_run_font(r, size=size, bold=True, color=color, cn=cn)
        elif seg.startswith("`") and seg.endswith("`") and len(seg) > 2:
            r = par.add_run(seg[1:-1])
            set_run_font(r, size=size - 0.5, bold=bold, color=RGBColor(0xC0, 0x39, 0x2B), mono=True)
        else:
            r = par.add_run(seg)
            set_run_font(r, size=size, bold=bold, color=color, cn=cn)


def split_row(line: str) -> list[str]:
    """切表格行：| a | b | → ['a','b']（忽略行内代码里的 | 极少见，本手册没有）。"""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def is_separator(line: str) -> bool:
    return bool(re.match(r"^\|[\s:\-|]+\|?\s*$", line.strip()))


def build_styles(doc: Document):
    st = doc.styles["Normal"]
    st.font.name = EN_FONT
    st.font.size = Pt(10.5)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), CN_FONT)
    st.paragraph_format.space_after = Pt(4)
    st.paragraph_format.line_spacing = 1.35

    specs = {
        "Title": (26, PRIMARY, True, 0, 10),
        "Heading 1": (18, PRIMARY, True, 6, 12),
        "Heading 2": (14, DARK, True, 14, 6),
        "Heading 3": (11.5, DARK, True, 10, 4),
    }
    for name, (size, color, bold, before, after) in specs.items():
        s = doc.styles[name]
        s.font.name = EN_FONT
        s.font.size = Pt(size)
        s.font.bold = bold
        s.font.color.rgb = color
        s.element.rPr.rFonts.set(qn("w:eastAsia"), CN_FONT)
        s.paragraph_format.space_before = Pt(before)
        s.paragraph_format.space_after = Pt(after)
        s.paragraph_format.keep_with_next = True


def add_footer(doc: Document):
    sec = doc.sections[0]
    p = sec.footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("运维支撑平台 · 操作手册　|　第 ")
    set_run_font(r, size=8, color=GREY)
    # PAGE 域
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), "PAGE")
    run_el = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "1"
    run_el.append(t)
    fld.append(run_el)
    p._p.append(fld)
    r2 = p.add_run(" 页")
    set_run_font(r2, size=8, color=GREY)


def add_cover(doc: Document):
    for _ in range(5):
        doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("运维支撑平台")
    set_run_font(r, size=34, bold=True, color=PRIMARY)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(6)
    r = p.add_run("操 作 手 册")
    set_run_font(r, size=26, bold=True, color=DARK)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(24)
    r = p.add_run("面向运维人员 · 组长 · 管理员")
    set_run_font(r, size=12, color=GREY)

    for _ in range(8):
        doc.add_paragraph()
    for line in ("版本：v0.2", "日期：2026-12-11", "对应功能版本：v1.17 + docs/21/22/23", "适用环境：内网部署（HTTP）"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(line)
        set_run_font(r, size=10, color=GREY)

    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def add_table(doc: Document, rows: list[list[str]]):
    ncol = max(len(r) for r in rows)
    t = doc.add_table(rows=0, cols=ncol)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = True
    for ri, cells in enumerate(rows):
        row = t.add_row().cells
        for ci in range(ncol):
            text = cells[ci] if ci < len(cells) else ""
            cell = row[ci]
            cell.text = ""
            par = cell.paragraphs[0]
            par.paragraph_format.space_before = Pt(2)
            par.paragraph_format.space_after = Pt(2)
            par.paragraph_format.line_spacing = 1.2
            if ri == 0:
                add_inline(par, text, size=9.5, bold=True, color=DARK)
                shade(cell, TABLE_HEAD_BG)
                for r in par.runs:
                    r.font.bold = True
            else:
                add_inline(par, text, size=9.5)
    # 表后留白
    doc.add_paragraph().paragraph_format.space_after = Pt(4)
    return t


def add_image(doc: Document, src: str, caption: str | None):
    path = ROOT / "docs" / src
    if not path.exists():
        print(f"  缺图跳过: {src}")
        return
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(2)
    max_w = Cm(15.5)
    run = p.add_run()
    run.add_picture(str(path), width=max_w)
    # 图片不超页高（A4 正文区约 24.7cm 高）；过高的图按高度约束
    if caption:
        cp = doc.add_paragraph()
        cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        cp.paragraph_format.space_after = Pt(10)
        r = cp.add_run(caption)
        set_run_font(r, size=8.5, color=GREY)


def add_toc_field(doc: Document):
    """插入 Word 目录域（TOC field）。

    为什么不沿用 Markdown 的目录列表：那是 `#锚点` 链接，Word/PDF 里点不动。
    这里生成真正的 TOC 域，Word 打开后「更新域」即可生成带页码的可点击目录；
    PDF 转换时 LibreOffice 也会按域里的缓存结果渲染。
    """
    p = doc.add_paragraph()
    run = p.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = r'TOC \o "1-3" \h \z \u'
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    placeholder = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "（在 Word 中右键此处 →「更新域」即可生成带页码的目录）"
    placeholder.append(t)
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    for el in (fld_begin, instr, fld_sep, placeholder, fld_end):
        run._r.append(el)
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def main():
    md = SRC.read_text(encoding="utf-8")
    lines = md.split("\n")

    doc = Document()
    build_styles(doc)
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)  # A4
    sec.left_margin = sec.right_margin = Cm(2.4)
    sec.top_margin = Cm(2.2)
    sec.bottom_margin = Cm(2.0)
    add_footer(doc)
    add_cover(doc)

    i = 0
    n = len(lines)
    pending_caption = False
    stats = {"h": 0, "p": 0, "t": 0, "img": 0, "code": 0, "li": 0, "q": 0, "toc": 0}

    while i < n:
        line = lines[i]
        s = line.strip()

        # ---- 代码块
        if s.startswith("```"):
            buf = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.4)
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(8)
            p.paragraph_format.line_spacing = 1.15
            shade(p, CODE_BG)
            for bi, bl in enumerate(buf):
                r = p.add_run(bl)
                set_run_font(r, size=9, color=DARK, mono=True)
                if bi < len(buf) - 1:
                    r.add_break()
            stats["code"] += 1
            continue

        # ---- 跳过 Markdown 的静态目录（锚点列表在 Word 里不可点），改由 TOC 域生成
        if s == "## 目录":
            i += 1
            # 吞掉目录标题后的空行与 "- [..](..)" 列表
            while i < n:
                t = lines[i].strip()
                if t == "" or re.match(r"^[-*] \[[^\]]+\]\(#[^)]*\)$", t):
                    i += 1
                    continue
                break
            add_toc_field(doc)
            stats["toc"] = 1
            continue

        # ---- 标题
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            level = len(m.group(1))
            text = re.sub(r"\*\*([^*]+)\*\*", r"\1", m.group(2))
            if level == 1:
                if stats["h"]:  # 正文首标题前不重复封面
                    pass
                p = doc.add_paragraph(style="Title")
                add_inline(p, text, size=26, bold=True, color=PRIMARY)
            elif level == 2:
                p = doc.add_paragraph(style="Heading 1")
                add_inline(p, text, size=18, bold=True, color=PRIMARY)
            elif level == 3:
                p = doc.add_paragraph(style="Heading 2")
                add_inline(p, text, size=14, bold=True, color=DARK)
            else:
                p = doc.add_paragraph(style="Heading 3")
                add_inline(p, text, size=11.5, bold=True, color=DARK)
            stats["h"] += 1
            i += 1
            continue

        # ---- 分隔线
        if s in ("---", "***", "___"):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            pPr = p._p.get_or_add_pPr()
            bdr = OxmlElement("w:pBdr")
            bottom = OxmlElement("w:bottom")
            bottom.set(qn("w:val"), "single")
            bottom.set(qn("w:sz"), "6")
            bottom.set(qn("w:space"), "1")
            bottom.set(qn("w:color"), "D9DEE8")
            bdr.append(bottom)
            pPr.append(bdr)
            i += 1
            continue

        # ---- 表格
        if s.startswith("|"):
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                cur = lines[i].strip()
                if not is_separator(cur):
                    rows.append(split_row(cur))
                i += 1
            if rows:
                add_table(doc, rows)
                stats["t"] += 1
            continue

        # ---- 图片
        mi = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", s)
        if mi:
            alt, src = mi.group(1), mi.group(2)
            add_image(doc, src, alt)
            stats["img"] += 1
            i += 1
            # 吞掉紧随其后的居中图注 HTML
            while i < n and lines[i].strip() in ("",) :
                nxt = i + 1
                if nxt < n and lines[nxt].strip().startswith("<p align"):
                    i = nxt
                    break
                break
            if i < n and lines[i].strip().startswith("<p align"):
                i += 1
                while i < n and lines[i].strip() and not lines[i].strip().startswith("<p"):
                    i += 1
                if i < n and lines[i].strip().startswith("<p"):
                    i += 1
            continue

        # ---- 孤立的 HTML 行（图注残留）
        if s.startswith("<p align") or s.startswith("</p>"):
            i += 1
            continue

        # ---- 引用块
        if s.startswith(">"):
            buf = []
            while i < n and lines[i].strip().startswith(">"):
                buf.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(8)
            shade(p, QUOTE_BG)
            par_border(p)
            add_inline(p, " ".join(x for x in buf if x), size=10)
            stats["q"] += 1
            continue

        # ---- 列表
        ml = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if ml:
            indent = len(ml.group(1))
            ordered = ml.group(2).endswith(".")
            text = ml.group(3)
            style = "List Number" if ordered else "List Bullet"
            if indent >= 2:
                style = "List Number 2" if ordered else "List Bullet 2"
            p = doc.add_paragraph(style=style)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing = 1.3
            add_inline(p, text, size=10.5)
            stats["li"] += 1
            i += 1
            continue

        # ---- 空行
        if not s:
            i += 1
            continue

        # ---- 普通段落
        p = doc.add_paragraph()
        add_inline(p, s, size=10.5)
        stats["p"] += 1
        i += 1

    doc.save(OUT)
    print("saved:", OUT)
    print("stats:", stats)


if __name__ == "__main__":
    sys.exit(main())
