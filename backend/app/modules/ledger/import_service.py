"""台账导入的**值归一 + 提交入口**（docs/23 §3.3/§3.4/§5.3、docs/23a §4.4）。

分两块：

## 1. 值归一（`parse_cell`，导入与 `import_adapter.parse_row` 共用）

| 场景 | 规则 | docs |
|---|---|---|
| 空 / 无法解析 | **该行失败并给出明确原因**（「下发时间无法识别：xxx」），绝不静默当 0 或置空 | 23 §3.3 |
| 整数 | 接受 `1,234` 千分位与 `123.0` | 23 §3.3 |
| 日期 | 接受 Excel 日期单元格（datetime）、`2026-12-10`、`2026/12/10`、`20261210`；**带时分的（`2026-12-10 15:30`）截断为当日** | 23 §3.4 |
| 数据量 | `12.3万` / `12.3w` → `wan`；`5亿` → `count`（亿归一成条）；`1.2GB` → `mb` 且值 ×1024；`800MB` → `mb` | 23 §3.3 |
| choice | 接受码值或中文，落库统一码值 | 23 §3.3 |
| bool | `是/否/1/0/true/false/y/n` | — |

**时区换算只走 `service_base.coerce_value()` → `core/timeutil.local_day_start_utc()`**：
本模块不出现任何 `timezone` / `ZoneInfo`，避免出现第二份时区逻辑（docs/23 §7.6）。

## 2. 提交入口（`submit_import`）

`POST {base}/import` 的响应契约（前端可据此开发）::

    HTTP 202
    {"import_job_id": 12, "id": 12, "status": "queued",
     "file_name": "下发台账.xlsx", "file_size": 12345,
     "message": "文件已上传，正在排队解析；请轮询 GET /api/v1/imports/{id} 查看进度"}

三条硬约束：
- **流式落盘**（`put_stream` 1MB 分块），绝不 `await file.read()`；
- **不在请求内解析**（500MB 会打满容器），解析由 worker + `import_adapter` 完成；
- **缺任一必填列 → 整份 422，不进队列**（docs/23 §5.3）。为此提交前沿用同一套
  `import_adapter.open()` 只读表头区（`read_only=True` 的 openpyxl 不加载单元格数据），
  坏文件/缺列在这里就拦掉，而不是让用户传完 500MB 等 worker 报错。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Sequence

from fastapi import UploadFile
from sqlalchemy.orm import Session

from app.core.errors import AppError, validation_error
from app.core.logging import get_logger
from app.core.permissions import CurrentUser
from app.modules.ledger.constants import biz_type_of
from app.modules.ledger.spec import (
    KIND_BOOL,
    KIND_CHOICE,
    KIND_DATE,
    KIND_DATETIME,
    KIND_INT,
    KIND_STR,
    KIND_TEXT,
    FieldDef,
    LedgerSpec,
)

logger = get_logger(__name__)

#: 数据量单位码值（与 docs/23 §3.3 一致；**不在本模块猜新单位**）
UNIT_COUNT = "count"
UNIT_WAN = "wan"

#: 「无法识别」类错误前缀（docs/23 §3.3/§3.4 的字面文案，测试逐字断言）
ERR_DATE = "日期无法识别"
ERR_INT = "必须是整数"
ERR_CHOICE = "只能是"
ERR_BOOL = "只能是是/否"


# ====================================================================== 基础工具
def is_blank(value: Any) -> bool:
    """空单元格判定：`None` / 全空白字符串（Excel 里空格也算空）。"""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    return False


def _show(value: Any) -> str:
    """错误文案里的原文展示（过长截断，避免把 2000 字备注塞进失败明细）。"""
    text = "" if value is None else str(value).replace("\n", " ").strip()
    text = "" if value is None else str(value).replace("\n", " ").strip()
    return (text[:40] + "…") if len(text) > 40 else text


def text_of(value: Any) -> str:
    """任意单元格 → 去空白文本（整数值的 `123.0` 归一成 `123`，日期不带 `00:00:00`）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, datetime):
        # Excel 日期单元格 → `2026-12-10`（日精度）或 `2026-12-10 15:30`
        if (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0):
            return value.date().isoformat()
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


