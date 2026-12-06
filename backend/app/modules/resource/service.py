"""资源台账业务层（docs/10 §4）。

要点：
- 列表/详情**强制**走 `apply_resource_scope`（docs/09 §3），不接受前端传 user_id 放宽；
- `today_delta/row_count/row_count_exact` 来自 backend-2 的 `resource_daily_metric`，**只读 + 可选导入**；
- `check-now` 转发到 `app.modules.inspect.service.check_now`，不存在时 501；
- `PUT` 用乐观锁 `version`，冲突 409 `VERSION_CONFLICT`。
"""
from __future__ import annotations

import io
from datetime import date
from typing import Any, Iterable

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, conflict, forbidden, not_found, not_implemented, validation_error
from app.core.logging import get_logger
from app.core.pagination import apply_sort, parse_page
from app.core.permissions import (
    CurrentUser,
    apply_resource_scope,
    get_current_user,
)
from app.core.timeutil import as_iso, local_day_start_utc, now_utc, today_local
from app.modules.resource.models import (
    COUNT_STRATEGIES,
    OBJECT_TYPES,
    RESOURCE_LEVEL_LABELS,
    RESOURCE_LEVELS,
    TIME_COLUMN_KINDS,
    UPDATE_MODE_LABELS,
    UPDATE_MODES,
    Resource,
    ResourceCategory,
    ResourceOwner,
    ResourceTag,
    Tag,
)

logger = get_logger(__name__)

EXPORT_MAX_PAGES = 5

IMPORT_COLUMNS = [
    ("datasource", "数据源名称*"),
    ("schema_name", "库/Schema"),
    ("object_name", "表名/视图名*"),
    ("display_name", "展示名"),
    ("object_type", "对象类型(TABLE/VIEW)"),
    ("update_mode", "更新模式(A/B/C)*"),
    ("resource_level", "资源级别(important/normal/project)"),
    ("category", "分类名称"),
    ("time_column", "时间列/自增列"),
    ("time_column_kind", "时间列类型(updated_at/id/biz_time)"),
    ("count_strategy", "计数策略(auto/exact/estimate/partition/none)"),
    ("inspect_interval_sec", "巡检周期(秒)"),
    ("timeout_sec", "采集超时(秒)"),
    ("primary_owner", "主负责人(用户名)"),
    ("secondary_owner", "备负责人(用户名)"),
    ("tags", "标签(逗号分隔)"),
    ("description", "说明"),
]


# ====================================================================== 序列化
class _Ctx:
    """批量序列化时的字典缓存，避免 N+1。"""

    def __init__(self, db: Session):
        self.ds = {}
        self.categories = {}
        self.users = {}
        self.tags = {}

    @classmethod
    def load(cls, db: Session) -> "_Ctx":
        from app.modules.datasource.models import Datasource
        from app.modules.user.models import SysUser

        ctx = cls(db)
        ctx.ds = {d.id: (d.name, d.type) for d in db.execute(select(Datasource)).scalars().all()}
        ctx.categories = {c.id: c.name for c in db.execute(select(ResourceCategory)).scalars().all()}
        ctx.users = {u.id: u.display_name for u in db.execute(select(SysUser)).scalars().all()}
        ctx.tags = {t.id: t for t in db.execute(select(Tag)).scalars().all()}
        return ctx


