"""动态台账导出（docs/31 §5.3 / §7.1 B 组）：xlsx 字节流。

**为什么不复用 `ledger.excel`**：那套引擎的列类型是台账框架的 7 种（`choice` / `link` /
`multilink` / `text`），由 `FieldDef` + `LedgerSpec` 驱动；动态台账只有 6 种 kind 且**没有 spec**。
强行造一个假 spec 去套用，等于让"导出列顺序"多一个来源（`spec.exportable_fields` 与
`ledger_dynamic_col.sort` 谁说了算？）。这里**只有一个来源**：`ledger_dynamic_col.sort`。

**但文本化规则必须与框架一致**（这条是踩过的坑，不能各写各的）：
`str/bool` 单元格一律 `number_format='@'`，否则 `12-3` 会被 Excel 当日期、`0.001` 变 `0`、
`/2026/12` 直接消失（§5.3）。`tests/test_dynamic_ledger_export.py` 对每个 kind 断言 `number_format`。

⚠️ **`datetime` 不做时区换算**（§5.3）：源库给什么写什么。台账框架会 `to_local()`，
动态台账**刻意不转** —— 源库时区未知，替它换算就是把数据改错。
"""
from __future__ import annotations

import io
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.core.logging import get_logger
from app.core.timeutil import now_utc, to_local
from app.modules.ledger_dynamic.constants import (
    KIND_BOOL,
    KIND_DATE,
    KIND_DATETIME,
    KIND_DECIMAL,
    KIND_INT,
    KIND_STR,
)
from app.modules.ledger_dynamic.models import LedgerDynamicCol

logger = get_logger(__name__)

EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

HEADER_FILL = "2F6BFF"
#: Excel 单元格文本硬上限（32767，留余量）
CELL_MAX_CHARS = 32000

DATE_FORMAT = "yyyy-mm-dd"
#: 动态台账的 datetime 写到**秒**（源库原值，不换算时区，§5.3）
DATETIME_FORMAT = "yyyy-mm-dd hh:mm:ss"
TEXT_FORMAT = "@"
INT_FORMAT = "0"
#: decimal 保留源值小数位（不四舍五入 → 给一个足够宽的格式）
DECIMAL_FORMAT = "General"


def export_columns(cols: list[LedgerDynamicCol]) -> list[LedgerDynamicCol]:
    """导出列 = `exportable=1` 的列，按 `sort, id`（= 前端列顺序，**单一来源**）。"""
    rows = [c for c in cols if bool(c.exportable)]
    return sorted(rows, key=lambda c: (int(c.sort or 0), int(c.id or 0)))


def filename_of(name: str, *, now: datetime | None = None) -> str:
    """导出文件名：`<台账名>_YYYYMMDD_HHmm.xlsx`（北京时间，避免跨零点错日）。"""
    stamp = to_local(now or now_utc()).strftime("%Y%m%d_%H%M")
    safe = "".join(ch for ch in (name or "动态台账") if ch not in '\\/:*?"<>|').strip() or "动态台账"
    return f"{safe}_{stamp}.xlsx"


def cell_value(col: LedgerDynamicCol, value: Any) -> Any:
    """单格值（**纯函数，测试直接断言它**，不必生成整个文件）。"""
    if value is None:
        return ""
    kind = col.kind
    if kind == KIND_BOOL:
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("1", "true", "t", "yes", "y", "是"):
                return "是"
            if low in ("0", "false", "f", "no", "n", "否"):
                return "否"
            return value
        return "是" if value else "否"
    if kind == KIND_INT:
        try:
            return int(value)
        except (TypeError, ValueError):
            return str(value)
    if kind == KIND_DECIMAL:
        if isinstance(value, Decimal):
            return float(value)
        try:
            return float(str(value))
        except (TypeError, ValueError):
            return str(value)
    if kind == KIND_DATE:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        text = str(value).strip()
        try:
            return datetime.fromisoformat(text.replace("/", "-")).date()
        except ValueError:
            return text  # 解析不出来就留文本，绝不静默置空
    if kind == KIND_DATETIME:
        if isinstance(value, datetime):
            return value  # **不换算时区**（§5.3）
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day)
        text = str(value).strip()
        try:
            return datetime.fromisoformat(text.replace("/", "-").replace("Z", ""))
        except ValueError:
            return text
    return value if isinstance(value, str) else str(value)


def _write_cell(ws: Any, row_idx: int, col_idx: int, col: LedgerDynamicCol, value: Any) -> None:
    cell = ws.cell(row=row_idx, column=col_idx)
    kind = col.kind
    if kind == KIND_DATE:
        cell.value = value
        cell.number_format = DATE_FORMAT
        return
    if kind == KIND_DATETIME:
        cell.value = value
        cell.number_format = DATETIME_FORMAT
        return
    if kind == KIND_INT and isinstance(value, int) and not isinstance(value, bool):
        cell.value = value
        cell.number_format = INT_FORMAT
        return
    if kind == KIND_DECIMAL and isinstance(value, float):
        cell.value = value
        cell.number_format = DECIMAL_FORMAT
        return
    text = value if isinstance(value, str) else str(value)
    if len(text) > CELL_MAX_CHARS:
        logger.warning("导出单元格超过 %s 字符，已截断（列 %s）", CELL_MAX_CHARS, col.alias)
        text = text[:CELL_MAX_CHARS]
    cell.value = text
    # `str` / `bool`：强制文本格式，防 `12-3` / `0.001` / `/2026/12` 被 Excel 自动转换（§5.3）
    if kind in (KIND_STR, KIND_BOOL):
        cell.number_format = TEXT_FORMAT


def build_workbook(
    title: str, cols: list[LedgerDynamicCol], items: list[dict[str, Any]]
) -> bytes:
    """把行数据导成 xlsx 字节流（列顺序 = `sort`；`exportable=0` 不导出）。

    `items` 是 `query_service.rows_to_items()` 的输出（`{alias: value}`），
    因此导出与列表**取的是同一份数据、同一套 SQL**（§10 "同一套 `_build_final_sql()`"）。
    """
    from openpyxl import Workbook

    fields = export_columns(cols)
    wb = Workbook(write_only=False)
    ws = wb.active
    ws.title = (title or "动态台账")[:31] or "动态台账"

    fill = PatternFill("solid", fgColor=HEADER_FILL)
    for idx, col in enumerate(fields, start=1):
        cell = ws.cell(row=1, column=idx, value=col.label)
        cell.fill = fill
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(idx)].width = min(40, max(12, len(col.label) * 2 + 6))
    ws.freeze_panes = "A2"

    for r_i, item in enumerate(items, start=2):
        for c_i, col in enumerate(fields, start=1):
            _write_cell(ws, r_i, c_i, col, cell_value(col, item.get(col.alias)))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


__all__ = [
    "CELL_MAX_CHARS",
    "DATETIME_FORMAT",
    "DATE_FORMAT",
    "EXCEL_MIME",
    "TEXT_FORMAT",
    "build_workbook",
    "cell_value",
    "export_columns",
    "filename_of",
]
