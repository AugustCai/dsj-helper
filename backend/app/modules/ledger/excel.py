"""通用导出/模板 Excel 引擎（docs/23a §4.5 / docs/23 §5.5）：**一份代码覆盖全部台账**。

由 spec 驱动，N 张台账共用同一套写法：

| 列 kind | 导出写法 |
|---|---|
| `str/text` | **强制 `str()`**（防 `12-3` / `0.001` / `/2026/12` 被 Excel 自动转换） |
| `int` | 数值 cell + `number_format='0'` |
| `date` | `date` 对象 + `number_format='yyyy-mm-dd'`（**日精度，绝不写时分**，docs/23 §3.4） |
| `datetime` | `datetime` 对象 + `yyyy-mm-dd hh:mm` |
| `bool` | 是/否（文本化） |
| `choice` | **中文 label**（不写码值，docs/23 §5.5） |
| `link`（派生列） | `=HYPERLINK("<APP_BASE_URL>/#/task/{id}", "<名称>")` |
| `multilink`（派生列，任务名） | 每行一个 HYPERLINK 公式、`\n` 连接同一单元格 + `wrap_text` + 行高 `18*n` |

## 三个必须有单测兜住的硬约束（每一条都是项目踩过的坑）

1. **文本化**：`12-3` 会被 Excel 当成日期、`0.001` 会变成 `0`、`/2026/12` 会消失。所以
   `text_export=True` 的列写 `str`，且单元格 `number_format='@'`（双保险）。
2. **超链接列绝不写坏公式**：`APP_BASE_URL` 为空（或不是 http/https）→ 退化为**纯文本任务名 +
   warning 日志**；绝不留一个 `#REF!` 或空链接给用户。
3. **多任务**：一个单元格塞 N 个公式，用 `\n` 连接，`wrap_text` + 行高 `18*max(1,n)` 撑开，
   否则用户只能看到第一条（docs/23 §5.5）。

> 单元格文本总长上限 32767（Excel 硬限制，docs/23 §7.4）→ 超长截断，**不抛错**。

`build_workbook` 是路由/测试的便捷入口；`export_rows` 是唯一实现。
"""
from __future__ import annotations

import io
from datetime import date, datetime, timezone
from typing import Any, Sequence

from openpyxl.styles import Alignment, Font, PatternFill

from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.timeutil import local_date_of, now_utc, to_local
from app.modules.ledger.constants import EXPORT_MAX_ROWS
from app.modules.ledger.spec import (
    KIND_BOOL,
    KIND_CHOICE,
    KIND_DATE,
    KIND_DATETIME,
    KIND_INT,
    KIND_LINK,
    KIND_MULTILINK,
    KIND_STR,
    KIND_TEXT,
    LedgerSpec,
)

logger = get_logger(__name__)

EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADER_FILL = "2F6BFF"
LINK_FONT_COLOR = "2F6BFF"

#: Excel 单元格文本硬上限（docs/23 §7.4）
CELL_MAX_CHARS = 32000
#: 任务名截断长度（docs/23 §5.5「名称截断 255」）
LINK_TEXT_MAX = 255
#: 多任务单元格的行高基数（每行 18 磅，docs/23 §5.5）
ROW_HEIGHT_PER_TASK = 18

#: 时间列输出格式
DATE_FORMAT = "yyyy-mm-dd"
DATETIME_FORMAT = "yyyy-mm-dd hh:mm"
TEXT_FORMAT = "@"
INT_FORMAT = "0"


# ====================================================================== 单格值
def cell_value(f: Any, raw: Any) -> Any:
    """**单格值**转换（文本化 / 数值 / 日期 / choice 中文的唯一规则）。

    测试可直接断言本函数，不用生成整个文件；导入适配器不复用它（导入是反方向），
    但"文本化只此一处"这条约束靠它保证——否则 `12-3` 被 Excel 转成日期的坑必然复发。
    """
    if raw is None:
        return ""
    kind = getattr(f, "kind", None)
    if kind == KIND_CHOICE:
        if f.resolved_text_export:
            # 有中文 → 写中文（不写码值）；没有 → 原样文本（不静默丢数据）
            hit = f.choice_map.get(str(raw))
            return str(hit) if hit is not None else str(raw)
        return f.choice_map.get(str(raw), raw)
    if kind == KIND_BOOL:
        if isinstance(raw, str):
            return raw
        return "是" if raw else "否"
    if kind == KIND_INT:
        try:
            return int(raw)
        except (TypeError, ValueError):
            try:
                return int(round(float(str(raw).replace(",", "").strip())))
            except (TypeError, ValueError):
                # 值坏了也不能让整份导出失败：留文本，用户一眼看得出来
                return str(raw)
    if kind in (KIND_DATE, KIND_DATETIME):
        # 时间列由调用方按业务自然日取值并写 date 对象（见 select_export_rows / _time_cell）
        return raw
    if getattr(f, "resolved_text_export", True):
        return str(raw)
    return raw