def _owners_map(db: Session, resource_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    if not resource_ids:
        return {}
    from app.modules.user.models import SysUser

    rows = db.execute(
        select(ResourceOwner, SysUser.display_name, SysUser.username)
        .join(SysUser, SysUser.id == ResourceOwner.user_id, isouter=True)
        .where(ResourceOwner.resource_id.in_(resource_ids))
        .order_by(ResourceOwner.role.asc(), ResourceOwner.id.asc())
    ).all()
    out: dict[int, list[dict[str, Any]]] = {}
    for owner, display_name, username in rows:
        out.setdefault(owner.resource_id, []).append(
            {
                "user_id": owner.user_id,
                "username": username,
                "display_name": display_name,
                "role": owner.role,
            }
        )
    return out


def _tags_map(db: Session, resource_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    if not resource_ids:
        return {}
    rows = db.execute(
        select(ResourceTag.resource_id, Tag.id, Tag.name, Tag.color)
        .join(Tag, Tag.id == ResourceTag.tag_id)
        .where(ResourceTag.resource_id.in_(resource_ids))
    ).all()
    out: dict[int, list[dict[str, Any]]] = {}
    for rid, tid, name, color in rows:
        out.setdefault(rid, []).append({"id": tid, "name": name, "color": color, "resource_count": 0})
    return out


def _projects_map(db: Session, resource_ids: list[int]) -> dict[int, list[int]]:
    if not resource_ids:
        return {}
    try:
        from app.modules.project.models import ProjectResource
    except ImportError:  # pragma: no cover
        return {}
    rows = db.execute(
        select(ProjectResource.resource_id, ProjectResource.project_id).where(ProjectResource.resource_id.in_(resource_ids))
    ).all()
    out: dict[int, list[int]] = {}
    for rid, pid in rows:
        out.setdefault(rid, []).append(pid)
    return out


# ------------------------------------------------------------------ daily metric（可选导入）
def _daily_metric_map(db: Session, resource_ids: list[int]) -> dict[int, dict[str, Any]]:
    """从 backend-2 的 `resource_daily_metric` 读当日增量与末值量。

    模型不存在（backend-2 未就绪）→ 返回 {}，接口字段为 None。
    """
    if not resource_ids:
        return {}
    try:
        from app.modules.inspect.models import ResourceDailyMetric  # type: ignore
    except ImportError:
        return {}
    except Exception as exc:  # noqa: BLE001 - 对方模型半成品时不阻断
        logger.debug("读取 resource_daily_metric 失败：%s", exc)
        return {}
    today = today_local()
    try:
        rows = db.execute(
            select(
                ResourceDailyMetric.resource_id,
                ResourceDailyMetric.delta_rows,
                ResourceDailyMetric.row_count_end,
                ResourceDailyMetric.last_update_at,
            ).where(ResourceDailyMetric.resource_id.in_(resource_ids), ResourceDailyMetric.stat_date == today)
        ).all()
    except Exception as exc:  # noqa: BLE001 - 表不存在等
        logger.debug("查询 resource_daily_metric 失败：%s", exc)
        return {}
    return {int(r[0]): {"delta": r[1], "row_count": r[2], "last_update_at": r[3]} for r in rows}


def get_today_metric(db: Session, resource_id: int) -> dict[str, Any] | None:
    return _daily_metric_map(db, [resource_id]).get(resource_id)


# ====================================================================== 查询
def get_resource(db: Session, resource_id: int) -> Resource:
    r = db.get(Resource, resource_id)
    if r is None:
        raise not_found("资源")
    return r


def get_visible_resource(db: Session, resource_id: int, user: CurrentUser) -> Resource:
    """详情：越权返回 404（不泄露存在性）。"""
    stmt = apply_resource_scope(select(Resource).where(Resource.id == resource_id), db, user)
    row = db.execute(stmt).scalars().first()
    if row is None:
        raise not_found("资源")
    return row


def _category_descendants(db: Session, category_id: int) -> list[int]:
    rows = db.execute(select(ResourceCategory.id, ResourceCategory.parent_id)).all()
    children: dict[int | None, list[int]] = {}
    for cid, pid in rows:
        children.setdefault(pid, []).append(cid)
    out, stack, seen = [], [category_id], set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(children.get(cur, []))
    return out


def list_resources(
    db: Session,
    user: CurrentUser,
    *,
    ds_id: int | None = None,
    category_id: int | None = None,
    update_mode: str | None = None,
    level: str | None = None,
    state: str | None = None,
    keyword: str | None = None,
    owner_id: int | None = None,
    project_id: int | None = None,
    tag_ids: list[int] | None = None,
    ids: list[int] | None = None,
    object_type: str | None = None,
    enabled: bool | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-updated_at",
    with_metric: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    stmt = select(Resource)
    stmt = apply_resource_scope(stmt, db, user)  # 数据范围（必须）
    if ds_id:
        stmt = stmt.where(Resource.ds_id == ds_id)
    if category_id:
        stmt = stmt.where(Resource.category_id.in_(_category_descendants(db, category_id)))
    if update_mode:
        stmt = stmt.where(Resource.update_mode == update_mode)
    if level:
        stmt = stmt.where(Resource.resource_level == level)
    if state:
        stmt = stmt.where(Resource.state == state)
    if object_type:
        stmt = stmt.where(Resource.object_type == object_type)
    if enabled is not None:
        stmt = stmt.where(Resource.enabled.is_(enabled))
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(
            or_(
                Resource.object_name.like(like),
                Resource.display_name.like(like),
                Resource.schema_name.like(like),
                Resource.description.like(like),
            )
        )
    if owner_id:
        stmt = stmt.where(Resource.id.in_(select(ResourceOwner.resource_id).where(ResourceOwner.user_id == owner_id)))
    if project_id:
        try:
            from app.modules.project.models import ProjectResource

            stmt = stmt.where(Resource.id.in_(select(ProjectResource.resource_id).where(ProjectResource.project_id == project_id)))
        except ImportError:  # pragma: no cover
            stmt = stmt.where(Resource.id == -1)
    if tag_ids:
        stmt = stmt.where(Resource.id.in_(select(ResourceTag.resource_id).where(ResourceTag.tag_id.in_(tag_ids))))
    if ids:
        stmt = stmt.where(Resource.id.in_(ids))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    stmt = apply_sort(
        stmt,
        Resource,
        sort,
        allowed={"id", "object_name", "display_name", "state", "update_mode", "resource_level", "created_at", "updated_at", "last_update_time", "last_check_time"},
    )
    if not getattr(stmt, "_order_by_clauses", None):
        stmt = stmt.order_by(Resource.id.asc())
    rows = db.execute(stmt.offset((max(page, 1) - 1) * page_size).limit(page_size)).scalars().all()
    items = serialize_many(db, rows, with_metric=with_metric)
    return items, total


def serialize_many(db: Session, rows: list[Resource], *, with_metric: bool = True) -> list[dict[str, Any]]:
    if not rows:
        return []
    ids = [r.id for r in rows]
    ctx = _Ctx.load(db)
    owners = _owners_map(db, ids)
    tags = _tags_map(db, ids)
    projects = _projects_map(db, ids)
    metrics = _daily_metric_map(db, ids) if with_metric else {}
    return [_serialize(r, ctx, owners.get(r.id, []), tags.get(r.id, []), projects.get(r.id, []), metrics.get(r.id)) for r in rows]


def serialize(db: Session, resource: Resource, *, with_metric: bool = True) -> dict[str, Any]:
    return serialize_many(db, [resource], with_metric=with_metric)[0]


def _serialize(r: Resource, ctx: _Ctx, owners: list[dict], tags: list[dict], project_ids: list[int], metric: dict | None) -> dict[str, Any]:
    ds_name, ds_type = ctx.ds.get(r.ds_id, (None, None))
    primary = next((o for o in owners if o.get("role") == "primary"), (owners[0] if owners else None))
    return {
        "id": r.id,
        "ds_id": r.ds_id,
        "ds_name": ds_name,
        "ds_type": ds_type,
        "schema_name": r.schema_name,
        "object_name": r.object_name,
        "display_name": r.display_name,
        "object_type": r.object_type,
        "update_mode": r.update_mode,
        "update_mode_label": UPDATE_MODE_LABELS.get(r.update_mode),
        "resource_level": r.resource_level,
        "resource_level_label": RESOURCE_LEVEL_LABELS.get(r.resource_level),
        "category_id": r.category_id,
        "category_name": ctx.categories.get(r.category_id) if r.category_id else None,
        "time_column": r.time_column,
        "time_column_kind": r.time_column_kind,
        "count_strategy": r.count_strategy,
        "inspect_interval_sec": r.inspect_interval_sec,
        "timeout_sec": r.timeout_sec,
        "maintenance_window": r.maintenance_window,
        "alert_rule_template_id": r.alert_rule_template_id,
        "state": r.state or "unknown",
        "last_update_time": as_iso(r.last_update_time),
        "last_check_time": as_iso(r.last_check_time),
        "last_check_duration_ms": r.last_check_duration_ms,
        "today_delta": (metric or {}).get("delta"),
        "row_count": (metric or {}).get("row_count"),
        "row_count_exact": None,
        "enabled": bool(r.enabled),
        "description": r.description,
        "version": r.version,
        "owners": owners,
        "owner_name": (primary or {}).get("display_name"),
        "tags": tags,
        "project_ids": project_ids,
        "created_at": as_iso(r.created_at),
        "updated_at": as_iso(r.updated_at),
    }


# ====================================================================== 校验/赋值
def _assert_ds(db: Session, ds_id: int) -> None:
    try:
        from app.modules.datasource.models import Datasource
    except ImportError:  # pragma: no cover
        return
    if db.get(Datasource, ds_id) is None:
        raise validation_error(f"数据源 {ds_id} 不存在")


def _assert_category(db: Session, category_id: int | None) -> None:
    if category_id and db.get(ResourceCategory, category_id) is None:
        raise validation_error(f"分类 {category_id} 不存在")


def _assert_tags(db: Session, tag_ids: Iterable[int]) -> list[int]:
    ids = list(dict.fromkeys(int(t) for t in tag_ids))
    if not ids:
        return []
    found = set(db.execute(select(Tag.id).where(Tag.id.in_(ids))).scalars().all())
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(f"标签不存在：{missing}")
    return ids


def _assert_users(db: Session, user_ids: Iterable[int]) -> None:
    from app.modules.user.models import SysUser

    ids = [int(u) for u in user_ids]
    if not ids:
        return
    found = set(db.execute(select(SysUser.id).where(SysUser.id.in_(ids))).scalars().all())
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(f"用户不存在：{missing}")


def _set_owners(db: Session, resource_id: int, owners: list[dict[str, Any]]) -> None:
    if not owners:
        db.execute(delete(ResourceOwner).where(ResourceOwner.resource_id == resource_id))
        return
    _assert_users(db, [o["user_id"] for o in owners])
    db.execute(delete(ResourceOwner).where(ResourceOwner.resource_id == resource_id))
    seen_primary = False
    for o in owners:
        role = o.get("role") or "primary"
        if role == "primary":
            if seen_primary:
                role = "secondary"
            seen_primary = True
        db.add(ResourceOwner(resource_id=resource_id, user_id=int(o["user_id"]), role=role))
    # 至少一个主责
    if not seen_primary:
        first = db.execute(select(ResourceOwner).where(ResourceOwner.resource_id == resource_id).order_by(ResourceOwner.id)).scalars().first()
        if first is not None:
            first.role = "primary"
    db.flush()


def _set_tags(db: Session, resource_id: int, tag_ids: list[int]) -> None:
    ids = _assert_tags(db, tag_ids)
    db.execute(delete(ResourceTag).where(ResourceTag.resource_id == resource_id))
    for tid in ids:
        db.add(ResourceTag(resource_id=resource_id, tag_id=tid))
    db.flush()


def _can_write(user: CurrentUser, resource: Resource | None, db: Session) -> bool:
    """写权限：有 resource:write；operator 只能改自己是负责人的资源（SELF 范围已由 apply_resource_scope 保证）。"""
    if user.has("resource:write"):
        return True
    return False


# ====================================================================== 写
def create_resource(db: Session, data: dict[str, Any], user: CurrentUser) -> Resource:
    if not user.has("resource:write"):
        raise forbidden("缺少权限：resource:write")
    _assert_ds(db, data["ds_id"])
    _assert_category(db, data.get("category_id"))
    dup = db.execute(
        select(Resource.id).where(
            Resource.ds_id == data["ds_id"],
            Resource.schema_name.is_(data.get("schema_name")) if not data.get("schema_name") else Resource.schema_name == data["schema_name"],
            Resource.object_name == data["object_name"],
        )
    ).scalars().first()
    if dup:
        raise conflict("RESOURCE_EXISTS", "同一数据源下已存在相同 schema+表名的资源", {"resource_id": dup})
    owners = data.pop("owners", []) or []
    tag_ids = data.pop("tag_ids", []) or []
    if not owners:
        owners = [{"user_id": user.id, "role": "primary"}]  # 默认负责人=创建人（operator 才能看到自己的资源）
    resource = Resource(**data, created_by=user.id, state="unknown", version=0)
    db.add(resource)
    db.flush()
    _set_owners(db, resource.id, owners)
    _set_tags(db, resource.id, tag_ids)
    return resource


def update_resource(db: Session, resource_id: int, data: dict[str, Any], user: CurrentUser) -> Resource:
    resource = get_visible_resource(db, resource_id, user)
    if not _can_write(user, resource, db):
        raise forbidden("缺少权限：resource:write")
    # 非管理员只能改自己负责的（专项内只读）
    if not user.is_admin:
        owned = db.execute(
            select(ResourceOwner.user_id).where(ResourceOwner.resource_id == resource_id, ResourceOwner.user_id == user.id)
        ).scalars().first()
        if owned is None and not user.has("resource:delete"):
            raise forbidden("仅资源负责人可编辑该资源")
    expect = data.pop("version", None)
    if expect is not None and int(expect) != int(resource.version or 0):
        raise AppError(
            "VERSION_CONFLICT",
            "资源已被他人修改，请刷新后重试",
            409,
            {"current_version": resource.version, "your_version": expect},
        )
    if "ds_id" in data and data["ds_id"]:
        _assert_ds(db, data["ds_id"])
    if "category_id" in data:
        _assert_category(db, data["category_id"])
    owners = data.pop("owners", None)
    tag_ids = data.pop("tag_ids", None)
    for k, v in data.items():
        if v is None and k in ("object_name", "update_mode", "resource_level", "count_strategy", "object_type"):
            continue
        setattr(resource, k, v)
    resource.version = int(resource.version or 0) + 1
    if owners is not None:
        _set_owners(db, resource.id, owners or [])
    if tag_ids is not None:
        _set_tags(db, resource.id, tag_ids)
    db.flush()
    return resource


def delete_resource(db: Session, resource_id: int, user: CurrentUser) -> None:
    if not user.has("resource:delete"):
        raise forbidden("缺少权限：resource:delete")
    resource = get_visible_resource(db, resource_id, user)
    db.execute(delete(ResourceOwner).where(ResourceOwner.resource_id == resource_id))
    db.execute(delete(ResourceTag).where(ResourceTag.resource_id == resource_id))
    try:
        from app.modules.project.models import ProjectResource

        db.execute(delete(ProjectResource).where(ProjectResource.resource_id == resource_id))
    except ImportError:  # pragma: no cover
        pass
    db.delete(resource)
    db.flush()


def set_owners(db: Session, resource_id: int, owners: list[dict[str, Any]], user: CurrentUser) -> Resource:
    resource = get_visible_resource(db, resource_id, user)
    if not user.has("resource:write"):
        raise forbidden("缺少权限：resource:write")
    if not user.is_admin:
        owned = db.execute(
            select(ResourceOwner.user_id).where(ResourceOwner.resource_id == resource_id, ResourceOwner.user_id == user.id)
        ).scalars().first()
        if owned is None:
            raise forbidden("仅资源负责人可变更负责人")
    _set_owners(db, resource_id, owners)
    resource.version = int(resource.version or 0) + 1
    db.flush()
    return resource


def batch(db: Session, action: str, ids: list[int], *, user: CurrentUser, owner_ids: list[int] | None = None, category_id: int | None = None) -> dict[str, Any]:
    """批量：enable / disable / set_owner / set_category。"""
    if action not in ("enable", "disable", "set_owner", "set_category"):
        raise validation_error("action 仅支持 enable/disable/set_owner/set_category")
    if not ids:
        raise validation_error("ids 不能为空")
    if action == "set_owner" and not owner_ids:
        raise validation_error("set_owner 需要 owner_ids")
    if action == "set_category" and category_id is not None:
        _assert_category(db, category_id)
    success = failed = 0
    errors: list[dict[str, Any]] = []
    for rid in ids:
        try:
            resource = get_visible_resource(db, rid, user)
            if not _can_write(user, resource, db):
                raise forbidden("缺少权限：resource:write")
            if action in ("enable", "disable"):
                resource.enabled = action == "enable"
            elif action == "set_owner":
                _set_owners(db, rid, [{"user_id": uid, "role": "primary" if i == 0 else "secondary"} for i, uid in enumerate(owner_ids)])
            elif action == "set_category":
                resource.category_id = category_id
            resource.version = int(resource.version or 0) + 1
            db.flush()
            success += 1
        except AppError as exc:
            failed += 1
            errors.append({"row": rid, "error": exc.message})
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append({"row": rid, "error": str(exc)[:200]})
    return {"success": success, "failed": failed, "errors": errors}


# ====================================================================== 导入
FIELD_LABELS = dict(IMPORT_COLUMNS)


def _norm(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _parse_int(v: Any, default: int | None = None, lo: int | None = None, hi: int | None = None) -> int | None:
    s = _norm(v)
    if not s:
        return default
    try:
        n = int(float(s))
    except ValueError as exc:
        raise ValueError(f"「{s}」不是整数") from exc
    if lo is not None and n < lo:
        raise ValueError(f"不能小于 {lo}")
    if hi is not None and n > hi:
        raise ValueError(f"不能大于 {hi}")
    return n


def build_import_template() -> bytes:
    """生成 Excel 导入模板（含示例行 + 说明页）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "资源导入"
    head_fill = PatternFill("solid", fgColor="2F6BFF")
    for idx, (_key, label) in enumerate(IMPORT_COLUMNS, start=1):
        cell = ws.cell(row=1, column=idx, value=label)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(idx)].width = max(12, min(len(label) * 2 + 4, 34))
    sample = {
        "datasource": "示例数据源",
        "schema_name": "dw",
        "object_name": "dwd_order_detail",
        "display_name": "订单明细",
        "object_type": "TABLE",
        "update_mode": "A",
        "resource_level": "important",
        "category": "电商域/订单",
        "time_column": "updated_at",
        "time_column_kind": "updated_at",
        "count_strategy": "auto",
        "inspect_interval_sec": 3600,
        "timeout_sec": 10,
        "primary_owner": "zhangsan",
        "secondary_owner": "lisi",
        "tags": "核心,日更",
        "description": "订单明细主表",
    }
    for idx, (key, _label) in enumerate(IMPORT_COLUMNS, start=1):
        ws.cell(row=2, column=idx, value=sample.get(key))
    ws.freeze_panes = "A2"

    ws2 = wb.create_sheet("填写说明")
    guide = [
        ("列", "说明"),
        ("数据源名称*", "必填，须为系统中已存在的数据源 name"),
        ("库/Schema", "可选；MySQL 为库名，PG 为 schema"),
        ("表名/视图名*", "必填"),
        ("对象类型", "TABLE 或 VIEW，默认 TABLE"),
        ("更新模式*", "A=只关注更新，B=持续更新，C=存量更新"),
        ("资源级别", "important/normal/project，默认 important"),
        ("分类名称", "如「电商域/订单」，多级用 / 分隔；不存在会自动创建"),
        ("时间列/自增列", "如 updated_at / id / biz_time（可空）"),
        ("时间列类型", "updated_at / id / biz_time"),
        ("计数策略", "auto/exact/estimate/partition/none"),
        ("巡检周期(秒)", "默认 3600，范围 60~604800"),
        ("采集超时(秒)", "默认 10，范围 1~300"),
        ("主负责人(用户名)", "可选；为空则默认为导入人"),
        ("备负责人(用户名)", "可选"),
        ("标签", "逗号分隔，不存在会自动创建"),
        ("说明", "可空"),
    ]
    for r, row in enumerate(guide, start=1):
        for c, val in enumerate(row, start=1):
            ws2.cell(row=r, column=c, value=val)
            if r == 1:
                ws2.cell(row=r, column=c).font = Font(bold=True)
    ws2.column_dimensions["A"].width = 22
    ws2.column_dimensions["B"].width = 70
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _find_or_create_category(db: Session, path: str, cache: dict[str, int]) -> int | None:
    path = (path or "").strip()
    if not path:
        return None
    if path in cache:
        return cache[path]
    parts = [p.strip() for p in path.replace("\\", "/").split("/") if p.strip()]
    parent_id: int | None = None
    full = ""
    for part in parts:
        full = f"{full}/{part}" if full else part
        if full in cache:
            parent_id = cache[full]
            continue
        row = db.execute(
            select(ResourceCategory).where(
                ResourceCategory.name == part,
                ResourceCategory.parent_id.is_(None) if parent_id is None else ResourceCategory.parent_id == parent_id,
            )
        ).scalars().first()
        if row is None:
            row = ResourceCategory(code="domain", name=part, parent_id=parent_id, sort=0)
            db.add(row)
            db.flush()
        cache[full] = row.id
        parent_id = row.id
    return parent_id


def _find_or_create_tag(db: Session, name: str, cache: dict[str, int]) -> int:
    if name in cache:
        return cache[name]
    row = db.execute(select(Tag).where(Tag.name == name)).scalars().first()
    if row is None:
        row = Tag(name=name[:32], created_at=now_utc())
        db.add(row)
        db.flush()
    cache[name] = row.id
    return row.id


class ImportHeaderError(ValueError):
    """表头不合法（缺少必需列 / 无工作表 / 空文件）——异步任务需要与"单行失败"区分。"""


class _ImportCtx:
    """一次导入的只读上下文（表头映射 + 名称字典），单次加载、全程复用（避免每行查库）。"""

    __slots__ = ("col_index", "ds_by_name", "user_by_name", "cat_cache", "tag_cache")

    def __init__(self, db: Session, col_index: dict[str, int]) -> None:
        from app.modules.datasource.models import Datasource
        from app.modules.user.models import SysUser

        self.col_index = col_index
        self.ds_by_name = {d.name: d for d in db.execute(select(Datasource)).scalars().all()}
        self.user_by_name = {u.username: u for u in db.execute(select(SysUser)).scalars().all()}
        self.cat_cache: dict[str, int] = {}
        self.tag_cache: dict[str, int] = {}

    def cell(self, row: tuple, key: str) -> Any:
        i = self.col_index.get(key)
        if i is None or i >= len(row):
            return None
        return row[i]


def build_col_index(header_row: tuple) -> dict[str, int]:
    """表头 → `{字段key: 列下标}`。

    兼容三种写法：中文标签（含结尾 `*` 的有无）、英文 key；顺序无关。
    """
    header = [_norm(c) for c in header_row]
    label_to_key = {label: key for key, label in IMPORT_COLUMNS}
    key_to_key = {key: key for key, _ in IMPORT_COLUMNS}
    label_to_key_stripped = {label.rstrip("*"): key for key, label in IMPORT_COLUMNS}
    col_index: dict[str, int] = {}
    for i, h in enumerate(header):
        if not h:
            continue
        if h in label_to_key:
            col_index[label_to_key[h]] = i
        elif h in key_to_key:
            col_index[h] = i
        elif h.rstrip("*") in label_to_key_stripped:
            col_index[label_to_key_stripped[h.rstrip("*")]] = i
    if "object_name" not in col_index:
        raise ImportHeaderError("表头缺少「表名/视图名*」列，请使用导入模板")
    return col_index


def open_import_rows(content: bytes | None = None, *, stream: Any = None) -> tuple[Any, dict[str, int], Any]:
    """打开 Excel 并返回 `(worksheet, col_index, workbook)`，**不读取数据行**。

    - `content` 用于小文件（`/resources/import` 同步接口，≤20MB）；
    - `stream`（文件对象 / BytesIO）用于大文件，配合 `openpyxl(read_only=True)` 逐行迭代，
      **禁止 `list(ws.iter_rows())`**——500MB 台账会把整表读进内存直接 OOM（docs/10 §14 约束 2）。
    """
    from openpyxl import load_workbook

    src = stream if stream is not None else io.BytesIO(content or b"")
    try:
        wb = load_workbook(src, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise validation_error(f"无法解析 Excel 文件：{exc}") from exc
    try:
        ws = wb.worksheets[0] if wb.worksheets else None
        if ws is None:
            raise validation_error("Excel 中没有工作表")
        it = ws.iter_rows(values_only=True)
        try:
            header_row = next(it)
        except StopIteration:
            raise validation_error("Excel 内容为空") from None
        try:
            col_index = build_col_index(header_row or ())
        except ImportHeaderError as exc:
            # 保持原有对外语义：表头不合法 → 422 VALIDATION_ERROR
            raise validation_error(str(exc)) from None
    except BaseException:
        wb.close()
        raise
    return ws, col_index, wb


def iter_import_rows(ws: Any, col_index: dict[str, int]) -> Any:
    """逐行产出 `(行号, 行元组)`，跳过全空行（行号从 2 开始，与 Excel 行号一致）。"""
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if row is None or all(_norm(c) == "" for c in row):
            continue
        yield row_no, row


def parse_row(db: Session, row: tuple, ctx: _ImportCtx, user: CurrentUser) -> Resource:
    """把一行 Excel 落成资源（调用方负责 SAVEPOINT / 批提交）。

    校验失败抛 `ValueError`（消息直接给用户看），落库失败抛原始异常。
    """
    object_name = _norm(ctx.cell(row, "object_name"))
    if not object_name:
        raise ValueError("表名/视图名不能为空")
    ds_name = _norm(ctx.cell(row, "datasource"))
    if not ds_name:
        raise ValueError("数据源名称不能为空")
    ds = ctx.ds_by_name.get(ds_name)
    if ds is None:
        raise ValueError(f"数据源「{ds_name}」不存在")
    schema_name = _norm(ctx.cell(row, "schema_name")) or None
    exists = db.execute(
        select(Resource.id).where(
            Resource.ds_id == ds.id,
            Resource.object_name == object_name,
            Resource.schema_name.is_(None) if schema_name is None else Resource.schema_name == schema_name,
        )
    ).scalars().first()
    if exists:
        raise ValueError(f"资源已存在（id={exists}）")
    update_mode = (_norm(ctx.cell(row, "update_mode")) or "A").upper()
    if update_mode not in UPDATE_MODES:
        raise ValueError("更新模式仅支持 A/B/C")
    object_type = (_norm(ctx.cell(row, "object_type")) or "TABLE").upper()
    if object_type not in OBJECT_TYPES:
        raise ValueError("对象类型仅支持 TABLE/VIEW")
    level = _norm(ctx.cell(row, "resource_level")) or "important"
    if level not in RESOURCE_LEVELS:
        raise ValueError("资源级别仅支持 important/normal/project")
    kind = _norm(ctx.cell(row, "time_column_kind")) or None
    if kind and kind not in TIME_COLUMN_KINDS:
        raise ValueError("时间列类型仅支持 updated_at/id/biz_time")
    strategy = _norm(ctx.cell(row, "count_strategy")) or "auto"
    if strategy not in COUNT_STRATEGIES:
        raise ValueError("计数策略不合法")
    interval = _parse_int(ctx.cell(row, "inspect_interval_sec"), 3600, 60, 86400 * 7) or 3600
    timeout = _parse_int(ctx.cell(row, "timeout_sec"), 10, 1, 300) or 10
    category_id = _find_or_create_category(db, _norm(ctx.cell(row, "category")), ctx.cat_cache)

    owners: list[dict[str, Any]] = []
    primary_name = _norm(ctx.cell(row, "primary_owner"))
    if primary_name:
        pu = ctx.user_by_name.get(primary_name)
        if pu is None:
            raise ValueError(f"用户「{primary_name}」不存在")
        owners.append({"user_id": pu.id, "role": "primary"})
    secondary_name = _norm(ctx.cell(row, "secondary_owner"))
    if secondary_name:
        su = ctx.user_by_name.get(secondary_name)
        if su is None:
            raise ValueError(f"用户「{secondary_name}」不存在")
        owners.append({"user_id": su.id, "role": "secondary"})
    if not owners:
        owners = [{"user_id": user.id, "role": "primary"}]

    resource = Resource(
        ds_id=ds.id,
        schema_name=schema_name,
        object_name=object_name,
        display_name=_norm(ctx.cell(row, "display_name")) or None,
        object_type=object_type,
        update_mode=update_mode,
        resource_level=level,
        category_id=category_id,
        time_column=_norm(ctx.cell(row, "time_column")) or None,
        time_column_kind=kind,
        count_strategy=strategy,
        inspect_interval_sec=interval,
        timeout_sec=timeout,
        description=_norm(ctx.cell(row, "description")) or None,
        enabled=True,
        state="unknown",
        version=0,
        created_by=user.id,
    )
    db.add(resource)
    db.flush()
    _set_owners(db, resource.id, owners)
    tag_names = [t.strip() for t in _norm(ctx.cell(row, "tags")).replace("，", ",").split(",") if t.strip()]
    if tag_names:
        _set_tags(db, resource.id, [_find_or_create_tag(db, t, ctx.tag_cache) for t in tag_names])
    return resource


def parse_row_safe(db: Session, row: tuple, ctx: _ImportCtx, user: CurrentUser) -> dict[str, Any]:
    """单行解析 + SAVEPOINT 隔离：成功返回 `{ok:True}`，失败回滚到保存点并返回错误信息。"""
    sp = db.begin_nested()
    try:
        parse_row(db, row, ctx, user)
        sp.commit()
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001 - 单行失败继续
        sp.rollback()
        msg = exc.message if isinstance(exc, AppError) else str(exc)
        return {"ok": False, "error": (msg or "未知错误")[:300]}


def import_excel(db: Session, content: bytes | None, user: CurrentUser, *, stream: Any = None) -> dict[str, Any]:
    """Excel 导入：逐行校验并返回 `{success, failed, errors:[{row, error}]}`。

    - **逐行迭代**（`openpyxl(read_only=True)`），绝不 `list(iter_rows())`——台账最大 500MB；
    - 单行失败不影响其他行；每行用 SAVEPOINT 隔离；
    - 每 `settings.IMPORT_BATCH_ROWS`（默认 500）行提交一次，控制事务体积与内存；
    - 表头按 `IMPORT_COLUMNS` 的中文标签匹配（顺序无关，也接受英文 key）。
    """
    if not user.has("resource:import"):
        raise forbidden("缺少权限：resource:import")
    ws, col_index, wb = open_import_rows(content, stream=stream)
    batch_rows = max(1, int(getattr(settings, "IMPORT_BATCH_ROWS", 500) or 500))
    try:
        ctx = _ImportCtx(db, col_index)
        success = failed = 0
        errors: list[dict[str, Any]] = []
        for row_no, row in iter_import_rows(ws, col_index):
            result = parse_row_safe(db, row, ctx, user)
            if result["ok"]:
                success += 1
            else:
                failed += 1
                errors.append({"row": row_no, "error": result["error"]})
            if (success + failed) % batch_rows == 0:
                db.commit()  # 批提交：已成功的行落库，失败行已各自回滚
        db.commit()
    finally:
        wb.close()
    return {"success": success, "failed": failed, "errors": errors}


# ====================================================================== 导出
def export_excel(db: Session, user: CurrentUser, **filters: Any) -> bytes:
    """导出当前筛选条件下的可见资源（数据范围同列表）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    items: list[dict[str, Any]] = []
    for page in range(1, EXPORT_MAX_PAGES + 1):  # 分批拉取，单次 200 行，上限 1000 行避免内存爆
        more, total = list_resources(db, user, page=page, page_size=200, with_metric=True, **filters)
        items.extend(more)
        if len(items) >= total or not more:
            break
    wb = Workbook()
    ws = wb.active
    ws.title = "资源台账"
    headers = [
        "ID", "数据源", "数据源类型", "库/Schema", "表名/视图名", "展示名", "对象类型",
        "更新模式", "资源级别", "分类", "时间列", "计数策略", "巡检周期(秒)",
        "状态", "今日增量", "数据量", "负责人", "标签", "是否启用", "最近更新", "说明",
    ]
    fill = PatternFill("solid", fgColor="2F6BFF")
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=i, value=h)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = fill
        ws.column_dimensions[get_column_letter(i)].width = max(10, min(len(h) * 2 + 6, 30))
    for r_idx, it in enumerate(items, start=2):
        owners = ", ".join(o.get("display_name") or o.get("username") or "" for o in it["owners"])
        tags = ", ".join(t["name"] for t in it["tags"])
        values = [
            it["id"], it["ds_name"], it["ds_type"], it["schema_name"], it["object_name"], it["display_name"],
            it["object_type"], it["update_mode"], it["resource_level"], it["category_name"], it["time_column"],
            it["count_strategy"], it["inspect_interval_sec"], it["state"], it["today_delta"], it["row_count"],
            owners, tags, "是" if it["enabled"] else "否", it["last_update_time"], it["description"],
        ]
        for c_idx, v in enumerate(values, start=1):
            ws.cell(row=r_idx, column=c_idx, value=v)
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ====================================================================== check-now 转发
def check_now(db: Session, resource_id: int, user: CurrentUser) -> dict[str, Any]:
    """立即巡检：转发 backend-2 的 `inspect.service.check_now`。模块未就绪 → 501。"""
    if not user.has("inspect:run_now"):
        raise forbidden("缺少权限：inspect:run_now")
    resource = get_visible_resource(db, resource_id, user)
    try:
        from app.modules.inspect import service as inspect_service
    except ImportError as exc:
        raise not_implemented("巡检引擎（inspect 模块）尚未就绪，无法立即巡检") from exc
    fn = getattr(inspect_service, "check_now", None)
    if fn is None:
        raise not_implemented("巡检引擎未提供 check_now 接口")
    result = fn(db, resource_id)
    db.commit()
    db.refresh(resource)
    payload = result if isinstance(result, dict) else {"message": str(result)}
    return {
        "ok": bool(payload.get("ok", True)),
        "message": payload.get("message") or "已触发巡检",
        "job_id": payload.get("job_id"),
        "state": payload.get("state") or resource.state,
        "raw": payload,
    }


# ====================================================================== 详情（含计划/规则摘要）
def get_detail(db: Session, resource_id: int, user: CurrentUser) -> dict[str, Any]:
    """资源详情：台账字段 + 巡检计划摘要 + 预警规则摘要（跨模块只读，可选导入）。"""
    resource = get_visible_resource(db, resource_id, user)
    data = serialize(db, resource)
    data["plans"] = _plans_of(db, resource_id)
    data["rule"] = _rule_of(db, resource_id)
    return data


def _plans_of(db: Session, resource_id: int) -> list[dict[str, Any]]:
    try:
        from sqlalchemy import select as _select

        from app.modules.inspect.models import InspectPlan
    except ImportError:  # pragma: no cover
        return []
    try:
        rows = db.execute(_select(InspectPlan).where(InspectPlan.resource_id == resource_id)).scalars().all()
    except Exception:  # 表不存在等情况
        db.rollback()
        return []
    return [
        {
            "id": r.id,
            "name": r.name,
            "cron_expr": r.cron_expr,
            "next_run_at": as_iso(r.next_run_at),
            "last_run_at": as_iso(r.last_run_at),
            "enabled": bool(r.enabled),
        }
        for r in rows
    ]


def _rule_of(db: Session, resource_id: int) -> dict[str, Any] | None:
    try:
        from sqlalchemy import select as _select

        from app.modules.alert.models import AlertRule
    except ImportError:  # pragma: no cover
        return None
    try:
        row = db.execute(_select(AlertRule).where(AlertRule.resource_id == resource_id)).scalars().first()
    except Exception:
        db.rollback()
        return None
    if row is None:
        return None
    spec = getattr(row, "rules_spec", None) or getattr(row, "rules_json", None) or {}
    return {"id": row.id, "enabled": bool(getattr(row, "enabled", True)), "rules_spec": spec}


# ====================================================================== 分类
def category_tree(db: Session) -> list[dict[str, Any]]:
    rows = db.execute(select(ResourceCategory).order_by(ResourceCategory.sort.asc(), ResourceCategory.id.asc())).scalars().all()
    counts = dict(db.execute(select(Resource.category_id, func.count()).group_by(Resource.category_id)).all())
    nodes = {
        r.id: {
            "id": r.id,
            "code": r.code,
            "name": r.name,
            "parent_id": r.parent_id,
            "parent_name": None,
            "sort": r.sort,
            "description": r.description,
            "resource_count": int(counts.get(r.id) or 0),
            "children": [],
        }
        for r in rows
    }
    for node in nodes.values():
        parent = nodes.get(node["parent_id"]) if node["parent_id"] else None
        if parent is not None:
            node["parent_name"] = parent["name"]
    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        parent = nodes.get(node["parent_id"]) if node["parent_id"] else None
        if parent is None:
            roots.append(node)
        else:
            parent["children"].append(node)
    return roots


def list_categories_flat(db: Session) -> list[dict[str, Any]]:
    counts = dict(db.execute(select(Resource.category_id, func.count()).group_by(Resource.category_id)).all())
    rows = db.execute(select(ResourceCategory).order_by(ResourceCategory.sort.asc(), ResourceCategory.id.asc())).scalars().all()
    names = {r.id: r.name for r in rows}
    return [
        {
            "id": r.id,
            "code": r.code,
            "name": r.name,
            "parent_id": r.parent_id,
            "parent_name": names.get(r.parent_id) if r.parent_id else None,
            "sort": r.sort,
            "description": r.description,
            "resource_count": int(counts.get(r.id) or 0),
            "children": [],
        }
        for r in rows
    ]


def create_category(db: Session, data: dict[str, Any]) -> ResourceCategory:
    parent_id = data.get("parent_id")
    if parent_id and db.get(ResourceCategory, parent_id) is None:
        raise validation_error("上级分类不存在")
    dup = db.execute(
        select(ResourceCategory.id).where(
            ResourceCategory.name == data["name"],
            ResourceCategory.parent_id.is_(None) if parent_id is None else ResourceCategory.parent_id == parent_id,
        )
    ).scalars().first()
    if dup:
        raise conflict("CATEGORY_EXISTS", "同级下已存在同名分类")
    row = ResourceCategory(**data)
    db.add(row)
    db.flush()
    return row


def update_category(db: Session, category_id: int, data: dict[str, Any]) -> ResourceCategory:
    row = db.get(ResourceCategory, category_id)
    if row is None:
        raise not_found("分类")
    if "parent_id" in data and data["parent_id"]:
        if data["parent_id"] == category_id:
            raise validation_error("上级分类不能是自己")
        if data["parent_id"] in _category_descendants(db, category_id):
            raise validation_error("上级分类不能是自己的下级")
        if db.get(ResourceCategory, data["parent_id"]) is None:
            raise validation_error("上级分类不存在")
    for k, v in data.items():
        if v is not None or k in ("parent_id", "description"):
            setattr(row, k, v)
    db.flush()
    return row


def delete_category(db: Session, category_id: int) -> None:
    row = db.get(ResourceCategory, category_id)
    if row is None:
        raise not_found("分类")
    children = db.execute(select(func.count()).select_from(ResourceCategory).where(ResourceCategory.parent_id == category_id)).scalar() or 0
    if children:
        raise conflict("CATEGORY_HAS_CHILDREN", "请先删除下级分类")
    used = db.execute(select(func.count()).select_from(Resource).where(Resource.category_id == category_id)).scalar() or 0
    if used:
        raise conflict("CATEGORY_IN_USE", f"该分类下还有 {used} 个资源")
    db.delete(row)
    db.flush()


# ====================================================================== 标签
def list_tags(db: Session) -> list[dict[str, Any]]:
    counts = dict(db.execute(select(ResourceTag.tag_id, func.count()).group_by(ResourceTag.tag_id)).all())
    rows = db.execute(select(Tag).order_by(Tag.id.asc())).scalars().all()
    return [{"id": t.id, "name": t.name, "color": t.color, "resource_count": int(counts.get(t.id) or 0)} for t in rows]


def create_tag(db: Session, data: dict[str, Any]) -> Tag:
    dup = db.execute(select(Tag.id).where(Tag.name == data["name"])).scalars().first()
    if dup:
        raise conflict("TAG_EXISTS", "标签已存在")
    row = Tag(name=data["name"], color=data.get("color"), created_at=now_utc())
    db.add(row)
    db.flush()
    return row


def update_tag(db: Session, tag_id: int, data: dict[str, Any]) -> Tag:
    row = db.get(Tag, tag_id)
    if row is None:
        raise not_found("标签")
    if data.get("name"):
        dup = db.execute(select(Tag.id).where(Tag.name == data["name"], Tag.id != tag_id)).scalars().first()
        if dup:
            raise conflict("TAG_EXISTS", "标签名已存在")
        row.name = data["name"]
    if "color" in data:
        row.color = data.get("color")
    db.flush()
    return row


def delete_tag(db: Session, tag_id: int) -> None:
    row = db.get(Tag, tag_id)
    if row is None:
        raise not_found("标签")
    db.execute(delete(ResourceTag).where(ResourceTag.tag_id == tag_id))
    db.delete(row)
    db.flush()
