"""值班排班业务服务：整天排班（无班次）+ 休假冲突提示 + 「当天值班人」公共查询。

docs/17 §5.1、docs/10 §13.3。

核心口径
--------
1. **一整天，无班次**：`ops_duty_shift` 只有 `duty_date + user_id`，不存在白班/夜班；
   同一日期可以多人同时值班（多行）；
2. **重复拦截**：同一人同一天重复排 → 409 `DUTY_CONFLICT`（唯一键 `uk_ops_duty_date_user` 兜底）；
3. **休假冲突分级**（docs/17 §5.1 末段）：
   - 排班人当天**整天 / 下午休假**（当天大部分时间不在岗）→ **允许保存但返回 `warning`**；
   - 排班人当天**只请上午**（下午在岗）→ 只返回**低级别 `hint`**，不阻断；
4. 批量填充：每 `interval` 周交替（`week_offset % interval == week_index % interval`）。

**对外公共函数（alert 模块四层通知链用，不依赖 CurrentUser）**::

    from app.modules.ops import duty_service
    duty_service.on_duty_user_ids(d=None) -> list[int]
    duty_service.duty_map(d=None) -> dict[int, dict]   # {user_id: {name, phone, shift_id}}

缓存：按天缓存（TTL 300s），任何写操作后主动失效。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Iterable, Sequence

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import cache
from app.core.errors import AppError, not_found, validation_error
from app.core.logging import get_logger
from app.core.timeutil import as_iso, today_local
from app.modules.ops import calendar_service, leave_service, models

logger = get_logger(__name__)

CACHE_TTL_SECONDS = 300
CACHE_KEY_DAY = "ops:duty:day:"          # + ISO 日期 → [{id,user_id}]
CACHE_KEY_RANGE = "ops:duty:range:"      # + from_to → 同上（区间查询用，避免逐日回源）

# 冲突级别（返回给前端按颜色区分，docs/17 §5.1）
LEVEL_ERROR = "error"      # 未使用（排不出班才阻断）
LEVEL_WARNING = "warning"  # 整天/下午休假：保存但标红
LEVEL_HINT = "hint"        # 只请上午：黄点提示，不阻断

# 每次批量写入的日期/人员上限（防御性限额，避免一次生成十年排班）
MAX_DATES = 400
MAX_USERS = 200
MAX_RANGE_DAYS = 731

_DUTY_CONFLICT = "DUTY_CONFLICT"


# ================================================================== 工具
def _parse_date(value: Any, field: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value or "").strip())
    except ValueError as exc:
        raise validation_error(f"{field} 必须是 YYYY-MM-DD 格式：{value}") from exc


def _normalize_ids(values: Iterable[Any] | None, field: str) -> list[int]:
    out: list[int] = []
    for raw in values or []:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise validation_error(f"{field} 含非法用户 id：{raw}") from exc
        if value not in out:
            out.append(value)
    if not out:
        raise validation_error(f"{field} 不能为空")
    if len(out) > MAX_USERS:
        raise validation_error(f"{field} 一次最多 {MAX_USERS} 人")
    return out


def _normalize_dates(values: Iterable[Any] | None) -> list[date]:
    out: list[date] = []
    for raw in values or []:
        day = _parse_date(raw, "dates")
        if day not in out:
            out.append(day)
    if not out:
        raise validation_error("dates 不能为空")
    if len(out) > MAX_DATES:
        raise validation_error(f"一次最多排 {MAX_DATES} 天，请分批提交")
    return sorted(out)


def _assert_users(db: Session, user_ids: Sequence[int]) -> dict[int, Any]:
    from app.modules.user.models import SysUser

    rows = db.execute(select(SysUser).where(SysUser.id.in_(list(user_ids)))).scalars().all()
    found = {int(u.id): u for u in rows}
    missing = [uid for uid in user_ids if uid not in found]
    if missing:
        raise validation_error(f"用户不存在：{missing}", {"missing_user_ids": missing})
    disabled = [uid for uid, u in found.items() if int(u.status or 0) != 1]
    if disabled:
        raise validation_error(
            f"账号已禁用，不能排班：{disabled}", {"disabled_user_ids": disabled}
        )
    return found


# ================================================================== 缓存
# 世代号：值班变更即自增，所有按天缓存立刻失效（见 leave_service 同名字段的说明）
_GEN_KEY = "ops:duty:gen"


def _generation() -> int:
    value = cache.get_json(_GEN_KEY)
    return int(value) if isinstance(value, int) else 0


def invalidate(day: date | None = None) -> None:
    """排班变更后调用（`day` 仅为语义清晰保留，实际整体失效；缓存量级很小）。"""
    del day
    cache.set_json(_GEN_KEY, _generation() + 1, ttl=CACHE_TTL_SECONDS * 100)


def _rows_on(db: Session | None, day: date) -> list[dict[str, Any]]:
    """某天值班行（轻量：`{id, user_id, note}`），带缓存。`db` 为空时用默认会话。"""
    key = f"{CACHE_KEY_DAY}{day.isoformat()}|{_generation()}"
    cached = cache.get_json(key)
    if isinstance(cached, list):
        return cached
    session, owned = leave_service._with_db(db)
    try:
        rows = session.execute(
            select(models.OpsDutyShift)
            .where(models.OpsDutyShift.duty_date == day)
            .order_by(models.OpsDutyShift.id.asc())
        ).scalars().all()
    finally:
        if owned:
            session.close()
    payload = [{"id": int(r.id), "user_id": int(r.user_id), "note": r.note} for r in rows]
    cache.set_json(key, payload, ttl=CACHE_TTL_SECONDS)
    return payload


# ================================================================== 公共查询
def on_duty_user_ids(d: date | None = None, db: Session | None = None) -> list[int]:
    """**某天的值班人 id 列表**（升序）。alert 模块四层通知链第 4 层的入口。

    :param d: 排班日期；`None` = 今天（按 `APP_TIMEZONE` 自然日）
    :param db: 可选会话；不传时使用 `app.db.session.SessionLocal`
    :return: 用户 id 列表；当天无人值班返回 `[]`
    """
    day = d or today_local()
    return [int(row["user_id"]) for row in _rows_on(db, day)]


def duty_map(d: date | None = None, db: Session | None = None) -> dict[int, dict[str, Any]]:
    """某天值班人明细 `{user_id: {name, phone, shift_id, note}}`（通讯录/预警详情展示用）。"""
    day = d or today_local()
    rows = _rows_on(db, day)
    if not rows:
        return {}
    session, owned = leave_service._with_db(db)
    try:
        briefs = leave_service.users_map(session, [r["user_id"] for r in rows])
    finally:
        if owned:
            session.close()
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        uid = int(row["user_id"])
        brief = briefs.get(uid)
        out[uid] = {
            "user_id": uid,
            "name": brief.display_name if brief else None,
            "phone": brief.phone if brief else None,
            "shift_id": int(row["id"]),
            "note": row.get("note"),
        }
    return out


def is_on_duty(user_id: int, d: date | None = None, db: Session | None = None) -> bool:
    return int(user_id) in on_duty_user_ids(d, db=db)


# ================================================================== 冲突校验
def conflict_level_of(db: Session, day: date, user_id: int) -> tuple[str | None, str | None]:
    """某人某天排班的休假冲突级别 → `(level, message)`；无冲突返回 `(None, None)`。

    口径（docs/17 §5.1）：
    - 整天 / 下午休假 → `warning`（当天大部分时间不在岗，保存但标红）
    - 只请上午 → `hint`（下午在岗，只给黄点提示）
    - 未休假 → 无
    """
    periods = leave_service.daily_leave_periods(db, day)
    period = periods.get(int(user_id))
    if period is None:
        return None, None
    name = leave_service.users_map(db, [user_id]).get(int(user_id))
    who = name.display_name if name else f"用户{user_id}"
    if period == models.PERIOD_AM:
        return LEVEL_HINT, f"{who} 当天上午休假，下午在岗，仍可值班（仅提示）"
    label = models.PERIOD_LABELS.get(period, period)
    return LEVEL_WARNING, f"{who} 当天{label}休假（下午不在岗），值班安排存在缺口风险"


def _conflict_warnings(db: Session, dates: Sequence[date], user_ids: Sequence[int]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for day in dates:
        for uid in user_ids:
            level, message = conflict_level_of(db, day, uid)
            if level is None:
                continue
            out.append(
                {
                    "date": day.isoformat(),
                    "user_id": int(uid),
                    "level": level,
                    "type": "leave_conflict",
                    "message": message,
                }
            )
    out.sort(key=lambda x: (0 if x["level"] == LEVEL_WARNING else 1, x["date"], x["user_id"]))
    return out


# ================================================================== 序列化
def _names(db: Session, user_ids: Iterable[int]) -> dict[int, leave_service.UserBrief]:
    return leave_service.users_map(db, user_ids)


def serialize(db: Session, row: models.OpsDutyShift, *, names: dict[int, Any] | None = None) -> dict[str, Any]:
    brief = (names or _names(db, [row.user_id])).get(int(row.user_id))
    return {
        "id": row.id,
        "duty_date": row.duty_date.isoformat() if row.duty_date else None,
        "user_id": row.user_id,
        "user_name": brief.display_name if brief else None,
        "phone": brief.phone if brief else None,
        "org_id": row.org_id,
        "note": row.note,
        "created_by": row.created_by,
        "created_at": as_iso(row.created_at),
        "updated_at": as_iso(getattr(row, "updated_at", None)),
    }


def list_shifts(
    db: Session,
    *,
    start: date | None = None,
    end: date | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """排班查询（docs/10 §13.3）。返回 `{items, by_date, total, from, to}`，另附冲突提示。"""
    start = start or today_local()
    end = end or (start + timedelta(days=30))
    if end < start:
        raise validation_error("to 不能早于 from")
    if (end - start).days > MAX_RANGE_DAYS:
        raise validation_error(f"一次最多查询 {MAX_RANGE_DAYS} 天")
    stmt = (
        select(models.OpsDutyShift)
        .where(models.OpsDutyShift.duty_date >= start)
        .where(models.OpsDutyShift.duty_date <= end)
        .order_by(models.OpsDutyShift.duty_date.asc(), models.OpsDutyShift.id.asc())
    )
    if user_id is not None:
        stmt = stmt.where(models.OpsDutyShift.user_id == int(user_id))
    rows = list(db.execute(stmt).scalars().all())
    names = _names(db, [r.user_id for r in rows])
    items = [serialize(db, r, names=names) for r in rows]
    by_date: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_date.setdefault(item["duty_date"], []).append(item)
    # 冲突提示只返回区间内的（按人按天）
    conflicts: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for item in items:
        key = (item["duty_date"], int(item["user_id"]))
        if key in seen:
            continue
        seen.add(key)
        level, message = conflict_level_of(db, date.fromisoformat(item["duty_date"]), int(item["user_id"]))
        if level is not None:
            conflicts.append(
                {
                    "date": item["duty_date"],
                    "user_id": item["user_id"],
                    "user_name": item["user_name"],
                    "level": level,
                    "type": "leave_conflict",
                    "message": message,
                }
            )
    return {
        "items": items,
        "by_date": by_date,
        "total": len(items),
        "from": start.isoformat(),
        "to": end.isoformat(),
        "warnings": conflicts,
    }


def get_shift(db: Session, shift_id: int) -> models.OpsDutyShift:
    row = db.get(models.OpsDutyShift, int(shift_id))
    if row is None:
        raise not_found("值班安排")
    return row


# ================================================================== 写：批量排班
def _dedup_key(day: date, user_id: int) -> tuple[str, int]:
    return day.isoformat(), int(user_id)


def create_shifts(
    db: Session,
    *,
    dates: Iterable[Any],
    user_ids: Iterable[Any],
    note: str | None = None,
    operator: Any = None,
) -> dict[str, Any]:
    """新增/批量排班（`{dates:[], user_ids:[], note?}`）。

    - 同人同日重复（含本次请求内重复、库里已有）→ 409 `DUTY_CONFLICT`；
    - 休假冲突 → 仍然保存，但在响应的 `warnings` 里返回（`warning` 标红 / `hint` 黄点）。
    """
    day_list = _normalize_dates(dates)
    uid_list = _normalize_ids(user_ids, "user_ids")
    users = _assert_users(db, uid_list)
    text = (note or "").strip()[:255] or None

    # 库里已有的同人同日
    existing = db.execute(
        select(models.OpsDutyShift.duty_date, models.OpsDutyShift.user_id)
        .where(models.OpsDutyShift.duty_date.in_(day_list))
        .where(models.OpsDutyShift.user_id.in_(uid_list))
    ).all()
    if existing:
        conflicts = [{"date": d.isoformat() if isinstance(d, date) else str(d), "user_id": int(u)} for d, u in existing]
        raise AppError(
            _DUTY_CONFLICT,
            f"同一人同一天不能重复排班：{conflicts[0]['date']} 用户{conflicts[0]['user_id']} 已在值班",
            409,
            {"conflicts": conflicts},
        )

    created: list[models.OpsDutyShift] = []
    try:
        for day in day_list:
            for uid in uid_list:
                shift = models.OpsDutyShift(
                    duty_date=day,
                    user_id=int(uid),
                    org_id=getattr(users[int(uid)], "org_id", None),
                    note=text,
                    created_by=int(getattr(operator, "id", 0) or 0) or None,
                )
                db.add(shift)
                created.append(shift)
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        invalidate()
        raise AppError(_DUTY_CONFLICT, "同一人同一天不能重复排班", 409) from exc
    invalidate()
    for day in day_list:
        invalidate(day)

    names = _names(db, uid_list)
    warnings = _conflict_warnings(db, day_list, uid_list)
    return {
        "created": len(created),
        "items": [serialize(db, row, names=names) for row in created],
        "warnings": warnings,
        "has_warning": any(w["level"] == LEVEL_WARNING for w in warnings),
        "has_hint": any(w["level"] == LEVEL_HINT for w in warnings),
    }


def fill_shifts(
    db: Session,
    *,
    start: Any,
    end: Any,
    weekdays: Iterable[Any] | None,
    user_ids: Iterable[Any],
    interval: int = 1,
    note: str | None = None,
    operator: Any = None,
    skip_conflicts: bool = True,
) -> dict[str, Any]:
    """批量填充：按星期 + 每 `interval` 周在 `user_ids` 之间交替（docs/10 §13.3）。

    - `weekdays`：ISO 星期（1=周一 … 7=周日）；不传默认周六日；
    - `interval`：每 N 周轮换一个人（1 = 每周都轮换；2 = 每两周交替，docs/17 §5.1 "每 N 周交替"）；
    - 轮换规则：以 `start` 所在周为第 0 周，`week_index % interval` → 取 `user_ids[该序号 % len(user_ids)]`；
    - `skip_conflicts=True`（默认）时跳过"已排过"的组合，不因单人重复而整批失败。
    """
    a = _parse_date(start, "from")
    b = _parse_date(end, "to")
    if b < a:
        raise validation_error("to 不能早于 from")
    if (b - a).days > MAX_RANGE_DAYS:
        raise validation_error(f"一次最多填充 {MAX_RANGE_DAYS} 天")
    uid_list = _normalize_ids(user_ids, "user_ids")
    users = _assert_users(db, uid_list)
    try:
        weeks = [int(w) for w in (weekdays if weekdays is not None else [6, 7])]
    except (TypeError, ValueError) as exc:
        raise validation_error("weekdays 必须是 1–7 的整数（1=周一 … 7=周日）") from exc
    weeks = sorted({w for w in weeks if 1 <= w <= 7})
    if not weeks:
        raise validation_error("weekdays 必须是 1–7 的整数（1=周一 … 7=周日）")
    span = max(1, int(interval or 1))
    if span > 52:
        raise validation_error("interval 不能超过 52 周")
    text = (note or "").strip()[:255] or None

    # 生成 (日期, 用户) 计划
    week_zero_start = a - timedelta(days=a.isoweekday() - 1)
    plan: list[tuple[date, int]] = []
    day = a
    while day <= b:
        if day.isoweekday() in weeks:
            week_index = (day - week_zero_start).days // 7
            slot = (week_index // span) % len(uid_list)
            plan.append((day, uid_list[slot]))
        day += timedelta(days=1)

    # 去掉已存在的
    existing: set[tuple[str, int]] = set()
    if plan:
        day_list = sorted({p[0] for p in plan})
        rows = db.execute(
            select(models.OpsDutyShift.duty_date, models.OpsDutyShift.user_id)
            .where(models.OpsDutyShift.duty_date.in_(day_list))
            .where(models.OpsDutyShift.user_id.in_(uid_list))
        ).all()
        existing = {_dedup_key(d, int(u)) for d, u in rows}
    skipped = 0
    to_create: list[tuple[date, int]] = []
    for day, uid in plan:
        if _dedup_key(day, uid) in existing:
            skipped += 1
            if not skip_conflicts:
                raise AppError(_DUTY_CONFLICT, f"{day.isoformat()} 用户{uid} 已有值班安排", 409)
            continue
        to_create.append((day, uid))

    try:
        for day, uid in to_create:
            db.add(
                models.OpsDutyShift(
                    duty_date=day,
                    user_id=int(uid),
                    org_id=getattr(users[int(uid)], "org_id", None),
                    note=text,
                    created_by=int(getattr(operator, "id", 0) or 0) or None,
                )
            )
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        invalidate()
        raise AppError(_DUTY_CONFLICT, "批量填充时出现重复排班，请重试", 409) from exc
    invalidate()  # 一次清空全部排班缓存（批量填充可能跨月，逐日清理反而更贵）

    names = _names(db, uid_list)
    warnings = _conflict_warnings(db, sorted({d for d, _ in plan}), uid_list)
    return {
        "created": len(to_create),
        "skipped": skipped,
        "dates": sorted({d.isoformat() for d, _ in to_create}),
        "items": [
            {"duty_date": d.isoformat(), "user_id": u, "user_name": (names.get(u).display_name if names.get(u) else None)}
            for d, u in to_create
        ],
        "warnings": warnings,
        "has_warning": any(w["level"] == LEVEL_WARNING for w in warnings),
        "has_hint": any(w["level"] == LEVEL_HINT for w in warnings),
    }


# ================================================================== 写：换人 / 取消
def update_shift(
    db: Session,
    shift_id: int,
    data: dict[str, Any],
    *,
    operator: Any = None,
) -> dict[str, Any]:
    """换人 / 改日期 / 改备注（`PUT /duty-shifts/{id}`）。"""
    row = get_shift(db, shift_id)
    new_date = _parse_date(data["duty_date"], "duty_date") if data.get("duty_date") else row.duty_date
    new_user = int(data["user_id"]) if data.get("user_id") not in (None, "") else int(row.user_id)
    if new_user != int(row.user_id) or new_date != row.duty_date:
        _assert_users(db, [new_user])
        dup = db.execute(
            select(models.OpsDutyShift.id)
            .where(models.OpsDutyShift.duty_date == new_date)
            .where(models.OpsDutyShift.user_id == new_user)
            .where(models.OpsDutyShift.id != row.id)
        ).scalar()
        if dup:
            raise AppError(
                _DUTY_CONFLICT,
                f"{new_date.isoformat()} 用户{new_user} 已在该天值班，不能重复",
                409,
                {"duty_date": new_date.isoformat(), "user_id": new_user},
            )
    old_day = row.duty_date
    row.duty_date = new_date
    row.user_id = new_user
    if "note" in data:
        row.note = (str(data.get("note") or "").strip() or None)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(_DUTY_CONFLICT, "同一人同一天不能重复排班", 409) from exc
    invalidate(old_day)
    invalidate(new_date)
    level, message = conflict_level_of(db, row.duty_date, int(row.user_id))
    return {
        "item": serialize(db, row),
        "warnings": (
            [{"date": row.duty_date.isoformat(), "user_id": int(row.user_id), "level": level, "type": "leave_conflict", "message": message}]
            if level
            else []
        ),
    }


def delete_shift(db: Session, shift_id: int) -> dict[str, Any]:
    row = get_shift(db, shift_id)
    day = row.duty_date
    user_id = int(row.user_id)
    db.delete(row)
    db.flush()
    invalidate(day)
    return {"ok": True, "id": shift_id, "duty_date": day.isoformat(), "user_id": user_id}


def delete_by_date(db: Session, day: date, *, user_id: int | None = None) -> int:
    stmt = delete(models.OpsDutyShift).where(models.OpsDutyShift.duty_date == day)
    if user_id is not None:
        stmt = stmt.where(models.OpsDutyShift.user_id == int(user_id))
    result = db.execute(stmt)
    invalidate(day)
    return int(result.rowcount or 0)


def purge_for_user(db: Session, user_id: int) -> int:
    """删除某人的全部值班（**仅供单测清理**）。"""
    result = db.execute(delete(models.OpsDutyShift).where(models.OpsDutyShift.user_id == int(user_id)))
    invalidate()
    return int(result.rowcount or 0)


def calendar_rows(db: Session, start: date, end: date) -> list[models.OpsDutyShift]:
    """区间内的排班（只读，供日历复用；与 calendar_service.duties_between 同源口径）。"""
    return calendar_service.duties_between(db, start, end)


__all__ = [
    "CACHE_TTL_SECONDS",
    "LEVEL_HINT",
    "LEVEL_WARNING",
    "conflict_level_of",
    "create_shifts",
    "delete_by_date",
    "delete_shift",
    "duty_map",
    "fill_shifts",
    "get_shift",
    "invalidate",
    "is_on_duty",
    "list_shifts",
    "on_duty_user_ids",
    "purge_for_user",
    "serialize",
    "update_shift",
]
