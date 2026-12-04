"""Markdown → 安全 HTML 渲染（任务分享页 / 报告导出 / 预览使用）。

**为什么自己实现**：环境里没有安装 `markdown`（不能 pip install），且分享页要求
"禁止原始 HTML + 渲染时脱敏"。因此这里实现一个够用的渲染器：

- 支持：ATX 标题、段落、粗体/斜体/行内代码、代码块（``` 围栏）、表格（GFM）、
  有序/无序列表、任务清单、引用、分隔线、图片、链接、自动链接、硬换行。
- 输出前对**所有文本做 HTML 转义**；原始 HTML 一律转义为文本（不允许注入）。
- 链接/图片只允许 `http(s)://`、站内相对路径 `/api/v1/files/...`、`data:image/*`，其余丢弃（返回纯文本）。
- 可选 `mask_sensitive=True`：渲染前对 Markdown 源文本做脱敏（IP:PORT / password=xxx / jdbc: / 手机号 / 邮箱）。

若后续安装了 `markdown` 库，可通过 `render_markdown(..., prefer_lib=True)` 走库渲染（同样先转义原始 HTML）。
"""
from __future__ import annotations

import html
import re
from typing import Any

try:  # pragma: no cover - 环境未安装 markdown
    import markdown as _markdown_lib  # type: ignore

    HAS_MARKDOWN_LIB = True
except Exception:  # noqa: BLE001
    _markdown_lib = None
    HAS_MARKDOWN_LIB = False


# ====================================================================== 脱敏
MASK = "***"