# ====================================================================== 数据量（docs/23 §3.3）
_UNIT_FACTORS: dict[str, tuple[float, str]] = {
    # 记号 → (换算到条/字节的倍数, 目标单位)
    "w": (10_000.0, UNIT_WAN),
    "万": (10_000.0, UNIT_WAN),
    "万条": (10_000.0, UNIT_WAN),
    "亿": (100_000_000.0, UNIT_COUNT),
    "b": (1.0, UNIT_COUNT),
    "条": (1.0, UNIT_COUNT),
    "count": (1.0, UNIT_COUNT),
    "mb": (1.0, "mb"),
    "m": (1.0, "mb"),
    "兆": (1.0, "mb"),
    "gb": (1024.0, "mb"),
    "g": (1024.0, "mb"),
    "吉": (1024.0, "mb"),
}

#: 单位列（如 `volume_unit`）的中文/别名 → 码值（docs/23 §3.3 末段）。
#: **这里只放"单位列写什么"的映射**；数值里的 `1.2GB` 折算见 `parse_volume_text`。
UNIT_ALIASES: dict[str, str] = {
    "count": "count",
    "条": "count",
    "件": "count",
    "个": "count",
    "wan": "wan",
    "万": "wan",
    "万条": "wan",
    "mb": "mb",
    "兆": "mb",
    "m": "mb",
    "gb": "gb",
    "g": "gb",
    "吉": "gb",
    "other": "other",
    "其他": "other",
    "其它": "other",
}


def parse_volume_text(raw: Any) -> tuple[int, str | None]:
    """解析「数据量」单元格 → `(整数, 建议单位码值 | None)`。

    - `1234567` / `1,234,567` / `1234567.0` → `(1234567, None)`
    - `12.3万` / `12.3w` → `(123000, "wan")`
    - `5 亿` / `5亿` → `(500000000, None)`（亿归一成条）
    - `1.2GB` → `(1229, "mb")`（1200MB 量级，向上取整到整 MB）；`800MB` → `(800, "mb")`
    - `1.5G`（无 B）→ 同上，提示单位 `mb`
    - 空 / 无法解析 → 抛 422 `VALIDATION_ERROR`（**绝不静默当 0**）
    """
    import re

    if is_blank(raw):
        raise validation_error("数据量不能为空")
    if isinstance(raw, bool):
        raise validation_error(f"数据量无法识别：{_show(raw)}")
    if isinstance(raw, int):
        return int(raw), None
    if isinstance(raw, float):
        if not raw.is_integer():
            raise validation_error(f"数据量必须是整数：{_show(raw)}")
        return int(raw), None

    text = str(raw).strip().replace(",", "").replace(" ", "").replace("，", "")
    text = text.replace("（", "(").replace("）", ")")
    text = text.replace("条", "条").replace("B", "b")
    # 单位列已单独填写时，数值里可能只剩数字（`12.3` + 单位列「万」）→ 由调用方乘倍数
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([A-Za-z\u4e00-\u9fa5]*)", text)
    if not m:
        raise validation_error(f"数据量无法识别：{_show(raw)}")
    number = float(m.group(1))
    suffix = (m.group(2) or "").strip()
    lower = suffix.lower()

    if not suffix:
        if number != int(number):
            raise validation_error(f"数据量必须是整数：{_show(raw)}")
        return int(number), None

    # 单位后缀归一（`w`/`万`/`万条`/`亿`/`gb`/`g`/`mb`/`m`/`兆`/`吉`）
    for token in (lower, suffix):
        if token in _UNIT_FACTORS:
            factor, unit = _UNIT_FACTORS[token]
            break
    else:
        raise validation_error(f"数据量单位无法识别：{_show(raw)}")

    total = number * factor
    if unit in ("mb", "gb"):
        # 存储类：归一成整 MB（`1.2GB` = 1228.8MB → 1229MB，宁可多报不可少报）
        value = int(total) if float(total).is_integer() else int(total) + 1
        return value, "mb"
    # 条 / 万 / 亿：一律整数
    if not float(total).is_integer():
        raise validation_error(f"数据量必须是整数：{_show(raw)}")
    return int(total), (UNIT_WAN if unit == UNIT_WAN else None)


def parse_volume_unit(raw: Any) -> str | None:
    """解析单位列（如「万」「GB」）→ 码值；空 → `None`（调用方按 `count`）；无法识别 → 422。"""
    if is_blank(raw):
        return None
    text = str(raw).strip().replace(" ", "").lower()
    unit = UNIT_ALIASES.get(text)
    if unit is None:
        raise validation_error(f"单位无法识别：{_show(raw)}")
    return unit


def volume_to_count(value: int, unit: str) -> int:
    """(数值, 单位码值) → 条数（导出/统计用；`mb/gb` 不做条数换算，原样返回）。"""
    if unit == UNIT_WAN:
        return int(round(int(value) * 10_000))
    return int(value)


