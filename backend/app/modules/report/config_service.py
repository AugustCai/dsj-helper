"""周报生成设置（docs/27 §4.6 / §5.1 / §5.1.1）——**唯一时间口径**。

存储用 `system_config`（键 `report.schedule.*`），不新建表：就几个标量，`audit` 模块已有
`get_config/set_config` 与审计，单独建表反而要再造一套读写。

## 关键口径（v1.4 用户定案）

- **目标周次 = 触发时刻所在周（本周）**：12-13（周日）15:00 生成 → `12-07 ~ 12-13` 的周报；
- **默认**：每周日 15:00；
- **补跑**：触发时刻没跑（worker 停机）→ `catchup_days` 天内恢复仍补跑，且**目标周次按触发时刻所在周算**，
  不能用"当前时间所在周"（否则周一 10:00 恢复时会把要多补的那一周错算成下一周，整整错开 7 天）。

所有"下次什么时候跑 / 跑哪一周"的展示（前端灰字、设置页影响预览、CLI）都调本模块，
**禁止任何地方自己算星期几**。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import local_tz, to_local

logger = get_logger(__name__)

# ---- system_config 键 ----
KEY_DOW = "report.schedule.dow"
KEY_TIME = "report.schedule.time"
KEY_CATCHUP = "report.schedule.catchup_days"
KEY_EMPTY_REPORT = "report.schedule.empty_report"
KEY_NOTIFY_SELF = "report.schedule.notify_self"
KEY_REQUIRE_STAR = "report.schedule.require_star_sections"

_DOW_ZH = ["一", "二", "三", "四", "五", "六", "日"]
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

# ---- 出厂默认 ----
DEFAULT_DOW = 6  # 周日（Python weekday(): 周一=0 … 周日=6）
DEFAULT_HOUR = 15
DEFAULT_MINUTE = 0
DEFAULT_CATCHUP_DAYS = 2
MAX_CATCHUP_DAYS = 7

# 周报要覆盖「本周」，在周一~周四生成会缺当周剩余天数（只提示、不硬拦）
COMPLETENESS_WARN_DOW = 4


@dataclass(frozen=True)
class ReportSchedule:
    dow: int = DEFAULT_DOW
    hour: int = DEFAULT_HOUR
    minute: int = DEFAULT_MINUTE
    catchup_days: int = DEFAULT_CATCHUP_DAYS
    empty_report: bool = False
    notify_self: bool = False
    require_star_sections: bool = False

    @property
    def cron_label(self) -> str:
        """`每周日 15:00`"""
        return f"每周{_DOW_ZH[self.dow]} {self.hour:02d}:{self.minute:02d}"

    @property
    def time_text(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"

    @property
    def week_completeness_warn(self) -> bool:
        """`dow < 4`（周一~周四）时为 True：本周口径的周报会缺当周剩余天数。"""
        return self.dow < COMPLETENESS_WARN_DOW

    def as_dict(self) -> dict[str, Any]:
        return {
            "dow": self.dow,
            "time": self.time_text,
            "catchup_days": self.catchup_days,
            "empty_report": self.empty_report,
            "notify_self": self.notify_self,
            "require_star_sections": self.require_star_sections,
            "cron_label": self.cron_label,
            "week_rule": "current",
            "week_completeness_warn": self.week_completeness_warn,
        }


# ====================================================================== 读写
def _get(db: Session, key: str) -> Any:
    try:
        from app.modules.audit.router import get_config

        return get_config(db, key)
    except Exception:  # noqa: BLE001 - 配置表缺失时用默认值
        return None


def _coerce_int(raw: Any, default: int, lo: int, hi: int) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return val if lo <= val <= hi else default


def _coerce_bool(raw: Any, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _parse_time(raw: Any) -> tuple[int, int] | None:
    if not isinstance(raw, str):
        return None
    m = _TIME_RE.match(raw.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def load_schedule(db: Session) -> ReportSchedule:
    """读取生成设置。**逐项校验**：任何一项非法/缺失 → 回落到该项默认值 + WARN，
    绝不让一条脏配置把周报调度整个打挂（与 `task_reminder.reminder_days()` 同一防御口径）。
    """
    dow = _coerce_int(_get(db, KEY_DOW), DEFAULT_DOW, 0, 6)
    parsed = _parse_time(_get(db, KEY_TIME))
    hour, minute = parsed if parsed else (DEFAULT_HOUR, DEFAULT_MINUTE)
    catchup = _coerce_int(_get(db, KEY_CATCHUP), DEFAULT_CATCHUP_DAYS, 0, MAX_CATCHUP_DAYS)
    return ReportSchedule(
        dow=dow,
        hour=hour,
        minute=minute,
        catchup_days=catchup,
        empty_report=_coerce_bool(_get(db, KEY_EMPTY_REPORT), False),
        notify_self=_coerce_bool(_get(db, KEY_NOTIFY_SELF), False),
        require_star_sections=_coerce_bool(_get(db, KEY_REQUIRE_STAR), False),
    )


def save_schedule(db: Session, incoming: ReportSchedule, *, user_id: int | None = None) -> ReportSchedule:
    """写入生成设置（调用方负责 commit）。"""
    from app.modules.audit.router import set_config

    set_config(db, KEY_DOW, incoming.dow, description="周报自动生成：星期几（0=周一 … 6=周日）", user_id=user_id)
    set_config(db, KEY_TIME, incoming.time_text, description="周报自动生成：时刻 HH:MM（北京时间）", user_id=user_id)
    set_config(db, KEY_CATCHUP, incoming.catchup_days, description="周报错过触发的补跑窗口（天）", user_id=user_id)
    set_config(db, KEY_EMPTY_REPORT, incoming.empty_report, description="周报：无任务是否也生成空周报", user_id=user_id)
    set_config(db, KEY_NOTIFY_SELF, incoming.notify_self, description="周报：生成后是否给本人发站内信", user_id=user_id)
    set_config(db, KEY_REQUIRE_STAR, incoming.require_star_sections, description="周报：*必填章节未填时是否禁止保存", user_id=user_id)
    return incoming


def validate_payload(payload: dict[str, Any], base: ReportSchedule) -> tuple[ReportSchedule, list[dict[str, str]]]:
    """校验前端提交的生成设置，返回 (新设置, 错误列表)。错误不抛异常，由路由层转 422。"""
    errors: list[dict[str, str]] = []
    dow = base.dow
    hour, minute = base.hour, base.minute
    catchup = base.catchup_days

    if "dow" in payload and payload["dow"] is not None:
        raw = payload["dow"]
        if isinstance(raw, bool) or not isinstance(raw, int) or not (0 <= raw <= 6):
            errors.append({"field": "dow", "message": "星期几必须是 0~6 的整数（0=周一 … 6=周日）"})
        else:
            dow = raw

    if "time" in payload and payload["time"] is not None:
        parsed = _parse_time(payload["time"])
        if parsed is None:
            errors.append({"field": "time", "message": "时刻格式必须是 HH:MM（00:00 ~ 23:59）"})
        else:
            hour, minute = parsed

    if "catchup_days" in payload and payload["catchup_days"] is not None:
        raw = payload["catchup_days"]
        if isinstance(raw, bool) or not isinstance(raw, int) or not (0 <= raw <= MAX_CATCHUP_DAYS):
            errors.append({"field": "catchup_days", "message": f"补跑窗口必须是 0~{MAX_CATCHUP_DAYS} 的整数（天）"})
        else:
            catchup = raw

    def _flag(name: str, current: bool) -> bool:
        if name in payload and payload[name] is not None:
            return _coerce_bool(payload[name], current)
        return current

    merged = ReportSchedule(
        dow=dow,
        hour=hour,
        minute=minute,
        catchup_days=catchup,
        empty_report=_flag("empty_report", base.empty_report),
        notify_self=_flag("notify_self", base.notify_self),
        require_star_sections=_flag("require_star_sections", base.require_star_sections),
    )
    return merged, errors


# ====================================================================== 时间推导
def _local_dt(d: date, *, hour: int, minute: int) -> datetime:
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=local_tz())


def trigger_point(local: datetime, schedule: ReportSchedule) -> tuple[datetime, date]:
    """返回 `(本地时区 aware)` 的 **(上一个触发时刻, 该触发对应的目标周次周一)**。

    - ① 取 `local` 之前最近的一个「星期 `schedule.dow` 的 `hh:mm`」（含今天，向前回退 0~6 天）；
    - ② `week_start` = **该触发时刻所在周**的周一 ← 触发落在哪一周，就写哪一周的周报（v1.4）；
    - ③ `next_run_at` = ① + 7 天。

    ⚠️ 第②步必须按「触发时刻」算，不能用 `local` 算：
       补跑期间（周日 15:00 停机、周一 10:00 恢复）`local` 已在下一周，
       若用 `local` 算就会把"要多补的那一周"错成下一周 → 周报内容与服务对象整整错开 7 天。
    """
    delta = (local.weekday() - schedule.dow) % 7
    due_date = local.date() - timedelta(days=delta)
    due = _local_dt(due_date, hour=schedule.hour, minute=schedule.minute)
    if due > local:  # 今天就是 dow 但还没到点 → 退一周
        due -= timedelta(days=7)
    week_start = due.date() - timedelta(days=due.weekday())
    return due, week_start


def next_run(schedule: ReportSchedule, now_utc: datetime) -> tuple[datetime, date, date]:
    """`(下次触发时刻[本地], 目标周次开始, 目标周次结束)`。

    下次触发 = 上一个触发 + 7 天：若"上一个触发"仍在补跑窗口内且还没派过，
    严格说"下一次真正会跑"就是这个补跑时刻；这里统一给出**未来的触发时刻**（展示用），
    而在 `due_window()` 里单独判断"现在是否处于可补跑窗口"。
    """
    local = to_local(now_utc)
    due, week_start = trigger_point(local, schedule)
    nxt = due + timedelta(days=7)
    week_start = week_start + timedelta(days=7)
    return nxt, week_start, week_start + timedelta(days=6)


def due_window(schedule: ReportSchedule, now_utc: datetime) -> tuple[datetime, date, bool]:
    """判断"现在是否处于某次触发的可执行窗口"。

    返回 `(触发时刻[本地], 目标周次周一, 是否可执行)`。
    可执行 = `due <= local` 且 `local - due <= catchup_days 天`（`catchup_days=0` 时必须当天）。
    是否**已经派过**由调用方用 `system_config` 去重键判断。
    """
    local = to_local(now_utc)
    due, week_start = trigger_point(local, schedule)
    if local < due:
        return due, week_start, False
    # 按**自然日差**算窗口（不能用 timedelta.days：due=12-13 15:00、local=12-19 09:00 时
    # timedelta.days 只有 5，会把"快到下一次触发"的日子误判成可补跑）
    day_gap = (local.date() - due.date()).days
    if schedule.catchup_days <= 0:
        ok = day_gap == 0
    else:
        ok = day_gap <= schedule.catchup_days
    return due, week_start, ok


def trigger_hint(schedule: ReportSchedule, now_utc: datetime) -> str:
    """人话版当前状态，写进批次 / 日志：`每周日 15:00（本次目标周 12-07 ~ 12-13）`。"""
    due, week_start, ready = due_window(schedule, now_utc)
    tail = "待派发" if ready else "未到触发时间"
    return (
        f"{schedule.cron_label}（本次触发 {due.strftime('%Y-%m-%d %H:%M')}，"
        f"目标周 {week_start.month:02d}-{week_start.day:02d} ~ "
        f"{(week_start + timedelta(days=6)).month:02d}-{(week_start + timedelta(days=6)).day:02d}，{tail}）"
    )


def with_overrides(base: ReportSchedule, **kwargs: Any) -> ReportSchedule:
    """构造一个"候选设置"用于前端的 config/preview（不落库）。"""
    return replace(base, **kwargs)


__all__ = [
    "ReportSchedule",
    "load_schedule",
    "save_schedule",
    "validate_payload",
    "trigger_point",
    "next_run",
    "due_window",
    "trigger_hint",
    "with_overrides",
    "DEFAULT_DOW",
    "DEFAULT_HOUR",
    "DEFAULT_MINUTE",
    "DEFAULT_CATCHUP_DAYS",
    "MAX_CATCHUP_DAYS",
]
