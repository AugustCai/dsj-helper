"""台账通用服务层（docs/23a §4.3）：一次写，N 个台账复用。

`docs/23 §7` 里记录的每个坑，都在这里**做一次**，所有台账永久免疫：

| 能力 | 固定做法 |
|---|---|
| 排序 | 白名单取自 `spec.fields[].sortable`；`-` 前缀降序；**时间列 NULL 恒排最后** |
| 日期零时点 | `kind in (date, datetime)` 统一 `core/timeutil.local_day_start_utc()`（存 UTC） |
| 文本归一 | `FieldDef.normalize` → `NORMALIZERS` 函数表；`str` 默认 strip |
| 序列化 | 列表一次 `WHERE id IN (...)` 批量装配关联任务，**禁 N+1** |
| 审计 | 增/改/删逐条写 before/after 摘要；`audit_redact=True` 的列不进全文 |
| 删除 | 主表 + 关联行**服务层显式删**（不依赖 FK） |
| 分页 | `core/pagination.make_page` → `{items,total,page,page_size,pages}` |

## 关于"排序 NULL 恒排最后"

MySQL 的 `ORDER BY col DESC` **把 NULL 排在最前**（PostgreSQL 默认相反，SQLite 也把 NULL 当最小值）。
项目踩过：任务列表按 `due_at` 排序时"没设截止时间"的顶到列表头。

框架统一用**可移植写法**（不依赖任一数据库的 NULL 语义）：

    # 时间列 / 升序：NULL 视为无穷大 → 排最后
    ORDER BY CASE WHEN col IS NULL THEN 1 ELSE 0 END ASC, col ASC
    # 时间列 / 降序：NULL 视为负无穷 → 仍排最后
    ORDER BY CASE WHEN col IS NULL THEN 1 ELSE 0 END ASC, col DESC

第一排序键是表达式，第二键是列本身 —— SQLAlchemy 里用元组 `order_by(*(k1, k2, k3...))`
展开，保证顺序稳定（同值再按 id）。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import and_, case, delete, exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, not_found, validation_error
from app.core.logging import get_logger
from app.core.permissions import CurrentUser
from app.core.pagination import make_page, parse_page
from app.core.timeutil import as_iso, local_day_start_utc, local_date_of, now_utc, to_local, to_utc
from app.modules.ledger.constants import AUDIT_ACTION_PREFIX
from app.modules.ledger.spec import (
    BUILTIN_SORT_COLUMNS,
    FIELD_KIND_DERIVED,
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

#: 排序表达式里的列名白名单格式（防注入：`?sort=` 只可能是标识符）
_SORT_RE = re.compile(r"^-?[A-Za-z_][A-Za-z0-9_]*$")

#: 时间区间筛选参数后缀：`{field}_from` / `{field}_to`（闭区间，按业务自然日）
RANGE_FROM = "from"
RANGE_TO = "to"


# ====================================================================== 归一器
def _norm_none(v: Any) -> Any:
    return v


def _norm_strip(v: Any) -> Any:
    return v.strip() if isinstance(v, str) else v


def _norm_trailing_slash(v: Any) -> Any:
    """文件目录归一：多重斜杠折叠为一个、不以 `/` 结尾则补上（docs/23 §5.2 `file_path`）。"""
    if not isinstance(v, str):
        return v
    text = re.sub(r"/{2,}", "/", v.strip())
    if text and not text.endswith("/"):
        text += "/"
    return text


def _norm_trailing_slash_strip(v: Any) -> Any:
    out = _norm_trailing_slash(v)
    return out.strip() if isinstance(out, str) else out


#: 归一器名 → 函数（名字在 `spec.ALLOWED_NORMALIZERS` 里登记，此处是唯一实现）
NORMALIZERS: dict[str, Any] = {
    "none": _norm_none,
    "strip": _norm_strip,
    "trailing_slash": _norm_trailing_slash,
    "trailing_slash_strip": _norm_trailing_slash_strip,
}


# ====================================================================== 值归一
def coerce_date(value: Any) -> date | None:
    """把入参归一成 `date`（**不做时区换算**：带时分的值只取"业务自然日"）。

    - `date` 原样；`datetime` 取 `.date()`（docs/23 §3.4：带时分一律截断到当日，不报错）；
    - `str`：接受 `YYYY-MM-DD` / `YYYY/MM/DD` / `YYYYMMDD` / ISO（取日期部分）。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    head = text.replace("T", " ").split(" ")[0]
    digits = re.sub(r"\D", "", head)
    try:
        if len(digits) == 8:
            return date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
        m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", head)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError as exc:
        raise validation_error(f"日期无法识别：{value}") from exc
    raise validation_error(f"日期无法识别：{value}")


