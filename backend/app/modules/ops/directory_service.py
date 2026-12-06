"""资源分类 A/B 角 + 部门通讯录（docs/17 §7、docs/10 §13.4）。

三件事
------
1. **分类 A/B 角**（`category_owner`）：A 角 / B 角**两人必须都填、必须是两个不同的人、账号必须启用**，
   否则 422 `CATEGORY_OWNER_INVALID`；其余校验不通过也统一用这个错误码（前端只需处理一种）。
2. **通讯录** `GET /directory`：全员可见、**含手机号**、分页 + 关键词搜索（姓名/手机号/用户名）、
   **禁用账号不返回**、**不提供导出**（docs/17 §7.2）。
3. **四层通知链解析** `owner_chain(resource_id)`：给 alert 模块用（AGENTS.md §5.12、docs/17 §5.2）::

       resource_owner(primary→secondary) → category A → category B → on_duty → leader/admin

   每项 `{user_id, name, layer, reason, phone}`；**每层跳过休假中与禁用账号**；
   值班层对半天假（只请上午 / 只请下午）仍算在岗，与 `leave_service.is_on_leave` 同一口径。

缓存：`owner_chain` 结果按资源缓存（TTL 300s）；分类 A/B 角变更、值班变更、请假审核变更都要失效，
这里提供 `invalidate()` / `invalidate_chain_all()` 供 router 在写操作后调用。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Sequence

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core import cache
from app.core.errors import AppError, not_found
from app.core.logging import get_logger
from app.core.timeutil import today_local
from app.core.pagination import PageParams, apply_sort, make_page
from app.modules.ops import leave_service, models

logger = get_logger(__name__)

CACHE_TTL_SECONDS = 300
CACHE_KEY_CHAIN = "ops:ownerchain:"        # + resource_id → list[dict]
CACHE_KEY_CHAIN_INDEX = "ops:ownerchain:index"
CACHE_KEY_DIRECTORY = "ops:directory:"     # + 查询参数指纹

CATEGORY_OWNER_INVALID = "CATEGORY_OWNER_INVALID"

# 四层链的层名（前端"为什么发给他"的可解释性展示，docs/10 §13.5）
LAYER_RESOURCE_OWNER = "resource_owner"
LAYER_CATEGORY_A = "category_a"
LAYER_CATEGORY_B = "category_b"
LAYER_ON_DUTY = "on_duty"
LAYER_LEADER_ADMIN = "leader_admin"

LAYER_LABELS = {
    LAYER_RESOURCE_OWNER: "资源负责人",
    LAYER_CATEGORY_A: "分类 A 角",
    LAYER_CATEGORY_B: "分类 B 角",
    LAYER_ON_DUTY: "当天值班人",
    LAYER_LEADER_ADMIN: "组长 / 管理员（兜底）",
}

ROLE_LABELS = {"primary": "主责", "secondary": "备责"}


# ================================================================== 缓存工具
# 世代号：链内容依赖"资源负责人 / 分类 A-B 角 / 值班 / 休假 / 账号状态"五类数据，
# 任一类变更都整体失效即可（一天至多几十次预警解析，缓存只是削峰）。
_GEN_KEY = "ops:ownerchain:gen"


def _generation() -> int:
    value = cache.get_json(_GEN_KEY)
    return int(value) if isinstance(value, int) else 0


def invalidate(resource_id: int | None = None) -> None:
    """失效四层链缓存（世代号自增；`resource_id` 仅为语义清晰保留）。"""
    del resource_id
    cache.set_json(_GEN_KEY, _generation() + 1, ttl=CACHE_TTL_SECONDS * 100)


def invalidate_all() -> None:
    """分类 A/B 角、值班、请假、账号变更后调用：四层链 + 通讯录全部失效。"""
    invalidate(None)


# ================================================================== 基础查询
def _user_briefs(db: Session, user_ids: Iterable[int]) -> dict[int, leave_service.UserBrief]:
    return leave_service.users_map(db, user_ids)


def _active_leave_ids(db: Session, day: date | None = None) -> set[int]:
    """当天"休假中"的人（**半天精度不参与**：这里给显示用，full/am/pm 都算休假）。"""
    return set(leave_service.daily_leave_periods(db, day or today_local()))  # type: ignore[arg-type]


def _org_names(db: Session, org_ids: Iterable[int | None]) -> dict[int, str]:
    from app.modules.user.models import SysOrganization

    wanted = {int(i) for i in org_ids if i}
    if not wanted:
        return {}
    return {
        int(oid): name
        for oid, name in db.execute(
            select(SysOrganization.id, SysOrganization.name).where(SysOrganization.id.in_(list(wanted)))
        ).all()
    }


# ================================================================== 分类 A/B 角
def _owner_rows(db: Session, category_id: int) -> list[models.CategoryOwner]:
    return list(
        db.execute(
            select(models.CategoryOwner)
            .where(models.CategoryOwner.category_id == int(category_id))
            .order_by(models.CategoryOwner.role.asc(), models.CategoryOwner.id.asc())
        ).scalars().all()
    )


def _get_category(db: Session, category_id: int):
    from app.modules.resource.models import ResourceCategory

    category = db.get(ResourceCategory, int(category_id))
    if category is None:
        raise not_found("资源分类")
    return category


def owner_snapshot(db: Session, category_id: int) -> dict[str, Any]:
    """分类 A/B 角快照：`{category_id, category_name, a: {...}|None, b: {...}|None, complete, issue}`。"""
    category = _get_category(db, category_id)
    rows = _owner_rows(db, category_id)
    briefs = _user_briefs(db, [r.user_id for r in rows])
    leaves = _active_leave_ids(db)
    by_role: dict[str, dict[str, Any]] = {}
    issue: str | None = None
    for row in rows:
        brief = briefs.get(int(row.user_id))
        if brief is None:
            issue = issue or "负责人账号不存在"
            continue
        if not brief.enabled:
            issue = issue or "负责人账号已禁用，请重新设置 A/B 角"
        by_role[row.role] = {
            "user_id": brief.id,
            "name": brief.display_name,
            "phone": brief.phone,
            "role": row.role,
            "enabled": brief.enabled,
            "on_leave": brief.id in leaves,
        }
    if not by_role.get(models.CATEGORY_ROLE_A) or not by_role.get(models.CATEGORY_ROLE_B):
        issue = issue or "A/B 角未配置完整"
    return {
        "category_id": category.id,
        "category_name": category.name,
        "a": by_role.get(models.CATEGORY_ROLE_A),
        "b": by_role.get(models.CATEGORY_ROLE_B),
        "complete": bool(by_role.get(models.CATEGORY_ROLE_A) and by_role.get(models.CATEGORY_ROLE_B)),
        "issue": issue,
    }


def _validate_owner_pair(db: Session, a_user_id: Any, b_user_id: Any) -> tuple[Any, Any]:
    """校验 A/B 角：两人必填、不同、均存在且启用。任何一条不满足 → 422 `CATEGORY_OWNER_INVALID`。"""

    def _fail(message: str, **detail: Any) -> AppError:
        return AppError(CATEGORY_OWNER_INVALID, message, 422, detail)

    if a_user_id in (None, "", 0):
        raise _fail("必须指定 A 角负责人")
    if b_user_id in (None, "", 0):
        raise _fail("必须指定 B 角负责人（分类至少需要 2 人）")
    try:
        a_id, b_id = int(a_user_id), int(b_user_id)
    except (TypeError, ValueError) as exc:
        raise _fail("A/B 角负责人 id 不合法") from exc
    if a_id == b_id:
        raise _fail("A 角与 B 角不能是同一个人", a_user_id=a_id, b_user_id=b_id)
    from app.modules.user.models import SysUser

    rows = {
        int(u.id): u
        for u in db.execute(select(SysUser).where(SysUser.id.in_([a_id, b_id]))).scalars().all()
    }
    for role, uid in ((models.CATEGORY_ROLE_A, a_id), (models.CATEGORY_ROLE_B, b_id)):
        user = rows.get(uid)
        label = "A 角" if role == models.CATEGORY_ROLE_A else "B 角"
        if user is None:
            raise _fail(f"{label}负责人不存在：{uid}", user_id=uid, role=role)
        if int(user.status or 0) != 1:
            raise _fail(f"{label}负责人账号已禁用：{user.display_name}", user_id=uid, role=role)
    return rows[a_id], rows[b_id]


def set_owners(
    db: Session,
    category_id: int,
    *,
    a_user_id: Any = None,
    b_user_id: Any = None,
    operator: Any = None,
) -> dict[str, Any]:
    """设置分类 A/B 角（**全量覆盖**：两人一人一行，role=A / role=B）。"""
    category = _get_category(db, category_id)
    a_user, b_user = _validate_owner_pair(db, a_user_id, b_user_id)
    db.execute(delete(models.CategoryOwner).where(models.CategoryOwner.category_id == category.id))
    db.flush()
    creator = int(getattr(operator, "id", 0) or 0) or None
    db.add(
        models.CategoryOwner(
            category_id=category.id,
            user_id=int(a_user.id),
            role=models.CATEGORY_ROLE_A,
            created_by=creator,
        )
    )
    db.add(
        models.CategoryOwner(
            category_id=category.id,
            user_id=int(b_user.id),
            role=models.CATEGORY_ROLE_B,
            created_by=creator,
        )
    )
    db.flush()
    invalidate_all()
    return owner_snapshot(db, category.id)


def categories_with_owners(db: Session, *, only_incomplete: bool = False) -> list[dict[str, Any]]:
    """全部分类的 A/B 角（管理页表格）。"""
    from app.modules.resource.models import ResourceCategory

    categories = list(
        db.execute(select(ResourceCategory).order_by(ResourceCategory.sort.asc(), ResourceCategory.id.asc())).scalars().all()
    )
    out = [owner_snapshot(db, c.id) for c in categories]
    if only_incomplete:
        out = [o for o in out if not o["complete"]]
    return out


def owners_of_category(db: Session, category_id: int) -> dict[str, dict[str, Any]]:
    """`{A: {...}, B: {...}}`（只含已配置的），供四层链使用。"""
    rows = _owner_rows(db, category_id)
    briefs = _user_briefs(db, [r.user_id for r in rows])
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        brief = briefs.get(int(row.user_id))
        if brief is None or not brief.enabled:
            continue
        out[row.role] = {"user_id": brief.id, "name": brief.display_name, "phone": brief.phone}
    return out


# ================================================================== 四层通知链
def _entry(brief: leave_service.UserBrief, layer: str, reason: str, **extra: Any) -> dict[str, Any]:
    item = {
        "user_id": brief.id,
        "name": brief.display_name,
        "layer": layer,
        "layer_label": LAYER_LABELS.get(layer, layer),
        "reason": reason,
        "phone": brief.phone,
    }
    item.update(extra)
    return item


def owner_chain(resource_id: int, *, db: Session | None = None, day: date | None = None, use_cache: bool = True) -> list[dict[str, Any]]:
    """**四层通知链**（AGENTS.md §5.12、docs/17 §5.2）。alert 模块的通知接收人解析入口。

    顺序：资源级负责人(primary→secondary) → 分类 A 角 → 分类 B 角 → 当天值班人 → 组长/管理员（兜底）。
    **每一层都跳过"休假中"与"禁用"账号**；返回**所有命中层**的人（调用方按层顺序取第一个非空层，
    或把全部作为接收人，见 docs/06 §5.2）。

    :param resource_id: 资源 id
    :param db: 可选会话；不传时使用 `app.db.session.SessionLocal`
    :param day: 判定"当天值班 / 是否休假"用的自然日；`None` = 今天
    :param use_cache: 是否使用 5 分钟缓存（调试排查时传 False 强制回源）
    :return: `[{user_id, name, layer, layer_label, reason, phone}]`；资源不存在返回 `[]`
    """
    rid = int(resource_id)
    key = f"{CACHE_KEY_CHAIN}{rid}|{_generation()}"
    if use_cache:
        cached = cache.get_json(key)
        if isinstance(cached, list):
            return cached

    chain = _build_chain(db, rid, day)

    if use_cache:
        cache.set_json(key, chain, ttl=CACHE_TTL_SECONDS)
    return chain


def _build_chain(db: Session | None, resource_id: int, day: date | None) -> list[dict[str, Any]]:
    session, owned = leave_service._with_db(db)
    try:
        return _build_chain_in(session, resource_id, day)
    except Exception as exc:  # noqa: BLE001 - 四层链解析异常绝不打断预警主流程
        logger.warning("四层链：解析失败（resource=%s）：%s", resource_id, type(exc).__name__)
        return []
    finally:
        if owned:
            session.close()


def _build_chain_in(db: Session, resource_id: int, day: date | None) -> list[dict[str, Any]]:
    from app.modules.ops import duty_service
    from app.modules.resource.models import Resource, ResourceCategory, ResourceOwner

    target_day = day or today_local()
    resource = db.get(Resource, resource_id)
    if resource is None:
        return []

    chain: list[dict[str, Any]] = []
    seen: set[int] = set()

    def _add(brief: leave_service.UserBrief | None, layer: str, reason: str, **extra: Any) -> bool:
        if brief is None or not brief.enabled or brief.id in seen:
            return False
        if leave_service.is_on_leave(brief.id, _at_for(day), db=db):
            return False
        seen.add(brief.id)
        chain.append(_entry(brief, layer, reason, **extra))
        return True

    # ---- 第 1 层：资源级负责人（primary → secondary）
    owner_rows = db.execute(
        select(ResourceOwner)
        .where(ResourceOwner.resource_id == resource.id)
        .order_by(
            # primary 在前
            (ResourceOwner.role != "primary").asc(),
            ResourceOwner.id.asc(),
        )
    ).scalars().all()
    briefs = _user_briefs(db, [r.user_id for r in owner_rows])
    for row in owner_rows:
        brief = briefs.get(int(row.user_id))
        role_label = ROLE_LABELS.get(row.role, row.role)
        if _add(brief, LAYER_RESOURCE_OWNER, f"资源负责人（{role_label}）"):
            continue
        if brief is not None and brief.enabled and brief.id not in seen:
            logger.debug("四层链：资源负责人 %s 休假中，已跳过", brief.id)

    # ---- 第 2/3 层：分类 A 角 / B 角
    category_name: str | None = None
    if resource.category_id:
        category = db.get(ResourceCategory, resource.category_id)
        category_name = category.name if category else None
        category_briefs = _user_briefs(db, [r.user_id for r in _owner_rows(db, resource.category_id)])
        for role, layer in ((models.CATEGORY_ROLE_A, LAYER_CATEGORY_A), (models.CATEGORY_ROLE_B, LAYER_CATEGORY_B)):
            row = next((r for r in _owner_rows(db, resource.category_id) if r.role == role), None)
            if row is None:
                continue
            brief = category_briefs.get(int(row.user_id))
            label = "A 角" if role == models.CATEGORY_ROLE_A else "B 角"
            suffix = f"（分类：{category_name}）" if category_name else ""
            _add(brief, layer, f"资源分类 {label}{suffix}")

    # ---- 第 4 层：当天值班人
    on_duty = duty_service.duty_map(target_day, db=db)
    for uid, info in on_duty.items():
        brief = leave_service.UserBrief(
            id=int(uid),
            display_name=info.get("name") or f"用户{uid}",
            phone=info.get("phone"),
            org_id=None,
            status=1,
        )
        _add(brief, LAYER_ON_DUTY, f"{target_day.isoformat()} 值班人")

    # ---- 第 5 层：组长 / 管理员（兜底，必达）
    leader_id = _resource_leader_id(db, resource)
    if leader_id:
        brief = _user_briefs(db, [leader_id]).get(int(leader_id))
        _add(brief, LAYER_LEADER_ADMIN, "资源所属组组长（兜底）")
    if not any(item["layer"] == LAYER_LEADER_ADMIN for item in chain):
        # 兜底必达：至少给一个管理员
        admin_id = _first_admin_id(db)
        if admin_id:
            brief = _user_briefs(db, [admin_id]).get(int(admin_id))
            _add(brief, LAYER_LEADER_ADMIN, "部门管理员（兜底）")
    return chain


def _at_for(day: date | None):
    """把自然日转成"判定时刻"：该日 12:00 前用上午、之后用下午都不可能两边都算；
    这里取当日 02:00（上午段）——半天假的人当天无论如何都会被"半天精度"判为部分在岗。

    实际口径：**通知路由按"事件发生时刻"判定**（`is_on_leave(uid)` 默认 now），
    只有显式传 `day`（历史回看）时才退化到当日 09:00。
    """
    if day is None:
        return None
    from datetime import datetime, time

    return datetime.combine(day, time(9, 0))


def _resource_leader_id(db: Session, resource: Any) -> int | None:
    """资源所属组组长：资源没存 org，按"资源负责人所在组"或"分类 A 角所在组"推断。"""
    from app.modules.resource.models import ResourceOwner
    from app.modules.user.models import SysUser

    for owner_row in db.execute(
        select(ResourceOwner.user_id).where(ResourceOwner.resource_id == resource.id).order_by(ResourceOwner.id.asc())
    ).scalars().all():
        org_id = db.execute(select(SysUser.org_id).where(SysUser.id == int(owner_row))).scalar()
        leader = leave_service.org_leader_id(db, org_id)
        if leader:
            return int(leader)
    if resource.category_id:
        for row in _owner_rows(db, resource.category_id):
            org_id = db.execute(select(SysUser.org_id).where(SysUser.id == int(row.user_id))).scalar()
            leader = leave_service.org_leader_id(db, org_id)
            if leader:
                return int(leader)
    return None


def _first_admin_id(db: Session) -> int | None:
    from app.modules.user.models import SysUser

    row = db.execute(
        select(SysUser.id).where(SysUser.is_admin.is_(True), SysUser.status == 1).order_by(SysUser.id.asc()).limit(1)
    ).scalar()
    return int(row) if row else None


def first_layer_recipients(chain: Sequence[dict[str, Any]]) -> tuple[str, list[int]]:
    """按层顺序取**第一个非空层**的接收人 → `(layer, [user_id])`；链为空时返回 `("", [])`。

    docs/06 §5.2 的默认策略：命中哪一层就发给哪一层；调用方也可把整条链都作为接收人。
    """
    order = [LAYER_RESOURCE_OWNER, LAYER_CATEGORY_A, LAYER_CATEGORY_B, LAYER_ON_DUTY, LAYER_LEADER_ADMIN]
    for layer in order:
        ids = [int(item["user_id"]) for item in chain if item.get("layer") == layer]
        if ids:
            return layer, ids
    return "", []


# ================================================================== 通讯录
def _directory_item(
    brief: leave_service.UserBrief,
    *,
    org_names: dict[int, str],
    leave_periods: dict[int, str],
    duty_ids: dict[int, dict[str, Any]],
    owner_roles: dict[int, list[dict[str, Any]]],
) -> dict[str, Any]:
    period = leave_periods.get(brief.id)
    duty = duty_ids.get(brief.id)
    return {
        "user_id": brief.id,
        "display_name": brief.display_name,
        "phone": brief.phone,
        "org_id": brief.org_id,
        "org_name": org_names.get(int(brief.org_id)) if brief.org_id else None,
        # 当天状态（docs/17 §7.2：姓名、手机、所属分类 A/B 角、当前是否休假、今日是否值班）
        "on_leave": period is not None,
        "leave_period": period,
        "leave_period_label": models.PERIOD_LABELS.get(period, period) if period else None,
        "on_duty": duty is not None,
        "category_roles": owner_roles.get(brief.id, []),
    }


def list_owner_roles(db: Session) -> dict[int, list[dict[str, Any]]]:
    """`{user_id: [{category_id, category_name, role}]}`（通讯录展示"所属分类 A/B 角"）。"""
    from app.modules.resource.models import ResourceCategory

    rows = db.execute(select(models.CategoryOwner)).scalars().all()
    if not rows:
        return {}
    names = {
        int(c.id): c.name
        for c in db.execute(
            select(ResourceCategory).where(ResourceCategory.id.in_({r.category_id for r in rows}))
        ).scalars().all()
    }
    out: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(int(row.user_id), []).append(
            {
                "category_id": row.category_id,
                "category_name": names.get(int(row.category_id)),
                "role": row.role,
            }
        )
    for items in out.values():
        items.sort(key=lambda x: (x.get("category_name") or "", x["role"]))
    return out


def directory(
    db: Session,
    params: PageParams,
    *,
    keyword: str | None = None,
    org_id: int | None = None,
    on_duty_only: bool = False,
    on_leave_only: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """部门通讯录（docs/10 §13.4）：**全员可见、含手机号、禁用账号不返回、不可导出**。"""
    from app.modules.user.models import SysUser, STATUS_ENABLED

    day = today or today_local()
    stmt = select(SysUser).where(SysUser.status == STATUS_ENABLED)
    text = (keyword or "").strip()
    if text:
        like = f"%{text}%"
        stmt = stmt.where(
            or_(SysUser.display_name.like(like), SysUser.phone.like(like), SysUser.username.like(like))
        )
    if org_id is not None:
        stmt = stmt.where(SysUser.org_id == int(org_id))
    if on_duty_only:
        from app.modules.ops import duty_service

        duty_ids = list(duty_service.duty_map(day, db=db).keys())
        stmt = stmt.where(SysUser.id.in_(duty_ids or [-1]))
    if on_leave_only:
        leave_ids = list(leave_service.daily_leave_periods(db, day).keys())
        stmt = stmt.where(SysUser.id.in_(leave_ids or [-1]))
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, SysUser, params.sort or "display_name", allowed={"id", "display_name", "org_id", "username"})
    if not stmt._order_by_clauses:  # type: ignore[attr-defined]
        stmt = stmt.order_by(SysUser.org_id.asc(), SysUser.display_name.asc())
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())
    briefs = {
        int(u.id): leave_service.UserBrief(
            id=int(u.id), display_name=u.display_name, phone=u.phone, org_id=u.org_id, status=int(u.status or 0)
        )
        for u in rows
    }
    org_names = _org_names(db, [u.org_id for u in rows])
    leave_periods = leave_service.daily_leave_periods(db, day)
    from app.modules.ops import duty_service

    duty_ids = duty_service.duty_map(day, db=db)
    owner_roles = list_owner_roles(db)
    items = [
        _directory_item(
            brief,
            org_names=org_names,
            leave_periods=leave_periods,
            duty_ids=duty_ids,
            owner_roles=owner_roles,
        )
        for brief in briefs.values()
    ]
    return make_page(items, total, params)


def contact_of(db: Session, user_id: int) -> dict[str, Any] | None:
    """通讯录口径的单人名片（预警详情"一键复制手机号"用；禁用账号返回 None）。"""
    brief = leave_service.users_map(db, [user_id]).get(int(user_id))
    if brief is None or not brief.enabled:
        return None
    org_names = _org_names(db, [brief.org_id])
    return {
        "user_id": brief.id,
        "name": brief.display_name,
        "phone": brief.phone,
        "org_id": brief.org_id,
        "org_name": org_names.get(int(brief.org_id)) if brief.org_id else None,
    }


def contacts_of(db: Session, user_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """批量名片（预警详情/任务详情展示用），键为用户 id。"""
    briefs = _user_briefs(db, user_ids)
    org_names = _org_names(db, [b.org_id for b in briefs.values()])
    out: dict[int, dict[str, Any]] = {}
    for uid, brief in briefs.items():
        if not brief.enabled:
            continue
        out[int(uid)] = {
            "user_id": brief.id,
            "name": brief.display_name,
            "phone": brief.phone,
            "org_id": brief.org_id,
            "org_name": org_names.get(int(brief.org_id)) if brief.org_id else None,
        }
    return out


def on_duty_panel(db: Session, day: date | None = None) -> dict[str, Any]:
    """某日面板（`GET /directory/on-duty?date=`）：值班人 + 休假人 + 冲突提示。"""
    from app.modules.ops import duty_service

    target = day or today_local()
    duty = duty_service.duty_map(target, db=db)
    periods = leave_service.daily_leave_periods(db, target)
    briefs = _user_briefs(db, list(duty.keys()) + list(periods.keys()))
    org_names = _org_names(db, [b.org_id for b in briefs.values()])
    duties = [
        {
            "user_id": uid,
            "name": info.get("name") or (briefs.get(uid).display_name if briefs.get(uid) else None),
            "phone": info.get("phone") or (briefs.get(uid).phone if briefs.get(uid) else None),
            "shift_id": info.get("shift_id"),
            "note": info.get("note"),
        }
        for uid, info in duty.items()
    ]
    leaves = []
    for uid, period in periods.items():
        brief = briefs.get(int(uid))
        leaves.append(
            {
                "user_id": int(uid),
                "name": brief.display_name if brief else None,
                "phone": brief.phone if brief else None,
                "org_name": org_names.get(int(brief.org_id)) if brief and brief.org_id else None,
                "period": period,
                "period_label": models.PERIOD_LABELS.get(period, period),
            }
        )
    conflicts = []
    for uid in duty.keys() & periods.keys():
        period = periods[uid]
        level = duty_service.LEVEL_HINT if period == models.PERIOD_AM else duty_service.LEVEL_WARNING
        conflicts.append(
            {
                "date": target.isoformat(),
                "user_id": uid,
                "level": level,
                "type": "leave_duty_overlap",
                "message": (
                    f"{briefs[uid].display_name if briefs.get(uid) else uid} 当天"
                    f"{models.PERIOD_LABELS.get(period, period)}休假，但仍排了值班"
                ),
            }
        )
    return {
        "date": target.isoformat(),
        "on_duty": duties,
        "on_leave": leaves,
        "conflicts": conflicts,
    }


__all__ = [
    "CATEGORY_OWNER_INVALID",
    "CACHE_TTL_SECONDS",
    "LAYER_CATEGORY_A",
    "LAYER_CATEGORY_B",
    "LAYER_LEADER_ADMIN",
    "LAYER_ON_DUTY",
    "LAYER_RESOURCE_OWNER",
    "categories_with_owners",
    "contact_of",
    "contacts_of",
    "directory",
    "first_layer_recipients",
    "invalidate",
    "invalidate_all",
    "list_owner_roles",
    "on_duty_panel",
    "owner_chain",
    "owner_snapshot",
    "owners_of_category",
    "set_owners",
]
