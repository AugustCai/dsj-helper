"""运维日历业务服务：日历条目判定、有效时长、月视图、某日详情、按年状态、CSV 导出。

docs/17 §3 / §6、docs/06 §6、docs/10 §13.1。

核心口径：
- **日历条目是判定输入，不是展示**：`entry_of()` 按 `models.KIND_PRIORITY`
  （maintenance > holiday > month_end > workday > custom）取当天"影响最大"的条目；
- **`effective_hours()` 是防"节后误报"的核心**：自然时长扣掉落在 `holiday` / `maintenance`
  区间内的时长；**周末默认不扣**（docs/06 §6.2：周末与工作日同判定）；
- 性能：日历条目一年才几十条，**整体加载进进程内缓存**（按 db 连接池身份隔离，避免
  API/worker 多进程与单测多库之间串数据），增删改时先失效再重新查询；
- 请假 / 值班数据只做**只读查询**（task-4 负责其写入侧与审批流），不依赖其实现。
"""
from __future__ import annotations

import csv
import io
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import not_found, validation_error
from app.core.timeutil import local_date_of, local_day_start_utc, local_tz, now_utc, today_local
from app.modules.ops import lunar, models

# 影响策略的默认值（docs/17 §6.1）：holiday 默认 skip；其余类型默认 none（只展示/只放宽阈值）
DEFAULT_EFFECT_BY_KIND = {
    models.KIND_HOLIDAY: models.EFFECT_SKIP,
    models.KIND_WORKDAY: models.EFFECT_NONE,
    models.KIND_MAINTENANCE: models.EFFECT_SKIP,
    models.KIND_MONTH_END: models.EFFECT_NONE,
    models.KIND_CUSTOM: models.EFFECT_NONE,
}

# 月结日波动阈值默认放宽系数（docs/06 §6.1 第 4 步 / §6.4）
DEFAULT_MONTH_END_FACTOR = 5.0

# 参与"有效时长"扣除的条目类型：holiday 与 maintenance（docs/06 §6.2）
DEDUCT_KINDS = frozenset({models.KIND_HOLIDAY, models.KIND_MAINTENANCE})

KIND_LABELS = {
    models.KIND_HOLIDAY: "法定节假日",
    models.KIND_WORKDAY: "调休补班",
    models.KIND_MAINTENANCE: "计划维护",
    models.KIND_MONTH_END: "月结日",
    models.KIND_CUSTOM: "特殊安排",
}

MIN_YEAR = 2000
MAX_YEAR = 2100

# 请假会影响日历展示的状态（pending 也显示，便于组长看出来；rejected/cancelled 不计）
DISPLAY_LEAVE_STATUSES = (models.LEAVE_PENDING, models.LEAVE_APPROVED)
# 判定用的请假状态：只有审核通过才算"休假中"
ACTIVE_LEAVE_STATUSES = (models.LEAVE_APPROVED,)


# ================================================================== 进程内条目缓存
@dataclass(frozen=True)
class CalendarEntry:
    """日历条目的不可变快照（脱离 Session 使用，避免懒加载/过期问题）。"""

    id: int
    name: str
    kind: str
    start_date: date
    end_date: date
    year: int
    effect: str
    severity_override: str | None = None
    threshold_factor: float | None = None
    remark: str | None = None
    source: str = "manual"
    enabled: bool = True

    @property
    def priority(self) -> int:
        return models.KIND_PRIORITY.get(self.kind, 0)

    @property
    def deducts(self) -> bool:
        """是否参与 `effective_hours` 扣除。"""
        return self.kind in DEDUCT_KINDS and self.effect != models.EFFECT_NONE

    @property
    def days(self) -> int:
        return (self.end_date - self.start_date).days + 1

    def covers(self, d: date) -> bool:
        return self.start_date <= d <= self.end_date

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "kind_label": KIND_LABELS.get(self.kind, self.kind),
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "year": self.year,
            "effect": self.effect,
            "severity_override": self.severity_override,
            "threshold_factor": self.threshold_factor,
            "remark": self.remark,
            "source": self.source,
            "enabled": self.enabled,
            "days": self.days,
        }


def _to_entry(row: models.OpsCalendar) -> CalendarEntry:
    factor = row.threshold_factor
    return CalendarEntry(
        id=row.id,
        name=row.name,
        kind=row.kind,
        start_date=row.start_date,
        end_date=row.end_date,
        year=row.year,
        effect=row.effect or DEFAULT_EFFECT_BY_KIND.get(row.kind, models.EFFECT_NONE),
        severity_override=row.severity_override,
        threshold_factor=float(factor) if factor is not None else None,
        remark=row.remark,
        source=row.source or "manual",
        enabled=bool(row.enabled),
    )