# ====================================================================== 通用单元格归一
def parse_date_cell(raw: Any, *, label: str, required: bool) -> date | None:
    """日期单元格 → `date`（**日精度**：带时分一律截断，不报错，docs/23 §3.4）。"""
    from app.modules.ledger.service_base import coerce_date

    if is_blank(raw):
        if required:
            raise validation_error(f"{label}不能为空")
        return None
    try:
        day = coerce_date(raw)
    except AppError as exc:
        raise validation_error(f"{label}无法识别：{_show(raw)}") from exc
    if day is None:
        raise validation_error(f"{label}无法识别：{_show(raw)}")
    return day


def parse_cell(f: FieldDef, raw: Any, *, required: bool | None = None) -> Any:
    """把一个单元格按 `FieldDef.kind` 归一成"落库值"。

    与 `service_base.coerce_value()` 的关系：**时间列/文本归一/choice 全部委托给它**
    （唯一落点，见 docs/23 §3.4）；本函数只负责"导入特有的前置解析"：
    数据量顿号、单位后缀、布尔中文、空必填的明确报错文案。

    返回 `None` 表示"空值"（必填时由调用方按 `required` 判定，见 `parse_row_values`）。
    """
    req = bool(f.required) if required is None else required
    kind = f.kind

    if kind in (KIND_STR, KIND_TEXT):
        text = text_of(raw)
        if text == "":
            if req:
                raise validation_error(f"{f.label}不能为空")
            return None
        if f.max_len is not None and len(text) > int(f.max_len):
            raise validation_error(f"{f.label}超长（最多 {f.max_len} 字，当前 {len(text)} 字）")
        if f.pattern:
            import re

            if not re.fullmatch(f.pattern, text):
                raise validation_error(f"{f.label}格式不正确：{_show(text)}")
        return _apply_normalizer(f, text)

    if kind == KIND_INT:
        if is_blank(raw):
            if req:
                raise validation_error(f"{f.label}不能为空")
            return None
        if isinstance(raw, bool):
            raise validation_error(f"{f.label}必须是整数：{_show(raw)}")
        try:
            value, _unit_hint = parse_volume_text(raw)
        except AppError:
            # 统一成"字段名 + 原文"的文案（如「数据量无法识别：很多」）
            raise validation_error(f"{f.label}无法识别：{_show(raw)}") from None
        if f.min_value is not None and value < int(f.min_value):
            raise validation_error(f"{f.label}不能小于 {f.min_value}：{value}")
        if f.max_value is not None and value > int(f.max_value):
            raise validation_error(f"{f.label}不能大于 {f.max_value}：{value}")
        return value

    if kind == KIND_BOOL:
        if is_blank(raw):
            if req:
                raise validation_error(f"{f.label}不能为空")
            return None
        from app.modules.ledger.service_base import coerce_value

        try:
            return coerce_value(f, raw)
        except AppError as exc:
            raise validation_error(f"{f.label}只能是是/否：{_show(raw)}") from exc

    if kind == KIND_CHOICE:
        if is_blank(raw):
            if req:
                raise validation_error(f"{f.label}不能为空")
            return None
        hit = f.choice_value(raw)
        if hit is None:
            allowed = "、".join(str(t) for _v, t in f.choices)
            raise validation_error(f"{f.label}只能是 {allowed} 之一（或其码值）：{_show(raw)}")
        return hit

    if kind in (KIND_DATE, KIND_DATETIME):
        day = parse_date_cell(raw, label=f.label, required=req)
        if day is None:
            return None
        from app.modules.ledger.service_base import coerce_value

        # 时间列的唯一时区落点（`local_day_start_utc`）；这里只传 `date`，不传时分
        return coerce_value(f, day)

    raise validation_error(f"{f.label}：未知字段类型 {kind}")


def _apply_normalizer(f: FieldDef, text: str) -> str:
    """文本归一（`trailing_slash` 等）复用 `service_base.NORMALIZERS`，不另写一套。"""
    from app.modules.ledger.service_base import NORMALIZERS

    func = NORMALIZERS.get(f.normalize or "strip")
    out = func(text) if func else text
    return out if out not in ("", None) else ""


