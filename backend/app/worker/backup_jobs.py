"""数据库备份 worker 线程（docs/29 §5.4）。

与 `report_jobs` 同构：
- 每 `BACKUP_POLL_SECONDS`（默认 5s）`claim_one()` 取一条 queued 备份并执行；
- **全局并发 1**（`claim_one` 内部已保证：已有 running 就返回 None）；
- 单条失败只写 `error_msg`，**不退出线程**；
- 随 `rt.stopping` 退出，退出时把 running 还给队列（重启后立刻继续）。

⚠️ **与 report_jobs 的唯一区别**：卡死回收是**判 failed 而不是重新排队**。
半截 dump 没有意义，重排会让"备份一直失败"被状态掩盖（见 `service.requeue_stale`）。
"""
from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.modules.backup import service
from app.worker import heartbeat, runtime

logger = get_logger(__name__)

DEFAULT_POLL_SECONDS = 5.0


def poll_seconds() -> float:
    return max(1.0, float(getattr(settings, "BACKUP_POLL_SECONDS", DEFAULT_POLL_SECONDS) or DEFAULT_POLL_SECONDS))


def run_tick(db: Any, rt: Any = None) -> dict[str, Any] | None:
    """认领并执行一条备份。无任务返回 None。**同步、可测试**。"""
    worker_id = getattr(rt, "instance", None) if rt is not None else None
    row = service.claim_one(db, worker_id=worker_id)
    if row is None:
        # 空闲时回收一次卡死的 running（无需额外线程）
        reclaimed = service.requeue_stale(db)
        if reclaimed:
            heartbeat(db, "backup_jobs", status="degraded", detail={"reclaimed": reclaimed})
        return None
    return service.execute(db, row)


def run_forever(rt: Any = None, poll: float | None = None) -> None:
    """备份消费循环（线程目标）。"""
    rt = rt or runtime
    interval = poll or poll_seconds()
    logger.info("backup_jobs 启动（instance=%s, poll=%ss）", rt.instance, interval)
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            stats = run_tick(db, rt)
            if stats:
                rt.stats.setdefault("backup_jobs", {})
                rt.stats["backup_jobs"] = stats
                heartbeat(db, "backup_jobs", status="ok", detail=stats)
                try:
                    db.commit()
                except Exception:  # noqa: BLE001
                    db.rollback()
        except Exception:  # noqa: BLE001 - 循环体吞异常，单条失败不退出线程
            logger.exception("backup_jobs 循环异常")
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
        finally:
            db.close()
        if rt.wait(interval):
            break
    # 退出：把 running 还给队列，重启后立刻继续（不必等 40 分钟卡死回收）
    try:
        db = SessionLocal()
        try:
            n = service.release_on_shutdown(db)
            if n:
                logger.info("备份队列已归还 %s 条 running 任务（worker 退出）", n)
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        pass
    logger.info("backup_jobs 已退出")


__all__ = ["run_forever", "run_tick", "poll_seconds"]
