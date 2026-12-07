"""请假业务服务：提交 / 审核 / 驳回 / 撤回 + 「是否休假中」公共判定（docs/17 §4、docs/10 §13.2）。

核心口径（docs/17 §4.2.1 / §4.3 / §4.4）
--------------------------------------
1. **时长三档**：`start_period` / `end_period` ∈ {am, pm, full}；
   **跨天时区间内部日期一律 full**（不落库，读取时由 `period_on()` 推导），只有首日与末日可以 am/pm；
2. **重叠校验按半天精度**：同一天 `am` vs `pm` **不算重叠**；任一段为 `full` 或同段 → 重叠；
3. **状态机** `pending → approved | rejected | cancelled`：
   - 审核人 = 申请人所属组的**组长**（`sys_organization.leader_id`）；申请人本人是组长 → **管理员**审核；
   - 驳回**必填理由**；撤回仅 `pending`，且只能撤回自己的；
4. **审核结果发站内信**（`notify.service.send_inapp`），**失败静默**——通知异常绝不回滚审批。

**对外公共函数（给 alert 模块的四层通知链用，不依赖 CurrentUser）**::

    from app.modules.ops import leave_service
    leave_service.is_on_leave(user_id, at=None) -> bool          # 半天精度
    leave_service.daily_leave_periods(d=None) -> dict[int, str]  # 某天在岗粒度，带缓存

**生效口径**：只有 `approved` 的请假才算"休假中"（`pending` 只是申请，不能据此把通知转走）。
缓存 TTL 300s（`app/core/cache.py`，Redis 优先、不可用降级进程内），任何写操作后主动失效。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core import cache
from app.core.errors import AppError, conflict, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, local_tz, now_utc, today_local
from app.modules.ops import calendar_service, models

logger = get_logger(__name__)

# ================================================================== 常量
# 只有"审核通过"才是休假中（docs/17 §4.4）；pending 仅在日历上以浅色显示
ACTIVE_STATUSES = (models.LEAVE_APPROVED,)
# 有交集就不能重复提交的状态：pending + approved
BLOCKING_STATUSES = (models.LEAVE_PENDING, models.LEAVE_APPROVED)
# 领导层角色编码（sys_role.code），做兜底判断用
ROLE_CODES_LEADER = ("leader",)

CACHE_TTL_SECONDS = 300
CACHE_KEY_DAY = "ops:leave:day:"          # + ISO 日期 → {user_id: period}
CACHE_KEY_AT = "ops:leave:at:"            # + 分钟时间戳 → [user_id]（此刻休假中的人）

# 审批相关站内信的业务类型（复用 notify 的 notice 类）
NOTIFY_BIZ_TYPE = "notice"

# 进程内互斥锁：缓存回填时避免同一进程内重复查库（跨进程无所谓，Redis 兜底）
_refresh_locks: dict[str, threading.Lock] = {}
_refresh_locks_guard = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _refresh_locks_guard:
        lock = _refresh_locks.get(key)
        if lock is None:
            lock = _refresh_locks[key] = threading.Lock()
        return lock


# ================================================================== 基础工具
def _now_local() -> datetime:
    moment = now_utc()
    return moment.replace(tzinfo=timezone.utc).astimezone(local_tz())


def default_session() -> Session:
    """在没有 db 上下文时打开的默认会话（`SessionLocal`）。

    **延迟查属性**：`app.db.session.SessionLocal` 是模块级变量，`set_engine()` / 单测里
    monkeypatch 会整体替换它，所以这里必须每次调用都重新取，不能 `from ... import SessionLocal`。
    """
    from app.db.session import SessionLocal

    return SessionLocal()


def default_read_session() -> Session:
    """**没有调用方会话时**可用的只读会话：直接使用 `SessionLocal`。

    （生产 worker / 无 db 上下文的流程都走这里；排队/缓存未命中时用它查询。）
    """
    return default_session()


def _with_db(db: Session | None):
    """`db` 为空时临时开一个默认会话；返回 `(session, owned)`，`owned=True` 表示用完要关。"""
    if db is not None:
        return db, False
    return default_session(), True


def _to_local(moment: datetime | None) -> datetime:
    """接受 None / naive UTC / aware 时间，统一转本地时区（naive local）。"""
    if moment is None:
        return _now_local()
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc).astimezone(local_tz())
    return moment.astimezone(local_tz())


def _parse_date(value: Any, field: str = "日期") -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise validation_error(f"{field} 必须是 YYYY-MM-DD 格式：{value}") from exc


def _check_period(period: str | None, field: str) -> str:
    value = (period or models.PERIOD_FULL).strip()
    if value not in models.LEAVE_PERIODS:
        raise validation_error(f"{field} 只能是 am / pm / full：{period}")
    return value


def _same_day(a: date, b: date) -> bool:
    """比较两个"日期"是否同一天：按 `(年, 月, 日)` 比较，避免 date 子类/代理对象（如 freezegun 的 FakeDate）
    因为内部持有 datetime 而与 `==` 不相等。"""
    return (a.year, a.month, a.day) == (b.year, b.month, b.day)


def period_on(leave: models.OpsLeaveRequest, day: date) -> str | None:
    """某天该请假单的粒度：首日取 `start_period`、末日取 `end_period`，**中间日期一律 full**。

    与 `calendar_service.leave_period_on` 口径一致（docs/17 §4.2.1），这里保留同一实现是为了
    服务层不依赖 calendar_service 的演化；二者由测试 `test_leave_period_combination_rules` 对齐。
    """
    if not (leave.start_date <= day <= leave.end_date):
        return None
    if _same_day(leave.start_date, leave.end_date):
        return leave.start_period or models.PERIOD_FULL
    if _same_day(day, leave.start_date):
        return leave.start_period or models.PERIOD_FULL
    if _same_day(day, leave.end_date):
        return leave.end_period or models.PERIOD_FULL
    return models.PERIOD_FULL


def _period_halves(period: str) -> tuple[bool, bool]:
    """粒度 → (上午休, 下午休)。"""
    if period == models.PERIOD_AM:
        return True, False
    if period == models.PERIOD_PM:
        return False, True
    return True, True


def _days_inclusive(start: date, end: date) -> Iterable[date]:
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


# ================================================================== 用户信息
@dataclass(frozen=True)
class UserBrief:
    id: int
    display_name: str
    phone: str | None
    org_id: int | None
    status: int

    @property
    def enabled(self) -> bool:
        return int(self.status or 0) == 1


def users_map(db: Session, user_ids: Iterable[int | None]) -> dict[int, UserBrief]:
    from app.modules.user.models import SysUser

    wanted = {int(i) for i in user_ids if i}
    if not wanted:
        return {}
    rows = db.execute(
        select(SysUser.id, SysUser.display_name, SysUser.phone, SysUser.org_id, SysUser.status).where(
            SysUser.id.in_(list(wanted))
        )
    ).all()
    return {
        int(uid): UserBrief(id=int(uid), display_name=name or f"用户{uid}", phone=phone, org_id=org_id, status=int(st or 0))
        for uid, name, phone, org_id, st in rows
    }


def org_leader_id(db: Session, org_id: int | None) -> int | None:
    """某组组长：优先 `sys_organization.leader_id`，缺失时回退到「标记了该组、且拥有 leader 角色的用户」。"""
    if not org_id:
        return None
    from app.modules.user.models import SysOrganization, SysRole, SysUser, SysUserRole

    leader = db.execute(select(SysOrganization.leader_id).where(SysOrganization.id == int(org_id))).scalar()
    if leader:
        return int(leader)
    row = db.execute(
        select(SysUser.id)
        .join(SysUserRole, SysUserRole.user_id == SysUser.id)
        .join(SysRole, SysRole.id == SysUserRole.role_id)
        .where(SysUser.org_id == int(org_id), SysRole.code.in_(ROLE_CODES_LEADER), SysUser.status == 1)
        .order_by(SysUser.id.asc())
        .limit(1)
    ).scalar()
    return int(row) if row else None


def user_is_leader_of(db: Session, user_id: int, org_id: int | None) -> bool:
    if not org_id:
        return False
    return org_leader_id(db, org_id) == int(user_id)


def org_leader_map(db: Session, org_ids: Iterable[int | None]) -> dict[int, int]:
    """批量解析「组织 → 组长」，一次查询搞定，供列表/计数避免 N+1。

    口径与 `org_leader_id` 完全一致（优先 `sys_organization.leader_id`，
    缺失时回退到该组内拥有 leader 角色且启用的最早用户），只是把逐条查询改成批量。
    返回 `{org_id: leader_user_id}`，无组长的组织不出现在结果里。
    """
    from app.modules.user.models import SysOrganization, SysRole, SysUser, SysUserRole

    wanted = {int(o) for o in org_ids if o}
    if not wanted:
        return {}

    out: dict[int, int] = {}
    # 1) 组织表上显式设置的组长
    rows = db.execute(
        select(SysOrganization.id, SysOrganization.leader_id).where(
            SysOrganization.id.in_(list(wanted)), SysOrganization.leader_id.is_not(None)
        )
    ).all()
    for org_id, leader_id in rows:
        if leader_id:
            out[int(org_id)] = int(leader_id)

    # 2) 未设置的：回退到组内 leader 角色的最早用户（每组织取 min(id)）
    missing = wanted - set(out)
    if missing:
        fallback = db.execute(
            select(SysUser.org_id, func.min(SysUser.id))
            .join(SysUserRole, SysUserRole.user_id == SysUser.id)
            .join(SysRole, SysRole.id == SysUserRole.role_id)
            .where(
                SysUser.org_id.in_(list(missing)),
                SysRole.code.in_(ROLE_CODES_LEADER),
                SysUser.status == 1,
            )
            .group_by(SysUser.org_id)
        ).all()
        for org_id, leader_id in fallback:
            if org_id and leader_id:
                out[int(org_id)] = int(leader_id)
    return out


def approver_of(
    db: Session,
    leave: models.OpsLeaveRequest,
    *,
    leader_map: dict[int, int] | None = None,
) -> int | None:
    """该请假单的审核人（docs/17 §4.3）。

    - 组长提交的请假**免审直接生效**（状态已是 approved，`approver_id` 记本人），不参与待审；
    - 一般申请人：所属组组长；
    - 申请人本人就是组长（或所在组没有组长）→ `None`，表示"由管理员审核"。

    :param leader_map: 可选的组织→组长映射（`org_leader_map()` 的结果）。
        批量场景（列表、计数）务必传入，否则每条记录都会查库（N+1）。
    """
    # 免审单已 approved，不属于任何人的待审；返回 None 避免被计入"待管理员审核"统计
    if leave.status != models.LEAVE_PENDING:
        return None
    if leader_map is not None:
        leader = leader_map.get(int(leave.org_id)) if leave.org_id else None
    else:
        leader = org_leader_id(db, leave.org_id)
    if leader is not None and leader != int(leave.user_id):
        return int(leader)
    return None


# ================================================================== 序列化
def _span_text(leave: models.OpsLeaveRequest) -> str:
    """`2026-03-05 下午 ~ 2026-03-09 整天` 这类人读文案（通知用）。"""
    first, last = leave.start_period or models.PERIOD_FULL, leave.end_period or models.PERIOD_FULL
    if leave.start_date == leave.end_date:
        return f"{leave.start_date.isoformat()} {models.PERIOD_LABELS.get(first, first)}"
    return (
        f"{leave.start_date.isoformat()} {models.PERIOD_LABELS.get(first, first)} ~ "
        f"{leave.end_date.isoformat()} {models.PERIOD_LABELS.get(last, last)}"
    )


def days_count(leave: models.OpsLeaveRequest) -> float:
    """请假天数（半天按 0.5 计；中间日期一律整天）。"""
    total = 0.0
    for day in _days_inclusive(leave.start_date, leave.end_date):
        period = period_on(leave, day)
        total += 0.5 if period in (models.PERIOD_AM, models.PERIOD_PM) else 1.0
    return total


def serialize(
    db: Session,
    leave: models.OpsLeaveRequest,
    *,
    names: dict[int, UserBrief] | None = None,
    leader_map: dict[int, int] | None = None,
) -> dict[str, Any]:
    """序列化请假单。

    :param leader_map: 批量场景传入 `org_leader_map()` 结果，避免每行查一次组长（N+1）。
    """
    names = names if names is not None else users_map(db, [leave.user_id, leave.approver_id])
    applicant = names.get(int(leave.user_id))
    approver = names.get(int(leave.approver_id)) if leave.approver_id else None
    approver_target = approver_of(db, leave, leader_map=leader_map)
    target = names.get(approver_target) if approver_target else None
    return {
        "id": leave.id,
        "user_id": leave.user_id,
        "user_name": applicant.display_name if applicant else None,
        "phone": applicant.phone if applicant else None,
        "org_id": leave.org_id,
        "leave_type": leave.leave_type,
        "leave_type_label": models.LEAVE_TYPE_LABELS.get(leave.leave_type, leave.leave_type),
        "start_date": leave.start_date.isoformat() if leave.start_date else None,
        "start_period": leave.start_period,
        "end_date": leave.end_date.isoformat() if leave.end_date else None,
        "end_period": leave.end_period,
        "period_label": models.PERIOD_LABELS.get(leave.start_period or models.PERIOD_FULL, ""),
        "days": days_count(leave),
        "span_text": _span_text(leave),
        "reason": leave.reason,
        "emergency_contact": leave.emergency_contact,
        "status": leave.status,
        "status_label": {
            models.LEAVE_PENDING: "待审核",
            models.LEAVE_APPROVED: "已通过",
            models.LEAVE_REJECTED: "已驳回",
            models.LEAVE_CANCELLED: "已撤回",
        }.get(leave.status, leave.status),
        "approver_id": leave.approver_id,
        "approver_name": approver.display_name if approver else None,
        # 当前"该谁审核"：组长 id；None 表示需管理员审核
        "pending_approver_id": approver_target,
        "pending_approver_name": target.display_name if target else None,
        "needs_admin": approver_target is None,
        "approved_at": as_iso(leave.approved_at),
        "reject_reason": leave.reject_reason,
        "created_at": as_iso(leave.created_at),
        "updated_at": as_iso(getattr(leave, "updated_at", None)),
    }


# ================================================================== 重叠校验（半天精度）
def _overlaps(start_a: date, end_a: date, start_b: date, end_b: date) -> bool:
    return start_a <= end_b and start_b <= end_a


def _halves_overlap(period_a: str, period_b: str) -> bool:
    """同一天的半天精度重叠：am vs pm 不重叠；任一段 full 或同段 → 重叠。"""
    am_a, pm_a = _period_halves(period_a)
    am_b, pm_b = _period_halves(period_b)
    return (am_a and am_b) or (pm_a and pm_b)


def find_overlapping(
    db: Session,
    *,
    user_id: int,
    start_date: date,
    start_period: str,
    end_date: date,
    end_period: str,
    exclude_id: int | None = None,
    statuses: Sequence[str] = BLOCKING_STATUSES,
    for_update: bool = False,
) -> models.OpsLeaveRequest | None:
    """查找与该请假区间**按半天精度**重叠的既有请假单（无则 None）。

    :param for_update: 加 `SELECT ... FOR UPDATE` 行级锁。**提交请假时必须传 True**——
        否则并发两次提交会同时查不到重叠记录、双双插入成功，产生重复请假单
        （2026-12-06 实测可复现：3 个并发请求全部 201、库里出现 3 条重复记录）。
        注意：同一用户**首次**请假时没有可锁的行，因此调用方还需配合唯一兜底（见 create_leave）。
    """
    stmt = (
        select(models.OpsLeaveRequest)
        .where(models.OpsLeaveRequest.user_id == int(user_id))
        .where(models.OpsLeaveRequest.start_date <= end_date)
        .where(models.OpsLeaveRequest.end_date >= start_date)
        .where(models.OpsLeaveRequest.status.in_(list(statuses)))
        .order_by(models.OpsLeaveRequest.start_date.asc())
    )
    if exclude_id is not None:
        stmt = stmt.where(models.OpsLeaveRequest.id != int(exclude_id))
    if for_update:
        stmt = stmt.with_for_update()
    new_probe = _ProbeRange(start_date, start_period, end_date, end_period)
    for row in db.execute(stmt).scalars().all():
        if _ranges_overlap(new_probe, row):
            return row
    return None


# 同一用户请假提交的串行化锁：由 **router 层**持有，必须包住到 commit 之后。
# 原因：若锁在 service 内释放，下一个请求会在前一事务提交前进来，
# 重叠检查查不到刚插入的行，从而产生重复请假单（2026-12-06 实测可复现）。
_LEAVE_SUBMIT_LOCK = "ops:leave:submit:{user_id}"

# 兼容旧引用
_LEAVE_SUBMIT_LOCK_TTL = 15


def submit_lock_key(user_id: int) -> str:
    """请假提交的互斥锁 key（router 层用 `cache.mutex(submit_lock_key(uid))` 包裹 create+commit）。"""
    return _LEAVE_SUBMIT_LOCK.format(user_id=int(user_id))


@dataclass(frozen=True)
class _ProbeRange:
    """内存中的请假区间（尚未落库时用来和既有单比对）。"""

    start_date: date
    start_period: str
    end_date: date
    end_period: str

    def period_on(self, day: date) -> str | None:
        if not (self.start_date <= day <= self.end_date):
            return None
        if _same_day(self.start_date, self.end_date):
            return self.start_period or models.PERIOD_FULL
        if _same_day(day, self.start_date):
            return self.start_period or models.PERIOD_FULL
        if _same_day(day, self.end_date):
            return self.end_period or models.PERIOD_FULL
        return models.PERIOD_FULL


def _ranges_overlap(a: Any, b: Any) -> bool:
    start = max(a.start_date, b.start_date)
    end = min(a.end_date, b.end_date)
    for day in _days_inclusive(start, end):
        pa, pb = period_on(a, day), period_on(b, day)
        if pa and pb and _halves_overlap(pa, pb):
            return True
    return False


def lay_out_periods(leave: models.OpsLeaveRequest) -> list[dict[str, Any]]:
    """把请假区间展开成每日粒度（前端日历斜纹、审核详情展示用，docs/17 §4.2.1）。"""
    out: list[dict[str, Any]] = []
    for day in _days_inclusive(leave.start_date, leave.end_date):
        period = period_on(leave, day) or models.PERIOD_FULL
        out.append(
            {
                "date": day.isoformat(),
                "period": period,
                "period_label": models.PERIOD_LABELS.get(period, period),
                "is_boundary": day in (leave.start_date, leave.end_date),
            }
        )
    return out


# ================================================================== 缓存
# 每条数据缓存旁挂一个"世代号"（`gen_key`）：祖先令自增即等于旧值失效，
# 时间点缓存（按分钟）也挂同一个世代号，因此**任何一次无效化都能连带清掉时间点缓存**，
# 不必维护 key 索引（Redis 与进程内降级缓存都支持）。
_GEN_KEY = "ops:leave:gen"
_AT_GEN_KEY = "ops:leave:at:gen"


def _day_key(day: date) -> str:
    return f"{CACHE_KEY_DAY}{day.isoformat()}|{generation(_GEN_KEY)}"


def _at_key(moment: datetime) -> str:
    return f"{CACHE_KEY_AT}{moment.strftime('%Y-%m-%dT%H:%M')}|{generation(_AT_GEN_KEY)}"


def generation(gen_key: str = _GEN_KEY) -> int:
    value = cache.get_json(gen_key)
    return int(value) if isinstance(value, int) else 0


def _bump(*gen_keys: str) -> None:
    for gen_key in gen_keys:
        cache.set_json(gen_key, generation(gen_key) + 1, ttl=CACHE_TTL_SECONDS * 100)


def invalidate(day: date | None = None) -> None:
    """请假变更后失效全部休假缓存（日缓存 + 周末/分界时刻缓存一起作废）。

    缓存量级很小（一天至多几十个人），整体失效比精确失效更简单可靠。
    """
    del day  # 保留形参，调用方语义上可只关心某天
    _bump(_GEN_KEY, _AT_GEN_KEY)


def _period_rank(period: str) -> int:
    return {models.PERIOD_FULL: 2, models.PERIOD_AM: 1, models.PERIOD_PM: 1}.get(period, 0)


def daily_leave_periods(db: Session | None, day: date | None = None) -> dict[int, str]:
    """某天**休假中**的用户 → 粒度（am/pm/full）。带缓存（TTL 5 分钟）。

    `db` 可为 None（缓存命中时根本不需要库；未命中时用默认会话查）。

    **缓存未命中时有 db 就复用调用方会话**（先把调用方未 flush 的行 flush 进事务）：否则读不到
    调用方`autoflush=False` 下刚添加的请假行，同一进程内会得到两份不同的事实。
    """
    d = day or today_local()
    key = _day_key(d)
    cached = cache.get_json(key)
    if isinstance(cached, dict):
        return {int(k): str(v) for k, v in cached.items()}
    with _lock_for(key):
        cached = cache.get_json(key)
        if isinstance(cached, dict):
            return {int(k): str(v) for k, v in cached.items()}
        spans = _load_day_spans(db, d)
        result: dict[int, str] = {}
        for span in spans:
            # 同一天多条时取"覆盖更多时间"的那条（full 优先），避免 am+pm 拆单误判为仍在休假
            current = result.get(int(span.user_id))
            if current is None or _period_rank(span.period) > _period_rank(current):
                result[int(span.user_id)] = span.period
        cache.set_json(key, {str(k): v for k, v in result.items()}, ttl=CACHE_TTL_SECONDS)
        return result


def _bound_session(db: Any) -> Session | None:
    """把调用方传入的 `db` 归一成可用的只读会话：不是会话对象（如误传 `get_db` 生成器函数）→ `None`。"""
    if db is None or not all(hasattr(db, attr) for attr in ("new", "dirty", "execute")):
        return None
    return db


def _load_day_spans(db: Any, d: date) -> list[Any]:
    """加载某天休假片段：有可用会话就复用（先 flush 调用方的待写对象），否则另开只读会话。"""
    session = _bound_session(db)
    owned = session is None
    if session is None:
        session = default_session()
    else:
        try:
            if session.new or session.dirty:
                session.flush()
        except Exception as exc:  # noqa: BLE001 - 别人的脏数据不能拖垮休假判定
            logger.warning("daily_leave_periods: flush 调用方会话失败：%s", type(exc).__name__)
    try:
        return calendar_service.leaves_on(session, d, statuses=ACTIVE_STATUSES)
    finally:
        if owned:
            session.close()


# ================================================================== 公共判定：是否休假中
def is_on_leave(user_id: int, at: datetime | None = None, db: Session | None = None) -> bool:
    """**某人某刻是否休假中**（半天精度，docs/17 §4.4）。alert 模块四层通知链的判定入口。

    - 只请**上午**：12:00 之后返回 False（下午在岗，恢复接收通知）；
    - 只请**下午**：12:00 之前返回 False；
    - **整天 / 跨天区间内部日期**：整天都返回 True；
    - 只看 `approved` 的请假（pending 不算）。
    - 只有**显式传 `at`** 时才按分钟缓存判定结果；`at=None`（现在）每次都按日缓存实时推导。

    :param user_id: 用户 id
    :param at: 判定时刻；`None` = 现在。naive 视为 **UTC**（与全系统存库口径一致），
               aware 按其自身偏移处理。
    :param db: 可选会话。**不传**时使用 `app.db.session.SessionLocal`
               （worker/alert 后台流程与接口都可以不传；单测里用 `dependency_overrides`
               替换 `get_db` 时请显式传入，才能命中当次事务的数据）。
    :return: True = 休假中（调用方应跳过此人）
    """
    moment = _to_local(at)
    day = moment.date()
    morning = moment.hour < models.NOON_HOUR
    # "此刻"（at=None，worker / 通知路由常态）**不**用分钟级缓存：缓存键是整分钟，
    # 同一分钟内不同用例/不同时刻的判定会互相串（真实事故：一个用例判定过 10:00 后，
    # 本小时内的后续判定全部命中旧结果）。显式传 at（历史回看、批量重算）才按分钟缓存。
    key = _at_key(moment) if at is not None else None
    if key is not None:
        cached = cache.get_json(key)
        if isinstance(cached, list):
            return int(user_id) in {int(i) for i in cached}

    # 直接由日缓存推导"此刻在休假"的集合（口径只有一个，避免两套缓存互相矛盾）
    periods = daily_leave_periods(db, day)
    on_leave = {uid for uid, period in periods.items() if _period_halves(period)[0 if morning else 1]}
    if key is not None:
        cache.set_json(key, sorted(on_leave), ttl=CACHE_TTL_SECONDS)
    return int(user_id) in on_leave


def on_leave_user_ids(at: datetime | None = None, db: Session | None = None) -> list[int]:
    """某刻全部休假中的用户 id（供调试/预警详情展示）。"""
    moment = _to_local(at)
    periods = daily_leave_periods(db, moment.date())
    idx = 0 if moment.hour < models.NOON_HOUR else 1
    return sorted(uid for uid, period in periods.items() if _period_halves(period)[idx])


# ================================================================== 查询
def _scope_condition(db: Session, user: Any):
    """列表数据范围：本人 / 本组（含子组）/ 全部。返回 SQL 条件或 None（不过滤）。"""
    if getattr(user, "is_admin", False):
        return None
    scope = getattr(user, "data_scope", "SELF")
    if scope == "ALL":
        return None
    if scope == "TEAM" and getattr(user, "org_id", None):
        from app.core.permissions import team_user_ids

        ids = team_user_ids(db, user)
        if ids is None:
            return None
        return models.OpsLeaveRequest.user_id.in_(list(ids) or [int(user.id)])
    return models.OpsLeaveRequest.user_id == int(user.id)


def list_leaves(
    db: Session,
    user: Any,
    params: PageParams,
    *,
    status: str | None = None,
    user_id: int | None = None,
    start: date | None = None,
    end: date | None = None,
    pending_for_me: bool = False,
) -> dict[str, Any]:
    """请假列表（按数据范围过滤，docs/10 §13.2）。

    `pending_for_me=True` 只返回"该我审核"的单子。

    **数据范围强制**：不再接受 `scope` 入参。历史实现有 `scope=all` 开关，
    任何有 `leave:apply` 的人传 `?scope=all` 即可列出全员请假单（含手机号、
    事由、紧急联系人），属数据范围越权（AGENTS.md §5.1）。
    `_scope_condition` 已对管理员 / data_scope=ALL 放行，无需外部开关。
    """
    stmt = select(models.OpsLeaveRequest)
    condition = _scope_condition(db, user)
    if condition is not None and condition is not True:
        stmt = stmt.where(condition)
    if status:
        stmt = stmt.where(models.OpsLeaveRequest.status == status)
    if user_id is not None:
        stmt = stmt.where(models.OpsLeaveRequest.user_id == int(user_id))
    if start is not None:
        stmt = stmt.where(models.OpsLeaveRequest.end_date >= start)
    if end is not None:
        stmt = stmt.where(models.OpsLeaveRequest.start_date <= end)
    if pending_for_me:
        stmt = stmt.where(models.OpsLeaveRequest.status == models.LEAVE_PENDING)
        if not getattr(user, "is_admin", False):
            # 把「该我审核」下推到 SQL，避免全量取回后逐条 approver_of() 查库（N+1）。
            # 口径：申请人属于某个组，且该组组长正是当前用户，且申请人不是本人
            # （组长自己的单是免审直接 approved 的，本就不会出现在 pending 里）。
            from app.modules.user.models import SysOrganization

            my_id = int(getattr(user, "id", 0))
            stmt = stmt.join(SysOrganization, SysOrganization.id == models.OpsLeaveRequest.org_id).where(
                SysOrganization.leader_id == my_id,
                models.OpsLeaveRequest.user_id != my_id,
            )
            total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
            stmt = apply_sort(
                stmt,
                models.OpsLeaveRequest,
                params.sort or "-created_at",
                allowed={"id", "created_at", "start_date", "end_date", "status", "user_id"},
            )
            rows = db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all()
            leader_map = org_leader_map(db, [r.org_id for r in rows])
            names = users_map(db, [r.user_id for r in rows] + [r.approver_id for r in rows])
            return make_page(
                [serialize(db, r, names=names, leader_map=leader_map) for r in rows], total, params
            )
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(
        stmt,
        models.OpsLeaveRequest,
        params.sort or "-created_at",
        allowed={"id", "created_at", "start_date", "end_date", "status", "user_id"},
    )
    if not stmt._order_by_clauses:  # type: ignore[attr-defined]
        stmt = stmt.order_by(models.OpsLeaveRequest.id.desc())
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())
    names = users_map(db, [r.user_id for r in rows] + [r.approver_id for r in rows])
    return make_page([serialize(db, r, names=names) for r in rows], total, params)


def get_leave(db: Session, leave_id: int) -> models.OpsLeaveRequest:
    row = db.get(models.OpsLeaveRequest, int(leave_id))
    if row is None:
        raise not_found("请假单")
    return row


def can_view(db: Session, user: Any, leave: models.OpsLeaveRequest) -> bool:
    if getattr(user, "is_admin", False) or leave.user_id == int(getattr(user, "id", 0)):
        return True
    if approver_of(db, leave) == int(getattr(user, "id", 0)):
        return True
    condition = _scope_condition(db, user)
    if condition is None:
        return True
    if condition is True:  # 只看自己的单子（SELF 范围）
        return False
    return bool(db.execute(select(models.OpsLeaveRequest.id).where(models.OpsLeaveRequest.id == leave.id).where(condition)).scalar())


def pending_count(db: Session, user: Any) -> dict[str, Any]:
    """待我审核数量（顶栏角标）+ 我提交的待审核数。"""
    uid = int(getattr(user, "id", 0))
    mine = int(
        db.execute(
            select(func.count())
            .select_from(models.OpsLeaveRequest)
            .where(
                models.OpsLeaveRequest.user_id == uid,
                models.OpsLeaveRequest.status == models.LEAVE_PENDING,
            )
        ).scalar()
        or 0
    )
    if getattr(user, "is_admin", False):
        to_review = int(
            db.execute(
                select(func.count())
                .select_from(models.OpsLeaveRequest)
                .where(models.OpsLeaveRequest.status == models.LEAVE_PENDING)
            ).scalar()
            or 0
        )
        # 管理员只处理"没有组长可审"的单子（本组长/无组长），否则会抢组长的活；
        # 但顶栏角标口径按 docs/17 §4.3：管理员可审全部，这里给出可直接处理的数量。
        rows = db.execute(
            select(models.OpsLeaveRequest).where(models.OpsLeaveRequest.status == models.LEAVE_PENDING)
        ).scalars().all()
        direct = sum(1 for r in rows if approver_of(db, r) is None)
        return {"to_approve": direct, "pending_any": to_review, "my_pending": mine}
    rows = db.execute(
        select(models.OpsLeaveRequest).where(models.OpsLeaveRequest.status == models.LEAVE_PENDING)
    ).scalars().all()
    to_review = sum(1 for r in rows if approver_of(db, r) == uid)
    return {"to_approve": to_review, "pending_any": len(rows), "my_pending": mine}


# ================================================================== 写：提交
def _validate_range(start_date: date, end_date: date, start_period: str, end_period: str) -> None:
    if end_date < start_date:
        raise validation_error("结束日期不能早于开始日期")
    if start_date == end_date:
        if start_period != end_period:
            raise validation_error("单日请假的首日时长与末日时长必须一致（只传 start_period 即可）")
        return
    # 跨天：内部日期一律 full（不落库）；首末可以是 am/pm
    if start_period == models.PERIOD_PM or end_period == models.PERIOD_AM:
        pass  # 允许（首日下午起 / 末日只到上午）
    # 首日 am + 末日 pm 也允许（其余日期整天）


def create_leave(db: Session, data: dict[str, Any], user: Any) -> models.OpsLeaveRequest:
    """提交请假（docs/17 §4.2）：不能代他人请假、按半天精度校验重叠。"""
    applicant_id = int(getattr(user, "id", 0))
    if data.get("user_id") not in (None, "", applicant_id):
        raise forbidden("不能代他人请假")
    leave_type = (data.get("leave_type") or "annual").strip()
    if leave_type not in models.LEAVE_TYPES:
        raise validation_error(f"leave_type 不合法：{leave_type}")

    start_date = _parse_date(data.get("start_date"), "start_date")
    end_date = _parse_date(data.get("end_date") or data.get("start_date"), "end_date")
    start_period = _check_period(data.get("start_period"), "start_period")
    end_period = _check_period(data.get("end_period") or data.get("start_period"), "end_period")
    if start_date == end_date and data.get("end_period") in (None, ""):
        end_period = start_period
    _validate_range(start_date, end_date, start_period, end_period)

    if _days_inclusive(start_date, end_date):
        pass
    if (end_date - start_date).days > 365:
        raise validation_error("一次请假不能超过 366 天，请分段提交")

    reason = (data.get("reason") or "").strip() or None
    if reason and len(reason) > 500:
        raise validation_error("请假事由不能超过 500 字")
    contact = (data.get("emergency_contact") or "").strip() or None
    if contact and len(contact) > 64:
        raise validation_error("紧急联系人不能超过 64 字")

    overlap = find_overlapping(
        db,
        user_id=applicant_id,
        start_date=start_date,
        start_period=start_period,
        end_date=end_date,
        end_period=end_period,
    )
    if overlap is not None:
        raise AppError(
            "LEAVE_OVERLAP",
            f"与已提交的请假时间重叠：{_span_text(overlap)}（同一天上午与下午不算重叠）",
            409,
            {
                "overlap_leave_id": overlap.id,
                "overlap_status": overlap.status,
                "overlap_span": _span_text(overlap),
            },
        )

    try:
        org_id = getattr(user, "org_id", None)
        if org_id is None:
            from app.modules.user.models import SysUser

            org_id = db.execute(select(SysUser.org_id).where(SysUser.id == applicant_id)).scalar()
        # 免审直接生效（docs/17 §4.3）：
        # - **组长**：组长本身就是本组审批人，没有人能审他 → 提交即生效；
        # - **系统管理员**：具备全部审批权，同样没人能审他；
        # 二者 `approver_id` 记录为本人，审计里可区分"免审生效"与"他人审批通过"。
        # 普通组员仍需本组组长审核。
        self_approved = user_is_leader_of(db, applicant_id, org_id) or bool(getattr(user, "is_admin", False))
        row = models.OpsLeaveRequest(
            user_id=applicant_id,
            org_id=org_id,
            leave_type=leave_type,
            start_date=start_date,
            start_period=start_period,
            end_date=end_date,
            end_period=end_period,
            reason=reason,
            emergency_contact=contact,
            status=models.LEAVE_APPROVED if self_approved else models.LEAVE_PENDING,
            approver_id=applicant_id if self_approved else None,
            approved_at=now_utc() if self_approved else None,
        )
        db.add(row)
        db.flush()
    except Exception:
        invalidate()
        raise
    invalidate()
    # 免审生效的无需再发"待审核"站内信，改为告知本组已生效（由日历/通知链自行读取）
    if not self_approved:
        _notify_new_leave(db, row, user)
    return row


def _notify_new_leave(db: Session, leave: models.OpsLeaveRequest, user: Any) -> None:
    """给审核人（组长 / 管理员）发站内信。**失败静默**，绝不影响提交。"""
    try:
        from app.modules.notify import service as notify_service

        targets: list[int] = []
        leader = approver_of(db, leave)
        if leader is not None:
            targets = [leader]
        else:
            from app.modules.user.models import SysUser

            targets = list(db.execute(select(SysUser.id).where(SysUser.is_admin.is_(True), SysUser.status == 1)).scalars().all())
        targets = [t for t in targets if t and int(t) != int(leave.user_id)]
        if not targets:
            return
        notify_service.send_inapp(
            db,
            targets,
            title="有新的休假申请待审核",
            content=f"{getattr(user, 'display_name', '') or '同事'} 提交了休假申请：{_span_text(leave)}，请及时审核。",
            link=f"/ops/leaves?leave_id={leave.id}",
            level="info",
            biz_type=NOTIFY_BIZ_TYPE,
            biz_id=int(leave.id),
        )
    except Exception as exc:  # noqa: BLE001 - 通知失败不影响业务
        logger.warning("请假提交通知发送失败（leave=%s）：%s", getattr(leave, "id", None), type(exc).__name__)


def _notify_result(db: Session, leave: models.OpsLeaveRequest, *, approved: bool, operator: Any) -> None:
    """审核结果站内信（申请人收）。**失败静默**。"""
    try:
        from app.modules.notify import service as notify_service

        operator_name = getattr(operator, "display_name", None) or getattr(operator, "username", None) or "审核人"
        if approved:
            title = "休假申请已通过"
            content = f"你提交的休假申请（{_span_text(leave)}）已由 {operator_name} 审核通过。"
            level = "info"
        else:
            title = "休假申请被驳回"
            content = f"你提交的休假申请（{_span_text(leave)}）被 {operator_name} 驳回：{leave.reject_reason or ''}"
            level = "warning"
        notify_service.send_inapp(
            db,
            [leave.user_id],
            title=title,
            content=content,
            link=f"/ops/leaves?leave_id={leave.id}",
            level=level,
            biz_type=NOTIFY_BIZ_TYPE,
            biz_id=int(leave.id),
        )
    except Exception as exc:  # noqa: BLE001 - 通知失败不影响审批
        logger.warning("请假审核通知发送失败（leave=%s）：%s", getattr(leave, "id", None), type(exc).__name__)


# ================================================================== 写：审核 / 驳回 / 撤回
def _check_approver(db: Session, leave: models.OpsLeaveRequest, operator: Any) -> None:
    """审核权限：组长审本组；本人是组长 / 无组长 → 管理员审（docs/17 §4.3）。"""
    operator_id = int(getattr(operator, "id", 0))
    is_admin = bool(getattr(operator, "is_admin", False))
    leader = approver_of(db, leave)
    if leader is not None:
        if operator_id != leader and not is_admin:
            raise forbidden("只有申请人所属组的组长或管理员可以审核")
        return
    if not is_admin:
        raise forbidden("申请人本人是组长（或所在组无组长），需由管理员审核")


def approve(db: Session, leave_id: int, operator: Any, *, comment: str | None = None) -> models.OpsLeaveRequest:
    leave = get_leave(db, leave_id)
    if leave.status != models.LEAVE_PENDING:
        raise AppError("LEAVE_STATE_INVALID", f"当前状态（{leave.status}）不可审核", 409)
    # 允许自审的例外（docs/17 §4.3）：本人是**组长**（本组审批人）或**系统管理员**时，
    # 可以审核自己的申请 —— 否则这类人的单会永久挂着没人能批。
    # 普通组员仍然不能自审。
    self_review_allowed = _may_self_review(db, leave, operator)
    if int(leave.user_id) == int(getattr(operator, "id", -1)) and not self_review_allowed:
        raise forbidden("不能审核自己提交的请假")
    _check_approver(db, leave, operator)
    leave.status = models.LEAVE_APPROVED
    leave.approver_id = int(getattr(operator, "id", 0)) or None
    leave.approved_at = now_utc()
    leave.reject_reason = (comment or "").strip()[:255] or None
    db.flush()
    invalidate()
    _notify_result(db, leave, approved=True, operator=operator)
    return leave


def _may_self_review(db: Session, leave: models.OpsLeaveRequest, operator: Any) -> bool:
    """本人能否审核自己的请假：系统管理员，或申请人所属组的组长。"""
    operator_id = int(getattr(operator, "id", 0))
    if bool(getattr(operator, "is_admin", False)):
        return True
    return user_is_leader_of(db, operator_id, getattr(leave, "org_id", None))


def reject(db: Session, leave_id: int, operator: Any, *, reason: str | None) -> models.OpsLeaveRequest:
    leave = get_leave(db, leave_id)
    if leave.status != models.LEAVE_PENDING:
        raise AppError("LEAVE_STATE_INVALID", f"当前状态（{leave.status}）不可驳回", 409)
    self_review_allowed = _may_self_review(db, leave, operator)
    if int(leave.user_id) == int(getattr(operator, "id", -1)) and not self_review_allowed:
        raise forbidden("不能驳回自己提交的请假")
    _check_approver(db, leave, operator)
    text = (reason or "").strip()
    if not text:
        raise validation_error("驳回必须填写理由")
    if len(text) > 255:
        raise validation_error("驳回理由不能超过 255 字")
    leave.status = models.LEAVE_REJECTED
    leave.approver_id = int(getattr(operator, "id", 0)) or None
    leave.approved_at = now_utc()
    leave.reject_reason = text
    db.flush()
    invalidate()
    _notify_result(db, leave, approved=False, operator=operator)
    return leave


def cancel(db: Session, leave_id: int, operator: Any) -> models.OpsLeaveRequest:
    """撤回：仅申请人本人、仅 pending（docs/17 §4.1）。"""
    leave = get_leave(db, leave_id)
    if int(leave.user_id) != int(getattr(operator, "id", 0)) and not getattr(operator, "is_admin", False):
        raise forbidden("只能撤回自己提交的请假")
    if leave.status != models.LEAVE_PENDING:
        raise AppError("LEAVE_STATE_INVALID", f"当前状态（{leave.status}）不可撤回", 409)
    leave.status = models.LEAVE_CANCELLED
    db.flush()
    invalidate()
    return leave


# ================================================================== 给日历 / 通讯录复用
def leave_rows_between(db: Session, start: date, end: date, *, statuses: Sequence[str] = ACTIVE_STATUSES):
    stmt = (
        select(models.OpsLeaveRequest)
        .where(models.OpsLeaveRequest.start_date <= end)
        .where(models.OpsLeaveRequest.end_date >= start)
        .where(models.OpsLeaveRequest.status.in_(list(statuses)))
        .order_by(models.OpsLeaveRequest.start_date.asc(), models.OpsLeaveRequest.id.asc())
    )
    return list(db.execute(stmt).scalars().all())


def purge_for_user(db: Session, user_id: int) -> int:
    """删除某人的全部请假单（**仅供单测清理**，生产不提供此能力）。"""
    result = db.execute(delete(models.OpsLeaveRequest).where(models.OpsLeaveRequest.user_id == int(user_id)))
    invalidate()
    return int(result.rowcount or 0)


__all__ = [
    "ACTIVE_STATUSES",
    "BLOCKING_STATUSES",
    "CACHE_TTL_SECONDS",
    "approve",
    "approver_of",
    "can_view",
    "cancel",
    "create_leave",
    "daily_leave_periods",
    "days_count",
    "find_overlapping",
    "get_leave",
    "invalidate",
    "is_on_leave",
    "lay_out_periods",
    "leave_rows_between",
    "list_leaves",
    "on_leave_user_ids",
    "org_leader_id",
    "pending_count",
    "period_on",
    "purge_for_user",
    "reject",
    "serialize",
    "user_is_leader_of",
    "users_map",
]