def coerce_datetime_utc(value: Any) -> datetime | None:
    """入参 → UTC naive datetime（**时区换算只用 `core/timeutil`**）。

    - `datetime`（带 tz）：`to_utc()`；naive 视为 UTC；
    - `date`：业务日零时点（`local_day_start_utc`）；
    - `str`：ISO 优先；否则按业务自然日解析后取零时点。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return to_utc(value)
    if isinstance(value, date):
        return local_day_start_utc(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return to_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        pass
    d = coerce_date(text)
    return local_day_start_utc(d) if d else None


def coerce_value(f: FieldDef, value: Any) -> Any:
    """按 FieldDef.kind 把入参归一成"落库值"（建/改/导入三入口共用）。

    时间列在这里做**零时点归一**（`local_day_start_utc`），是 `docs/23 §3.4` 的唯一落点。
    """
    if value is None:
        return None
    kind = f.kind
    if kind in (KIND_STR, KIND_TEXT):
        out = value if isinstance(value, str) else str(value)
        out = NORMALIZERS.get(f.normalize or "strip", _norm_strip)(out)
        return out if out != "" else None
    if kind == KIND_INT:
        if isinstance(value, bool):
            return int(value)
        try:
            # 允许 "1,234,567" / "1234567.0" 这类 Excel 文本（导入场景）
            text = str(value).replace(",", "").replace(" ", "").strip()
            num = float(text) if ("." in text or "e" in text.lower()) else int(text)
            return int(round(num))
        except (TypeError, ValueError) as exc:
            raise validation_error(f"{f.label}必须是整数：{value}") from exc
    if kind == KIND_BOOL:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "y", "是", "真"):
            return True
        if text in ("0", "false", "no", "n", "否", "假", ""):
            return False
        raise validation_error(f"{f.label}只能是是/否：{value}")
    if kind == KIND_CHOICE:
        hit = f.choice_value(value)
        if hit is None:
            raise validation_error(f"{f.label}只能是 {'/'.join(str(v) for v, _ in f.choices)} 之一：{value}")
        return hit
    if kind == KIND_DATE:
        # 日精度：取业务自然日零点（存 UTC）
        d = coerce_date(value)
        return local_day_start_utc(d) if d else None
    if kind == KIND_DATETIME:
        return coerce_datetime_utc(value)
    raise validation_error(f"未知字段类型：{kind}")


def validate_required(spec: LedgerSpec, data: dict[str, Any]) -> None:
    """必填校验（导入与部分更新场景在 coerce 之后调用；schema 层已挡一遍）。"""
    missing = [f.label for f in spec.required_fields if data.get(f.key) in (None, "")]
    if missing:
        raise validation_error(f"缺少必填字段：{'、'.join(missing)}", {"missing": missing})


def build_payload(spec: LedgerSpec, raw: dict[str, Any], *, require_all: bool = True) -> dict[str, Any]:
    """把入参 dict（来自 Pydantic / 导入行）变成"只含 spec 字段"的归一化 payload。

    `extra` 字段（不在 spec 里的 key）**一律丢弃**——省得有人绕过 spec 直接塞列；
    **派生列（link/multilink）/ 只读列（audit 列 id/created_at/updated_at）跳过**（库里没有派生列；
    只读列由框架/数据库维护，不能从写接口覆盖）。
    """
    writeable = [f for f in spec.fields if f.is_writable]
    out: dict[str, Any] = {}
    for f in writeable:
        if f.key not in raw:
            continue
        out[f.key] = coerce_value(f, raw.get(f.key))
    if require_all:
        for f in writeable:
            out.setdefault(f.key, coerce_value(f, f.default) if f.default is not None else None)
    return out


# ====================================================================== 自定义字段（docs/33 P2）
def _custom_defs(spec: Any) -> dict[str, Any]:
    return getattr(spec, "custom_defs", None) or {}


def _is_custom(spec: Any, key: str) -> bool:
    return key in _custom_defs(spec)


def _custom_value_model():
    from app.modules.ledger_config.models import LedgerCustomValue

    return LedgerCustomValue


def split_custom_payload(spec: Any, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """把归一层 payload 拆成 `(内置字段 dict, 自定义字段 dict)`。"""
    defs = _custom_defs(spec)
    if not defs:
        return dict(payload), {}
    builtin: dict[str, Any] = {}
    custom: dict[str, Any] = {}
    for key, value in payload.items():
        (custom if key in defs else builtin)[key] = value
    return builtin, custom


def _stored_columns(f: FieldDef, value: Any) -> dict[str, Any]:
    """自定义字段「落库值」→ `ledger_custom_value` 类型列字典。"""
    if f.kind in (KIND_STR, KIND_TEXT, KIND_CHOICE):
        return {"val_str": str(value), "val_int": None, "val_dt": None}
    if f.kind == KIND_INT:
        return {"val_str": None, "val_int": int(value), "val_dt": None}
    if f.kind == KIND_BOOL:
        return {"val_str": None, "val_int": 1 if value else 0, "val_dt": None}
    if f.kind in (KIND_DATE, KIND_DATETIME):
        return {"val_str": None, "val_int": None, "val_dt": value}
    raise validation_error(f"未知自定义字段类型：{f.kind}")


def load_custom_values(db: Session, spec: Any, row_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """批量读取自定义字段值（**一次查询**，禁止逐行）：`{row_id: {field_key: 带类型值}}`。"""
    defs = _custom_defs(spec)
    if not defs or not row_ids:
        return {}
    V = _custom_value_model()
    ids = [int(i) for i in row_ids]
    rows = db.execute(
        select(V).where(V.ledger_code == spec.code, V.row_id.in_(ids))
    ).scalars().all()
    all_map = {f.key: f for f in _all_fields(spec)}
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        f = all_map.get(r.field_key)
        if f is None or f.key not in defs:
            continue
        if f.kind in (KIND_STR, KIND_TEXT, KIND_CHOICE):
            val = r.val_str
        elif f.kind == KIND_INT:
            val = r.val_int
        elif f.kind == KIND_BOOL:
            val = None if r.val_int is None else bool(r.val_int)
        elif f.kind in (KIND_DATE, KIND_DATETIME):
            val = r.val_dt
        else:
            continue
        if val is None:
            continue
        out.setdefault(int(r.row_id), {})[r.field_key] = val
    return out


def write_custom_values(db: Session, spec: Any, row_id: int, values: dict[str, Any]) -> None:
    """写入/清空单行的自定义字段值（**只处理传入的 key**；空值删除值行，不写 NULL 行）。"""
    defs = _custom_defs(spec)
    if not defs:
        return
    keys = [k for k in values if k in defs]
    if not keys:
        return
    V = _custom_value_model()
    all_map = {f.key: f for f in _all_fields(spec)}
    existing = {
        r.field_key: r
        for r in db.execute(
            select(V).where(V.ledger_code == spec.code, V.row_id == int(row_id), V.field_key.in_(keys))
        ).scalars().all()
    }
    for key in keys:
        f = all_map.get(key)
        if f is None:
            continue
        value = values.get(key)
        row = existing.get(key)
        if value is None or (isinstance(value, str) and value == ""):
            if row is not None:
                db.delete(row)
            continue
        cols = _stored_columns(f, value)
        if row is None:
            row = V(ledger_code=spec.code, row_id=int(row_id), field_key=key)
            db.add(row)
        for col, val in cols.items():
            setattr(row, col, val)
    db.flush()


def delete_custom_values(db: Session, spec: Any, row_id: int) -> int:
    """删除单行全部自定义字段值（台账行真删时服务层显式清理）。"""
    if not _custom_defs(spec):
        return 0
    V = _custom_value_model()
    res = db.execute(delete(V).where(V.ledger_code == spec.code, V.row_id == int(row_id)))
    return int(res.rowcount or 0)


def _custom_value_attr(f: FieldDef) -> Any:
    V = _custom_value_model()
    if f.kind in (KIND_STR, KIND_TEXT, KIND_CHOICE):
        return V.val_str
    if f.kind in (KIND_INT, KIND_BOOL):
        return V.val_int
    if f.kind in (KIND_DATE, KIND_DATETIME):
        return V.val_dt
    raise validation_error(f"未知自定义字段类型：{f.kind}")


def _custom_value_expr(spec: Any, model: Any, f: FieldDef):
    """自定义字段排序用相关标量子查询：`(SELECT val_* ... WHERE row_id = model.id AND field_key = f.key LIMIT 1)`。"""
    V = _custom_value_model()
    col = _custom_value_attr(f)
    # 唯一键 (ledger_code,row_id,field_key) 保证至多一行，无需 LIMIT（避免部分 MySQL 版本对
    # ORDER BY 内带 LIMIT 的相关子查询限制）
    return (
        select(col)
        .where(V.ledger_code == spec.code, V.row_id == model.id, V.field_key == f.key)
        .correlate(model)
        .scalar_subquery()
    )


def _custom_exists(spec: Any, model: Any, f: FieldDef, condition: Any) -> Any:
    """自定义字段筛选存在性子查询（EXISTS 避免 JOIN 放大行数/影响 COUNT）。"""
    V = _custom_value_model()
    return exists(
        select(1)
        .select_from(V)
        .where(V.ledger_code == spec.code, V.row_id == model.id, V.field_key == f.key, condition)
    )


# ====================================================================== 审计
def audit_action(spec: LedgerSpec, verb: str) -> str:
    """审计 action：`ledger.create` / `ledger.update` / `ledger.delete` …（target_type = spec.code）。"""
    return f"{AUDIT_ACTION_PREFIX}.{verb}"


def _all_fields(spec: Any) -> tuple[FieldDef, ...]:
    """全部字段（含被台账设置隐藏的）：序列化/审计用。

    `ResolvedLedger.fields` 只含**可见**字段；隐藏字段的值仍保留并随 GET 返回（D3：隐藏非脱敏）。
    """
    return tuple(getattr(spec, "all_fields", None) or spec.fields)


def audit_snapshot(spec: Any, row: Any, *, custom_values: dict[str, Any] | None = None) -> dict[str, Any]:
    """审计 before/after 摘要：`audit_redact=True` 的列只留"有值/无值"；含自定义字段当前值。"""
    defs = _custom_defs(spec)
    custom_values = custom_values or {}
    out: dict[str, Any] = {"id": getattr(row, "id", None)}
    for f in _all_fields(spec):
        if f.kind in FIELD_KIND_DERIVED:
            continue  # 派生列不存在于模型上
        if f.key in defs:
            value = custom_values.get(f.key)
        else:
            value = getattr(row, f.key, None)
        if f.audit_redact:
            out[f.key] = "***" if value not in (None, "") else None
        elif isinstance(value, datetime):
            out[f.key] = as_iso(value)
        elif isinstance(value, date):
            out[f.key] = value.isoformat()
        else:
            out[f.key] = value
    return out


def _record(
    db: Session,
    user: CurrentUser | None,
    *,
    action: str,
    spec: LedgerSpec,
    target_id: Any,
    before: Any = None,
    after: Any = None,
    extra: Any = None,
) -> None:
    """调 `audit.service.record()`；**任何异常都不影响业务**（该函数自身也 try/except）。"""
    try:
        from app.modules.audit.service import record as audit_record
    except ImportError:  # pragma: no cover - 审计模块未就绪
        return
    try:
        audit_record(
            db,
            user=user,
            action=action,
            target_type=spec.code,
            target_id=target_id,
            before=before,
            after=after,
            extra=extra,
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败绝不能影响业务
        logger.debug("台账审计写入失败（已忽略）：%s %s", action, exc)


# ====================================================================== 序列化
def _serialize_field_value(out: dict[str, Any], f: FieldDef, value: Any) -> None:
    """单字段写进序列化 dict（内置与自定义字段同一套 `_on` / `_label` 约定）。"""
    if f.kind == KIND_DATE:
        # 时间列的两种表示：`*` = UTC ISO（入库真值），`*_on` = 业务自然日（展示/筛选口径）
        out[f.key] = as_iso(value) if isinstance(value, datetime) else None
        if isinstance(value, datetime):
            day = local_date_of(value)
            out[f"{f.key}_on"] = day.isoformat() if day else None
        elif value is not None:
            out[f"{f.key}_on"] = value.isoformat() if hasattr(value, "isoformat") else value
    elif f.kind == KIND_DATETIME:
        out[f.key] = as_iso(value) if isinstance(value, datetime) else None
        if isinstance(value, datetime):
            # datetime 的 `_on` = 业务时区完整时间字符串（`YYYY-MM-DD HH:mm:ss`，展示/编辑回填用；
            # 前端绝不做时区换算；导出仍走 raw 由 excel._time_cell 转本地时间）
            out[f"{f.key}_on"] = to_local(value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
    elif f.kind == KIND_CHOICE:
        out[f.key] = value
        out[f"{f.key}_label"] = f.choice_map.get(str(value)) if value not in (None, "") else None
    else:
        out[f.key] = value


def serialize_row(spec: Any, row: Any) -> dict[str, Any]:
    """单行 → dict（按 `all_fields`，含隐藏字段占位与自定义字段占位；自定义实际值由 `serialize_many` 批量合并）。

    `*_on` 字段：时序（`date`）列额外给业务自然日字符串（`delivered_on` 这类），
    避免前端自行做时区换算（AGENTS.md 反复强调的伤口）。
    """
    out: dict[str, Any] = {"id": row.id}
    for f in _all_fields(spec):
        if f.kind in FIELD_KIND_DERIVED:
            # 派生列（如「下发任务名称」）由 `serialize_many` 从关联表装配，不读模型属性
            out.setdefault(f.key, None)
            continue
        value = getattr(row, f.key, None)
        _serialize_field_value(out, f, value)
    out.update(
        {
            "created_by": getattr(row, "created_by", None),
            "created_at": as_iso(getattr(row, "created_at", None)),
            "updated_by": getattr(row, "updated_by", None),
            "updated_at": as_iso(getattr(row, "updated_at", None)),
        }
    )
    return out


def user_name_map(db: Session, user_ids: Iterable[int | None]) -> dict[int, str]:
    """一次批量取用户显示名（**禁止逐行 `db.get`**）。"""
    ids = {int(u) for u in user_ids if u}
    if not ids:
        return {}
    try:
        from app.modules.user.models import SysUser

        rows = db.execute(select(SysUser.id, SysUser.display_name).where(SysUser.id.in_(list(ids)))).all()
    except Exception as exc:  # noqa: BLE001 - 用户表缺失不应让列表 500
        logger.debug("批量取用户名失败：%s", exc)
        return {}
    return {int(r[0]): r[1] for r in rows}


def serialize_many(db: Session, spec: LedgerSpec, rows: Sequence[Any], *, with_task_link: bool = True) -> list[dict[str, Any]]:
    """列表批量序列化：**一次**取关联任务，禁止 N+1（docs/23 §7.10）。

    返回给前端的每个 item 额外带 `tasks / task_count / task_dead_count`（仅 `task_link` 台账），
    以及 `created_by_name / updated_by_name`。
    """
    items = [serialize_row(spec, r) for r in rows]
    # 自定义字段值一次批量装配（禁止 N+1）：内置占位之外覆盖真实值（含隐藏字段，GET 仍返回）
    defs = _custom_defs(spec)
    if defs and items:
        custom_vals = load_custom_values(db, spec, [int(i["id"]) for i in items])
        custom_field_map = {f.key: f for f in _all_fields(spec) if f.key in defs}
        for item in items:
            rv = custom_vals.get(int(item["id"]), {})
            for key, f in custom_field_map.items():
                _serialize_field_value(item, f, rv.get(key))
    names = user_name_map(
        db,
        [getattr(r, "created_by", None) for r in rows] + [getattr(r, "updated_by", None) for r in rows],
    )
    for item in items:
        item["created_by_name"] = names.get(item["created_by"]) if item.get("created_by") else None
        item["updated_by_name"] = names.get(item["updated_by"]) if item.get("updated_by") else None

    if spec.task_link is not None and with_task_link and items:
        from app.modules.ledger import task_link as link_service

        links = link_service.links_of(db, spec, [int(i["id"]) for i in items])
        for item in items:
            tasks = links.get(int(item["id"]), [])
            item["tasks"] = tasks
            item["task_count"] = len(tasks)
            item["task_dead_count"] = sum(1 for t in tasks if t.get("deleted"))
    return items


# ====================================================================== 排序
def _null_last_terms(model: Any, column_name: str, desc_flag: bool) -> list[Any]:
    """`(NULL 恒排最后)` 的可移植排序键：先按"是否 NULL"，再按列本身。

    见模块顶部说明：MySQL 的 NULL 语义与 PG/SQLite 不同，必须用 CASE 抹平。
    """
    col = getattr(model, column_name)
    is_null = case((col.is_(None), 1), else_=0)
    return [is_null.asc(), col.desc() if desc_flag else col.asc()]


def parse_sort(spec: LedgerSpec, sort: str | None) -> list[tuple[str, bool]]:
    """解析 `?sort=-delivered_at,subject` → `[("delivered_at", True), ("subject", False)]`。

    **白名单只来自 spec**：不在 `sortable` 里的列静默忽略（`?sort=` 不能注入任意列）——
    与 `core/pagination.apply_sort(allowed=...)` 同一口径。全部非法时退回 `spec.default_sort`。

    审计列（`id/created_at/updated_at/...`，见 `spec.BUILTIN_SORT_COLUMNS`）**永远可排**：
    它们由 `LedgerBase` 提供，不需要 spec 重复声明 `sortable`。
    """
    # `fields` 是生效可见字段（ResolvedLedger）或全部字段（裸 spec）：隐藏字段不参与写入/校验
    model_keys = {f.key for f in spec.fields}
    allowed = set(spec.sortable_keys) | set(BUILTIN_SORT_COLUMNS)

    def _pick(raw_sort: str) -> list[tuple[str, bool]]:
        chosen: list[tuple[str, bool]] = []
        for raw in str(raw_sort or "").split(","):
            part = raw.strip()
            if not part or not _SORT_RE.match(part):
                continue
            desc_flag = part.startswith("-")
            col = part.lstrip("-")
            if col not in allowed:
                continue
            if col not in model_keys and col not in BUILTIN_SORT_COLUMNS:
                continue
            if any(col == c for c, _ in chosen):
                continue
            chosen.append((col, desc_flag))
        return chosen

    chosen = _pick(sort or "")
    if chosen:
        return chosen
    return _pick(spec.default_sort or "")


def apply_ledger_sort(stmt: Any, spec: LedgerSpec, sort: str | None, model: Any = None):
    """应用白名单排序 + **时间列 NULL 恒排最后** + 稳定兜底 `id`。"""
    model = model or spec.resolve_model()
    keys: list[Any] = []
    for col, desc_flag in parse_sort(spec, sort):
        if _is_custom(spec, col):
            f = spec.field_map.get(col)
            if f is None:
                continue
            expr = _custom_value_expr(spec, model, f)
            # 自定义字段缺失值多：统一 NULL 恒排最后（先按是否 NULL，再按值）
            keys.append(case((expr.is_(None), 1), else_=0).asc())
            keys.append(expr.desc() if desc_flag else expr.asc())
            continue
        is_time = col in spec.time_columns
        if is_time:
            keys.extend(_null_last_terms(model, col, desc_flag))
        else:
            column = getattr(model, col, None)
            if column is None:
                continue
            keys.append(column.desc() if desc_flag else column.asc())
    # 稳定兜底：同值再按 id（否则分页翻页会"重复/漏行"）
    id_col = getattr(model, "id", None)
    if id_col is not None and not any(getattr(k, "key", None) == "id" for k in keys):
        keys.append(id_col.desc())
    return stmt.order_by(*keys) if keys else stmt


# ====================================================================== 查询参数
def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _next_day(dt: datetime) -> date:
    """取 UTC 时间点对应的**业务自然日**的次日（用于闭区间上界 `< 次日零时`）。"""
    day = local_date_of(dt) or now_utc().date()
    return date.fromordinal(day.toordinal() + 1)


def build_where(
    spec: LedgerSpec,
    *,
    model: Any = None,
    filters: dict[str, Any] | None = None,
    keyword: str | None = None,
    ids: Sequence[int] | None = None,
) -> list[Any]:
    """按 spec 自动生成筛选条件（**服务端唯一口径**，导出的筛选复用本函数）。

    - `filters` 的 key 支持三种形态：
        * `{field}`          —— 普通字段等值（str 用 `like %v%`？不：等值，模糊走 keyword）；
        * `{field}_from/{field}_to` —— **时间列区间（闭区间，按业务自然日）**：
          `from` 取当日 `00:00:00`（北京时间→UTC），`to` 取当日 `23:59:59.999999`；
        * `{field}_min/{field}_max` —— int 区间。
    - `keyword`：对 `spec.search_columns` 做 OR 模糊匹配。
    - `ids`：导出选中行。
    """
    model = model or spec.resolve_model()
    clauses: list[Any] = []
    filters = {k: v for k, v in (filters or {}).items() if not _is_empty(v)}
    has_custom = bool(_custom_defs(spec))
    V = _custom_value_model() if has_custom else None

    # ---- 时间区间（先处理，避免被后面的等值逻辑误判）----
    for f in spec.fields:
        if f.kind not in (KIND_DATE, KIND_DATETIME):
            continue
        if _is_custom(spec, f.key):
            lo = filters.get(f"{f.key}_{RANGE_FROM}")
            hi = filters.get(f"{f.key}_{RANGE_TO}")
            if not _is_empty(lo):
                start = coerce_value(f, lo)
                if start is not None:
                    clauses.append(_custom_exists(spec, model, f, V.val_dt >= to_utc(start)))
            if not _is_empty(hi):
                end_start = coerce_value(f, hi)
                if end_start is not None:
                    clauses.append(
                        _custom_exists(spec, model, f, V.val_dt < local_day_start_utc(_next_day(end_start)))
                    )
            continue
        col = getattr(model, f.key, None)
        if col is None:
            continue
        lo = filters.get(f"{f.key}_{RANGE_FROM}")
        hi = filters.get(f"{f.key}_{RANGE_TO}")
        if not _is_empty(lo):
            start = coerce_value(f, lo)
            if start is not None:
                clauses.append(col >= to_utc(start))
        if not _is_empty(hi):
            end_start = coerce_value(f, hi)
            if end_start is not None:
                # 闭区间：结束日的 23:59:59.999999 === `col < 次日零时`（跨月/跨年/跨时区都安全）
                clauses.append(col < local_day_start_utc(_next_day(end_start)))

    for f in spec.fields:
        if f.kind in (KIND_DATE, KIND_DATETIME):
            # 时间列只支持区间筛选（等值筛选对日精度数据毫无意义）
            continue
        if _is_custom(spec, f.key):
            raw = filters.get(f.key)
            if not _is_empty(raw):
                value = coerce_value(f, raw)
                if value is not None:
                    if f.kind == KIND_BOOL:
                        cond = V.val_int == (1 if value else 0)
                    elif f.kind == KIND_INT:
                        cond = V.val_int == int(value)
                    else:
                        cond = V.val_str == str(value)
                    clauses.append(_custom_exists(spec, model, f, cond))
                continue
            if f.kind == KIND_INT:
                conds = []
                lo = filters.get(f"{f.key}_min")
                hi = filters.get(f"{f.key}_max")
                if not _is_empty(lo):
                    conds.append(V.val_int >= int(coerce_value(f, lo)))
                if not _is_empty(hi):
                    conds.append(V.val_int <= int(coerce_value(f, hi)))
                if conds:
                    clauses.append(_custom_exists(spec, model, f, and_(*conds)))
            continue
        col = getattr(model, f.key, None)
        if col is None:
            continue
        raw = filters.get(f.key)
        if not _is_empty(raw):
            value = coerce_value(f, raw)
            if value is not None:
                clauses.append(col == value)
            continue
        if f.kind == KIND_INT:
            lo = filters.get(f"{f.key}_min")
            hi = filters.get(f"{f.key}_max")
            if not _is_empty(lo):
                clauses.append(col >= coerce_value(f, lo))
            if not _is_empty(hi):
                clauses.append(col <= coerce_value(f, hi))

    if not _is_empty(keyword):
        like = f"%{str(keyword).strip()}%"
        parts = []
        for key in spec.search_columns:
            if has_custom and _is_custom(spec, key):
                f = spec.field_map.get(key)
                if f is not None:
                    parts.append(_custom_exists(spec, model, f, V.val_str.like(like)))
                continue
            col = getattr(model, key, None)
            if col is not None:
                parts.append(col.like(like))
        if parts:
            clauses.append(or_(*parts))

    if ids:
        cleaned = [int(i) for i in ids]
        if cleaned:
            clauses.append(model.id.in_(cleaned))
    return clauses


def build_query(
    spec: LedgerSpec,
    db: Session,
    *,
    filters: dict[str, Any] | None = None,
    keyword: str | None = None,
    ids: Sequence[int] | None = None,
    sort: str | None = None,
):
    """列表/导出共用的查询构造（**导出必须复用本函数**，保证口径一致）。"""
    model = spec.resolve_model()
    stmt = select(model)
    clauses = build_where(spec, model=model, filters=filters, keyword=keyword, ids=ids)
    if clauses:
        stmt = stmt.where(and_(*clauses))
    return apply_ledger_sort(stmt, spec, sort, model=model)


def count_query(db: Session, stmt: Any) -> int:
    return int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)


def list_rows(
    spec: LedgerSpec,
    db: Session,
    *,
    filters: dict[str, Any] | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str | None = None,
) -> dict[str, Any]:
    """分页列表：返回 `{items,total,page,page_size,pages}`（复用 `core/pagination.make_page`）。"""
    params = parse_page(page=page, page_size=page_size, sort=sort or spec.default_sort)
    params.sort = sort or spec.default_sort
    stmt = build_query(spec, db, filters=filters, keyword=keyword, sort=params.sort)
    total = count_query(db, stmt)
    rows = db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all()
    items = serialize_many(db, spec, rows)
    return make_page(items, total, params)


def get_row(db: Session, spec: LedgerSpec, row_id: int) -> Any:
    """取一行；不存在 → 404 `LEDGER_NOT_FOUND`。"""
    model = spec.resolve_model()
    row = db.get(model, int(row_id))
    if row is None:
        raise AppError("LEDGER_NOT_FOUND", f"{spec.title}记录不存在", 404, {"id": row_id, "code": spec.code})
    return row


def get_detail(db: Session, spec: LedgerSpec, row_id: int) -> dict[str, Any]:
    row = get_row(db, spec, row_id)
    return serialize_many(db, spec, [row])[0]


# ====================================================================== 写：增 / 改 / 删
def create_row(
    db: Session,
    spec: LedgerSpec,
    data: dict[str, Any],
    user: CurrentUser,
    *,
    task_ids: Sequence[int] | None = None,
) -> Any:
    """新建（写审计 `ledger.create`）。`data` 已经过 schema 校验，这里再做 kind 归一并落库。"""
    model = spec.resolve_model()
    payload = build_payload(spec, data, require_all=True)
    validate_required(spec, payload)
    builtin_payload, custom_payload = split_custom_payload(spec, payload)
    row = model(**builtin_payload, created_by=getattr(user, "id", None), created_at=now_utc(), updated_at=now_utc())
    db.add(row)
    db.flush()
    if custom_payload:
        write_custom_values(db, spec, row.id, custom_payload)

    if spec.task_link is not None and task_ids is not None:
        from app.modules.ledger import task_link as link_service

        link_service.replace_links(db, spec, row.id, task_ids, user)

    custom_vals = load_custom_values(db, spec, [row.id]).get(row.id, {}) if _custom_defs(spec) else {}
    _record(
        db,
        user,
        action=audit_action(spec, "create"),
        spec=spec,
        target_id=row.id,
        after=audit_snapshot(spec, row, custom_values=custom_vals),
    )
    return row


def update_row(
    db: Session,
    spec: LedgerSpec,
    row_id: int,
    data: dict[str, Any],
    user: CurrentUser,
    *,
    task_ids: Sequence[int] | None = None,
) -> Any:
    """全量更新（写审计 `ledger.update`，before/after 摘要）。

    ⚠️ 与 `docs/23 §5.2` 一致：`task_ids` **传了就整体替换关联**，不传（None）则保持原关联不动。
    """
    row = get_row(db, spec, row_id)
    defs = _custom_defs(spec)
    before_custom = load_custom_values(db, spec, [row.id]).get(row.id, {}) if defs else {}
    before = audit_snapshot(spec, row, custom_values=before_custom)
    payload = build_payload(spec, data, require_all=False)
    builtin_payload, custom_payload = split_custom_payload(spec, payload)
    # 只更新本次请求真正带来的字段（PUT 语义在本框架里按"传了什么改什么"实现：
    # 前端总是整表提交，两者等价；而导入走同一函数时只需给变更列）
    for key, value in builtin_payload.items():
        setattr(row, key, value)
    new_custom = dict(before_custom)
    new_custom.update(custom_payload)
    # 必填校验要按"落库后的最终状态"做（内置读属性 + 自定义读合并后的值；不碰派生列/只读列）
    writeable = [f for f in spec.fields if f.is_writable]
    final = {
        f.key: (new_custom.get(f.key) if f.key in defs else getattr(row, f.key, None))
        for f in writeable
    }
    validate_required(spec, final)
    row.updated_by = getattr(user, "id", None)
    row.updated_at = now_utc()
    db.flush()
    if custom_payload:
        write_custom_values(db, spec, row.id, custom_payload)

    if spec.task_link is not None and task_ids is not None:
        from app.modules.ledger import task_link as link_service

        link_service.replace_links(db, spec, row.id, task_ids, user)

    after_custom = load_custom_values(db, spec, [row.id]).get(row.id, {}) if defs else {}
    after = audit_snapshot(spec, row, custom_values=after_custom)
    changed = {
        k: {"before": before.get(k), "after": after.get(k)}
        for k in after
        if before.get(k) != after.get(k) and k != "id"
    }
    _record(
        db,
        user,
        action=audit_action(spec, "update"),
        spec=spec,
        target_id=row.id,
        before=before,
        after=after,
        extra={"changed": sorted(changed)} if changed else None,
    )
    return row


def delete_row(db: Session, spec: LedgerSpec, row_id: int, user: CurrentUser) -> None:
    """真删（`docs/23 §1 D5`）：**主表 + 关联行 + 自定义字段值服务层显式删**（不依赖 FK），并审计存量快照。"""
    row = get_row(db, spec, row_id)
    defs = _custom_defs(spec)
    before_custom = load_custom_values(db, spec, [row.id]).get(row.id, {}) if defs else {}
    before = audit_snapshot(spec, row, custom_values=before_custom)
    link_count = 0
    if spec.task_link is not None:
        from app.modules.ledger import task_link as link_service

        link_count = link_service.delete_links(db, spec, row.id)
    value_count = delete_custom_values(db, spec, row.id)
    db.delete(row)
    db.flush()
    _record(
        db,
        user,
        action=audit_action(spec, "delete"),
        spec=spec,
        target_id=row_id,
        before=before,
        extra={"deleted_links": link_count, "deleted_custom_values": value_count},
    )


__all__ = [
    "NORMALIZERS",
    "RANGE_FROM",
    "RANGE_TO",
    "apply_ledger_sort",
    "audit_action",
    "audit_snapshot",
    "build_payload",
    "build_query",
    "build_where",
    "coerce_date",
    "coerce_datetime_utc",
    "coerce_value",
    "count_query",
    "create_row",
    "delete_custom_values",
    "delete_row",
    "get_detail",
    "get_row",
    "list_rows",
    "load_custom_values",
    "parse_sort",
    "serialize_many",
    "serialize_row",
    "split_custom_payload",
    "update_row",
    "user_name_map",
    "validate_required",
    "write_custom_values",
]
