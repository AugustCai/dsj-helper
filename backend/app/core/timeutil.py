"""时间工具：DB 统一存 UTC naive；业务自然日按 Asia/Shanghai 计算。"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from app.core.config import settings


def now_utc() -> datetime:
    """当前 UTC 时间（naive，存库用）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def as_iso(dt: datetime | None) -> str | None:
    """naive UTC -> ISO8601 带 Z。"""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def local_tz() -> ZoneInfo:
    return ZoneInfo(settings.APP_TIMEZONE)


def to_local(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc).astimezone(local_tz())


def today_local() -> date:
    return to_local(now_utc()).date()


def local_day_start_utc(d: date) -> datetime:
    """某业务日的 00:00:00（按 APP_TIMEZONE）对应的 UTC naive。"""
    local_dt = datetime(d.year, d.month, d.day, tzinfo=local_tz())
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)


def local_date_of(dt_utc: datetime | None) -> date | None:
    if dt_utc is None:
        return None
    return to_local(dt_utc).date()


def humanize_since(dt_utc: datetime | None, now: datetime | None = None) -> str:
    """'2 分钟前' 这类描述（后端偶尔需要，主展示在前端）。"""
    if dt_utc is None:
        return "从未"
    now = now or now_utc()
    seconds = int((now - dt_utc).total_seconds())
    if seconds < 0:
        return "刚刚"
    if seconds < 60:
        return f"{seconds} 秒前"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟前"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} 小时前"
    return f"{hours // 24} 天前"