def _cell_text(value: Any) -> str:
    """单元格的超长保护：超过 Excel 上限直接截断（不抛错，docs/23 §7.4）。"""
    if not isinstance(value, str):
        return value
    if len(value) > CELL_MAX_CHARS:
        logger.warning("导出单元格超过 %s 字符，已截断", CELL_MAX_CHARS)
        return value[:CELL_MAX_CHARS]
    return value


# ====================================================================== 时间
def _time_cell(f: Any, raw: Any, on_value: Any = None) -> date | datetime | str:
    """时间列 → `date` / `datetime` 对象（**任何时区换算都用 `core/timeutil`**）。

    - `kind=date`：优先用 `serialize_row` 预计算好的业务自然日字符串（`*_on`），
      否则把 UTC 时间点经 `local_date_of()` 取业务日；**只写日期，不写时分**；
    - `kind=datetime`：经 `to_local()` 转业务时区后写 `datetime` 对象。
    """
    kind = getattr(f, "kind", None)
    if kind == KIND_DATE:
        day = _as_date(on_value) if on_value not in (None, "") else None
        if day is None:
            day = _as_date(raw)
        if day is None and isinstance(raw, datetime):
            # 没有 `*_on` 时也不能用 UTC 日期（跨零点会差一天）：统一走 `local_date_of`
            day = local_date_of(raw)
        if day is not None:
            return day
        # 实在解析不出来：留文本给用户看，绝不静默置空
        return "" if raw in (None, "") else str(raw)
    if kind == KIND_DATETIME:
        if isinstance(raw, datetime):
            # 库里存的是 UTC naive → 先按 UTC 补时区再转业务时区（`to_local` 内部按 UTC 解读 naive）
            # openpyxl 不支持带时区的 datetime（Excel 无时区概念）→ 去掉 tzinfo
            return to_local(raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw).replace(tzinfo=None)
        if isinstance(raw, date):
            return raw
        if isinstance(raw, str) and raw.strip():
            try:
                dt = to_local(datetime.fromisoformat(raw.replace("Z", "+00:00")))
                return dt.replace(tzinfo=None)
            except ValueError:
                return raw
        return ""
    return raw


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        text = value.strip()
        # UTC ISO（`serialize_row` 的 `item[f.key]` 就是这种）→ 必须经业务时区取日，
        # 直接切前 10 个字符会把 UTC 2026-12-09T20:00 错算成 12-09（跨零点差一天）。
        if "T" in text or text.endswith("Z"):
            try:
                return local_date_of(datetime.fromisoformat(text.replace("Z", "+00:00")))
            except ValueError:
                pass
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


# ====================================================================== 超链接列
def _escape_link_text(name: Any) -> str:
    """HYPERLINK 显示名的转义：`"` → `""`（Excel 公式字符串规则），并截断到 255。"""
    text = "" if name is None else str(name)
    text = text.replace('"', '""')
    return text[:LINK_TEXT_MAX]


def task_url(task_id: Any, base_url: str | None = None) -> str | None:
    """任务详情链接：`<APP_BASE_URL>/#/task/<id>`；base 为空/非法 → `None`（调用方退化纯文本）。"""
    if task_id in (None, ""):
        return None
    if base_url is None:
        from app.core.config import settings

        base_url = getattr(settings, "APP_BASE_URL", "") or ""
    base = str(base_url).strip().rstrip("/")
    if not base.lower().startswith(("http://", "https://")):
        return None
    return f"{base}/#/task/{task_id}"


def hyperlink_formula(url: str, text: Any) -> str:
    """`=HYPERLINK("<url>", "<text>")`（`"` 已转义、名称已截断）。"""
    return f'=HYPERLINK("{_escape_link_text(url)}", "{_escape_link_text(text)}")'


def _task_formula(task: dict[str, Any], base_url: str | None) -> str | None:
    url = task_url(task.get("id"), base_url)
    if url is None:
        return None
    name = task.get("title") or task.get("task_no") or str(task.get("id"))
    return hyperlink_formula(url, name)


