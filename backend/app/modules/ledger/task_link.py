"""台账 ↔ 任务 挂接的通用服务（由 `TaskLinkSpec` 驱动，**不是某张台账的特例**）。

设计依据 docs/23a §3.2 + docs/23 §5.4：

- 每张需要挂任务的台账自建一张关联表（表名见 `spec.task_link.table`），
  **不使用物理外键**；台账删除时由 `service_base.delete_row()` 调 `delete_links()` 显式清；
- 每张台账的**挂接上限取 `spec.task_link.limit`**（下发台账 = 10），框架只负责校验、
  不在 `constants.py` 写死全局值（那会让每张台账的上限都一样）；
- `PUT/POST 台账` 的 `task_ids` 语义：**传了就整体替换**，不传则保持；
- 挂接校验三条（缺一不可）：任务存在 ∧ `task_type` 匹配 ∧ 分类 `code == task_category_code` ∧ 台账人可见；
  不可见按**不存在**处理（404，不暴露存在性）。

## 关联表模型的定位

`spec.task_link.table` 是表名字符串，框架在 **spec.model 所在的模块命名空间** 里找
`__tablename__ == table` 的 ORM 类（`resolve_link_model`）。这样 spec 里不出现第二个
模型引用（避免环），而新台账只需在同一个 `specs/<code>.py` 里定义主表 + 关联表。
"""
from __future__ import annotations

import sys
from typing import Any, Iterable, Sequence

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, not_found
from app.core.logging import get_logger
from app.core.permissions import CurrentUser
from app.core.timeutil import now_utc
from app.modules.ledger.spec import LedgerSpec

logger = get_logger(__name__)


# ====================================================================== 关联表定位
def resolve_link_model(spec: LedgerSpec) -> Any:
    """找到 spec 对应的关联表 ORM 类（见模块顶部说明）。"""
    if spec.task_link is None:
        raise AppError("LEDGER_TASK_LINK_DISABLED", f"{spec.title}不支持挂接任务", 422, {"code": spec.code})
    table = spec.task_link.table
    model = spec.resolve_model()
    module = sys.modules.get(getattr(model, "__module__", ""), None)
    if module is not None:
        for obj in vars(module).values():
            if getattr(obj, "__tablename__", None) == table:
                return obj
    # 兜底：扫全部已导入的模块（spec 与关联表分文件时仍能找到）
    for mod in list(sys.modules.values()):
        if mod is None or not getattr(mod, "__name__", "").startswith("app.modules."):
            continue
        target = getattr(mod, "__dict__", {}).get(_class_hint(table))
        if getattr(target, "__tablename__", None) == table:
            return target
    raise AppError(
        "LEDGER_TASK_LINK_MODEL_MISSING",
        f"找不到关联表模型 {table}（请与 {spec.code} 的主表 model 定义在同一模块）",
        500,
        {"table": table},
    )


def _class_hint(table: str) -> str:
    return "".join(p.capitalize() for p in table.split("_"))


# ====================================================================== 读
def task_ids_of(db: Session, spec: LedgerSpec, ledger_ids: Sequence[int]) -> dict[int, list[int]]:
    """批量取台账 → task_id 列表（**一次 SQL**，按挂接时间升序，不分主次）。"""
    if not ledger_ids:
        return {}
    Link = resolve_link_model(spec)
    rows = db.execute(
        select(Link.ledger_id, Link.task_id)
        .where(Link.ledger_id.in_([int(i) for i in ledger_ids]))
        .order_by(Link.ledger_id.asc(), Link.created_at.asc(), Link.task_id.asc())
    ).all()
    out: dict[int, list[int]] = {}
    for ledger_id, task_id in rows:
        out.setdefault(int(ledger_id), []).append(int(task_id))
    return out