class _EntryCache:
    """按 db 绑定的条目缓存：一次加载全部启用条目，判定走内存。

    以 `db.get_bind()` 的 `id()` + 首次见到时的**代际序号**区分不同引擎/连接池：
    生产环境 api/worker 各自进程内一份，互不影响；测试里每个用例一个新 SQLite 内存引擎，
    也天然隔离。只存条目快照（`CalendarEntry`），不持有 ORM 对象。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_bind: dict[int, tuple[int, list[CalendarEntry]]] = {}
        self._serials: dict[int, int] = {}
        self._next_serial = 1

    def invalidate(self) -> None:
        """条目变更后清空。"""
        with self._lock:
            self._by_bind.clear()

    def _serial_of(self, bind: Any) -> int:
        key = id(bind)
        with self._lock:
            serial = self._serials.get(key)
            if serial is None:
                serial = self._next_serial
                self._next_serial += 1
                self._serials[key] = serial
            return serial

    def get(self, db: Session) -> list[CalendarEntry]:
        bind = db.get_bind()
        key = id(bind)
        serial = self._serial_of(bind)
        with self._lock:
            hit = self._by_bind.get(key)
            if hit is not None and hit[0] == serial:
                return hit[1]
        rows = db.execute(select(models.OpsCalendar).where(models.OpsCalendar.enabled == 1)).scalars().all()
        entries = [_to_entry(r) for r in rows]
        with self._lock:
            self._by_bind[key] = (serial, entries)
        return entries


_cache = _EntryCache()


def invalidate_cache() -> None:
    """日历条目变更后调用（新增/修改/删除/导入/种子）。"""
    _cache.invalidate()


def all_entries(db: Session) -> list[CalendarEntry]:
    """全部启用的日历条目（进程内缓存）。"""
    return _cache.get(db)


def _entries_in_range(db: Session, start: date, end: date) -> list[CalendarEntry]:
    return [e for e in all_entries(db) if e.start_date <= end and e.end_date >= start]


def _entries_within_year(db: Session, year: int) -> list[CalendarEntry]:
    return _entries_in_range(db, date(year, 1, 1), date(year, 12, 31))


def _best(entries: Iterable[CalendarEntry]) -> CalendarEntry | None:
    """按 KIND_PRIORITY 取影响最大者；同优先级取 id 大的（后录入的胜出，便于纠错覆盖）。"""
    best: CalendarEntry | None = None
    for e in entries:
        if best is None or (e.priority, e.id) > (best.priority, best.id):
            best = e
    return best


# ================================================================== 单个日期的判定
def entry_of(db: Session, d: date | None = None) -> CalendarEntry | None:
    """某天生效的日历条目（多条目时取优先级最高者）；无则 None。"""
    day = d or today_local()
    return _best(e for e in all_entries(db) if e.covers(day))


def entries_of(db: Session, d: date) -> list[CalendarEntry]:
    """某天全部生效条目，按优先级从高到低排序。"""
    rows = [e for e in all_entries(db) if e.covers(d)]
    return sorted(rows, key=lambda e: (-e.priority, e.id))


def entries_of_kind(db: Session, d: date, kind: str) -> CalendarEntry | None:
    return _best(e for e in all_entries(db) if e.kind == kind and e.covers(d))


def kind_of(db: Session, d: date | None = None) -> str | None:
    e = entry_of(db, d)
    return e.kind if e else None


def is_holiday(db: Session, d: date | None = None) -> bool:
    """是否法定节假日（`holiday` 条目命中）。**周末不算**，按条目判定。"""
    return entries_of_kind(db, d or today_local(), models.KIND_HOLIDAY) is not None


def is_maintenance(db: Session, d: date | None = None) -> bool:
    return entries_of_kind(db, d or today_local(), models.KIND_MAINTENANCE) is not None


def is_workday_override(db: Session, d: date | None = None) -> bool:
    """是否为调休补班日（周末但上班）：`workday` 条目命中且无更高优先级的 holiday。"""
    e = entry_of(db, d)
    return e is not None and e.kind == models.KIND_WORKDAY


def effect_of(db: Session, d: date | None = None) -> str:
    """当天对被判定资源的影响策略：skip / degrade / none。

    只有 holiday 与 maintenance 真正"影响判定"；其余类型返回 none
    （month_end 走 `threshold_factor_of`，workday 视为正常工作日）。
    """
    day = d or today_local()
    e = entry_of(db, day)
    if e is None:
        return models.EFFECT_NONE
    if e.kind in (models.KIND_HOLIDAY, models.KIND_MAINTENANCE):
        return e.effect or models.EFFECT_SKIP
    return models.EFFECT_NONE


def severity_override_of(db: Session, d: date | None = None) -> str | None:
    """degrade 策略下的降级目标级别（默认 P3 由调用方兜底）。"""
    e = entry_of(db, d or today_local())
    if e is not None and e.kind in (models.KIND_HOLIDAY, models.KIND_MAINTENANCE):
        return e.severity_override
    return None


def threshold_factor_of(db: Session, d: date | None = None) -> float:
    """月结日等场景的波动阈值放宽系数；非月结日返回 1.0（docs/06 §6.4）。"""
    e = entries_of_kind(db, d or today_local(), models.KIND_MONTH_END)
    if e is None:
        return 1.0
    return float(e.threshold_factor) if e.threshold_factor else DEFAULT_MONTH_END_FACTOR


def is_weekend(d: date) -> bool:
    return d.weekday() >= 5


def is_non_working_day(db: Session, d: date) -> bool:
    """是否"放假/停工"的日子：被 holiday 或 maintenance 条目覆盖（**周末不算**）。"""
    return any(e.deducts for e in entries_of(db, d))


# ================================================================== 有效时长（docs/06 §6.2）
def effective_hours(
    db: Session,
    since: datetime | None,
    now: datetime | None = None,
    *,
    skip_weekends: bool = False,
) -> float:
    """**有效未更新时长**（小时）= 自然时长 − 落在 holiday/maintenance 区间内的时长。

    参数：
    - `since` / `now`：**UTC naive**（与 `app.core.timeutil` 一致），None 视为无数据 → 返回 0.0；
    - `skip_weekends`：默认 False。docs/06 §6.2 与 AGENTS.md §5.13 明确"周末默认不扣"
      （周末与工作日同判定），只有调用方显式要求时才扣周末。

    示例（docs/06 §6.2）：周五 18:00 最后更新，周一二三放假，周四 09:00 评估
    → 自然 87h，扣掉周一~周三 72h，有效 15h → 不告警。
    """
    if since is None or now is None:
        return 0.0
    since = _as_utc_naive(since)
    now = _as_utc_naive(now)
    if now <= since:
        return 0.0
    entries = all_entries(db)
    if not any(e.deducts for e in entries) and not skip_weekends:
        return round((now - since).total_seconds() / 3600.0, 4)

    total_hours = 0.0
    day = utc_to_local_date(since)
    last_day = utc_to_local_date(now)
    while day <= last_day:
        day_start = local_day_start_utc(day)
        day_end = local_day_start_utc(day + timedelta(days=1))
        seg_start = max(day_start, since)
        seg_end = min(day_end, now)
        if seg_end > seg_start:
            excluded = (skip_weekends and is_weekend(day)) or any(e.deducts and e.covers(day) for e in entries)
            if not excluded:
                total_hours += (seg_end - seg_start).total_seconds() / 3600.0
        day += timedelta(days=1)
    return round(total_hours, 4)


def _as_utc_naive(dt: datetime) -> datetime:
    """带时区的 datetime 统一转成 UTC naive（与 timeutil 口径一致）。"""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def utc_to_local_date(dt_utc: datetime) -> date:
    """UTC naive → 本地业务日。"""
    return local_date_of(dt_utc)


def natural_hours(since: datetime | None, now: datetime | None) -> float:
    """自然时长（小时），便于详情展示"自然 vs 有效"。"""
    if since is None or now is None or now <= since:
        return 0.0
    return round((now - since).total_seconds() / 3600.0, 4)


def non_working_days(db: Session, start: date, end: date) -> list[date]:
    """区间内被 holiday/maintenance 覆盖的日期（假期异常汇总用）。"""
    out: list[date] = []
    d = start
    while d <= end:
        if is_non_working_day(db, d):
            out.append(d)
        d += timedelta(days=1)
    return out


# ================================================================== 请假 / 值班（只读）
@dataclass
class LeaveSpan:
    """请假在某个具体日期上的生效片段（跨天时中间日期一律 full，docs/17 §4.2.1）。"""

    leave_id: int
    user_id: int
    user_name: str | None
    leave_type: str
    period: str
    start_date: date
    end_date: date
    status: str

    def as_dict(self, d: date) -> dict[str, Any]:
        return {
            "id": self.leave_id,
            "user_id": self.user_id,
            "name": self.user_name,
            "type": self.leave_type,
            "type_label": models.LEAVE_TYPE_LABELS.get(self.leave_type, self.leave_type),
            "period": self.period,
            "period_label": models.PERIOD_LABELS.get(self.period, self.period),
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "status": self.status,
        }


def _user_names(db: Session, user_ids: Iterable[int]) -> dict[int, str]:
    ids = {i for i in user_ids if i}
    if not ids:
        return {}
    from app.modules.user.models import SysUser

    rows = db.execute(select(SysUser.id, SysUser.display_name).where(SysUser.id.in_(list(ids)))).all()
    return {int(uid): name for uid, name in rows}


def leave_periods_of(leave: models.OpsLeaveRequest) -> tuple[str, str]:
    """(首日时长, 末日时长)；单日请假统一按首日时长。"""
    if leave.start_date == leave.end_date:
        period = leave.start_period or models.PERIOD_FULL
        return period, period
    return leave.start_period or models.PERIOD_FULL, leave.end_period or models.PERIOD_FULL


def leave_period_on(leave: models.OpsLeaveRequest, d: date) -> str | None:
    """某天该请假的粒度：首日取 start_period、末日取 end_period，**中间日期一律 full**。"""
    if not (leave.start_date <= d <= leave.end_date):
        return None
    first, last = leave_periods_of(leave)
    # 用 (年,月,日) 比较：freezegun 的 FakeDate / 代理对象持有 datetime，直接 `==` 会不等
    if (d.year, d.month, d.day) == (leave.start_date.year, leave.start_date.month, leave.start_date.day):
        return first
    if (d.year, d.month, d.day) == (leave.end_date.year, leave.end_date.month, leave.end_date.day):
        return last
    return models.PERIOD_FULL


def leaves_between(
    db: Session, start: date, end: date, *, statuses: Sequence[str] = DISPLAY_LEAVE_STATUSES
) -> list[models.OpsLeaveRequest]:
    """与 [start, end] 有交集的请假单（只读）。

    区间判定放在 **Python 侧**用日期三元组比较：SQLite 的 `Date` 列以文本存储，SQL 里的
    `date` 比较会随字符串格式失效（`"2026-12-05" >= "2026-12-7"` 为 False，导致当天的假查不到）；
    freezegun（`freeze_time`）还会把 `date(datetime)` 绑定成 FakeDate，同样不能交给 SQL。
    请假单在部门内规模很小，按状态取全量后精确过滤即可。
    """
    stmt = (
        select(models.OpsLeaveRequest)
        .where(models.OpsLeaveRequest.status.in_(list(statuses)))
        .order_by(models.OpsLeaveRequest.start_date.asc(), models.OpsLeaveRequest.id.asc())
    )
    rows = list(db.execute(stmt).scalars().all())
    # 会话里可能已加载了同一行对象，其 `Date` 属性仍是**插入前**的 Python 值
    # （insert 时 `flush` 不会刷新属性；freezegun 下更是 FakeDate），因此统一按库值刷新，
    # 避免"刚提交的请假查不到"。
    from sqlalchemy.orm import attributes as _sa_attrs

    for r in rows:
        _sa_attrs.set_committed_value(r, "start_date", r.start_date)
        _sa_attrs.set_committed_value(r, "end_date", r.end_date)
    return [
        r
        for r in rows
        if _day_tuple(r.start_date) <= _day_tuple(end) and _day_tuple(r.end_date) >= _day_tuple(start)
    ]


def _day_tuple(value: date) -> tuple[int, int, int]:
    return int(value.year), int(value.month), int(value.day)


def leaves_on(db: Session, d: date, *, statuses: Sequence[str] = DISPLAY_LEAVE_STATUSES) -> list[LeaveSpan]:
    """某日休假名单（已按天展开为具体粒度）。"""
    rows = leaves_between(db, d, d, statuses=statuses)
    names = _user_names(db, [r.user_id for r in rows])
    out: list[LeaveSpan] = []
    for r in rows:
        period = leave_period_on(r, d)
        if period is None:  # pragma: no cover - SQL 已过滤
            continue
        out.append(
            LeaveSpan(
                leave_id=r.id,
                user_id=r.user_id,
                user_name=names.get(r.user_id),
                leave_type=r.leave_type,
                period=period,
                start_date=r.start_date,
                end_date=r.end_date,
                status=r.status,
            )
        )
    return out


@dataclass
class DutySpan:
    id: int
    user_id: int
    user_name: str | None
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "user_id": self.user_id, "name": self.user_name, "note": self.note}


def duties_on(db: Session, d: date) -> list[DutySpan]:
    """某日值班人（一整天，可多人）。"""
    rows = db.execute(
        select(models.OpsDutyShift).where(models.OpsDutyShift.duty_date == d).order_by(models.OpsDutyShift.id.asc())
    ).scalars().all()
    names = _user_names(db, [r.user_id for r in rows])
    return [DutySpan(id=r.id, user_id=r.user_id, user_name=names.get(r.user_id), note=r.note) for r in rows]


def duties_between(db: Session, start: date, end: date) -> list[models.OpsDutyShift]:
    return list(
        db.execute(
            select(models.OpsDutyShift)
            .where(models.OpsDutyShift.duty_date >= start)
            .where(models.OpsDutyShift.duty_date <= end)
            .order_by(models.OpsDutyShift.duty_date.asc(), models.OpsDutyShift.id.asc())
        ).scalars().all()
    )


def is_on_leave(db: Session, user_id: int, when: datetime | None = None) -> bool:
    """某用户此刻是否休假中（**按半天精度**，docs/17 §4.4）。

    半天口径：只请上午的人，12:00 之后恢复在岗（返回 False）；只请下午的人，12:00 之前仍在岗。

    > **仅供日历展示/调试**。通知路由的权威实现是 task-4 的
    > `leave_service.is_on_leave`（带缓存、可无 db 调用），alert 模块应使用后者。
    """
    moment = _as_utc_naive(when or now_utc())
    local = moment.replace(tzinfo=timezone.utc).astimezone(local_tz())
    day = local.date()
    for span in leaves_on(db, day, statuses=ACTIVE_LEAVE_STATUSES):
        if span.user_id != user_id:
            continue
        if span.period == models.PERIOD_FULL:
            return True
        if span.period == models.PERIOD_AM and local.hour < models.NOON_HOUR:
            return True
        if span.period == models.PERIOD_PM and local.hour >= models.NOON_HOUR:
            return True
    return False


# ================================================================== 冲突提示
def _leave_conflicts(d: date, leaves: list[LeaveSpan], duty_user_ids: set[int]) -> list[dict[str, Any]]:
    """休假与值班同日（docs/17 §5.1 冲突校验口径）。

    - 整天 / 下午休假 → **error**（当天大部分时间不在岗）；
    - 上午休假 → **warning**（下午在岗，只给低级别提示，不阻断）。
    """
    out: list[dict[str, Any]] = []
    for span in leaves:
        if span.user_id not in duty_user_ids:
            continue
        name = span.user_name or f"用户{span.user_id}"
        if span.period == models.PERIOD_AM:
            out.append(
                {
                    "date": d.isoformat(),
                    "type": "leave_duty_overlap",
                    "severity": "warning",
                    "msg": f"{name} 今日上午休假，但排了值班（下午在岗，仅提示）",
                }
            )
        else:
            label = models.PERIOD_LABELS.get(span.period, span.period)
            out.append(
                {
                    "date": d.isoformat(),
                    "type": "leave_duty_overlap",
                    "severity": "error",
                    "msg": f"{name} 今日{label}休假，但为其排了值班",
                }
            )
    return out


def _entry_conflicts(d: date, entries: list[CalendarEntry], duties: list[DutySpan], leaves: list[LeaveSpan]) -> list[dict[str, Any]]:
    """条目层面的冲突：维护窗口与节假日重叠、维护日无人值班、调休与放假冲突。"""
    del leaves  # 人员层面冲突由 _leave_conflicts 单独处理
    out: list[dict[str, Any]] = []
    kinds = {e.kind for e in entries}
    if models.KIND_MAINTENANCE in kinds:
        if models.KIND_HOLIDAY in kinds:
            out.append(
                {
                    "date": d.isoformat(),
                    "type": "maintenance_on_holiday",
                    "severity": "warning",
                    "msg": "今日既是法定节假日又是计划维护窗口，采集与判定均已停止",
                }
            )
        if not duties:
            out.append(
                {
                    "date": d.isoformat(),
                    "type": "maintenance_no_duty",
                    "severity": "warning",
                    "msg": "今日为计划维护窗口但未安排值班人",
                }
            )
    if models.KIND_WORKDAY in kinds and models.KIND_HOLIDAY in kinds:
        out.append(
            {
                "date": d.isoformat(),
                "type": "workday_holiday_conflict",
                "severity": "error",
                "msg": "同一天既标记为调休补班又标记为放假，请核对",
            }
        )
    return out


def _accumulate_conflicts(conflicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """去重（同日期同类型只保留一条）并排序：error 在前。"""
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for c in conflicts:
        key = (c.get("date", ""), c.get("type", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    out.sort(key=lambda c: (0 if c.get("severity") == "error" else 1, c.get("date", "")))
    return out


# ================================================================== 月视图 / 某日详情
def _day_payload(
    db: Session,
    d: date,
    *,
    names: dict[int, str] | None = None,
    leaves: list[LeaveSpan] | None = None,
    duties: list[DutySpan] | None = None,
    entries: list[CalendarEntry] | None = None,
) -> dict[str, Any]:
    entries = entries_of(db, d) if entries is None else entries
    leaves = leaves_on(db, d) if leaves is None else leaves
    duties = duties_on(db, d) if duties is None else duties
    best = _best(entries)
    try:
        lunar_tuple = lunar.solar_to_lunar(d)
        lunar_txt = lunar.lunar_text(d)
    except ValueError:  # pragma: no cover - 超出 1900-2100 才会发生
        lunar_tuple = None
        lunar_txt = None
    return {
        "date": d.isoformat(),
        "weekday": d.isoweekday(),
        "weekday_label": "一二三四五六日"[d.weekday()],
        "is_weekend": is_weekend(d),
        "lunar": lunar_txt,
        "lunar_day": lunar.lunar_day_text(d) if lunar_tuple else None,
        "lunar_month": f"{lunar_tuple[1]}" if lunar_tuple else None,
        "lunar_is_leap": bool(lunar_tuple[3]) if lunar_tuple else False,
        "festivals": lunar.festivals_of(d),
        "entries": [e.as_dict() for e in entries],
        "entry": best.as_dict() if best else None,
        "kind": best.kind if best else None,
        "effect": effect_of(db, d),
        "threshold_factor": threshold_factor_of(db, d) if entries else DEFAULT_MONTH_END_FACTOR,
        "leaves": [s.as_dict(d) for s in leaves],
        "duties": [x.as_dict() for x in duties],
        "is_holiday": any(e.kind == models.KIND_HOLIDAY for e in entries),
        "is_workday_override": any(e.kind == models.KIND_WORKDAY for e in entries),
        "is_maintenance": any(e.kind == models.KIND_MAINTENANCE for e in entries),
        "is_month_end": any(e.kind == models.KIND_MONTH_END for e in entries),
    }


def month_range(year: int, month: int | None = None) -> tuple[date, date]:
    """(首日, 末日)。`month` 为 None 时返回全年。"""
    _validate_year(year)
    if month is None:
        return date(year, 1, 1), date(year, 12, 31)
    if not 1 <= month <= 12:
        raise validation_error(f"月份必须在 1–12 之间：{month}")
    first = date(year, month, 1)
    last = date(year + 1, 1, 1) - timedelta(days=1) if month == 12 else date(year, month + 1, 1) - timedelta(days=1)
    return first, last


def _validate_year(year: int) -> None:
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise validation_error(f"年份超出支持范围（{MIN_YEAR}–{MAX_YEAR}）：{year}")


def month_view(db: Session, year: int, month: int | None = None) -> dict[str, Any]:
    """月视图（docs/10 §13.1）：`{year, month, days:[...], entries:[...], conflicts:[...]}`。"""
    start, end = month_range(year, month)
    entries = _entries_in_range(db, start, end)
    # 一次取回区间内的请假/值班，避免逐日查库
    leave_rows = leaves_between(db, start, end)
    duty_rows = duties_between(db, start, end)
    names = _user_names(db, [r.user_id for r in leave_rows] + [r.user_id for r in duty_rows])

    leaves_by_day: dict[date, list[LeaveSpan]] = {}
    for r in leave_rows:
        d = max(r.start_date, start)
        stop = min(r.end_date, end)
        while d <= stop:
            period = leave_period_on(r, d)
            if period is not None:
                leaves_by_day.setdefault(d, []).append(
                    LeaveSpan(
                        leave_id=r.id,
                        user_id=r.user_id,
                        user_name=names.get(r.user_id),
                        leave_type=r.leave_type,
                        period=period,
                        start_date=r.start_date,
                        end_date=r.end_date,
                        status=r.status,
                    )
                )
            d += timedelta(days=1)

    duties_by_day: dict[date, list[DutySpan]] = {}
    for r in duty_rows:
        duties_by_day.setdefault(r.duty_date, []).append(
            DutySpan(id=r.id, user_id=r.user_id, user_name=names.get(r.user_id), note=r.note)
        )

    by_day_entries: dict[date, list[CalendarEntry]] = {}
    for e in entries:
        d = max(e.start_date, start)
        stop = min(e.end_date, end)
        while d <= stop:
            by_day_entries.setdefault(d, []).append(e)
            d += timedelta(days=1)

    days: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    d = start
    while d <= end:
        day_entries = sorted(by_day_entries.get(d, []), key=lambda e: (-e.priority, e.id))
        day_leaves = leaves_by_day.get(d, [])
        day_duties = duties_by_day.get(d, [])
        days.append(_day_payload(db, d, entries=day_entries, leaves=day_leaves, duties=day_duties))
        duty_ids = {x.user_id for x in day_duties}
        conflicts.extend(_leave_conflicts(d, day_leaves, duty_ids))
        conflicts.extend(_entry_conflicts(d, day_entries, day_duties, day_leaves))
        d += timedelta(days=1)

    return {
        "year": year,
        "month": month,
        "range": {"from": start.isoformat(), "to": end.isoformat()},
        "days": days,
        "entries": [e.as_dict() for e in entries],
        "conflicts": _accumulate_conflicts(conflicts),
        "year_status": year_status(db, year),
    }


def day_detail(db: Session, d: date) -> dict[str, Any]:
    """某日详情（右侧面板）：条目、休假、值班，以及相关资源分类 A/B 角。"""
    payload = _day_payload(db, d)
    duty_ids = {x.user_id for x in duties_on(db, d)}
    payload["conflicts"] = _accumulate_conflicts(
        _leave_conflicts(d, leaves_on(db, d), duty_ids) + _entry_conflicts(d, entries_of(db, d), duties_on(db, d), leaves_on(db, d))
    )
    payload["category_owners"] = category_owners_with_contact(db, user_ids=[x.user_id for x in duties_on(db, d)])
    return payload


def category_owners_with_contact(db: Session, user_ids: Sequence[int] | None = None) -> list[dict[str, Any]]:
    """分类 A/B 角 + 联系方式（日历右侧面板"本组资源分类负责人"）。

    `user_ids` 不为空时只返回涉及这些人的分类（默认返回全部）。
    """
    from app.modules.resource.models import ResourceCategory
    from app.modules.user.models import SysUser

    stmt = select(models.CategoryOwner)
    if user_ids:
        stmt = stmt.where(models.CategoryOwner.user_id.in_(list(user_ids)))
    rows = db.execute(stmt.order_by(models.CategoryOwner.category_id.asc(), models.CategoryOwner.role.asc())).scalars().all()
    if not rows:
        return []
    cat_ids = {r.category_id for r in rows}
    uid = {r.user_id for r in rows}
    cats = {
        c.id: c.name
        for c in db.execute(select(ResourceCategory).where(ResourceCategory.id.in_(list(cat_ids)))).scalars().all()
    }
    users = {
        u.id: u
        for u in db.execute(select(SysUser).where(SysUser.id.in_(list(uid)), SysUser.status == 1)).scalars().all()
    }
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        item = out.setdefault(
            r.category_id,
            {"category_id": r.category_id, "category_name": cats.get(r.category_id), "A": None, "B": None},
        )
        user = users.get(r.user_id)
        if user is None:  # 账号已禁用 → 不展示（通讯录口径）
            continue
        item[r.role] = {"user_id": user.id, "name": user.display_name, "phone": user.phone}
    return list(out.values())


# ================================================================== 按年状态（顶部提醒）
def year_status(db: Session, year: int) -> dict[str, Any]:
    """某年节假日录入状态（docs/10 §13.1）：`{year, holiday_count, workday_count, complete, ...}`。

    `complete` 口径：**每个法定节假日至少一条 holiday 条目 + 那年所有调休补班都录入了**无法
    完全自动判断，这里用可解释的近似：
    1. 至少有 1 条 holiday 与 1 条 workday 条目（元旦/春节/清明/劳动/端午/中秋/国庆 会带来多条）；
    2. holiday 条目覆盖的放假天数 ≥ `MIN_HOLIDAY_DAYS[year]`（国务院每年公布的 11 天法定假日，
       2025 年起为 13 天；此处取保守下界 11）；
    3. 春节假期必须存在（最常见的漏录）。
    另外 `overdue`：docs/17 §3.4 规定**每年 10 月 1 日起**若下一年度未录入 → 提醒。
    """
    _validate_year(year)
    entries = _entries_within_year(db, year)
    holiday_kinds = [e for e in entries if e.kind == models.KIND_HOLIDAY]
    workday_kinds = [e for e in entries if e.kind == models.KIND_WORKDAY]
    holiday_days = sum(e.days for e in holiday_kinds)
    workday_days = sum(e.days for e in workday_kinds)
    today = today_local()
    min_days = _min_holiday_days(year)

    has_spring = any("春节" in (e.name or "") for e in holiday_kinds)
    complete = bool(holiday_kinds) and bool(workday_kinds) and holiday_days >= min_days and has_spring
    reasons: list[str] = []
    if not holiday_kinds:
        reasons.append("未录入法定节假日")
    else:
        if not has_spring:
            reasons.append("未找到春节假期")
        if holiday_days < min_days:
            reasons.append(f"放假天数偏少（{holiday_days} 天，至少 {min_days} 天）")
    if not workday_kinds:
        reasons.append("未录入调休补班")

    next_year = year + 1
    next_complete = False
    if next_year <= MAX_YEAR:
        counts = _year_counts(db, next_year)
        next_complete = counts["holiday_count"] > 0
    # docs/17 §3.4：每年 10 月 1 日起，若下一年度未录入 → 提示管理员补录
    need_next_year_reminder = (not next_complete) and (today.year > year or (today.year == year and today.month >= 10))

    return {
        "year": year,
        "holiday_count": len(holiday_kinds),
        "workday_count": len(workday_kinds),
        "holiday_days": holiday_days,
        "workday_days": workday_days,
        "complete": complete,
        "missing_reasons": [] if complete else reasons,
        "has_spring_festival": has_spring,
        "sources": sorted({e.source for e in entries}),
        "reminder": {
            "next_year": next_year if next_year <= MAX_YEAR else None,
            "next_year_complete": next_complete,
            "need_remind": need_next_year_reminder,
        },
    }


# 国务院每年公布的法定节假日天数：2008–2024 年为 11 天，2025 年起调整为 13 天
# （《全国年节及纪念日放假办法》2024-11 修订：春节、劳动节各增加 1 天）。
MIN_HOLIDAY_DAYS_BY_YEAR = {y: 13 for y in range(2025, MAX_YEAR + 1)}


def _min_holiday_days(year: int) -> int:
    """该年"完整"所需的最少放假天数（含调休连休，故实际条目天数通常更多）。"""
    return MIN_HOLIDAY_DAYS_BY_YEAR.get(year, 11)


def _year_counts(db: Session, year: int) -> dict[str, int]:
    entries = _entries_within_year(db, year)
    return {
        "holiday_count": sum(1 for e in entries if e.kind == models.KIND_HOLIDAY),
        "workday_count": sum(1 for e in entries if e.kind == models.KIND_WORKDAY),
    }


# ================================================================== CRUD
_ALLOWED_UPDATE_FIELDS = {
    "name",
    "kind",
    "start_date",
    "end_date",
    "effect",
    "severity_override",
    "threshold_factor",
    "remark",
    "enabled",
}


def _as_date(value: Any, field_name: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError as exc:
            raise validation_error(f"{field_name} 必须是 YYYY-MM-DD 格式：{value}") from exc
    raise validation_error(f"{field_name} 不能为空")


def _validate_payload(data: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """校验并归一化写入字段。`partial=True` 时（PUT）允许部分字段、忽略 None 的更新值。"""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key not in _ALLOWED_UPDATE_FIELDS:
            continue
        if partial and value is None and key not in ("severity_override", "threshold_factor", "remark"):
            continue
        out[key] = value

    if "kind" in out and out["kind"] not in models.CALENDAR_KINDS:
        raise validation_error(f"kind 只能是 {', '.join(models.CALENDAR_KINDS)}")
    if "effect" in out and out["effect"] is not None and out["effect"] not in models.CALENDAR_EFFECTS:
        raise validation_error(f"effect 只能是 {', '.join(models.CALENDAR_EFFECTS)}")
    if "name" in out:
        name = str(out["name"] or "").strip()
        if not name:
            raise validation_error("名称不能为空")
        if len(name) > 64:
            raise validation_error("名称不能超过 64 字")
        out["name"] = name
    for key in ("start_date", "end_date"):
        if key in out:
            out[key] = _as_date(out[key], key)
    if "threshold_factor" in out and out["threshold_factor"] is not None:
        try:
            out["threshold_factor"] = float(out["threshold_factor"])
        except (TypeError, ValueError) as exc:
            raise validation_error("threshold_factor 必须是数字") from exc
        if out["threshold_factor"] <= 0:
            raise validation_error("threshold_factor 必须大于 0")
    if "severity_override" in out and out["severity_override"] is not None:
        out["severity_override"] = str(out["severity_override"]).strip()[:16] or None
    if "remark" in out and out["remark"] is not None:
        out["remark"] = str(out["remark"]).strip()[:255] or None
    if "enabled" in out:
        out["enabled"] = bool(out["enabled"])
    return out


def get_entry(db: Session, entry_id: int) -> models.OpsCalendar:
    row = db.get(models.OpsCalendar, entry_id)
    if row is None or not row.enabled:
        raise not_found("日历条目")
    return row


def create_entry(db: Session, data: dict[str, Any], user: Any = None, *, source: str = "manual") -> models.OpsCalendar:
    """新增日历条目。日期区间必须合法（end >= start、跨度 ≤ 366 天、同 cast 当年）。"""
    payload = _validate_payload(data)
    for required in ("name", "kind", "start_date", "end_date"):
        if required not in payload:
            raise validation_error(f"缺少必填字段：{required}")
    start: date = payload["start_date"]
    end: date = payload["end_date"]
    if end < start:
        raise validation_error("结束日期不能早于开始日期")
    if (end - start).days > 366:
        raise validation_error("单个条目跨度不能超过 366 天（跨年请分开录入）")
    effect = payload.get("effect") or DEFAULT_EFFECT_BY_KIND.get(payload["kind"], models.EFFECT_NONE)
    row = models.OpsCalendar(
        name=payload["name"],
        kind=payload["kind"],
        start_date=start,
        end_date=end,
        year=start.year,
        effect=effect,
        severity_override=payload.get("severity_override"),
        threshold_factor=payload.get("threshold_factor"),
        remark=payload.get("remark"),
        source=source,
        enabled=payload.get("enabled", True),
        created_by=getattr(user, "id", None),
        updated_by=getattr(user, "id", None),
    )
    db.add(row)
    db.flush()
    invalidate_cache()
    return row


def update_entry(db: Session, entry_id: int, data: dict[str, Any], user: Any = None) -> models.OpsCalendar:
    row = get_entry(db, entry_id)
    payload = _validate_payload(data, partial=True)
    if "start_date" in payload and "end_date" not in payload and payload["start_date"] > row.end_date:
        raise validation_error("开始日期不能晚于原结束日期")
    if "end_date" in payload and "start_date" not in payload and payload["end_date"] < row.start_date:
        raise validation_error("结束日期不能早于原开始日期")
    for key, value in payload.items():
        setattr(row, key, value)
    if row.end_date < row.start_date:
        raise validation_error("结束日期不能早于开始日期")
    if (row.end_date - row.start_date).days > 366:
        raise validation_error("单个条目跨度不能超过 366 天（跨年请分开录入）")
    row.year = row.start_date.year
    if row.kind not in models.CALENDAR_KINDS:
        raise validation_error(f"kind 只能是 {', '.join(models.CALENDAR_KINDS)}")
    if not row.effect:
        row.effect = DEFAULT_EFFECT_BY_KIND.get(row.kind, models.EFFECT_NONE)
    row.updated_by = getattr(user, "id", None)
    db.flush()
    invalidate_cache()
    return row


def delete_entry(db: Session, entry_id: int, user: Any = None) -> None:
    """**软删**（`enabled=0`），保留审计与历史（docs/17 §3.4）。"""
    row = get_entry(db, entry_id)
    row.enabled = False
    row.updated_by = getattr(user, "id", None)
    db.flush()
    invalidate_cache()


def entry_snapshot(row: models.OpsCalendar) -> dict[str, Any]:
    """审计用快照（before/after）。"""
    return {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "start_date": row.start_date.isoformat() if row.start_date else None,
        "end_date": row.end_date.isoformat() if row.end_date else None,
        "year": row.year,
        "effect": row.effect,
        "severity_override": row.severity_override,
        "threshold_factor": float(row.threshold_factor) if row.threshold_factor is not None else None,
        "remark": row.remark,
        "source": row.source,
        "enabled": bool(row.enabled),
    }


def list_entries(
    db: Session,
    *,
    year: int | None = None,
    start: date | None = None,
    end: date | None = None,
    kinds: Sequence[str] | None = None,
    include_disabled: bool = False,
) -> list[models.OpsCalendar]:
    """条目列表（管理页/导入核对用）。"""
    stmt = select(models.OpsCalendar)
    if not include_disabled:
        stmt = stmt.where(models.OpsCalendar.enabled == 1)
    if year is not None:
        _validate_year(year)
        stmt = stmt.where(models.OpsCalendar.year == year)
    if start is not None:
        stmt = stmt.where(models.OpsCalendar.end_date >= start)
    if end is not None:
        stmt = stmt.where(models.OpsCalendar.start_date <= end)
    if kinds:
        stmt = stmt.where(models.OpsCalendar.kind.in_(list(kinds)))
    stmt = stmt.order_by(models.OpsCalendar.start_date.asc(), models.OpsCalendar.id.asc())
    return list(db.execute(stmt).scalars().all())


# ================================================================== CSV 导出
EXPORT_COLUMNS = [
    ("日期", "date"),
    ("星期", "weekday"),
    ("农历", "lunar"),
    ("节日", "festivals"),
    ("条目类型", "kind_label"),
    ("条目名称", "entry_name"),
    ("影响策略", "effect"),
    ("是否周末", "is_weekend"),
    ("休假", "leaves"),
    ("值班", "duties"),
]


def export_csv(db: Session, year: int) -> bytes:
    """导出某年日历 CSV（带 UTF-8 BOM，Excel 直接打开不乱码）。"""
    _validate_year(year)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([label for label, _ in EXPORT_COLUMNS])
    start, end = month_range(year)
    d = start
    # 一次性取区间数据
    entries = _entries_in_range(db, start, end)
    leave_rows = leaves_between(db, start, end)
    duty_rows = duties_between(db, start, end)
    names = _user_names(db, [r.user_id for r in leave_rows] + [r.user_id for r in duty_rows])
    while d <= end:
        day_entries = sorted([e for e in entries if e.covers(d)], key=lambda e: (-e.priority, e.id))
        leaves = [r for r in leave_rows if r.start_date <= d <= r.end_date]
        duties = [r for r in duty_rows if r.duty_date == d]
        writer.writerow(
            [
                d.isoformat(),
                "一二三四五六日"[d.weekday()],
                _safe_lunar_text(d),
                "、".join(lunar.festival_names(d)),
                "、".join(KIND_LABELS.get(e.kind, e.kind) for e in day_entries),
                "、".join(e.name for e in day_entries),
                effect_of(db, d) if day_entries else "",
                "是" if is_weekend(d) else "否",
                "、".join(
                    f"{names.get(r.user_id) or r.user_id}"
                    f"({models.PERIOD_LABELS.get(leave_period_on(r, d) or models.PERIOD_FULL, '整天')}"
                    f"{'/未审核' if r.status == models.LEAVE_PENDING else ''})"
                    for r in leaves
                ),
                "、".join(names.get(r.user_id) or str(r.user_id) for r in duties),
            ]
        )
        d += timedelta(days=1)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _safe_lunar_text(d: date) -> str:
    try:
        return lunar.lunar_text(d)
    except ValueError:  # pragma: no cover
        return ""


def import_template_csv() -> bytes:
    """节假日导入模板（task-5 异步导入共用此格式）：日期/类型/名称/影响策略/备注。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["start_date", "end_date", "kind", "name", "effect", "remark"])
    writer.writerow(["2028-01-01", "2028-01-03", "holiday", "元旦", "skip", "示例行，导入前请删除"])
    writer.writerow(["2028-01-08", "2028-01-08", "workday", "调休补班", "none", "周六上班"])
    writer.writerow(["说明：", "", "", "", "", "kind ∈ holiday/workday/maintenance/month_end/custom；effect ∈ skip/degrade/none"])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
