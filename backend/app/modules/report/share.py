"""周报二维码：把周报**纯文本全文**直接编成二维码（2026-12-25 用户口述修正）。

## 口径

- 二维码内容 = 周报纯文本全文（`markdown_to_plain` 转换后的正文），
  手机扫码**直接看到纯文字内容**，不是网页链接、也不依赖网络/登录。
- 纠错等级 **L**（版本 40 上限 2953 字节 UTF-8，中文约 900+ 字；周报正文通常 300~900 字节）。
  超长时**明确报错、不悄悄截断**（避免用户扫码看到的是一份缺了结尾的周报）。
- 不落库、不建表：文本实时取周报当前正文；周报编辑后重新打开二维码即最新内容。
"""
from __future__ import annotations

from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)

#: 二维码纠错等级：L = 最高容量（版本 40 可放 2953 字节 UTF-8）
QR_ECL = "L"


# ====================================================================== 二维码数据
def qrcode_payload(db: Any, user: Any, report_id: int) -> dict[str, Any]:
    """给周报详情「二维码」用：返回 `{report_id, title, text, bytes, capacity, svg}`。

    `text` 是二维码真正承载的内容（纯文本全文）；前端只做展示与复制，不自行改写。
    """
    from app.core.errors import conflict, not_found, validation_error
    from app.modules.report.models import Report
    from app.modules.report.qrcode_svg import capacity_bytes, svg_for_text
    from app.modules.report.render_text import markdown_to_plain
    from app.modules.report.service import can_view, get_content

    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    if not can_view(db, user, row):
        raise not_found("报告")
    if row.queue_status in ("queued", "running"):
        raise conflict("REPORT_NOT_READY", "周报正在生成中，请生成完成后再生成二维码")

    content, _source = get_content(row)
    text = markdown_to_plain(content or "").strip()
    if not text:
        raise validation_error("周报内容为空，无法生成二维码")

    cap = capacity_bytes(QR_ECL)
    size = len(text.encode("utf-8"))
    if size > cap:
        raise validation_error(
            f"周报内容较长（{size} 字节，约 {len(text)} 字），超过二维码容量上限（{cap} 字节），"
            "请精简正文后再生成二维码"
        )

    try:
        svg = svg_for_text(text, ecl=QR_ECL)
    except ValueError as exc:
        raise validation_error(f"生成二维码失败：{exc}") from exc

    return {
        "report_id": int(row.id),
        "title": row.title or "周报",
        "text": text,
        "bytes": size,
        "capacity": cap,
        "svg": svg,
    }


__all__ = ["QR_ECL", "qrcode_payload"]
