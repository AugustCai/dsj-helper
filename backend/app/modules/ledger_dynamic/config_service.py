"""动态台账定义层（docs/31 §5 / §7.1 A 组）：CRUD + 校验 + 审计。

**这一层不执行任何用户 SQL**（试跑与查询在 P2 的 `query_service`，且必须过
`adapters.base.assert_readonly_sql()`）。这里只做三件事：

1. **静态校验**：宿主台账存在、数据源可用、SQL 是单条只读 `SELECT/WITH`、列映射自洽；
2. **落库**：定义 + 列映射（列映射**整体替换**，不做逐列 diff —— 没有独立生命周期）；
3. **审计**：`target_type="ledger_dynamic"`，before/after 含 `sql_text` / `ds_id` / `host_ledger_code`。
   改挂宿主 = 改可见性，必须留痕（§14 / R6）。

⚠️ **校验口径的两处硬约束**（§5.4，都有回归用例）：
- `visible=0` 的列**不允许**配筛选（`filter_mode != none`）→ 会出现"看不见的筛选条件"；
- `like` 只能配在 `str` 列上 → 配在 `int` 上永远匹配不到，属管理员配错，保存时就拦。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import AdapterError, assert_readonly_sql
from app.core.errors import AppError, conflict, not_found
from app.core.logging import get_logger
from app.core.timeutil import now_utc
from app.modules.audit import service as audit_service
from app.modules.ledger.spec import REGISTRY, SPECS
from app.modules.ledger_dynamic.constants import (
    ALIAS_RE,
    AUDIT_TARGET_TYPE,
    EXACT_KINDS,
    FILTER_EXACT,
    FILTER_LIKE,
    FILTER_NONE,
    KIND_SET,
    LIKE_KINDS,
    MAX_COLUMNS,
    SQL_MAX_LEN,
    effective_max_rows,
)
from app.modules.ledger_dynamic.models import LedgerDynamicCol, LedgerDynamicDef
from app.modules.ledger_dynamic.schemas import DynamicColIn, DynamicDefCreateIn, DynamicDefUpdateIn

logger = get_logger(__name__)

#: 只允许以 SELECT / WITH 开头（Q6：**不允许 SHOW / DESC**，那是巡检的语义，不是台账数据）
_QUERY_HEAD_RE = re.compile(r"^\s*\(*\s*(select|with)\b", re.IGNORECASE)


# ====================================================================== 归一 / 静态校验
def normalize_sql(sql_text: str) -> str:
    """去首尾空白 + **至多去掉一个**结尾分号（§4.5）。

    只去"语句末字符"的那一个：中间的 `;` 是多语句，必须留给闸门去拒绝（不在这里猜测拆分）。
    """
    text = (sql_text or "").strip()
    if text.endswith(";"):
        text = text[:-1].rstrip()
    return text


def assert_query_sql(sql_text: str) -> str:
    """静态只读校验：返回归一后的 SQL；不合法抛 422 `DYNAMIC_LEDGER_SQL_NOT_READONLY`。

    两道：
    ① 头必须是 SELECT / WITH（Q6 不允许 SHOW/DESC）；
    ② 交给**全局闸门** `assert_readonly_sql()`（T1 CTE 放行 / T2 函数黑名单 / T2' 引号包裹 / T5 `/*!`）。
       闸门是唯一事实来源 —— **不在这里另写一份关键字黑名单**，否则两处口径必然漂移。
    """
    text = normalize_sql(sql_text)
    if not text:
        raise AppError("DYNAMIC_LEDGER_SQL_NOT_READONLY", "查询语句不能为空", 422, {"reason": "empty"})
    if len(text) > SQL_MAX_LEN:
        raise AppError(
            "DYNAMIC_LEDGER_SQL_TOO_LONG",
            f"查询语句过长（{len(text)} 字符，上限 {SQL_MAX_LEN}）",
            422,
            {"length": len(text), "max": SQL_MAX_LEN},
        )
    if not _QUERY_HEAD_RE.match(text):
        raise AppError(
            "DYNAMIC_LEDGER_SQL_NOT_READONLY",
            "只允许 SELECT / WITH 开头的只读查询（不支持 SHOW / DESC / 任何写语句）",
            422,
            {"reason": "head", "head": text[:40]},
        )
    try:
        assert_readonly_sql(text)
    except AdapterError as exc:
        raise AppError(
            "DYNAMIC_LEDGER_SQL_NOT_READONLY",
            exc.message,
            422,
            {"reason": "readonly_gate", "error_type": exc.error_type},
        ) from exc
    return text


def _require_host(host_code: str) -> Any:
    spec = REGISTRY.get((host_code or "").strip())
    if spec is None:
        raise AppError(
            "DYNAMIC_LEDGER_HOST_INVALID",
            f"挂载的台账页面 {host_code!r} 不存在或已下线",
            422,
            {"host_ledger_code": host_code, "available": sorted(REGISTRY)},
        )
    return spec


def _require_ds(db: Session, ds_id: int) -> Any:
    from app.modules.datasource.models import Datasource

    ds = db.get(Datasource, int(ds_id))
    if ds is None:
        raise not_found("数据源")
    if not ds.enabled:
        raise conflict(
            "DYNAMIC_LEDGER_DS_DISABLED",
            f"数据源「{ds.name}」已停用，请先启用或换一个",
            {"ds_id": ds.id, "name": ds.name},
        )
    return ds


def validate_columns(columns: Iterable[DynamicColIn], *, default_sort: str | None) -> list[dict[str, Any]]:
    """列映射自洽性校验（不做执行期校验：列是否真的在结果里由试跑/查询时判定）。"""
    rows = list(columns or [])
    if not rows:
        raise AppError("DYNAMIC_LEDGER_COLUMN_INVALID", "至少需要配置 1 个列映射", 422, {"reason": "empty"})
    if len(rows) > MAX_COLUMNS:
        raise AppError(
            "DYNAMIC_LEDGER_COLUMN_INVALID",
            f"列映射过多（{len(rows)} 列，上限 {MAX_COLUMNS}）",
            422,
            {"count": len(rows), "max": MAX_COLUMNS},
        )

    seen: set[str] = set()
    dup: list[str] = []
    payload: list[dict[str, Any]] = []
    for col in rows:
        alias = col.alias
        if alias in seen:
            dup.append(alias)
        seen.add(alias)
        if col.kind not in KIND_SET:  # 双保险：schema 已拦，服务层也要能独立拒绝
            raise AppError(
                "DYNAMIC_LEDGER_COLUMN_INVALID",
                f"列 {alias} 的类型 {col.kind!r} 不合法",
                422,
                {"alias": alias, "allowed": sorted(KIND_SET)},
            )
        # 目前 EXACT_KINDS 覆盖全部 6 种 kind，这个分支是**给未来新增 kind 的护栏**：
        # 新 kind 若不适合 `col = %s` 精确匹配，必须显式从 EXACT_KINDS 里排除，而不是悄悄放行。
        if col.filter_mode == FILTER_EXACT and col.kind not in EXACT_KINDS:
            raise AppError(
                "DYNAMIC_LEDGER_COLUMN_INVALID",
                f"列 {alias} 的类型 {col.kind} 不支持精准筛选",
                422,
                {"alias": alias, "filter_mode": col.filter_mode},
            )
        if col.filter_mode == FILTER_LIKE and col.kind not in LIKE_KINDS:
            raise AppError(
                "DYNAMIC_LEDGER_FILTER_KIND",
                f"列 {alias} 是 {col.kind} 类型，模糊查询只能配在文本列上",
                422,
                {"alias": alias, "kind": col.kind, "filter_mode": col.filter_mode},
            )
        # 看不见的筛选条件（§5.4 定死）：visible=0 只能是 none
        if not col.visible and col.filter_mode != FILTER_NONE:
            raise AppError(
                "DYNAMIC_LEDGER_HIDDEN_FILTER",
                f"列 {alias} 不在列表显示（visible=0），不能配筛选条件——用户会不知道数据为什么被过滤",
                422,
                {"alias": alias, "filter_mode": col.filter_mode},
            )
        payload.append(
            {
                "alias": alias,
                "label": col.label,
                "kind": col.kind,
                "visible": bool(col.visible),
                "exportable": bool(col.exportable),
                "sortable": bool(col.sortable),
                "filter_mode": col.filter_mode,
                "sort": int(col.sort or 0),
                "hint": (col.hint or "").strip() or None,
            }
        )
    if dup:
        raise conflict(
            "DYNAMIC_LEDGER_COLUMN_DUPLICATE",
            f"列名重复：{', '.join(sorted(set(dup)))}",
            {"duplicates": sorted(set(dup))},
        )
    if len({p["label"] for p in payload}) != len(payload):
        dup_label = sorted({p["label"] for p in payload if [x["label"] for x in payload].count(p["label"]) > 1})
        raise conflict(
            "DYNAMIC_LEDGER_COLUMN_DUPLICATE",
            f"中文标题重复：{', '.join(dup_label)}（表头/导出/筛选项都取它，重复会分不清）",
            {"duplicates": dup_label},
        )

    _validate_default_sort(default_sort, payload)
    return payload


def _validate_default_sort(default_sort: str | None, payload: list[dict[str, Any]]) -> None:
    text = (default_sort or "").strip()
    if not text:
        return
    col = text[1:] if text.startswith("-") else text
    col = col.strip()
    if not ALIAS_RE.match(col or ""):
        raise AppError(
            "DYNAMIC_LEDGER_DEFAULT_SORT",
            f"默认排序列 {text!r} 不合法（需为映射列名，可带 - 前缀）",
            422,
            {"default_sort": text},
        )
    match = next((p for p in payload if p["alias"] == col), None)
    if match is None:
        raise AppError(
            "DYNAMIC_LEDGER_DEFAULT_SORT",
            f"默认排序列 {col!r} 不在列映射里",
            422,
            {"default_sort": text, "columns": [p["alias"] for p in payload]},
        )
    if not match["sortable"]:
        raise AppError(
            "DYNAMIC_LEDGER_DEFAULT_SORT",
            f"默认排序列 {col!r} 未开启排序（sortable=0）",
            422,
            {"default_sort": text, "alias": col},
        )


# ====================================================================== 序列化
def _col_payload(row: LedgerDynamicCol) -> dict[str, Any]:
    return {
        "id": row.id,
        "alias": row.alias,
        "label": row.label,
        "kind": row.kind,
        "visible": bool(row.visible),
        "exportable": bool(row.exportable),
        "sortable": bool(row.sortable),
        "filter_mode": row.filter_mode,
        "filterable": row.filter_mode != FILTER_NONE,
        "sort": int(row.sort or 0),
        "hint": row.hint or "",
    }


#: 公开别名（跨模块用）：`query_service.tabs()` 要给前端下发列定义，
#: 不该去 import 一个下划线开头的私有名（同仓复用可以让耦合可见，但别让它变成"事实上的公开 API"）
col_payload = _col_payload


def def_payload(defn: LedgerDynamicDef, cols: list[LedgerDynamicCol] | None = None) -> dict[str, Any]:
    """定义 → 接口 JSON（`/settings` 列表/详情；`/tabs` 只用其中的列定义子集）。"""
    ordered = sorted(cols or [], key=lambda c: (int(c.sort or 0), int(c.id or 0)))
    return {
        "id": defn.id,
        "code": defn.code,
        "name": defn.name,
        "host_ledger_code": defn.host_ledger_code,
        "ds_id": defn.ds_id,
        "sql_text": defn.sql_text,
        "description": defn.description,
        "default_sort": defn.default_sort,
        "max_rows": int(defn.max_rows or 0),
        "effective_max_rows": effective_max_rows(defn.max_rows),
        "enabled": bool(defn.enabled),
        "sort": int(defn.sort or 0),
        "last_verified_at": defn.last_verified_at,
        "last_verified_ok": (None if defn.last_verified_ok is None else bool(defn.last_verified_ok)),
        "last_verified_msg": defn.last_verified_msg,
        "created_by": defn.created_by,
        "created_at": defn.created_at,
        "updated_by": defn.updated_by,
        "updated_at": defn.updated_at,
        "columns": [_col_payload(c) for c in ordered],
    }


def _audit_snapshot(defn: LedgerDynamicDef, cols: list[LedgerDynamicCol]) -> dict[str, Any]:
    """审计摘要：**不含密码**（本模块不接触数据源密码），含改挂宿主与列定义摘要。"""
    return {
        "code": defn.code,
        "name": defn.name,
        "host_ledger_code": defn.host_ledger_code,
        "ds_id": defn.ds_id,
        "sql_text": defn.sql_text,
        "description": defn.description,
        "default_sort": defn.default_sort,
        "max_rows": defn.max_rows,
        "enabled": bool(defn.enabled),
        "sort": defn.sort,
        "columns": [
            {
                "alias": c.alias,
                "label": c.label,
                "kind": c.kind,
                "visible": bool(c.visible),
                "exportable": bool(c.exportable),
                "sortable": bool(c.sortable),
                "filter_mode": c.filter_mode,
                "sort": c.sort,
            }
            for c in sorted(cols, key=lambda x: (int(x.sort or 0), int(x.id or 0)))
        ],
    }


# ====================================================================== 读取
def columns_of(db: Session, def_ids: list[int] | None = None) -> dict[int, list[LedgerDynamicCol]]:
    """批量取列映射，避免列表页 N+1。"""
    stmt = select(LedgerDynamicCol)
    if def_ids is not None:
        if not def_ids:
            return {}
        stmt = stmt.where(LedgerDynamicCol.def_id.in_([int(i) for i in def_ids]))
    out: dict[int, list[LedgerDynamicCol]] = {}
    for row in db.execute(stmt).scalars().all():
        out.setdefault(int(row.def_id), []).append(row)
    return out


def list_defs(db: Session) -> list[LedgerDynamicDef]:
    """配置页列表：**含停用台账**（停用只是为了不在 Tab 栏出现，配置页要能改回来）。"""
    return list(
        db.execute(
            select(LedgerDynamicDef).order_by(
                LedgerDynamicDef.host_ledger_code.asc(),
                LedgerDynamicDef.sort.asc(),
                LedgerDynamicDef.id.asc(),
            )
        )
        .scalars()
        .all()
    )


def get_def(db: Session, def_id: int) -> LedgerDynamicDef:
    defn = db.get(LedgerDynamicDef, int(def_id))
    if defn is None:
        raise not_found("动态台账")
    return defn


def defs_of_host(db: Session, host_code: str, *, only_enabled: bool = True) -> list[LedgerDynamicDef]:
    """某宿主页面下的动态台账（Tab 栏用；按 `sort, id`）。"""
    stmt = select(LedgerDynamicDef).where(LedgerDynamicDef.host_ledger_code == host_code)
    if only_enabled:
        stmt = stmt.where(LedgerDynamicDef.enabled.is_(True))
    stmt = stmt.order_by(LedgerDynamicDef.sort.asc(), LedgerDynamicDef.id.asc())
    return list(db.execute(stmt).scalars().all())


def get_by_code(db: Session, code: str) -> LedgerDynamicDef | None:
    return db.execute(select(LedgerDynamicDef).where(LedgerDynamicDef.code == (code or "").strip())).scalars().first()


def hosts() -> list[dict[str, Any]]:
    """可选的宿主台账页面（配置页下拉）——按菜单顺序（`SPECS` 顺序 = 菜单 sort 参考）。"""
    return [
        {
            "code": s.code,
            "title": s.title,
            "base_path": s.base_path,
            "page_key": s.page_key,
            "icon": s.icon,
        }
        for s in SPECS
    ]


# ====================================================================== 写入
def _ensure_unique(db: Session, *, code: str, host: str, name: str, exclude_id: int | None = None) -> None:
    stmt = select(LedgerDynamicDef).where(LedgerDynamicDef.code == code)
    if exclude_id is not None:
        stmt = stmt.where(LedgerDynamicDef.id != int(exclude_id))
    if db.execute(stmt).scalars().first() is not None:
        raise conflict("DYNAMIC_LEDGER_CODE_EXISTS", f"台账编码 {code} 已存在", {"code": code})

    stmt = select(LedgerDynamicDef).where(
        LedgerDynamicDef.host_ledger_code == host, LedgerDynamicDef.name == name
    )
    if exclude_id is not None:
        stmt = stmt.where(LedgerDynamicDef.id != int(exclude_id))
    if db.execute(stmt).scalars().first() is not None:
        raise conflict(
            "DYNAMIC_LEDGER_NAME_EXISTS",
            f"该台账页面下已有同名 Tab「{name}」",
            {"host_ledger_code": host, "name": name},
        )


def _validate_common(db: Session, payload: DynamicDefCreateIn | DynamicDefUpdateIn) -> tuple[str, list[dict[str, Any]]]:
    _require_host(payload.host_ledger_code)
    _require_ds(db, payload.ds_id)
    sql_text = assert_query_sql(payload.sql_text)
    cols = validate_columns(payload.columns, default_sort=payload.default_sort)
    return sql_text, cols


def _apply_columns(db: Session, defn: LedgerDynamicDef, cols: list[dict[str, Any]]) -> list[LedgerDynamicCol]:
    """**整体替换**列映射（先删后插）：列没有独立生命周期，diff 只会带来"残留旧列"的风险。"""
    db.execute(LedgerDynamicCol.__table__.delete().where(LedgerDynamicCol.def_id == defn.id))
    rows: list[LedgerDynamicCol] = []
    for item in cols:
        row = LedgerDynamicCol(def_id=defn.id, **item)
        db.add(row)
        rows.append(row)
    db.flush()
    return rows


def create_def(
    db: Session, payload: DynamicDefCreateIn, user: Any = None
) -> tuple[LedgerDynamicDef, list[LedgerDynamicCol]]:
    sql_text, cols = _validate_common(db, payload)
    code = payload.code.strip()
    _ensure_unique(db, code=code, host=payload.host_ledger_code, name=payload.name)

    defn = LedgerDynamicDef(
        code=code,
        name=payload.name,
        host_ledger_code=payload.host_ledger_code,
        ds_id=int(payload.ds_id),
        sql_text=sql_text,
        description=payload.description,
        default_sort=payload.default_sort,
        max_rows=int(payload.max_rows),
        enabled=bool(payload.enabled),
        sort=int(payload.sort or 0),
        created_by=getattr(user, "id", None) if user is not None else None,
        updated_by=getattr(user, "id", None) if user is not None else None,
    )
    db.add(defn)
    db.flush()
    rows = _apply_columns(db, defn, cols)
    audit_service.record(
        db,
        user,
        action=f"{AUDIT_TARGET_TYPE}.create",
        target_type=AUDIT_TARGET_TYPE,
        target_id=defn.id,
        after=_audit_snapshot(defn, rows),
    )
    logger.info("动态台账已创建：%s（宿主 %s，数据源 %s）", defn.code, defn.host_ledger_code, defn.ds_id)
    return defn, rows


def update_def(
    db: Session, def_id: int, payload: DynamicDefUpdateIn, user: Any = None
) -> tuple[LedgerDynamicDef, list[LedgerDynamicCol]]:
    defn = get_def(db, def_id)
    before_rows = columns_of(db, [defn.id]).get(int(defn.id), [])
    before = _audit_snapshot(defn, before_rows)

    sql_text, cols = _validate_common(db, payload)
    _ensure_unique(db, code=defn.code, host=payload.host_ledger_code, name=payload.name, exclude_id=defn.id)

    defn.name = payload.name
    defn.host_ledger_code = payload.host_ledger_code
    defn.ds_id = int(payload.ds_id)
    defn.sql_text = sql_text
    defn.description = payload.description
    defn.default_sort = payload.default_sort
    defn.max_rows = int(payload.max_rows)
    defn.enabled = bool(payload.enabled)
    defn.sort = int(payload.sort or 0)
    defn.updated_by = getattr(user, "id", None) if user is not None else None
    # SQL / 数据源变了 → 上次试跑结论失效（配置页据此提示"请重新试跑"）
    if before.get("sql_text") != sql_text or before.get("ds_id") != defn.ds_id:
        defn.last_verified_at = None
        defn.last_verified_ok = None
        defn.last_verified_msg = None
    db.flush()

    rows = _apply_columns(db, defn, cols)
    audit_service.record(
        db,
        user,
        action=f"{AUDIT_TARGET_TYPE}.update",
        target_type=AUDIT_TARGET_TYPE,
        target_id=defn.id,
        before=before,
        after=_audit_snapshot(defn, rows),
    )
    logger.info("动态台账已更新：%s（宿主 %s → %s）", defn.code, before.get("host_ledger_code"), defn.host_ledger_code)
    return defn, rows


def delete_def(db: Session, def_id: int, user: Any = None) -> None:
    defn = get_def(db, def_id)
    numeric_id = int(defn.id)
    rows = columns_of(db, [numeric_id]).get(numeric_id, [])
    before = _audit_snapshot(defn, rows)
    # 无物理外键 → 服务层显式级联（与台账框架 service_base.delete_one 同口径）
    db.execute(LedgerDynamicCol.__table__.delete().where(LedgerDynamicCol.def_id == numeric_id))
    db.delete(defn)
    db.flush()
    audit_service.record(
        db,
        user,
        action=f"{AUDIT_TARGET_TYPE}.delete",
        target_type=AUDIT_TARGET_TYPE,
        # 与 create/update 一致用**数字 id**：审计页按 target_id 反查时不会一半是 id 一半是 code
        target_id=numeric_id,
        before=before,
    )
    logger.info("动态台账已删除：%s", before.get("code"))


def mark_verified(
    db: Session, defn: LedgerDynamicDef, *, ok: bool, message: str | None = None, when=None
) -> None:
    """记录一次试跑结论（P2 的 verify 接口调用；配置页展示"这张台账还能跑通吗"）。"""
    defn.last_verified_at = when or now_utc()
    defn.last_verified_ok = bool(ok)
    defn.last_verified_msg = (message or None) and str(message)[:512]
    db.flush()


__all__ = [
    "assert_query_sql",
    "col_payload",
    "columns_of",
    "create_def",
    "def_payload",
    "defs_of_host",
    "delete_def",
    "get_by_code",
    "get_def",
    "hosts",
    "list_defs",
    "mark_verified",
    "normalize_sql",
    "update_def",
    "validate_columns",
]
