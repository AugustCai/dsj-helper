"""周报二维码：**按模块（章节）**生成，支持改内容后再生成（2026-12-27 用户需求）。

## 口径

- 整篇周报内容太长，直接编成一个二维码容易超出容量/扫不动 → 改为**每个模块（`## 章节`）各生成一个二维码**：
  `GET /reports/{id}/qrcode` 返回 `{report_id, title, capacity, sections}`，
  每个 section = `{title, text, bytes, capacity, svg, over_capacity}`；
  `text` = 模块标题 + `markdown_to_plain(章节正文)`（扫码直接看到该模块的纯文字内容）。
- 单个模块超容量时**不让整个接口失败**：该 section `over_capacity=True`、`svg=""`，用户可删减后再生成。
- 支持**改内容后再生成**：`POST /reports/{id}/qrcode`（body `{text, title?}`）对编辑后的文本生成二维码，
  返回 `{report_id, title, text, bytes, capacity, svg}`；空文本 / 超过容量上限 → 422 明确提示。
- 二维码内容始终是**纯文本**（不是链接/网页），不依赖网络或登录；
- 不落库、不建表：文本实时取周报当前正文；周报编辑后重新打开二维码即最新内容；
- 纠错等级 **L**（版本 40 上限 2953 字节 UTF-8，中文约 900+ 字），超长**明确报错、不截断**。
"""
from __future__ import annotations

import re
from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)

#: 二维码纠错等级：L = 最高容量（版本 40 可放 2953 字节 UTF-8）
QR_ECL = "L"

#: 模块（章节）标题正则：与 `template_service._SECTION_RE` 同口径（`## *标题`，`*` 是必填标记不是标题内容）
_SECTION_RE = re.compile(r"^##\s+(\*?)\s*(.+?)\s*$", re.MULTILINE)


# ====================================================================== 内容拆分
def split_sections(content_md: str) -> list[dict[str, str]]:
    """把周报 Markdown 按 `## 标题` 拆成模块列表 `[{title, text}]`。

    `text` = 标题 + 纯文本正文（正文经 `markdown_to_plain`，与「复制全文」同一套规则）。
    没有任何 `##` 章节时（异常/自定义正文）整体作为单个模块「全文」返回。
    """
    from app.modules.report.render_text import markdown_to_plain

    md = (content_md or "").replace("\r\n", "\n").replace("\r", "\n")
    matches = list(_SECTION_RE.finditer(md))
    out: list[dict[str, str]] = []
    for i, m in enumerate(matches):
        title = m.group(2).strip()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md)
        body = markdown_to_plain(md[m.end() : end]).strip()
        out.append({"title": title, "text": f"{title}\n{body}".strip()})
    if not out:
        plain = markdown_to_plain(md).strip()
        if plain:
            out.append({"title": "全文", "text": plain})
    return out


def _qr_item(title: str, text: str, cap: int) -> dict[str, Any]:
    """生成单个模块的二维码数据；超容量时不抛错，返回 `over_capacity=True` + 空 `svg`。"""
    from app.modules.report.qrcode_svg import svg_for_text

    clean = (text or "").replace("\r\n", "\n").strip()
    size = len(clean.encode("utf-8"))
    over = size > cap
    svg = "" if over or not clean else svg_for_text(clean, ecl=QR_ECL)
    return {
        "title": title,
        "text": clean,
        "bytes": size,
        "capacity": cap,
        "over_capacity": over,
        "svg": svg,
    }


def _visible_ready_report(db: Any, user: Any, report_id: int) -> Any:
    """取可见的周报；不存在/不可见 → 404，生成中 → 409。"""
    from app.core.errors import conflict, not_found
    from app.modules.report.models import Report
    from app.modules.report.service import can_view

    row = db.get(Report, report_id)
    if row is None or not can_view(db, user, row):
        raise not_found("报告")
    if row.queue_status in ("queued", "running"):
        raise conflict("REPORT_NOT_READY", "周报正在生成中，请生成完成后再生成二维码")
    return row


# ====================================================================== 二维码数据
def qrcode_payload(db: Any, user: Any, report_id: int) -> dict[str, Any]:
    """给周报详情「二维码」用（按模块）：返回 `{report_id, title, capacity, sections}`。

    每个 section 带 `{title, text, bytes, capacity, svg, over_capacity}`；前端只做展示与复制，不自行改写。
    """
    from app.core.errors import validation_error
    from app.modules.report.qrcode_svg import capacity_bytes
    from app.modules.report.service import get_content

    row = _visible_ready_report(db, user, report_id)
    content, _source = get_content(row)
    sections = split_sections(content or "")
    if not sections:
        raise validation_error("周报内容为空，无法生成二维码")

    cap = capacity_bytes(QR_ECL)
    return {
        "report_id": int(row.id),
        "title": row.title or "周报",
        "capacity": cap,
        "sections": [_qr_item(sec["title"], sec["text"], cap) for sec in sections],
    }


def qrcode_for_text(db: Any, user: Any, report_id: int, text: str, *, title: str | None = None) -> dict[str, Any]:
    """「改内容后再生成」：对编辑后的文本生成一个二维码。

    返回 `{report_id, title, text, bytes, capacity, svg}`；空文本 / 超容量 → 422（不截断）。
    """
    from app.core.errors import validation_error
    from app.modules.report.qrcode_svg import capacity_bytes, svg_for_text

    row = _visible_ready_report(db, user, report_id)
    clean = (text or "").replace("\r\n", "\n").strip()
    if not clean:
        raise validation_error("二维码内容不能为空")

    cap = capacity_bytes(QR_ECL)
    size = len(clean.encode("utf-8"))
    if size > cap:
        raise validation_error(
            f"内容较长（{size} 字节，约 {len(clean)} 字），超过二维码容量上限（{cap} 字节），"
            "请删减后再生成二维码"
        )

    try:
        svg = svg_for_text(clean, ecl=QR_ECL)
    except ValueError as exc:
        raise validation_error(f"生成二维码失败：{exc}") from exc

    return {
        "report_id": int(row.id),
        "title": (title or row.title or "周报").strip() or "周报",
        "text": clean,
        "bytes": size,
        "capacity": cap,
        "svg": svg,
    }


__all__ = ["QR_ECL", "split_sections", "qrcode_payload", "qrcode_for_text"]
