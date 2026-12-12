"""周报自动派发（docs/27 §5.1）——`scheduler.tick()` 调用。

## 判定流程

```
读生成设置 → 算"上一次触发时刻 + 目标周次" → 是否处于可执行窗口 → 本周是否已派过 → 入队
```

**目标周次 = 触发时刻所在周（本周）**（v1.4 用户定案）：
周日 15:00 生成的是 `12-13` 所在周，即 `12-07 ~ 12-13`。

**补跑**：worker 周日 15:00 停机 → `catchup_days`（默认 2）天内恢复仍补跑，
目标周次仍按**触发时刻所在周**算（不是当前时间所在周），否则会整整错开 7 天。

**去重**：`system_config` 键 `report.weekly.enqueued:<周次周一>`，与时间配置**解耦**——
管理员改星期几只会影响"未来还没派过的周次"，不会让同一周重复生成。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.modules.report import config_service
from app.modules.report.models import JOB_TYPE_WEEKLY, TRIGGER_CRON

logger = get_logger(__name__)

DEDUP_PREFIX = "report.weekly.enqueued:"


def dedup_key(week_start: date) -> str:
    return f"{DEDUP_PREFIX}{week_start.isoformat()}"


def already_enqueued(db: Session, week_start: date) -> dict[str, Any] | None:
    try:
        from app.modules.audit.router import get_config

        raw = get_config(db, dedup_key(week_start))
    except Exception:  # noqa: BLE001
        return None
    if isinstance(raw, dict):
        return raw
    if raw:
        return {"raw": raw}
    return None


def mark_enqueued(db: Session, week_start: date, payload: dict[str, Any]) -> None:
    try:
        from app.modules.audit.router import set_config

        set_config(db, dedup_key(week_start), payload, description=f"周报自动生成去重标记：{week_start}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("周报去重标记写入失败（%s），本周可能重复派发：%s", week_start, exc)


def should_enqueue(db: Session, now: datetime | None = None, schedule: config_service.ReportSchedule | None = None) -> tuple[bool, date, str]:
    """是否该派发。返回 `(是否, 目标周次周一, 原因)`。**只判定，不写库**。"""
    now = now or now_utc()
    sched = schedule or config_service.load_schedule(db)
    due, week_start, ready = config_service.due_window(sched, now)
    if not ready:
        return False, week_start, f"未到触发窗口（下次 {due.strftime('%Y-%m-%d %H:%M')}）"
    if already_enqueued(db, week_start):
        return False, week_start, f"本周已派发过（{dedup_key(week_start)}）"
    return True, week_start, "ok"


def enqueue_weekly(
    db: Session,
    *,
    now: datetime | None = None,
    schedule: config_service.ReportSchedule | None = None,
    trigger: str = TRIGGER_CRON,
    created_by: int | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    """派发一批周报。返回批次信息；不需要派发时返回 `None`。

    `force=True`（CLI `--force`）跳过"已派过"检查。
    """
    from datetime import timedelta

    from app.modules.report.queue_service import enqueue_batch
    from app.modules.report.service import report_owner_ids

    now = now or now_utc()
    sched = schedule or config_service.load_schedule(db)
    due, week_start, ready = config_service.due_window(sched, now)
    if not ready:
        logger.debug("周报未到触发窗口（%s）：%s", sched.cron_label, due)
        return None
    if not force and already_enqueued(db, week_start):
        logger.debug("周报本周已派发过：%s", week_start)
        return None
    week_end = week_start + timedelta(days=6)

    owners = report_owner_ids(db)
    snapshot = sched.as_dict()
    snapshot["due_at"] = due.strftime("%Y-%m-%d %H:%M")
    snapshot["week"] = week_start.isoformat()
    job, created = enqueue_batch(
        db,
        user_ids=owners,
        period_start=week_start,
        period_end=week_end,
        trigger=trigger,
        created_by=created_by,
        job_type=JOB_TYPE_WEEKLY,
        schedule_snapshot=snapshot,
        force=False,
    )
    mark_enqueued(
        db,
        week_start,
        {"job_id": job.id, "at": as_iso(now), "count": created, "dow": sched.dow, "time": sched.time_text},
    )
    db.commit()
    logger.info(
        "周报已派发：周次 %s ~ %s，%s 人入队（job=%s，%s）",
        week_start,
        week_end,
        created,
        job.id,
        sched.cron_label,
    )
    return {
        "job_id": job.id,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "total": created,
        "owners": len(owners),
    }


def enqueue_week(
    db: Session,
    week_start: date,
    *,
    user_ids: list[int] | None = None,
    trigger: str = "cli",
    created_by: int | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """命令行 / 管理员补派某周（CLI `report-enqueue` 与 `POST /reports/jobs` 共用）。"""
    from datetime import timedelta

    from app.modules.report.queue_service import enqueue_batch
    from app.modules.report.service import report_owner_ids

    week_end = week_start + timedelta(days=6)
    owners = list(user_ids) if user_ids else report_owner_ids(db)
    if dry_run:
        return {"dry_run": True, "week_start": week_start.isoformat(), "week_end": week_end.isoformat(), "count": len(owners), "user_ids": owners}
    if not force and already_enqueued(db, week_start):
        existing = already_enqueued(db, week_start) or {}
        # 已经有一批：仍允许对"缺失的人"补派（这才是管理员补跑的真实需求）
        from app.modules.report.queue_service import find_report

        missing = [uid for uid in owners if find_report(db, user_id=uid, period_start=week_start) is None]
        if not missing:
            return {
                "skipped": True,
                "reason": "本周已全部派发",
                "week_start": week_start.isoformat(),
                "existing_job_id": existing.get("job_id"),
            }
        owners = missing

    sched = config_service.load_schedule(db)
    job, created = enqueue_batch(
        db,
        user_ids=owners,
        period_start=week_start,
        period_end=week_end,
        trigger=trigger,
        created_by=created_by,
        schedule_snapshot={**sched.as_dict(), "manual_week": week_start.isoformat()},
        force=force,
    )
    mark_enqueued(db, week_start, {"job_id": job.id, "at": as_iso(now_utc()), "count": created, "manual": True})
    db.commit()
    return {
        "job_id": job.id,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "total": created,
        "owners": len(owners),
    }


__all__ = [
    "should_enqueue",
    "enqueue_weekly",
    "enqueue_week",
    "already_enqueued",
    "mark_enqueued",
    "dedup_key",
    "DEDUP_PREFIX",
]
