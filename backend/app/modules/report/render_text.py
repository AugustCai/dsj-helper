"""Markdown → 纯文本（docs/27 §6.4.1）——「整篇复制」的服务端唯一实现。

**为什么不在前端转**：
1. 前端 `ReportView.vue` 里那份 `simpleMarkdown()` 是**渲染 HTML** 用的，
   不是转文本用的；两者规则不同（表格在 HTML 里是 `<table>`，在纯文本里是 `a | b | c`）；
2. 纯文本转换要处理表格对齐、粗体、标题层级、列表缩进、空行压缩，
   如果放前端，复制、导出、AI 摘要会各写一份，必然不一致。

**用户已定的复制范围**：只复制**正文**，不含「姓名 · 周次 · 生成时间」页脚、不含水印。
（页脚本来就不在 `content_md` 里，是渲染壳层加的——所以本函数天然只处理正文。）

## 转换规则（都有测试）

| Markdown | 纯文本 |
|----------|--------|
| `# 周报` / `## 本周完成工作` | `周报` / `本周完成工作`（去 `#`，保留换行与空行） |
| `**工作周报日期：** 十二月…` | `工作周报日期：十二月…` |
| 表格行（竖线分隔） | 每行 `分类 | 任务`（**丢掉** `---` 分隔行；单元格已去内联符号） |
| `- 列表` / `1. 列表` | `· 列表` / `1. 列表` |
| `> 引用` | 去掉 `>` 保留文字 |
| `---` 分隔线 | 直接删除 |
| `（待填写）` / `无` | **原样保留**（如实复制，粘出去的人能看出少了一节） |
"""
from __future__ import annotations

import re

_LIST_RE = re.compile(r"^(\s*)[-*+]\s+")
_OL_RE = re.compile(r"^(\s*)(\d+)\.\s+")
_HR_RE = re.compile(r"^\s*([-*_])\s*(?:\1\s*){2,}$")
_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]*)\)")
_CODE_FENCE_RE = re.compile(r"^\s*```")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
# **粗体** / __粗体__ / ~~删除线~~
_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
# ⚠️ **下划线斜体必须严格限定边界、且必须排在 `__粗体__` 之前**：
# 1. `_foo_` 是斜体，但 `ods_order` / `dwd_order_daily` 里的下划线是标识符的一部分，**绝不能删**
#    （真实踩到：纯文本里 `ods_order` 变成了 `odsorder`）；
# 2. 若先跑 `_BOLD_RE`，它会把 `_词_` 当成 `__…__` 粗体匹配掉（`^_` 被当开界）；
#    所以这里先按最严格边界处理 `_斜体_`，剩下的 `__粗体__` 才交给 `_BOLD_RE`。
# 规则：开 `_` 前是**行首或空白**，闭 `_` 后是**行尾或空白/中文标点**；
#       内容里不允许再出现 `_`（否则 `a_b_c` 会被吃掉）。
# 注：`\s` 在 Python 里**能匹配中文全角空格**，但不匹配"紧邻中文"——那种情况本来就该保留
#     （`_强调_开头` 更像标识符的一部分，且真实周报文本里极少出现无空格的下划线斜体）。
_UNDERSCORE_ITALIC_RE = re.compile(
    r"(^|\s)_([^\s_]+)_(?=\s|$|[\u3000-\u303f\uff00-\uffef])"
)
# 星号斜体（`*foo*`）不会有标识符歧义，按常规处理
_STAR_ITALIC_RE = re.compile(r"(?<![\*])\*(?!\s|\*)(.+?)(?<!\s|\*)\*(?![\*])")


def _strip_inline(text: str) -> str:
    """去掉行内 Markdown 符号（保留文字与 HTML 实体原文）。"""
    s = text
    s = _IMG_RE.sub(lambda m: m.group(1) or "图片", s)
    s = _LINK_RE.sub(lambda m: f"{m.group(1)}（{m.group(2)}）" if m.group(2) else m.group(1), s)
    s = _INLINE_CODE_RE.sub(r"\1", s)
    # 顺序很重要：先 `_斜体_`（严格边界），再 `__粗体__` / `**粗体**`，最后 `*斜体*`
    s = _UNDERSCORE_ITALIC_RE.sub(r"\1\2", s)
    s = _BOLD_RE.sub(r"\2", s)
    s = _STRIKE_RE.sub(r"\1", s)
    s = _STAR_ITALIC_RE.sub(r"\1", s)    # `**工作周报日期：** 12-07` → 粗体去掉后残留「： 」的空格，收紧中文标点后的空格
    s = re.sub(r"([：；，。、！？])\s+", r"\1", s)
    return s.strip()


def _split_table_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [c.strip() for c in body.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _split_table_row(line)
    if not cells:
        return False
    return all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells)


def markdown_to_plain(md: str) -> str:
    """Markdown → 纯文本（用于剪贴板复制 / 导出 txt）。"""
    text = (md or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return ""

    out: list[str] = []
    in_code = False
    prev_blank = True

    for raw in text.split("\n"):
        line = raw.rstrip()

        # ---- 代码块：原样保留 ----
        if _CODE_FENCE_RE.match(line):
            in_code = not in_code
            continue
        if in_code:
            out.append(line)
            prev_blank = False
            continue

        # ---- 分隔线：删掉 ----
        if _HR_RE.match(line):
            continue

        # ---- 空行：压缩连续空行 ----
        if not line.strip():
            if not prev_blank:
                out.append("")
            prev_blank = True
            continue

        # ---- 标题 ----
        h = re.match(r"^(#{1,6})\s+(\*\s*)?(.*)$", line)
        if h:
            # `## *本周工作中遇到的难题与痛点` → 纯文本里不该出现 `*`（它是"必填"标记，不是内容）
            title = _strip_inline(h.group(3))
            out.append(title)
            prev_blank = False
            continue

        # ---- 表格 ----
        if line.lstrip().startswith("|"):
            if _is_table_separator(line):
                continue
            cells = [_strip_inline(c) for c in _split_table_row(line)]
            out.append(" | ".join(c for c in cells))
            prev_blank = False
            continue

        # ---- 引用 ----
        if line.lstrip().startswith(">"):
            quote = line.lstrip()[1:].lstrip(" ")
            q = _strip_inline(quote)
            if q:
                out.append(q)
                prev_blank = False
            continue

        # ---- 有序列表 ----
        om = _OL_RE.match(line)
        if om:
            indent = " " * len(om.group(1))
            out.append(f"{indent}{om.group(2)}. {_strip_inline(line[om.end():])}")
            prev_blank = False
            continue

        # ---- 无序列表 ----
        lm = _LIST_RE.match(line)
        if lm:
            indent = " " * len(lm.group(1))
            out.append(f"{indent}· {_strip_inline(line[lm.end():])}")
            prev_blank = False
            continue

        out.append(_strip_inline(line))
        prev_blank = False

    # 去掉首尾空行
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


__all__ = ["markdown_to_plain"]