def link_cell(f: Any, tasks: Sequence[dict[str, Any]] | None, *, base_url: str | None = None) -> str:
    """派生列（link / multilink）的单元格值。

    - 无任务 → `""`（docs/23 §5.5「无任务 → 空字符串」）；
    - `link`：只写第一条；
    - `multilink`：每条一个 `=HYPERLINK(...)`，`\\n` 连接（导出时按任务挂接时间升序，由
      `task_link.links_of` 保证，框架不再排序 —— 口径只有一处）；
    - `APP_BASE_URL` 为空 → 退化为**纯文本任务名** + warning（绝不写坏公式）。
    """
    items = [t for t in (tasks or []) if isinstance(t, dict)]
    if not items:
        return ""
    formulas = [_task_formula(t, base_url) for t in items]
    if any(x is None for x in formulas):
        # 没有可用的 base url（或任务 id 缺失）→ 纯文本退化
        names = []
        for t in items:
            raw = t.get("title") or t.get("task_no") or t.get("id")
            if raw not in (None, ""):
                names.append(str(raw)[:LINK_TEXT_MAX])
        cell = "\n".join(names)
        logger.warning(
            "APP_BASE_URL 为空或非法，导出列 %r 退化为纯文本任务名（%s 条）",
            getattr(f, "label", "?"),
            len(names),
        )
        return _cell_text(cell)
    picked = formulas[:1] if getattr(f, "kind", None) == KIND_LINK else formulas
    return _cell_text("\n".join(picked))


# ====================================================================== 二维表
def _link_field_of(spec: LedgerSpec, link_column: str | None) -> Any:
    """找到任务挂接的派生列（默认取 spec 里第一个 multilink/link 可导出的字段）。"""
    fields = spec.exportable_fields
    if link_column:
        for f in fields:
            if f.key == link_column:
                return f
        return None
    for f in fields:
        if f.kind in (KIND_LINK, KIND_MULTILINK):
            return f
    return None


def select_export_rows(
    spec: LedgerSpec,
    items: Sequence[dict[str, Any]],
    *,
    link_column: str | None = None,
) -> list[list[Any]]:
    """把序列化行转成二维表（列顺序 = `spec.fields` 中 exportable 的顺序）。

    时间列取 `*_on`（业务自然日字符串，由 `service_base.serialize_row` 预计算），
    派生列取 `item[link_column]`（`tasks` 列表，由 `serialize_many` 批量装配）。
    **不在此处做任何时区换算**（避免第二份时区逻辑）。
    """
    fields = spec.exportable_fields
    link_field = _link_field_of(spec, link_column)
    link_key = link_column or (link_field.key if link_field is not None else None)
    out: list[list[Any]] = []
    for item in items:
        line: list[Any] = []
        for f in fields:
            if f.kind in (KIND_LINK, KIND_MULTILINK):
                line.append(list(item.get(f.key) or item.get(link_key or f.key) or []))
                continue
            raw = item.get(f.key)
            if f.kind in (KIND_DATE, KIND_DATETIME):
                line.append(_time_cell(f, raw, item.get(f"{f.key}_on")))
                continue
            line.append(cell_value(f, raw))
        out.append(line)
    return out


def headers_of(spec: LedgerSpec) -> list[str]:
    """导出表头（与导入模板**同源**：`spec.fields[].label`）。"""
    return [f.label for f in spec.exportable_fields]


def filename_of(spec: LedgerSpec, *, now=None) -> str:
    """导出文件名：`<台账名>_YYYYMMDD_HHmm.xlsx`（北京时间，避免跨零点错日）。"""
    stamp = to_local(now or now_utc()).strftime("%Y%m%d_%H%M")
    return f"{spec.title}_{stamp}.xlsx"


# ====================================================================== 写文件
def _write_cell(ws: Any, row_idx: int, col_idx: int, f: Any, value: Any, *, base_url: str | None) -> None:
    """写一个单元格（类型 / number_format / 超链接样式都在这里，**唯一落点**）。"""
    cell = ws.cell(row=row_idx, column=col_idx)
    if f.kind in (KIND_LINK, KIND_MULTILINK):
        cell.value = _cell_text(link_cell(f, value, base_url=base_url))
        if isinstance(cell.value, str) and cell.value.startswith("="):
            cell.font = Font(color=LINK_FONT_COLOR, underline="single")
        if f.kind == KIND_MULTILINK:
            cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")
        return
    if f.kind == KIND_DATE:
        if isinstance(value, datetime):
            value = value.date()
        cell.value = value
        cell.number_format = DATE_FORMAT
        return
    if f.kind == KIND_DATETIME:
        cell.value = value
        cell.number_format = DATETIME_FORMAT
        return
    if f.kind == KIND_INT and isinstance(value, int) and not isinstance(value, bool):
        cell.value = value
        cell.number_format = INT_FORMAT
        return
    cell.value = _cell_text(value)
    if getattr(f, "resolved_text_export", False) and isinstance(cell.value, str):
        # 双保险：格式化字符串文本，防 `12-3` / `/2026/12` 被自动识别成日期
        cell.number_format = TEXT_FORMAT


