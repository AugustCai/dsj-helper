"""采集执行器（docs/05 §4）。

循环：
1. `claim_jobs`：MySQL `SELECT ... FOR UPDATE SKIP LOCKED`，SQLite 普通 where（见 inspect.service）；
2. 按数据源并发上限取批次，交线程池执行 `inspect.service.run_job`（内含 adapter.probe + 落库）；
3. 失败后写 `inspect_job.error_type` + 计划连续失败计数（退避由 scheduler 的 next_run_at 退避实现）；
4. 每个 job 独立事务、独立异常边界：**单条失败（含"源库连不上"）只记录，不崩进程**。

`run_job` 内部已做"资源状态字段集中更新"（`update_resource_state`）与 snapshot/daily_metric/state_event 落库，
本模块只负责调度并发、超时兜底（future 超时 → 写 timeout）、心跳。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.db.session import SessionLocal
from app.modules.inspect import service as inspect_service
from app.modules.inspect.models import (
    JOB_FAILED,
    JOB_RUNNING,
    JOB_TIMEOUT,
    InspectJob,
    InspectPlan,
)
from app.modules.inspect.models import TRIGGER_MANUAL_PLAN  # noqa: F401  (文档化触发类型)
from app.worker import heartbeat, runtime

logger = get_logger(__name__)

# 单个 job 的硬超时：采集超时（资源级，默认 10s）+ 落库余量
HARD_TIMEOUT_MARGIN_SEC = 30
MAX_ATTEMPT = 3


def _concurrency() -> int:
    return max(1, int(getattr(settings, "COLLECTOR_GLOBAL_CONCURRENCY", 16) or 16))


def _per_ds_concurrency(db: Session, ds_id: int | None) -> int:
    default = max(1, int(getattr(settings, "COLLECTOR_DATA_SOURCE_CONCURRENCY", 4) or 4))
    if ds_id is None:
        return default
    try:
        limits = inspect_service.per_datasource_limits(db)
        return max(1, int(limits.get(int(ds_id)) or default))
    except Exception:  # noqa: BLE001
        return default


class _DsLimiter:
    """按数据源的并发信号量（docs/05 §4 保护措施 1）。"""

    def __init__(self) -> None:
        self._sem: dict[int | None, threading.BoundedSemaphore] = {}
        self._lock = threading.Lock()

    def get(self, ds_id: int | None, limit: int) -> threading.BoundedSemaphore:
        with self._lock:
            sem = self._sem.get(ds_id)
            if sem is None or sem._initial_value != limit:  # noqa: SLF001 - 无公开只读属性
                sem = threading.BoundedSemaphore(limit)
                self._sem[ds_id] = sem
            return sem


_limiter = _DsLimiter()


def claim(db: Session, limit: int | None = None) -> list[InspectJob]:
    """抢占一批待执行任务（已置 running）。"""
    n = max(1, int(limit or _concurrency()))
    try:
        return inspect_service.claim_jobs(db, runtime.instance, limit=n)
    except Exception as exc:  # noqa: BLE001 - claim 失败（表缺失/锁冲突）不应退出循环
        logger.warning("claim_jobs 失败：%s", type(exc).__name__)
        db.rollback()
        return []


def _job_timeout(job: InspectJob) -> int:
    return int(getattr(settings, "COLLECTOR_DEFAULT_TIMEOUT_SEC", 10) or 10) + HARD_TIMEOUT_MARGIN_SEC


def _mark_timeout(db: Session, job_id: int, seconds: int) -> None:
    job = db.get(InspectJob, job_id)
    if job is None or job.status != JOB_RUNNING:
        return
    inspect_service.finish_job(
        db,
        job,
        JOB_TIMEOUT,
        error_type="timeout",
        error_msg=f"采集执行超时（>{seconds}s）",
        duration_ms=seconds * 1000,
    )
    db.flush()


def _bump_plan_fail(db: Session, job: InspectJob, error_type: str | None) -> None:
    """计划级连续失败计数（scheduler 据此退避），并记录最后一次错误类型。"""
    if not job.plan_id:
        return
    try:
        plan = db.get(InspectPlan, job.plan_id)
        if plan is None:
            return
        plan.consecutive_fail = int(plan.consecutive_fail or 0) + 1
        plan.last_error_type = error_type or "unknown"
        db.flush()
    except Exception as exc:  # noqa: BLE001
        logger.debug("计划失败计数写入失败：%s", type(exc).__name__)


def execute_job(job_id: int, ds_id: int | None = None) -> dict[str, Any]:
    """执行单个 job（在独立 Session + 线程池中运行）。**不抛异常**。"""
    db = SessionLocal()
    try:
        sem = _limiter.get(ds_id, _per_ds_concurrency(db, ds_id))
        acquired = sem.acquire(timeout=max(1, _job_timeout_limit()))
        if not acquired:
            job = db.get(InspectJob, job_id)
            if job is not None and job.status == JOB_RUNNING:
                inspect_service.finish_job(db, job, JOB_FAILED, error_type="timeout", error_msg="排队等待超时（数据源并发已满）")
                _bump_plan_fail(db, job, "timeout")
            db.commit()
            return {"job_id": job_id, "status": JOB_FAILED, "reason": "queue_wait_timeout"}
        try:
            job = db.get(InspectJob, job_id)
            if job is None:
                return {"job_id": job_id, "status": "missing"}
            result = inspect_service.run_job(db, job, runtime.instance)
            if result.get("status") not in ("success",):
                _bump_plan_fail(db, job, result.get("error_type"))
            db.commit()
            return result
        finally:
            sem.release()
    except Exception as exc:  # noqa: BLE001 - 任何异常都落成 job=failed
        logger.exception("执行巡检任务失败 job=%s", job_id)
        db.rollback()
        try:
            job = db.get(InspectJob, job_id)
            if job is not None and job.status == JOB_RUNNING:
                inspect_service.finish_job(db, job, JOB_FAILED, error_type="unknown", error_msg=f"{type(exc).__name__}: {exc}")
                _bump_plan_fail(db, job, "unknown")
                db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
        return {"job_id": job_id, "status": JOB_FAILED, "error_type": "unknown", "error": str(exc)[:300]}
    finally:
        db.close()


def _job_timeout_limit() -> int:
    return int(getattr(settings, "COLLECTOR_DEFAULT_TIMEOUT_SEC", 10) or 10) * 4 + 60


def tick(db: Session, *, limit: int | None = None, wait: bool = True) -> dict[str, Any]:
    """执行一批任务（同步等待完成；`wait=False` 时只提交到线程池）。"""
    jobs = claim(db, limit)
    if not jobs:
        try:
            db.commit()  # claim_jobs 内可能回收了僵尸任务
        except Exception:  # noqa: BLE001
            db.rollback()
        heartbeat(db, "runner", status="ok", detail={"claimed": 0})
        _safe_commit(db)
        return {"claimed": 0, "ok": 0, "failed": 0, "timeout": 0, "results": []}
    snapshot = [(j.id, j.ds_id, _job_timeout(j)) for j in jobs]
    try:
        db.commit()  # 先提交 running 状态，避免长时间持锁
    except Exception:  # noqa: BLE001
        db.rollback()
    futures: list[tuple[int, Future, int]] = []
    for job_id, ds_id, timeout_sec in snapshot:
        fut = runtime.pool.submit(execute_job, job_id, ds_id)
        futures.append((job_id, fut, timeout_sec))
    results: list[dict[str, Any]] = []
    if wait:
        for job_id, fut, timeout_sec in futures:
            try:
                results.append(fut.result(timeout=timeout_sec + 60))
            except Exception as exc:  # noqa: BLE001 - 含 FutureTimeout
                logger.warning("任务 %s 执行超时/异常：%s", job_id, type(exc).__name__)
                _timeout_finish(job_id, timeout_sec)
                results.append({"job_id": job_id, "status": JOB_TIMEOUT, "error_type": "timeout"})
    summary = {
        "claimed": len(snapshot),
        "ok": sum(1 for r in results if r.get("status") == "success"),
        "failed": sum(1 for r in results if r.get("status") == JOB_FAILED),
        "timeout": sum(1 for r in results if r.get("status") == JOB_TIMEOUT),
        "skipped": sum(1 for r in results if r.get("status") == "skipped"),
        "results": results[:20],
    }
    heartbeat(db, "runner", status="ok" if not summary["failed"] else "degraded", detail={k: v for k, v in summary.items() if k != "results"})
    _safe_commit(db)
    return summary


def _timeout_finish(job_id: int, seconds: int) -> None:
    db = SessionLocal()
    try:
        _mark_timeout(db, job_id, seconds)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    finally:
        db.close()


def _safe_commit(db: Session) -> None:
    try:
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()


def recover_stale(db: Session, lease_seconds: int = 300) -> int:
    """回收 worker 崩溃后遗留的 running 任务（置回 queued）。"""
    try:
        n = inspect_service.reclaim_stale(db, lease_seconds=lease_seconds)
        db.commit()
        return n
    except Exception:  # noqa: BLE001
        db.rollback()
        return 0


def run_forever(rt=runtime, interval: float = 2.0) -> None:
    """采集循环（线程目标）。"""
    logger.info("runner 启动（instance=%s, concurrency=%s）", rt.instance, _concurrency())
    last_recover = 0.0
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            if time.time() - last_recover > 60:
                n = recover_stale(db)
                if n:
                    logger.info("回收僵尸巡检任务 %s 个", n)
                last_recover = time.time()
            stats = tick(db)
            rt.stats["runner"] = stats
            if stats.get("claimed"):
                logger.info("巡检执行：%s", {k: v for k, v in stats.items() if k != "results"})
        except Exception as exc:  # noqa: BLE001
            logger.exception("runner 循环异常：%s", exc)
            db.rollback()
        finally:
            db.close()
        if rt.wait(interval):
            break
    logger.info("runner 已退出")


def queue_view(db: Session, *, older_than_minutes: int = 10) -> dict[str, Any]:
    """队列自检（运维排障用）：积压与最老待执行任务。"""
    from sqlalchemy import func

    rows = db.execute(select(InspectJob.status, func.count()).group_by(InspectJob.status)).all()
    oldest = db.execute(select(func.min(InspectJob.due_at)).where(InspectJob.status == "queued")).scalar()
    now = now_utc()
    backlog = None
    if oldest is not None:
        backlog = int((now - oldest).total_seconds() / 60)
    return {
        "by_status": {s: int(c) for s, c in rows},
        "oldest_queued_due_at": as_iso(oldest),
        "backlog_minutes": backlog,
        "congested": bool(backlog is not None and backlog > older_than_minutes),
        "at": as_iso(now),
    }


def expired_due(delta_seconds: int = 0) -> datetime:
    return now_utc() + timedelta(seconds=delta_seconds)
