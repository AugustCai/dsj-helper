"""定时备份策略（docs/29 §4.3）。

**存 `system_config`，不新建表**：就几个标量，`report/schedule` 已有先例
（详见 `app/modules/report/config_service.py` 开头的取舍说明）。

⚠️ **唯一时间口径**：`next_run_at()` 与 `due_window()` 都在这里实现，
前端 / CLI / worker **一律调它，禁止各自算星期几或日期**。
docs/27 踩过的坑：用"当前时间所在周"去推"触发时刻所在周"会整整差 7 天，
补跑时整批错位——同类的日期推断必须收口在一个函数里。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import local_tz, now_utc

logger = get_logger(__name__)

# ---- system_config 键 ----
KEY_ENABLED = "backup.schedule.enabled"
KEY_FREQ = "backup.schedule.freq"
KEY_TIME = "backup.schedule.time"
KEY_DOW = "backup.schedule.dow"
KEY_DOM = "backup.schedule.dom"
KEY_KEEP = "backup.schedule.keep"
KEY_CATCHUP_HOURS = "backup.schedule.catchup_hours"
# 防重复入队的"上次执行"标记（与周报 `report.schedule.*` 的 last_run 同构）
KEY_LAST_RUN = "backup.schedule.last_run"

# ---- 出厂默认 ----
DEFAULT_ENABLED = False  # **默认关闭**：升级后不凭空开始占磁盘，管理员确认后自行开启
DEFAULT_FREQ = "daily"
DEFAULT_TIME_TEXT = "02:00"
DEFAULT_DOW = 0  # 周一（Python weekday(): 周一=0 … 周日=6）
DEFAULT_DOM = 1
DEFAULT_KEEP = 10
DEFAULT_CATCHUP_HOURS = 24
MAX_CATCHUP_HOURS = 168  # 7 天

FREQS = ("daily", "weekly", "monthly")
_FREQ_ZH = {"daily": "每天", "weekly": "每周", "monthly": "每月"}
_DOW_ZH = ["一", "二", "三", "四", "五", "六", "日"]
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

# ⚠️ 「每月几号」上限 **28**：选 29/30/31 会在 2 月（甚至小月）永远不触发，
#    表现为"设置了每月备份却两个月没备过"，现场极难排查。宁可限制也要保证一定能跑。
MAX_DOM = 28


@dataclass(frozen=True)
class BackupSchedule:
    enabled: bool = DEFAULT_ENABLED
    freq: str = DEFAULT_FREQ
    hour: int = 2
    minute: int = 0
    dow: int = DEFAULT_DOW
    dom: int = DEFAULT_DOM
    keep: int = DEFAULT_KEEP
    catchup_hours: int = DEFAULT_CATCHUP_HOURS

    @property
    def time_text(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"

    @property
    def cron_label(self) -> str:
        """给人看的一句话：`每天 02:00` / `每周一 02:00` / `每月 1 日 02:00`。"""
        if self.freq == "weekly":
            return f"每周{_DOW_ZH[self.dow]} {self.time_text}"
        if self.freq == "monthly":
            return f"每月 {self.dom} 日 {self.time_text}"
        return f"每天 {self.time_text}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "freq": self.freq,
            "freq_label": _FREQ_ZH.get(self.freq, self.freq),
            "time": self.time_text,
            "dow": self.dow,
            "dom": self.dom,
            "keep": self.keep,
            "catchup_hours": self.catchup_hours,
            "cron_label": self.cron_label,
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


def _parse_time(text: Any) -> tuple[int, int] | None:
    raw = str(text or "").strip()
    m = _TIME_RE.match(raw)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def load_schedule(db: Session) -> BackupSchedule:
    """读当前策略。**任何非法值都安静回落默认**（脏配置不能让定时备份整个失效）。"""
    freq = str(_get(db, KEY_FREQ) or DEFAULT_FREQ).strip().lower()
    if freq not in FREQS:
        freq = DEFAULT_FREQ
    parsed = _parse_time(_get(db, KEY_TIME))
    hour, minute = parsed if parsed else (2, 0)
    return BackupSchedule(
        enabled=_coerce_bool(_get(db, KEY_ENABLED), DEFAULT_ENABLED),
        freq=freq,
        hour=hour,
        minute=minute,
        dow=_coerce_int(_get(db, KEY_DOW), DEFAULT_DOW, 0, 6),
        dom=_coerce_int(_get(db, KEY_DOM), DEFAULT_DOM, 1, MAX_DOM),
        keep=_coerce_int(_get(db, KEY_KEEP), DEFAULT_KEEP, 1, 100),
        catchup_hours=_coerce_int(_get(db, KEY_CATCHUP_HOURS), DEFAULT_CATCHUP_HOURS, 1, MAX_CATCHUP_HOURS),
    )


def save_schedule(db: Session, payload: dict[str, Any], *, user_id: int | None = None) -> BackupSchedule:
    """写入策略（**不 commit**，由调用方与审计同事务提交）。"""
    from app.modules.audit.router import set_config

    cur = load_schedule(db)
    freq = str(payload.get("freq") or cur.freq).strip().lower()
    if freq not in FREQS:
        raise ValueError("freq 必须是 daily / weekly / monthly")
    time_text = str(payload.get("time") or cur.time_text).strip()
    parsed = _parse_time(time_text)
    if parsed is None:
        raise ValueError("time 必须是 HH:MM（00:00–23:59）")
    dow = _coerce_int(payload.get("dow", cur.dow), cur.dow, 0, 6)
    dom = _coerce_int(payload.get("dom", cur.dom), cur.dom, 1, MAX_DOM)
    if "dom" in payload:
        try:
            raw_dom = int(payload["dom"])
        except (TypeError, ValueError):
            raise ValueError("dom 必须是 1–28 的整数") from None
        if not 1 <= raw_dom <= MAX_DOM:
            raise ValueError(f"每月几号必须在 1–{MAX_DOM} 之间（超过 {MAX_DOM} 在某些月份不会触发）")
        dom = raw_dom
    keep = _coerce_int(payload.get("keep", cur.keep), cur.keep, 1, 100)
    catchup = _coerce_int(
        payload.get("catchup_hours", cur.catchup_hours), cur.catchup_hours, 1, MAX_CATCHUP_HOURS
    )
    enabled = _coerce_bool(payload.get("enabled", cur.enabled), cur.enabled)

    values = {
        KEY_ENABLED: enabled,
        KEY_FREQ: freq,
        KEY_TIME: f"{parsed[0]:02d}:{parsed[1]:02d}",
        KEY_DOW: dow,
        KEY_DOM: dom,
        KEY_KEEP: keep,
        KEY_CATCHUP_HOURS: catchup,
    }
    for key, val in values.items():
        set_config(db, key, val, user_id=user_id)

    # 首次开启时写一条 last_run 基线：否则 worker 会把"本周期内已过去的那次"当成漏跑，
    # 用户下午一开启就会立刻补跑一次（本意是"从现在起每天 02:00 跑"）。
    newly_enabled = enabled and not cur.enabled
    if newly_enabled and last_run_at(db) is None:
        mark_last_run(db)

    return load_schedule(db)


def mark_last_run(db: Session, when: datetime | None = None) -> None:
    """记下"这一轮已经入队过"，防止 30s tick 重复入队。**不 commit**。"""
    from app.modules.audit.router import set_config

    set_config(db, KEY_LAST_RUN, _iso(when or now_utc()))


def last_run_at(db: Session) -> datetime | None:
    raw = _get(db, KEY_LAST_RUN)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def _iso(dt: datetime) -> str:
    return dt.replace(tzinfo=None).isoformat(timespec="seconds")


# ====================================================================== 时间计算（唯一口径）
def _local_candidate(cfg: BackupSchedule, day: date) -> datetime:
    """把 `day` + `time` 组合成**本地时区**的 datetime。"""
    return datetime.combine(day, time(cfg.hour, cfg.minute), tzinfo=local_tz())


def next_run_at(cfg: BackupSchedule, now: datetime | None = None) -> datetime | None:
    """下一次执行时刻（**本地时区**）。未启用时返回 `None`。

    规则：
    - daily  ：今天的时间点；已过则明天；
    - weekly ：下（含今天）一个指定星期几的时间点；
    - monthly：下（含本月）一个指定日的时间点；当月该日已过则下月。
    """
    if not cfg.enabled:
        return None
    now_local = (now or now_utc()).astimezone(local_tz())
    today = now_local.date()

    if cfg.freq == "daily":
        cand = _local_candidate(cfg, today)
        return cand if cand > now_local else _local_candidate(cfg, today + timedelta(days=1))

    if cfg.freq == "weekly":
        delta = (cfg.dow - today.weekday()) % 7
        cand = _local_candidate(cfg, today + timedelta(days=delta))
        return cand if cand > now_local else _local_candidate(cfg, today + timedelta(days=delta + 7))

    # monthly：dom 已被限制在 1–28，所有月份都一定存在该日
    cand = _local_candidate(cfg, today.replace(day=cfg.dom))
    if cand > now_local:
        return cand
    year, month = today.year, today.month
    if month == 12:
        year, month = year + 1, 1
    else:
        month += 1
    return _local_candidate(cfg, date(year, month, cfg.dom))


def due_window(
    cfg: BackupSchedule,
    now: datetime | None = None,
    *,
    last_run: datetime | None = None,
    never_ran: bool = False,
) -> dict[str, Any]:
    """当前这一轮是否"到点该入队"。

    与周报派发的判定同构（`report.dispatch`）：
    - `due_at`：本周期内**最近一次已经过去**的计划时刻；
    - 若 `now - due_at <= catchup_hours` → `ready=True`（含补跑窗口）；
    - 已入队过（`last_run >= due_at`）→ `already_done=True`。

    `last_run` 由调用方从库里读出后传入（**纯函数、无隐式状态**，便于测试与并发安全）。

    `never_ran=True`（刚开启定时、从未跑过）：**不在当天补跑"历史漏掉的空窗"**，
    只从**下一次计划时刻**开始。否则用户一开启，系统会立刻认为自己漏跑了昨天那次
    （进而在业务高峰补一次备份），而用户的本意是"从现在起每天 02:00 跑"。

    返回 `{due_at, next_at, ready, already_done, catchup_hours}`。
    """
    now_local = (now or now_utc()).astimezone(local_tz())
    if not cfg.enabled:
        return {
            "due_at": None,
            "next_at": None,
            "ready": False,
            "already_done": False,
            "catchup_hours": cfg.catchup_hours,
        }

    nxt = next_run_at(cfg, now_local)
    due = _current_period_due(cfg, now_local, nxt)

    if never_ran and last_run is None:
        # 首次开启：把"已跑过"标记视为刚补过，等下一个自然时刻
        return {
            "due_at": due,
            "next_at": nxt,
            "ready": False,
            "already_done": False,
            "catchup_hours": cfg.catchup_hours,
            "first_activation": True,
        }

    already_done = last_run is not None and last_run >= due
    window_ok = now_local >= due and (now_local - due) <= timedelta(hours=cfg.catchup_hours)
    return {
        "due_at": due,
        "next_at": nxt,
        "ready": bool(window_ok and not already_done),
        "already_done": already_done,
        "catchup_hours": cfg.catchup_hours,
    }


def _current_period_due(cfg: BackupSchedule, now_local: datetime, nxt: datetime) -> datetime:
    """当前这一轮「最近一次已经过去」的计划时刻。

    ⚠️ 直接 `nxt - 一个周期` 是**错的**：本轮时间点还没到时（每天 02:00、现在是 01:00），
    `next_run_at` 返回**今天** 02:00，减一天得到**昨天** 02:00；若昨天那次没跑过
    （刚开启定时、或 last_run 为空），就会在同一刻被判成"该补跑了"，
    于是凌晨 1 点跑一次、2 点又跑一次 —— 多跑一次备份虽然不致命，但不是用户设定的语义。

    正确做法：**独立地算出本周期已过去的那个时刻**，不依赖 next 的方向。
    """
    if cfg.freq == "daily":
        cand = now_local.replace(hour=cfg.hour, minute=cfg.minute, second=0, microsecond=0)
        return cand if cand <= now_local else cand - timedelta(days=1)

    if cfg.freq == "weekly":
        # 本周（或上周）的 dow 那天的时间点
        delta = (now_local.weekday() - cfg.dow) % 7
        cand = (now_local - timedelta(days=delta)).replace(
            hour=cfg.hour, minute=cfg.minute, second=0, microsecond=0
        )
        return cand if cand <= now_local else cand - timedelta(days=7)

    # monthly：本月的 dom；本月该日还没到就用上月
    this_month = _local_candidate(cfg, now_local.date().replace(day=cfg.dom))
    if this_month <= now_local:
        return this_month
    return _prev_month_point(this_month, cfg.dom)


def _prev_month_point(point: datetime, dom: int) -> datetime:
    year, month = point.year, point.month
    if month == 1:
        year, month = year - 1, 12
    else:
        month -= 1
    return _local_candidate(
        BackupSchedule(hour=point.hour, minute=point.minute, dom=dom), date(year, month, dom)
    )


def last_run_local(db: Session) -> datetime | None:
    """把库里存的 `last_run`（无 tzinfo 的本地时间串）还原为**本地时区 aware**，供 `due_window` 比较。"""
    raw = last_run_at(db)
    if raw is None:
        return None
    return raw.replace(tzinfo=local_tz()) if raw.tzinfo is None else raw.astimezone(local_tz())
