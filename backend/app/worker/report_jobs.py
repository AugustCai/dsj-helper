"""周报生成 worker 线程（docs/25 §5.2 / §5.3）。

**为什么不由 API 进程生成**：40 人 × AI 调用要跑 5~10 分钟，放请求里必然超时；
且进程重启就丢任务。这里作为 worker 进程的独立线程，与 `importer` 同构：

- 每 `REPORT_POLL_SECONDS`（默认 3s）`claim_one()` 取一条 `queued` 生成一次；
- **全局并发 1**（`settings.REPORT_CONCURRENCY`，`claim_one` 内部再校验一次）；
- 请求级失败（AI 超时 / 模板错）→ 该条 `failed`，**不影响线程与其它条**；
- 随 `rt.stopping` 退出，退出时把 `running` 还给队列（不必等 30 分钟回收）；
- 循环体吞异常，单条异常不退出线程。

**定时派发不在这里**：周五/周日的"到点入队"由 `worker/scheduler.py` 调
`report.dispatch.enqueue_weekly()` 完成（那里已经有 30s tick 与分布式锁）。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.modules.report import queue_service
from app.worker import heartbeat, runtime

logger = get_logger(__name__)

DEFAULT_POLL_SECONDS = 3.0
DEFAULT_ITEM_TIMEOUT = 180


def poll_seconds() -> float:
    return max(1.0, float(getattr(settings, "REPORT_POLL_SECONDS", DEFAULT_POLL_SECONDS) or DEFAULT_POLL_SECONDS))


def item_timeout() -> int:
    return max(10, int(getattr(settings, "REPORT_ITEM_TIMEOUT_SECONDS", DEFAULT_ITEM_TIMEOUT) or DEFAULT_ITEM_TIMEOUT))


def _run_coro(coro: Any) -> Any:
    """在**独立事件循环**里跑协程（本线程没有 running loop）。"""
    return asyncio.run(coro)


def process_one(db: Any, *, worker_id: str | None = None, block: bool = True) -> dict[str, Any] | None:
    """认领并生成一份周报。没有 queued 任务返回 `None`。

    `block=False` 时不加超时包装（测试里方便），生产用 `block=True` 加
    `REPORT_ITEM_TIMEOUT_SECONDS` 超时——AI 挂死不能把整个管道堵住。
    """
    from app.modules.report import config_service
    from app.modules.report.service import generate_one

    row = queue_service.claim_one(db, worker_id=worker_id)
    if row is None:
        return None

    report_id = int(row.id)
    schedule = None
    try:
        schedule = config_service.load_schedule(db)
    except Exception:  # noqa: BLE001 - 设置读不到就用默认（不阻断生成）
        schedule = config_service.ReportSchedule()

    try:
        if block:
            timeout = item_timeout()
            with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="report-ai") as pool:
                fut = pool.submit(lambda: _run_coro(generate_one(db, row, schedule=schedule)))
                try:
                    fut.result(timeout=timeout)
                except concurrent.futures.TimeoutError:
                    logger.warning("周报生成超时（%ss）：report=%s", timeout, report_id)
                    db.rollback()
                    fresh = db.get(type(row), report_id)
                    if fresh is not None:
                        queue_service.mark_failed(db, fresh, error_code="TIMEOUT", error_msg=f"生成超时（>{timeout}s）")
        else:
            _run_coro(generate_one(db, row, schedule=schedule))
    except Exception as exc:  # noqa: BLE001 - 单条失败不退出线程
        logger.exception("周报生成异常：report=%s", report_id)
        try:
            db.rollback()
            fresh = db.get(type(row), report_id)
            if fresh is not None and fresh.queue_status == "running":
                queue_service.mark_failed(db, fresh, error_code="UNKNOWN", error_msg=str(exc))
        except Exception:  # noqa: BLE001
            db.rollback()

    fresh = db.get(type(row), report_id)
    return {
        "report_id": report_id,
        "status": getattr(fresh, "status", None),
        "queue_status": getattr(fresh, "queue_status", None),
        "user_id": getattr(fresh, "user_id", None),
        "ai_status": getattr(fresh, "ai_status", None),
        "error": getattr(fresh, "error_msg", None),
    }


def run_tick(db: Any, rt: Any = None, *, block: bool = True) -> dict[str, Any] | None:
    """执行一次消费（认领一条并生成）。无任务返回 None。**同步、可测试**。"""
    worker_id = getattr(rt, "instance", None) if rt is not None else None
    return process_one(db, worker_id=worker_id, block=block)


def run_forever(rt: Any = None, poll: float | None = None) -> None:
    """周报消费循环（线程目标）。"""
    rt = rt or runtime
    interval = poll or poll_seconds()
    logger.info(
        "report_jobs 启动（instance=%s, poll=%ss, concurrency=%s, timeout=%ss）",
        rt.instance,
        interval,
        getattr(settings, "REPORT_CONCURRENCY", 1),
        item_timeout(),
    )
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            stats = run_tick(db, rt)
            if stats:
                rt.stats.setdefault("report_jobs", {})
                rt.stats["report_jobs"] = stats
                heartbeat(db, "report_jobs", status="ok", detail=stats)
                try:
                    db.commit()
                except Exception:  # noqa: BLE001
                    db.rollback()
            else:
                # 空闲时也回收一次卡死的 running（无需额外线程）
                requeued = queue_service.requeue_stale(db)
                if requeued:
                    heartbeat(db, "report_jobs", status="degraded", detail={"requeued": requeued})
        except Exception:  # noqa: BLE001 - 循环体吞异常
            logger.exception("report_jobs 循环异常")
            db.rollback()
        finally:
            db.close()
        if rt.wait(interval):
            break
    # 退出：把 running 还给队列，重启后立即继续
    try:
        db = SessionLocal()
        try:
            n = queue_service.release_on_shutdown(db)
            if n:
                logger.info("周报队列已归还 %s 条 running 任务（worker 退出）", n)
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        pass
    logger.info("report_jobs 已退出")


__all__ = ["run_forever", "run_tick", "process_one", "poll_seconds", "item_timeout"]