def parse_row_values(
    spec: LedgerSpec,
    row: Sequence[Any],
    col_index: dict[str, int],
    *,
    ignored: Sequence[str] = (),
) -> dict[str, Any]:
    """把一行 Excel 值按 `col_index`（字段 key → 列下标）归一成 payload。

    与 `service_base.build_payload` 的区别：**这里区分「没填」与「填错了」**——
    空白单元格不覆盖默认值，填错的单元格抛 422 带字段名与原文。
    """
    data: dict[str, Any] = {}
    for f in spec.fields:
        idx = col_index.get(f.key)
        if idx is None:
            continue
        raw = row[idx] if idx < len(row) else None
        if is_blank(raw):
            continue
        data[f.key] = parse_cell(f, raw)
    return data


# ====================================================================== 提交入口
def submit_import(db: Session, user: CurrentUser, spec: LedgerSpec, file: UploadFile) -> dict[str, Any]:
    """上传并创建异步导入任务（**立即返回 202，不在请求内解析**）。

    同步实现（在 `async def` 路由里直接调用）：上传流是 SpooledTemporaryFile，
    `put_stream` 内部按 1MB 分块阻塞读，没有 await 点，包成同步更好测。
    """
    from app.modules.importer import service as imp_service

    file_name = file.filename or ""
    fp = file.file
    try:
        size = _size_of(fp)
        job = imp_service.create_job_from_stream(
            db,
            user,
            fp=fp,
            file_name=file_name,
            size=size,
            mime=file.content_type,
            biz_type=spec.code,
        )
        db.commit()
        db.refresh(job)
    finally:
        try:
            fp.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响已入队任务
            pass

    # ---- 入库后、返回前：表头 lint（缺必填列 → 整份 422，并撤销刚建的任务）----
    try:
        _lint_header_or_raise(spec, job)
    except Exception:
        _discard_job(db, job)
        raise

    logger.info("台账导入任务已创建 code=%s job=%s file=%s", spec.code, job.id, file_name)
    return {
        "import_job_id": job.id,
        "id": job.id,
        "status": job.status,
        "file_name": job.file_name,
        "file_size": int(job.file_size or 0),
        "message": "文件已上传，正在排队解析；请轮询 GET /api/v1/imports/{id} 查看进度",
    }


def _size_of(fp: Any) -> int:
    """取上传流长度（游标回卷到 0，供后续分块读取）。"""
    try:
        fp.seek(0, 2)
        size = int(fp.tell())
        fp.seek(0)
        return size
    except Exception as exc:  # noqa: BLE001
        raise validation_error("无法读取上传文件大小") from exc


def _lint_header_or_raise(spec: LedgerSpec, job: Any) -> None:
    """只读表头区校验：缺任一必填列 / 表头全不识别 → 422（**不进队列**）。

    用 `read_only=True` 打开，openpyxl 只解析元数据与首行，不加载单元格数据
    （500MB 文件也不会在这里爆内存）。
    """
    from app.core.storage import get_store
    from app.modules.ledger.import_adapter import build_ledger_adapter

    if not job.file_key:
        return
    adapter = build_ledger_adapter(spec)
    stream = get_store().open_stream(job.file_key)
    wb = None
    try:
        _ws, _col_index, wb = adapter.open(stream)
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass


def _discard_job(db: Session, job: Any) -> None:
    """撤销刚建的导入任务（表头校验失败时用，避免队列里留一条注定失败的垃圾任务）。"""
    from app.core.storage import get_store

    try:
        if getattr(job, "file_key", None):
            try:
                get_store().delete(job.file_key)
            except Exception:  # noqa: BLE001 - 对象删不掉不影响撤销队列记录
                pass
        db.delete(job)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("撤销导入任务失败 job=%s：%s", getattr(job, "id", None), exc)


import_contract = {
    "method": "POST",
    "path": "{base}/import",
    "status": 202,
    "response": ["import_job_id", "id", "status", "file_name", "file_size", "message"],
    "polling": "GET /api/v1/imports/{id} => {status,total_rows,processed_rows,success_rows,failed_rows,progress}",
    "errors": {
        "413": "FILE_TOO_LARGE（> 500MB，上传前按 Content-Length 前置拦截）",
        "422": "VALIDATION_ERROR（缺必填列 / 表头无法识别）",
        "429": "IMPORT_BUSY（已有导入任务在队列中，全局并发 1）",
    },
}
_CONTRACT = import_contract


__all__ = [
    "ERR_BOOL",
    "ERR_CHOICE",
    "ERR_DATE",
    "ERR_INT",
    "UNIT_ALIASES",
    "UNIT_COUNT",
    "UNIT_WAN",
    "import_contract",
    "is_blank",
    "parse_cell",
    "parse_date_cell",
    "parse_row_values",
    "parse_volume_text",
    "parse_volume_unit",
    "submit_import",
    "text_of",
    "volume_to_count",
]