# 顺序重要：先长模式（jdbc / 完整 URL）再短模式（IP / 手机 / 邮箱）
_MASK_RULES: list[tuple[str, str]] = [
    # jdbc:mysql://user:pass@host:port/db 整段
    (r"jdbc:[A-Za-z0-9_\-]+://[^\s'\"`）)，。；;]+", MASK),
    # 带凭据的 URL： 协议://user:pass@host
    (r"([A-Za-z][A-Za-z0-9+.\-]*://)[^\s/@'\"]+:[^\s/@'\"]+@", r"\1" + MASK + "@"),
    # password=xxx / pwd: xxx / passwd xxx / secret=xxx / token=xxx
    (
        r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?key|token|passcode)\s*[:=：]\s*[^\s,;'\"]+",
        lambda m: f"{m.group(1)}={MASK}",
    ),
    # IP:PORT（IPv4）
    (r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b", MASK),
    # 邮箱
    (r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b", MASK),
    # 手机号（中国大陆）
    (r"(?<!\d)1[3-9]\d{9}(?!\d)", MASK),
    # 身份证
    (r"(?<!\d)\d{17}[\dXx](?!\d)", MASK),
]


def mask_sensitive_text(text: str, extra_patterns: list[str] | None = None) -> str:
    """对文本做敏感信息脱敏（分享页默认开启，不修改原文，只作用于渲染副本）。"""
    if not text:
        return text
    out = text
    for pattern, repl in _MASK_RULES:
        out = re.sub(pattern, repl, out)
    for pat in extra_patterns or []:
        try:
            out = re.sub(pat, MASK, out)
        except re.error:  # pragma: no cover - 非法正则忽略
            continue
    return out


def detect_sensitive(text: str) -> list[str]:
    """返回命中的敏感信息类型（审计/提示用，不返回命中内容）。"""
    found: list[str] = []
    labels = ["jdbc连接串", "带凭据URL", "口令字段", "IP地址", "邮箱", "手机号", "身份证"]
    for (pattern, _repl), label in zip(_MASK_RULES, labels):
        try:
            if re.search(pattern, text or ""):
                found.append(label)
        except re.error:  # pragma: no cover
            continue
    return found


# ====================================================================== URL 安全
_SAFE_URL_RE = re.compile(r"^(https?://|/|#|data:image/(png|jpe?g|gif|webp|svg\+xml);base64,)", re.I)
_DANGEROUS = re.compile(r"^(javascript|data:text|vbscript|file)\s*:", re.I)


def safe_url(url: str) -> str | None:
    u = (url or "").strip()
    if not u:
        return None
    if _DANGEROUS.match(u):
        return None
    if not _SAFE_URL_RE.match(u):
        return None
    return u


# ====================================================================== 行内渲染
_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"([^\"]*)\")?\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"([^\"]*)\")?\)")
_AUTOLINK_RAW_RE = re.compile(r"<(https?://[^>\s]+)>")  # Markdown 语法 <http://x>
_AUTOLINK_BARE_RE = re.compile(r"(?:https?://)[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")  # 裸 URL（最后一步才渲染）
_BOLD_RE = re.compile(r"\*\*(?=\S)([^<>\x00*]+?)(?<=\S)\*\*|__(?=\S)([^<>\x00_]+?)(?<=\S)__")
_ITALIC_RE = re.compile(
    r"(?<![*\w])(?<![*]\*)\*(?!\*)(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)"  # *斜体*（不吞掉 *** / **）
    r"|(?<![\w])_(?=_)(?=\S)([^_\n]+?)(?<=\S)_(?!_)(?![\w])"  # _斜体_
)
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_TAG_RE = re.compile(r"<[^>]+>")  # 已生成的安全标签（用于跳过自动链接）


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def render_inline(text: str) -> str:
    """行内渲染（安全）：原始 HTML 先转义，**强调/链接一律只作用于已转义文本**，
    因此脱敏用 `***`、字面量 `*`、换行都不会破坏标签结构。

    顺序：占位保护代码片段 → 整段转义 → 图片/链接 → 删除线 → 粗体 → 斜体 → 裸 URL 自动链接。
    """
    if not text:
        return ""
    placeholders: list[str] = []

    def _code(m: re.Match[str]) -> str:
        # 代码片段单独转义后占位；占位符形如 \x00N\x00，转义不会影响它
        placeholders.append(f"<code>{_esc(m.group(1))}</code>")
        return f"\x00{len(placeholders) - 1}\x00"

    work = _CODE_SPAN_RE.sub(_code, text)
    work = _esc(work)  # 此后 work 中不含任何未转义的标记字符

    work = _render_links_after_escape(text, work)
    work = _STRIKE_RE.sub(r"<del>\1</del>", work)
    work = _BOLD_RE.sub(lambda m: f"<strong>{_unwrap(m.group(1), m.group(2))}</strong>", work)
    work = _ITALIC_RE.sub(lambda m: f"<em>{_unwrap(m.group(1), m.group(2))}</em>", work)
    for i, snippet in enumerate(placeholders):
        work = work.replace(f"\x00{i}\x00", snippet)
    return work


def _render_links_after_escape(source: str, escaped: str) -> str:
    """链接/图片必须在**转义后**的文本上生成标签，但 URL 需要从原文取（避免 &amp; 判断失败）。

    做法：在转义文本上定位 `![alt](url)` / `[label](url)`，用原文中相同序号的匹配取 URL。
    两侧匹配数量不一致时（原文含被转义的方括号等）退化为：直接用转义文本里的 URL 再 `html.unescape`。
    """
    src_imgs = list(_IMAGE_RE.finditer(source))
    src_links = list(_LINK_RE.finditer(source))

    def _image(m: re.Match[str]) -> str:
        idx = _counter_imgs[0]
        _counter_imgs[0] += 1
        raw_url = src_imgs[idx].group(2) if idx < len(src_imgs) else html.unescape(m.group(2))
        url = safe_url(raw_url)
        if not url:
            return m.group(1)
        return f'<img src="{_esc(url)}" alt="{m.group(1)}" loading="lazy" />'

    def _link(m: re.Match[str]) -> str:
        idx = _counter_links[0]
        _counter_links[0] += 1
        raw_url = src_links[idx].group(2) if idx < len(src_links) else html.unescape(m.group(2))
        url = safe_url(raw_url)
        if not url:
            return m.group(1)
        return f'<a href="{_esc(url)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>'

    _counter_imgs = [0]
    _counter_links = [0]
    out = _IMAGE_RE.sub(_image, escaped)
    out = _LINK_RE.sub(_link, out)
    # Markdown 语法 <http://x>：转义后是 &lt;http://x&gt;
    out = re.sub(r"&lt;(https?://[^&]+?)&gt;", lambda m: _link_plain(m.group(1)), out)
    # 裸 URL（不吞掉已生成标签里的 href/src）：单遍扫描，只对标签外的片段做自动链接
    return _autolink_bare(out)


def _autolink_bare(html_text: str) -> str:
    out: list[str] = []
    pos = 0
    for tag in _TAG_RE.finditer(html_text):
        out.append(_AUTOLINK_BARE_RE.sub(_bare_url, html_text[pos : tag.start()]))
        out.append(tag.group(0))
        pos = tag.end()
    out.append(_AUTOLINK_BARE_RE.sub(_bare_url, html_text[pos:]))
    return "".join(out)


def _bare_url(m: re.Match[str]) -> str:
    """裸 URL 自动链接：去掉尾随标点后生成 <a>。"""
    raw = m.group(0)
    url = raw.rstrip(".,;:!?)'\"]")
    tail = raw[len(url):]
    safe = safe_url(url)
    if not safe:
        return raw
    return f'<a href="{_esc(safe)}" target="_blank" rel="noopener noreferrer">{_esc(url)}</a>{tail}'


def _strip_tags(html_text: str) -> str:
    """去掉已生成的安全标签，只留文本（`***` 脱敏标记跨标签时用它兜底）。"""
    return _TAG_RE.sub("", html_text)


def _unwrap(*groups: str | None) -> str:
    for g in groups:
        if g:
            if "<" in g:  # 标记横跨了之前生成的标签 → 去掉标签再包裹
                return _strip_tags(g)
            return g
    return ""


def _link_plain(url: str) -> str:
    safe = safe_url(url)
    if not safe:
        return _esc(url)
    return f'<a href="{_esc(safe)}" target="_blank" rel="noopener noreferrer">{_esc(url)}</a>'


# ====================================================================== 块级渲染
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)\s*([A-Za-z0-9_+\-.]*)\s*$")
_HR_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(.*)$")
_TASK_ITEM_RE = re.compile(r"^\[([ xX])\]\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_YAML_RE = re.compile(r"^---\s*$")


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _align_of(cell: str) -> str:
    c = cell.strip()
    if c.startswith(":") and c.endswith(":"):
        return "center"
    if c.startswith(":"):
        return "left"
    if c.endswith(":"):
        return "right"
    return ""


def _render_table(lines: list[str]) -> str:
    header = _split_row(lines[0])
    aligns = [_align_of(c) for c in _split_row(lines[1])] if len(lines) > 1 else []
    body = lines[2:]
    out = ['<table class="md-table"><thead><tr>']
    for i, cell in enumerate(header):
        align = aligns[i] if i < len(aligns) else ""
        style = f' style="text-align:{align}"' if align else ""
        out.append(f"<th{style}>{render_inline(cell)}</th>")
    out.append("</tr></thead><tbody>")
    for row in body:
        cells = _split_row(row)
        out.append("<tr>")
        for i in range(len(header)):
            cell = cells[i] if i < len(cells) else ""
            align = aligns[i] if i < len(aligns) else ""
            style = f' style="text-align:{align}"' if align else ""
            out.append(f"<td{style}>{render_inline(cell)}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _render_list(lines: list[str]) -> str:
    """渲染一段列表行（允许 - / * / + 与 1. 混排，最多两层缩进）。"""
    out: list[str] = []
    stack: list[str] = []  # 当前打开的标签：ul / ol
    for raw in lines:
        m_ul = _UL_RE.match(raw)
        m_ol = _OL_RE.match(raw)
        indent = len(raw) - len(raw.lstrip(" "))
        depth = 0 if indent < 2 else 1
        if m_ul:
            content = m_ul.group(2)
            tag = "ul"
        elif m_ol:
            content = m_ol.group(3)
            tag = "ol"
        else:
            continue
        # 关闭多余层级
        while len(stack) > depth + 1:
            out.append(f"</li></{stack.pop()}>")
        if len(stack) == depth + 1 and stack[depth] != tag:
            out.append(f"</li></{stack.pop()}>")
        if len(stack) < depth + 1:
            if stack:
                out.append("<li>")
            out.append(f"<{tag}>")
            stack.append(tag)
        else:
            out.append("</li>")
        task = _TASK_ITEM_RE.match(content)
        if task:
            checked = task.group(1).lower() == "x"
            box = '<input type="checkbox" disabled' + (" checked" if checked else "") + " /> "
            out.append(f'<li class="task-item">{box}{render_inline(task.group(2))}')
        else:
            out.append(f"<li>{render_inline(content)}")
    while stack:
        out.append(f"</li></{stack.pop()}>")
    return "".join(out)


def _is_table_start(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines):
        return False
    first, second = lines[i], lines[i + 1]
    if "|" not in first:
        return False
    return bool(_TABLE_SEP_RE.match(second)) and "-" in second


def _render_blocks(lines: list[str]) -> str:
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 代码块
        m = _FENCE_RE.match(line)
        if m:
            fence = m.group(1)
            lang = m.group(2)
            i += 1
            buf: list[str] = []
            while i < n and not lines[i].strip().startswith(fence):
                buf.append(lines[i])
                i += 1
            i += 1  # 跳过结束围栏
            cls = f' class="language-{_esc(lang)}"' if lang else ""
            out.append(f"<pre><code{cls}>{_esc(chr(10).join(buf))}</code></pre>")
            continue

        # 标题
        m = _HEADING_RE.match(stripped)
        if m:
            level = len(m.group(1))
            text = m.group(2).strip().rstrip("#").strip()
            anchor = re.sub(r"[^\w\u4e00-\u9fa5]+", "-", text).strip("-")[:60]
            out.append(f'<h{level} id="{_esc(anchor)}">{render_inline(text)}</h{level}>')
            i += 1
            continue

        # 分隔线
        if _HR_RE.match(stripped):
            out.append("<hr />")
            i += 1
            continue

        # 表格
        if _is_table_start(lines, i):
            j = i
            tbl: list[str] = []
            while j < n and "|" in lines[j] and lines[j].strip():
                tbl.append(lines[j])
                j += 1
            out.append(_render_table(tbl))
            i = j
            continue

        # 引用
        if _QUOTE_RE.match(line):
            buf = []
            while i < n and _QUOTE_RE.match(lines[i]):
                buf.append(_QUOTE_RE.match(lines[i]).group(1))  # type: ignore[union-attr]
                i += 1
            out.append(f"<blockquote>{_render_blocks(buf)}</blockquote>")
            continue

        # 列表
        if _UL_RE.match(line) or _OL_RE.match(line):
            buf = []
            while i < n and (_UL_RE.match(lines[i]) or _OL_RE.match(lines[i]) or (_QUOTE_RE.match(lines[i]) is None and lines[i].strip() and lines[i].startswith(("  ", "\t")))):
                buf.append(lines[i])
                i += 1
            out.append(_render_list(buf))
            continue

        # 段落（连续非空行合并）
        buf = [line]
        i += 1
        while i < n and lines[i].strip() and not (
            _HEADING_RE.match(lines[i].strip())
            or _FENCE_RE.match(lines[i])
            or _UL_RE.match(lines[i])
            or _OL_RE.match(lines[i])
            or _QUOTE_RE.match(lines[i])
            or _HR_RE.match(lines[i].strip())
            or _is_table_start(lines, i)
        ):
            buf.append(lines[i])
            i += 1
        out.append(f"<p>{render_inline(chr(10).join(buf))}</p>")
    return "\n".join(out)


def _strip_front_matter(md: str) -> tuple[str, str]:
    """去掉开头的 YAML front matter（任务模板的元数据区），并在正文顶部折叠展示。"""
    lines = md.splitlines()
    if lines and _YAML_RE.match(lines[0]):
        for idx in range(1, len(lines)):
            if _YAML_RE.match(lines[idx]):
                meta_lines = lines[1:idx]
                rest = "\n".join(lines[idx + 1 :])
                meta = "\n".join(meta_lines)
                return meta, rest
    return "", md


def render_markdown(
    md: str,
    *,
    mask: bool = False,
    extra_patterns: list[str] | None = None,
    prefer_lib: bool = False,
    front_matter_as_table: bool = True,
) -> str:
    """Markdown → HTML（安全）。`mask=True` 时先脱敏再渲染。"""
    text = md or ""
    meta, body = _strip_front_matter(text)
    if mask:
        body = mask_sensitive_text(body, extra_patterns)
        meta = mask_sensitive_text(meta, extra_patterns)

    body_html: str
    if prefer_lib and HAS_MARKDOWN_LIB:  # pragma: no cover - 环境未安装
        body_html = str(_markdown_lib.markdown(_esc(body), extensions=["tables", "fenced_code", "sane_lists"]))
    else:
        body_html = _render_blocks(body.splitlines())

    pieces: list[str] = []
    if meta and front_matter_as_table:
        rows = []
        for line in meta.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                rows.append(f"<tr><th>{_esc(k.strip())}</th><td>{render_inline(v.strip())}</td></tr>")
        if rows:
            pieces.append('<table class="md-meta">' + "".join(rows) + "</table>")
    pieces.append(body_html)
    return "\n".join(p for p in pieces if p)


def strip_markdown(text: str) -> str:
    """粗略去掉 Markdown 标记，用于生成纯文本摘要（AI 摘要兜底）。"""
    out = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    out = re.sub(r"`([^`]*)`", r"\1", out)
    out = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", out)
    out = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", out)
    out = re.sub(r"^\s{0,3}#{1,6}\s*", "", out, flags=re.M)
    out = re.sub(r"^\s{0,3}>\s?", "", out, flags=re.M)
    out = re.sub(r"[*_~]{1,3}", "", out)
    out = re.sub(r"^\s*[-*+]\s+(\[[ xX]\]\s*)?", "", out, flags=re.M)
    out = re.sub(r"^\s*\|.*$", " ", out, flags=re.M)
    out = re.sub(r"\s+", " ", out)
    return out.strip()


def watermark_svg(text: str, *, color: str = "#000000", opacity: float = 0.06) -> str:
    """生成平铺水印（data URI，供分享页/导出 HTML 的 CSS background 使用）。"""
    label = _esc(text)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180">'
        f'<text x="10" y="100" transform="rotate(-24 160 90)" font-size="16" '
        f'font-family="PingFang SC, Microsoft YaHei, sans-serif" fill="{color}" opacity="{opacity}">{label}</text>'
        f"</svg>"
    )
    import base64

    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def html_page(title: str, body_html: str, *, watermark_text: str | None = None, extra_css: str = "") -> str:
    """包一层独立的 HTML 文档（报告导出用）。"""
    wm_css = ""
    if watermark_text:
        uri = watermark_svg(watermark_text)
        wm_css = f'body::after{{content:"";position:fixed;inset:0;pointer-events:none;z-index:9999;background-image:url("{uri}");background-repeat:repeat;}}'
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<meta name="robots" content="noindex,nofollow" />
<title>{_esc(title)}</title>
<style>
body{{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#1f2937;line-height:1.75;max-width:960px;margin:32px auto;padding:0 16px;font-size:14px;}}
h1{{font-size:24px;border-bottom:2px solid #2f6bff;padding-bottom:8px;}}
h2{{font-size:18px;margin-top:28px;border-bottom:1px solid #e5e7eb;padding-bottom:6px;}}
table{{border-collapse:collapse;width:100%;margin:12px 0;}}
th,td{{border:1px solid #e5e7eb;padding:6px 10px;text-align:left;}}
th{{background:#f5f7fa;}}
pre{{background:#0f172a;color:#e2e8f0;padding:12px;border-radius:6px;overflow:auto;}}
code{{font-family:Menlo,Consolas,monospace;font-size:12.5px;}}
blockquote{{border-left:4px solid #cbd5e1;margin:12px 0;padding:4px 12px;color:#64748b;}}
.md-meta{{font-size:12px;color:#64748b;}} .md-meta th{{width:120px;font-weight:500;}}
img{{max-width:100%;}}
{wm_css}{extra_css}
</style></head><body>{body_html}</body></html>"""


def to_text_summary(md: str, limit: int = 160) -> str:
    text = strip_markdown(md)
    return text[:limit] + ("…" if len(text) > limit else "")


def render_mini_chart(data: Any) -> str:  # pragma: no cover - 预留扩展
    return ""