def export_rows(
    spec: LedgerSpec,
    rows: Sequence[dict[str, Any]],
    *,
    link_column: str | None = None,
) -> bytes:
    """把序列化后的行（`service_base.serialize_many` 的输出）导成 xlsx 字节流。

    - `rows` 超过 `EXPORT_MAX_ROWS` → 422 `EXPORT_TOO_LARGE`（本函数内校验，调用方不需重复）；
    - `link_column`：任务挂接列的 key（`task_link` 存在时由 router 传入 `tasks`），
      不传则自动取 spec 里第一个 link/multilink 字段。
    """
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    limit = EXPORT_MAX_ROWS
    if len(rows) > limit:
        raise AppError(
            "EXPORT_TOO_LARGE",
            f"导出数据超过 {limit} 行，请缩小筛选范围后再导出",
            422,
            {"limit": limit, "count": len(rows)},
        )

    from app.core.config import settings

    base_url = getattr(settings, "APP_BASE_URL", "") or ""
    fields = spec.exportable_fields
    link_field = _link_field_of(spec, link_column)

    wb = Workbook(write_only=False)
    ws = wb.active
    ws.title = spec.title[:31] or "台账"

    # ---- 表头（2F6BFF 底白字）----
    fill = PatternFill("solid", fgColor=HEADER_FILL)
    for idx, f in enumerate(fields, start=1):
        cell = ws.cell(row=1, column=idx, value=f.label)
        cell.fill = fill
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(idx)].width = min(40, max(12, len(f.label) * 2 + 6))
    ws.freeze_panes = "A2"

    # ---- 数据行 ----
    link_col_idx = None
    if link_field is not None:
        try:
            link_col_idx = [f.key for f in fields].index(link_field.key) + 1
        except ValueError:  # pragma: no cover - 理论上不可能
            link_col_idx = None

    for r_i, item in enumerate(rows, start=2):
        max_tasks = 0
        for c_i, f in enumerate(fields, start=1):
            key = link_column or f.key
            if f.kind in (KIND_LINK, KIND_MULTILINK):
                value = item.get(f.key) or item.get(key) or []
                if isinstance(value, list):
                    max_tasks = max(max_tasks, len(value))
            elif f.kind in (KIND_DATE, KIND_DATETIME):
                value = _time_cell(f, item.get(f.key), item.get(f"{f.key}_on"))
            else:
                value = cell_value(f, item.get(f.key))
            _write_cell(ws, r_i, c_i, f, value, base_url=base_url)
        # 多任务撑开行高（docs/23 §5.5：18 * max(1, n)），否则只会看到第一条
        if link_col_idx is not None and max_tasks > 1:
            ws.row_dimensions[r_i].height = ROW_HEIGHT_PER_TASK * max(1, max_tasks)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_workbook(spec: LedgerSpec, items: Sequence[dict[str, Any]], *, link_column: str | None = None) -> bytes:
    """导出实现入口（路由 `_render_export` 与测试都从这里进）。"""
    return export_rows(spec, items, link_column=link_column)


def build_error_workbook(file_name: str, errors: Sequence[dict[str, Any]]) -> bytes:
    """失败明细 xlsx（复用 importer 的现成实现；框架不重复造）。"""
    from app.modules.importer.service import build_error_workbook as _build

    return _build(file_name, list(errors))


__all__ = [
    "CELL_MAX_CHARS",
    "DATETIME_FORMAT",
    "DATE_FORMAT",
    "EXCEL_MIME",
    "HEADER_FILL",
    "LINK_TEXT_MAX",
    "ROW_HEIGHT_PER_TASK",
    "build_error_workbook",
    "build_workbook",
    "cell_value",
    "export_rows",
    "filename_of",
    "headers_of",
    "hyperlink_formula",
    "link_cell",
    "select_export_rows",
    "task_url",
]
