"""调度器（docs/05 §5）。

每个 tick（`settings.SCHEDULER_TICK_SECONDS`）：
1. 抢 MySQL 分布式锁 `GET_LOCK('dsj:scheduler', 5)`（非 MySQL 跳过）→ 多实例只允许一个调度循环；
2. 扫 `inspect_plan(enabled=1, next_run_at <= now)` → 建 queued `inspect_job` → croniter 计算 `next_run_at`；
3. 写心跳 `scheduler`。

主体逻辑复用 `app.modules.inspect.service.schedule_due_plans`（同资源已有排队任务时跳过、连续失败退避、
错峰 jitter、停机只补最近一次），本模块只负责"锁 + 事务 + 心跳 + 循环"。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.db.session import SessionLocal
from app.modules.inspect import service as inspect_service
from app.worker import heartbeat, release_lock, runtime, try_lock

logger = get_logger(__name__)

LOCK_KEY = "dsj:scheduler"


def tick(db: Session, *, now: datetime | None = None, use_lock: bool = True) -> dict[str, Any]:
    """执行一次调度 tick。返回 `{locked, scanned, enqueued, skipped, advanced, error}`。"""
    now = now or now_utc()
    result: dict[str, Any] = {"locked": False, "scanned": 0, "enqueued": 0, "skipped": 0, "advanced": 0, "error": None}
    locked = try_lock(db, LOCK_KEY, 5) if use_lock else True
    result["locked"] = bool(locked)
    if not locked:
        heartbeat(db, "scheduler", status="degraded", detail={"reason": "lock held by another instance"})
        try:
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
        return result
    try:
        stats = inspect_service.schedule_due_plans(db, now=now)
        result.update({k: int(stats.get(k) or 0) for k in ("scanned", "enqueued", "skipped", "advanced")})
        # 每日 00:05 后补固化昨日日聚合（防止跨日边界误差，docs/05 §3.2）
        finalized = _finalize_previous_day(db, now)
        if finalized is not None:
            result["finalized"] = finalized
        # 周报自动派发（docs/25 §5.1）：到点（默认每周日 15:00，可配）把当周周报放进队列。
        # 与上面的日固化同构：都是"按时间判断 + 用 system_config 标记防重复"。
        weekly = _enqueue_weekly_reports(db, now)
        if weekly is not None:
            result["weekly_report"] = weekly
        heartbeat(db, "scheduler", status="ok", detail={**result, "at": as_iso(now)})
        db.commit()
    except Exception as exc:  # noqa: BLE001 - 调度异常不能退出循环
        db.rollback()
        result["error"] = f"{type(exc).__name__}: {exc}"[:500]
        logger.exception("调度 tick 失败")
        try:
            heartbeat(db, "scheduler", status="error", error=result["error"])
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
    finally:
        if use_lock:
            release_lock(db, LOCK_KEY)
    return result


def _finalize_previous_day(db: Session, now: datetime) -> dict[str, int] | None:
    """每天 >= 00:05（本地时间）固化昨日聚合；用 sys_heartbeat.detail 记"今日已固化"，避免重复扫描。"""
    try:
        from app.core.timeutil import local_date_of, to_local, today_local

        local = to_local(now)
        if (local.hour, local.minute) < (0, 5):
            return None
        yday = today_local() - timedelta(days=1)
        stamp = f"finalized:{yday.isoformat()}"
        from sqlalchemy import select

        from app.modules.alert.models import SysHeartbeat

        row = db.execute(select(SysHeartbeat).where(SysHeartbeat.name == "retention")).scalars().first()
        if row is not None and (row.detail_json or {}).get("last_finalize_date") == yday.isoformat():
            return None
        result = inspect_service.finalize_day(db, yday)
        try:
            from app.modules.alert.service import beat

            beat(db, "daily_finalize", status="ok", detail={stamp: True, "last_finalize_date": yday.isoformat(), **result})
        except Exception:  # noqa: BLE001
            pass
        return result
    except Exception as exc:  # noqa: BLE001
        logger.debug("日聚合固化跳过：%s", type(exc).__name__)
        return None


def _enqueue_weekly_reports(db: Session, now: datetime) -> dict[str, Any] | None:
    """到点把当周周报放进队列（docs/25 §5.1）。

    - 判定全在 `report.dispatch.should_enqueue/enqueue_weekly`（**唯一时间口径**在 `report.config_service`）；
    - 这里只做"吞异常 + 不阻断调度"：周报派发失败不能影响巡检计划推进。
    """
    try:
        from app.modules.report.dispatch import enqueue_weekly

        return enqueue_weekly(db, now=now)
    except Exception as exc:  # noqa: BLE001 - 周报派发失败不能挂掉调度
        logger.exception("周报自动派发失败：%s", exc)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


def run_forever(rt=runtime) -> None:
    """调度循环（线程目标）。可被 `rt.stopping` 打断。"""
    logger.info("scheduler 启动（instance=%s, tick=%ss）", rt.instance, rt.tick_seconds)
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            stats = tick(db)
            rt.stats["scheduler"] = stats
            if stats.get("enqueued"):
                logger.info("调度入队 %s 个巡检任务", stats["enqueued"])
        except Exception as exc:  # noqa: BLE001
            logger.exception("scheduler 循环异常：%s", exc)
            db.rollback()
        finally:
            db.close()
        if rt.wait(rt.tick_seconds):
            break
    logger.info("scheduler 已退出")
