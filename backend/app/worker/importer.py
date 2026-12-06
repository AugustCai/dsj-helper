"""导入 worker 线程（docs/10 §14）——消费 `import_job` 队列。

**为什么不放 FastAPI BackgroundTasks**：500MB 台账解析会占满 CPU 与内存、堵住 API 进程，
且浏览器/容器重启就丢任务。这里作为 worker 进程的独立线程：
- 每 `poll_seconds`（默认 3s）查一条 `queued` 任务 → `importer.service.run_one`；
- **全局并发 1**（`settings.IMPORT_CONCURRENCY`，`run_one` 内部还会再校验一次）；
- 随 `rt.stopping` 退出（正在跑的任务在下一个批边界结束，已处理行已入库）；
- 循环体内吞异常，单任务失败不影响线程。
"""
from __future__ import annotations

import time
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.modules.importer import service as importer_service
from app.worker import heartbeat, runtime

logger = get_logger(__name__)

DEFAULT_POLL_SECONDS = 3.0


def poll_seconds() -> float:
    return max(1.0, float(getattr(settings, "IMPORT_POLL_SECONDS", DEFAULT_POLL_SECONDS) or DEFAULT_POLL_SECONDS))


class _StopRequested(KeyboardInterrupt):
    """worker 正在退出：继承 `BaseException` 子类，避免被 `except Exception` 当成导入失败。"""


def run_tick(db: Any, rt: Any = None) -> dict[str, Any] | None:
    """执行一次消费（取一条 queued 并解析）。无任务返回 None。

    `rt` 只用于在每行进度回调里检查停止信号（长导入可被优雅中断）。
    """

    def _on_tick(stage: str, payload: dict[str, Any]) -> None:
        if rt is not None and stage == "row" and rt.stopping.is_set():
            raise _StopRequested()

    try:
        return importer_service.run_one(db, on_tick=_on_tick)
    except _StopRequested:  # pragma: no cover - 仅在收到停止信号时
        db.rollback()
        logger.info("导入线程收到停止信号，当前任务中断（已处理行已入库）")
        _requeue_running(db)
        return None


def _requeue_running(db: Any) -> None:
    """退出时把 running 任务还给队列（重启后继续），避免永远卡在 running 挡住并发槽。"""
    try:
        from sqlalchemy import update

        from app.modules.importer.models import ST_QUEUED, ST_RUNNING, ImportJob

        db.execute(
            update(ImportJob)
            .where(ImportJob.status == ST_RUNNING)
            .values(status=ST_QUEUED, started_at=None, error_msg="worker 重启，任务重新排队")
        )
        db.commit()
        logger.info("导入任务已重新入队（worker 退出）")
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.debug("running 导入任务重新入队失败")


def run_forever(rt: Any = None, poll: float | None = None) -> None:
    """导入消费循环（线程目标）。"""
    rt = rt or runtime
    interval = poll or poll_seconds()
    logger.info("importer 启动（instance=%s, poll=%ss, concurrency=%s）", rt.instance, interval, settings.IMPORT_CONCURRENCY)
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            stats = run_tick(db, rt)
            if stats:
                rt.stats.setdefault("importer", {})
                rt.stats["importer"] = stats
                logger.info(
                    "导入任务结束 job=%s status=%s success=%s failed=%s",
                    stats.get("job_id"),
                    stats.get("status"),
                    stats.get("success_rows"),
                    stats.get("failed_rows"),
                )
                heartbeat(db, "importer", status="ok", detail=stats)
                try:
                    db.commit()
                except Exception:  # noqa: BLE001
                    db.rollback()
        except Exception:  # noqa: BLE001 - 单任务异常不能退出循环
            logger.exception("import 消费循环异常")
            db.rollback()
        finally:
            db.close()
        if rt.wait(interval):
            break
    try:
        db = SessionLocal()
        try:
            _requeue_running(db)
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        pass
    logger.info("importer 已退出")


__all__ = ["run_forever", "run_tick", "poll_seconds"]