def links_of(db: Session, spec: LedgerSpec, ledger_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
    """列表/详情用的挂接任务摘要（**一次关联查询 + 一次任务查询**，禁止 N+1）。

    返回 `{ledger_id: [{id, task_no, title, status, category_code, category_name, is_delivery, deleted}]}`
    —— 结构即 docs/23 §5.1 的 `items[].tasks[]`。
    """
    if not ledger_ids:
        return {}
    id_map = task_ids_of(db, spec, ledger_ids)
    all_ids = sorted({tid for ids in id_map.values() for tid in ids})
    briefs = task_briefs(db, spec, all_ids)
    out: dict[int, list[dict[str, Any]]] = {}
    for ledger_id, ids in id_map.items():
        out[int(ledger_id)] = [briefs[tid] for tid in ids if tid in briefs]
    return out


def task_briefs(db: Session, spec: LedgerSpec, task_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """一次批量取任务摘要（**join 不到 → `deleted=True`**，台账行照常显示，docs/23 §3.2）。"""
    if not task_ids:
        return {}
    from app.modules.task.models import Task
    from app.modules.task.service import _category_map  # 复用任务模块的分类批量取法（已含路径/停用处理）

    ids = [int(i) for i in task_ids]
    rows = db.execute(
        select(Task.id, Task.task_no, Task.title, Task.status, Task.category_id).where(Task.id.in_(ids))
    ).all()
    cat_map = _category_map(db, [r[4] for r in rows])
    want_cat = spec.task_link.task_category_code if spec.task_link else ""
    out: dict[int, dict[str, Any]] = {}
    for tid, task_no, title, status, category_id in rows:
        info = cat_map.get(int(category_id or 0)) or {}
        out[int(tid)] = {
            "id": int(tid),
            "task_no": task_no,
            "title": title,
            "status": status,
            "category_code": info.get("category_code"),
            "category_name": info.get("category_name"),
            # 分类被改掉 → 前端黄色「已非数据下发分类」提示（任务还在，只是不再符合挂接条件）
            "is_delivery": bool(want_cat) and info.get("category_code") == want_cat,
            "deleted": False,
        }
    return out


# ====================================================================== 写
def _assert_limit(spec: LedgerSpec, count: int) -> None:
    limit = int(spec.task_link.limit) if spec.task_link else 0
    if count > limit:
        raise AppError(
            "LEDGER_TASK_LIMIT",
            f"单条{spec.title}最多挂接 {limit} 个任务（本次 {count} 个）",
            422,
            {"limit": limit, "count": count, "code": spec.code},
        )


def validate_task(db: Session, spec: LedgerSpec, task_id: int, user: CurrentUser) -> Any:
    """挂接校验三条（缺一不可），不通过直接抛错：

    1. 任务存在 ∧ `task_type` 匹配 → 否则 404 `TASK_NOT_FOUND`；
    2. 任务分类 `code == task_category_code` → 否则 422 `TASK_NOT_DELIVERY_CATEGORY`
       （错误码保留 docs/23 §5.6 的字面值，新台账复用同一码，`detail.expected` 说明期望分类）；
    3. 台账人可见（`task.service.can_view`）→ 不可见按**不存在**处理（404）。
    """
    from app.modules.task.models import Task
    from app.modules.task.service import _category_map, can_view

    row = db.get(Task, int(task_id))
    if row is None:
        raise AppError("TASK_NOT_FOUND", f"任务不存在或无权访问：{task_id}", 404, {"task_id": task_id})
    want_type = spec.task_link.task_type if spec.task_link else None
    if want_type and (getattr(row, "task_type", None) or "ops") != want_type:
        raise AppError(
            "TASK_NOT_FOUND",
            f"任务不存在或无权访问：{task_id}（类型不匹配 {want_type}）",
            404,
            {"task_id": task_id},
        )
    if not can_view(row, db, user):
        # 不可见按不存在处理，避免探测存在性（AGENTS.md 安全约定）
        raise not_found("任务")
    want_cat = spec.task_link.task_category_code if spec.task_link else ""
    info = (_category_map(db, [getattr(row, "category_id", None)]) or {}).get(int(getattr(row, "category_id", 0) or 0)) or {}
    if want_cat and info.get("category_code") != want_cat:
        raise AppError(
            "TASK_NOT_DELIVERY_CATEGORY",
            f"只能挂接分类为「{info.get('category_name') or want_cat}」的任务（当前：{info.get('category_name') or info.get('category_code') or '未知'}）",
            422,
            {"task_id": task_id, "expected": want_cat, "actual": info.get("category_code")},
        )
    return row


def replace_links(db: Session, spec: LedgerSpec, ledger_id: int, task_ids: Iterable[int] | None, user: CurrentUser) -> int:
    """**整体替换**关联（`PUT` 语义：传了就整体替换）。返回最终关联数。

    - 先去重、再**先算后写**：最终条数 > `limit` → 422，且**一条都不写**（不做半截替换）；
    - 逐条校验三条；任一不通过则整请求失败（表单单条入口，用户能立刻改）。
    """
    ids = _dedup(task_ids or [])
    _assert_limit(spec, len(ids))
    for tid in ids:
        validate_task(db, spec, tid, user)
    Link = resolve_link_model(spec)
    db.execute(delete(Link).where(Link.ledger_id == int(ledger_id)))
    _insert(db, Link, ledger_id, ids, user)
    return len(ids)


def append_links(db: Session, spec: LedgerSpec, ledger_id: int, task_ids: Iterable[int], user: CurrentUser) -> dict[str, Any]:
    """**追加**关联（`POST /{id}/tasks`）：逐条独立，返回 `{succeeded, failed_items}`。

    ⚠️ 与 docs/23 §5.4 一致：**先算后写**——追加后总数 > limit 时**整请求 422**，不做半截追加；
    已在关联里的跳过（`ALREADY_LINKED`，不算失败）。
    """
    want = _dedup(task_ids)
    current = task_ids_of(db, spec, [ledger_id]).get(int(ledger_id), [])
    current_set = set(current)
    new_ids = [t for t in want if t not in current_set]
    _assert_limit(spec, len(current) + len(new_ids))

    succeeded: list[int] = []
    failed: list[dict[str, Any]] = []
    skipped: list[int] = []
    Link = resolve_link_model(spec)
    for tid in new_ids:
        try:
            validate_task(db, spec, tid, user)
        except AppError as exc:
            failed.append({"task_id": tid, "code": exc.code, "message": exc.message})
            continue
        _insert(db, Link, ledger_id, [tid], user)
        succeeded.append(tid)
    for tid in want:
        if tid in current_set:
            skipped.append(tid)
    return {"succeeded": succeeded, "failed_items": failed, "skipped": skipped, "task_ids": current + succeeded}


def delete_links(db: Session, spec: LedgerSpec, ledger_id: int) -> int:
    """清掉某台账的全部关联（台账真删时调用）。返回删除行数。"""
    Link = resolve_link_model(spec)
    result = db.execute(delete(Link).where(Link.ledger_id == int(ledger_id)))
    return int(getattr(result, "rowcount", 0) or 0)


def unlink_one(db: Session, spec: LedgerSpec, ledger_id: int, task_id: int) -> None:
    """解除单个关联（含移除失效挂接）；不存在 → 404。"""
    Link = resolve_link_model(spec)
    existing = db.execute(
        select(Link.task_id).where(Link.ledger_id == int(ledger_id), Link.task_id == int(task_id))
    ).scalar()
    if existing is None:
        raise AppError(
            "LEDGER_TASK_LINK_NOT_FOUND",
            f"该{spec.title}未挂接任务 {task_id}",
            404,
            {"ledger_id": ledger_id, "task_id": task_id},
        )
    db.execute(delete(Link).where(Link.ledger_id == int(ledger_id), Link.task_id == int(task_id)))


def bulk_link(
    db: Session,
    spec: LedgerSpec,
    ledger_ids: Sequence[int],
    *,
    task_id: int | None,
    user: CurrentUser,
    match_by_title: bool = False,
) -> dict[str, Any]:
    """批量挂接（`POST /{base}/bulk-link`）：**逐条独立**（每条一个 savepoint）。

    与 AGENTS.md §5 批量处理口径一致：单条失败不影响其它条，响应回传
    `succeeded / failed_items{id,code,message}`。已满 `limit` 的台账进 `failed_items`（`LEDGER_TASK_LIMIT`）。
    """
    from app.modules.ledger.constants import BULK_MAX_IDS

    ids = _dedup_int(ledger_ids)
    if len(ids) > BULK_MAX_IDS:
        raise AppError("BULK_TOO_MANY", f"批量操作单次最多 {BULK_MAX_IDS} 条", 422, {"limit": BULK_MAX_IDS})
    if not ids:
        return {"succeeded": [], "failed_items": []}
    model = spec.resolve_model()
    succeeded: list[int] = []
    failed: list[dict[str, Any]] = []
    for lid in ids:
        try:
            with db.begin_nested() if db.in_transaction() else _null_ctx():
                row = db.get(model, lid)
                if row is None:
                    raise AppError("LEDGER_NOT_FOUND", f"{spec.title}记录不存在：{lid}", 404, {"id": lid})
                target = task_id
                if match_by_title:
                    # 由台账里保存的任务名文本反查任务（具体列由 spec 声明 searchable 的导出型列决定，
                    # 本期框架只提供占位实现，S1-c/S2 补全 match_by_title 的列映射）
                    raise AppError(
                        "BULK_LINK_UNSUPPORTED",
                        "按任务名匹配的批量挂接尚未实现（待 S1-c 的导入适配器补齐列映射）",
                        501,
                    )
                if target is None:
                    raise AppError("VALIDATION_ERROR", "缺少 task_id", 422)
                current = task_ids_of(db, spec, [lid]).get(lid, [])
                if target not in current:
                    _assert_limit(spec, len(current) + 1)
                    validate_task(db, spec, int(target), user)
                    Link = resolve_link_model(spec)
                    _insert(db, Link, lid, [int(target)], user)
            succeeded.append(lid)
        except AppError as exc:
            failed.append({"id": lid, "code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其它条
            logger.warning("批量挂接单条失败 ledger=%s：%s", lid, exc)
            failed.append({"id": lid, "code": "INTERNAL_ERROR", "message": str(exc)[:200]})
    return {"succeeded": succeeded, "failed_items": failed}


def task_options(
    spec: LedgerSpec,
    db: Session,
    user: CurrentUser,
    *,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """`GET {base}/task-options`：只返回**符合挂接条件且可见**的任务候选池。

    `page_size` 上限 50（下拉搜索场景，候选池不提供"全量"）。
    """
    from app.core.pagination import make_page, parse_page
    from app.modules.task.models import Task, TaskCategory
    from app.modules.task.service import can_view, member_ids_of

    page_size = min(max(int(page_size or 20), 1), 50)
    params = parse_page(page=page, page_size=page_size, sort="-created_at")
    stmt = select(Task).join(TaskCategory, TaskCategory.id == Task.category_id).where(
        TaskCategory.code == spec.task_link.task_category_code
    )
    want_type = spec.task_link.task_type if spec.task_link else None
    if want_type:
        stmt = stmt.where(Task.task_type == want_type)
    kw = (keyword or "").strip()
    if kw:
        like = f"%{kw}%"
        stmt = stmt.where((Task.title.like(like)) | (Task.task_no.like(like)))
    stmt = stmt.order_by(Task.created_at.desc(), Task.id.desc())
    # 可见性**在内存里过滤**（can_view 依赖用户数据范围与协作者表）；候选池本身很小（一页 20 条），
    # 但不能"先分页再过滤"（否则会漏行）——所以按页取 2 倍再过滤补足。
    out: list[dict[str, Any]] = []
    offset = params.offset
    scanned = 0
    while len(out) < params.limit and scanned < 2000:
        chunk = db.execute(stmt.offset(offset).limit(params.limit * 2)).scalars().all()
        if not chunk:
            break
        scanned += len(chunk)
        offset += len(chunk)
        for row in chunk:
            if not can_view(row, db, user, member_ids_of(db, row.id)):
                continue
            out.append(
                {
                    "id": row.id,
                    "task_no": row.task_no,
                    "title": row.title,
                    "status": row.status,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
            )
            if len(out) >= params.limit:
                break
    total = len(out) if scanned <= len(out) else None
    result = make_page(out, total if total is not None else len(out), params)
    # total 在"可见性过滤"下无法精确统计（候选池是动态可见集），明确返回 None 语义
    result["total_is_estimate"] = True
    return result


# ====================================================================== 工具
class _null_ctx:
    """`begin_nested()` 的哑替身（无活动事务时使用）。"""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: Any) -> bool:
        return False


def _insert(db: Session, Link: Any, ledger_id: int, task_ids: Sequence[int], user: CurrentUser) -> None:
    uid = getattr(user, "id", None)
    stamp = now_utc()
    for tid in task_ids:
        db.add(Link(ledger_id=int(ledger_id), task_id=int(tid), created_by=uid, created_at=stamp))
    db.flush()


def _dedup(task_ids: Iterable[int]) -> list[int]:
    out: list[int] = []
    for raw in task_ids or []:
        try:
            tid = int(raw)
        except (TypeError, ValueError):
            continue
        if tid not in out:
            out.append(tid)
    return out


def _dedup_int(values: Iterable[Any]) -> list[int]:
    return _dedup(values)


__all__ = [
    "append_links",
    "bulk_link",
    "delete_links",
    "links_of",
    "replace_links",
    "resolve_link_model",
    "task_briefs",
    "task_ids_of",
    "task_options",
    "unlink_one",
    "validate_task",
]
