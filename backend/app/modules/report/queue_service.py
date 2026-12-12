"""周报队列（docs/27 §5.2 / §5.4）——`report_job`(批次) + `report`(明细自带队列字段)。

设计要点（照抄 `importer` 的成功范式，但**必须避开它的一个坑**）：

| 点 | 做法 |
|----|------|
| 并发 | 全局并发 `settings.REPORT_CONCURRENCY`（默认 1） |
| 认领 | 短事务 `queued → running` 后**立即 commit**（单条原子）；MySQL 用 `FOR UPDATE SKIP LOCKED` 防多实例抢同一条 |
| FIFO | `ORDER BY queued_at ASC, id ASC` |
| 崩溃回收 | `running` 且 `started_at < now - 30min` → 回 `queued`（`attempt` 不变） |
| 去重 | 唯一键 `(report_type, period_start, user_id)` 兜底；`queued` 复用、`running` 置 `rerun_requested` |
| 进度 | **不内存累加**：批次 `succeeded/failed` 每次都从 `report` 实算（worker 崩溃重启后计数自动正确） |

> ⚠️ **importer 的坑**：`import_job` 的主键是 `BigInteger` 而非 `PkMixin` 的 `PK_TYPE`，
> 在 SQLite 下不自增；这里全部用 `PkMixin`（见 `models.py`）。
"""
from __future__ import annotations

from datetime import datetime, date, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import conflict, forbidden, not_found
from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.modules.report.models import (
    JOB_ACTIVE,
    JOB_FAILED,
    JOB_PARTIAL,
    JOB_QUEUED,
    JOB_RUNNING,
    JOB_SUCCESS,
    JOB_TYPE_SINGLE,
    JOB_TYPE_WEEKLY,
    QUEUE_ACTIVE,
    QUEUE_CANCELLED,
    QUEUE_FAILED,
    QUEUE_QUEUED,
    QUEUE_RUNNING,
    QUEUE_SUCCESS,
    REPORT_WEEKLY,
    SCOPE_USER,
    STATUS_INCOMPLETE,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCESS,
    TRIGGER_CRON,
    Report,
    ReportJob,
)

logger = get_logger(__name__)

STALE_RUNNING_MINUTES = 30


def _concurrency() -> int:
    return max(1, int(getattr(settings, "REPORT_CONCURRENCY", 1) or 1))


# ====================================================================== 批次
def create_job(
    db: Session,
    *,
    period_start: date,
    period_end: date,
    job_type: str = JOB_TYPE_WEEKLY,
    trigger: str = TRIGGER_CRON,
    created_by: int | None = None,
    schedule_snapshot: dict[str, Any] | None = None,
) -> ReportJob:
    row = ReportJob(
        job_type=job_type,
        period_start=period_start,
        period_end=period_end,
        trigger=trigger,
        schedule_snapshot=schedule_snapshot,
        total=0,
        status=JOB_QUEUED,
        created_by=created_by,
        created_at=now_utc(),
    )
    db.add(row)
    db.flush()
    return row


def get_job_or_404(db: Session, job_id: int) -> ReportJob:
    row = db.get(ReportJob, job_id)
    if row is None:
        raise not_found("生成批次")
    return row


def refresh_job_progress(db: Session, job_id: int) -> ReportJob | None:
    """**从 report 实算**批次的 total/succeeded/failed/skipped，并推进批次状态。

    实算而不是内存累加：worker 崩在 commit 之间也不会让进度失真。
    """
    job = db.get(ReportJob, job_id)
    if job is None:
        return None
    rows = list(db.execute(select(Report).where(Report.job_id == job_id)).scalars().all())
    total = len(rows)
    succeeded = len([r for r in rows if r.queue_status in (QUEUE_SUCCESS, QUEUE_CANCELLED)])
    failed = len([r for r in rows if r.queue_status == QUEUE_FAILED])
    skipped = len([r for r in rows if r.queue_status is None])
    pending = len([r for r in rows if r.queue_status in QUEUE_ACTIVE])

    job.total = total
    job.succeeded = succeeded
    job.failed = failed
    job.skipped = skipped

    if total == 0:
        job.status = JOB_SUCCESS if job.status not in (JOB_QUEUED, JOB_RUNNING) else job.status
    elif pending > 0:
        job.status = JOB_RUNNING if job.started_at is not None else JOB_QUEUED
        job.started_at = job.started_at or now_utc()
        job.finished_at = None
    else:
        job.finished_at = now_utc()
        if failed == 0:
            job.status = JOB_SUCCESS
        elif succeeded == 0:
            job.status = JOB_FAILED
        else:
            job.status = JOB_PARTIAL
        if failed:
            job.message = f"成功 {succeeded} 份，失败 {failed} 份"
        else:
            job.message = f"成功 {succeeded} 份"
    db.flush()
    return job


def serialize_job(job: ReportJob, *, with_items: bool = False, db: Session | None = None) -> dict[str, Any]:
    total = int(job.total or 0)
    done = int(job.succeeded or 0) + int(job.failed or 0)
    out: dict[str, Any] = {
        "id": job.id,
        "job_type": job.job_type,
        "period_start": job.period_start.isoformat() if job.period_start else None,
        "period_end": job.period_end.isoformat() if job.period_end else None,
        "trigger": job.trigger,
        "status": job.status,
        "total": total,
        "succeeded": int(job.succeeded or 0),
        "failed": int(job.failed or 0),
        "skipped": int(job.skipped or 0),
        "percent": round(done / total * 100) if total else 0,
        "message": job.message,
        "schedule_snapshot": job.schedule_snapshot,
        "created_by": job.created_by,
        "created_at": as_iso(job.created_at),
        "started_at": as_iso(job.started_at),
        "finished_at": as_iso(job.finished_at),
    }
    if with_items and db is not None:
        from app.modules.report.service import serialize as serialize_report
        from app.modules.task.service import user_name_map

        rows = list(
            db.execute(select(Report).where(Report.job_id == job.id).order_by(Report.id.asc())).scalars().all()
        )
        names = user_name_map(db, {r.user_id for r in rows})
        out["items"] = [
            {
                **serialize_report(r, with_content=False, user_name=names.get(r.user_id)),
            }
            for r in rows
        ]
    return out


def list_jobs(db: Session, *, status: str | None = None, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    stmt = select(ReportJob)
    if status == "active":
        stmt = stmt.where(ReportJob.status.in_(JOB_ACTIVE))
    elif status:
        stmt = stmt.where(ReportJob.status == status)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    rows = (
        db.execute(stmt.order_by(ReportJob.created_at.desc(), ReportJob.id.desc()).offset((page - 1) * page_size).limit(page_size))
        .scalars()
        .all()
    )
    return {
        "items": [serialize_job(r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size if page_size else 0,
    }


# ====================================================================== 入队
def find_report(db: Session, *, user_id: int, period_start: date) -> Report | None:
    return (
        db.execute(
            select(Report).where(
                Report.report_type == REPORT_WEEKLY,
                Report.period_start == period_start,
                Report.user_id == user_id,
            )
        )
        .scalars()
        .first()
    )


def enqueue_report(
    db: Session,
    *,
    user_id: int,
    period_start: date,
    period_end: date,
    job_id: int | None = None,
    created_by: int | None = None,
    force_requeue: bool = False,
) -> tuple[Report, bool]:
    """把「某人 × 某周」的周报放进队列。返回 `(报告, 是否新建)`。

    幂等规则（§5.4）：
    - 不存在 → 新建 `queued`；
    - `queued` → **复用**（不重复入队、不插队）；
    - `running` → 置 `rerun_requested`（current run 完成后立即再排一次）；
    - `success/failed/incomplete` → 重新置 `queued`（`attempt+1`，`regen_count+1` 由调用方加）。

    并发安全：靠唯一键 `uk_report_user_week`；`IntegrityError` 时回查一次（另一个请求刚好建了）。
    """
    from sqlalchemy.exc import IntegrityError

    now = now_utc()
    row = find_report(db, user_id=user_id, period_start=period_start)
    if row is None:
        row = Report(
            report_type=REPORT_WEEKLY,
            period_start=period_start,
            period_end=period_end,
            scope_type=SCOPE_USER,
            scope_id=user_id,
            user_id=user_id,
            title=None,
            content_md="",
            status=STATUS_QUEUED,
            queue_status=QUEUE_QUEUED,
            job_id=job_id,
            queued_at=now,
            attempt=1,
            created_by=created_by,
            created_at=now,
        )
        db.add(row)
        try:
            db.flush()
            return row, True
        except IntegrityError:
            db.rollback()
            row = find_report(db, user_id=user_id, period_start=period_start)
            if row is None:
                raise
            return _requeue_existing(db, row, job_id=job_id, force=force_requeue, now=now)

    return _requeue_existing(db, row, job_id=job_id, force=force_requeue, now=now)


def _requeue_existing(
    db: Session, row: Report, *, job_id: int | None, force: bool, now: datetime
) -> tuple[Report, bool]:
    status = row.queue_status
    if status == QUEUE_QUEUED and not force:
        # 已在队列：复用它，别重复入队（用户连点两次不该产生两条）
        if job_id and not row.job_id:
            row.job_id = job_id
        db.flush()
        return row, False
    if status == QUEUE_RUNNING:
        # 正在生成：记一笔"完成后重跑"，不浪费一次运行、也不静默丢弃用户的点击
        row.rerun_requested = True
        db.flush()
        return row, False
    row.queue_status = QUEUE_QUEUED
    row.status = STATUS_QUEUED
    row.stage = None
    row.queued_at = now
    row.started_at = None
    row.finished_at = None
    row.error_code = None
    row.error_msg = None
    row.rerun_requested = False
    row.attempt = int(row.attempt or 0) + 1
    if job_id:
        row.job_id = job_id
    db.flush()
    return row, False


def enqueue_batch(
    db: Session,
    *,
    user_ids: list[int],
    period_start: date,
    period_end: date,
    trigger: str,
    created_by: int | None = None,
    job_type: str = JOB_TYPE_WEEKLY,
    schedule_snapshot: dict[str, Any] | None = None,
    force: bool = False,
) -> tuple[ReportJob, int]:
    """为一批人入队，返回 `(批次, 实际入队份数)`。"""
    job = create_job(
        db,
        period_start=period_start,
        period_end=period_end,
        job_type=job_type,
        trigger=trigger,
        created_by=created_by,
        schedule_snapshot=schedule_snapshot,
    )
    count = 0
    for uid in user_ids:
        try:
            _row, created = enqueue_report(
                db,
                user_id=int(uid),
                period_start=period_start,
                period_end=period_end,
                job_id=job.id,
                created_by=created_by,
                force_requeue=force,
            )
            count += 1 if created else 0
        except Exception as exc:  # noqa: BLE001 - 单个用户失败不影响整批
            logger.warning("周报入队失败（user=%s, week=%s）：%s", uid, period_start, exc)
    refresh_job_progress(db, job.id)
    db.flush()
    return job, count


# ====================================================================== 认领 / 消费
def _claim_lock_clause(db: Session):
    """MySQL：`FOR UPDATE SKIP LOCKED` 防多实例抢同一条；其它方言返回不可用标记。"""
    try:
        if db.get_bind().dialect.name != "mysql":
            return False
    except Exception:  # noqa: BLE001
        return False
    return True


def claim_one(db: Session, *, worker_id: str | None = None) -> Report | None:
    """取一条 queued → running。**全局并发 1**：已有 running 达到上限时返回 None。"""
    limit = _concurrency()
    running = int(
        db.execute(select(func.count()).select_from(Report).where(Report.queue_status == QUEUE_RUNNING)).scalar() or 0
    )
    if running >= limit:
        return None

    stmt = select(Report).where(Report.queue_status == QUEUE_QUEUED).order_by(Report.queued_at.asc(), Report.id.asc())
    if _claim_lock_clause(db):
        stmt = stmt.with_for_update(skip_locked=True)
    row = db.execute(stmt).scalars().first()
    if row is None:
        return None
    row.queue_status = QUEUE_RUNNING
    row.status = STATUS_RUNNING
    row.started_at = now_utc()
    row.stage = "collecting"
    row.worker_id = worker_id
    report_id = int(row.id)
    db.commit()  # 认领必须**单独提交**（与 importer 一致），否则长任务会长期持有锁
    # ⚠️ **提交后必须重新取一次**：`commit()` + `expire_on_commit=False` 会让 `row` 变成
    # "已提交但未过期"的游离快照；调用方再对它赋新值并 commit 时，ORM 会用这份旧快照做 flush，
    # 把别人（或本次其它事务）刚写的列覆盖回去。
    # 真实踩到：`period_label / title / done_count` 的 UPDATE 被执行后又被旧快照刷回 NULL。
    db.expire_all()
    fresh = db.get(Report, report_id)
    if fresh is None:  # pragma: no cover - 极端并发删除
        return None
    return fresh


def requeue_stale(db: Session, *, minutes: int = STALE_RUNNING_MINUTES, now: datetime | None = None) -> int:
    """回收卡在 running 的任务（worker 崩溃）。返回回收条数。"""
    now = now or now_utc()
    threshold = now - timedelta(minutes=minutes)
    try:
        res = db.execute(
            update(Report)
            .where(Report.queue_status == QUEUE_RUNNING, or_(Report.started_at.is_(None), Report.started_at < threshold))
            .values(queue_status=QUEUE_QUEUED, status=STATUS_QUEUED, started_at=None, stage=None, worker_id=None)
        )
        db.commit()
        count = int(res.rowcount or 0)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("周报 running 回收失败：%s", exc)
        return 0
    if count:
        logger.info("周报队列回收 %s 条超时 running 任务", count)
    return count


def release_on_shutdown(db: Session) -> int:
    """worker 退出时把 running 还给队列（避免重启后 30 分钟空等）。"""
    try:
        res = db.execute(
            update(Report)
            .where(Report.queue_status == QUEUE_RUNNING)
            .values(queue_status=QUEUE_QUEUED, status=STATUS_QUEUED, started_at=None, stage=None, worker_id=None)
        )
        db.commit()
        return int(res.rowcount or 0)
    except Exception:  # noqa: BLE001
        db.rollback()
        return 0


def finish_report(
    db: Session,
    row: Report,
    *,
    stage: str | None = None,
    status: str | None = None,
) -> None:
    """推进阶段（worker 在生成过程中调用，用于前端展示"正在调用 AI"之类）。"""
    if stage:
        row.stage = stage
    if status:
        row.status = status
    db.commit()


def mark_success(
    db: Session,
    row: Report,
    *,
    content_md: str,
    missing_sections: list[str],
    ai_status: str,
    ai_model: str | None,
    ai_degraded: bool,
    template_id: int | None,
    template_version: int | None,
    prompt_snapshot: dict[str, Any] | None,
    period_label: str | None = None,
    done_count: int | None = None,
    title: str | None = None,
) -> Report:
    row.content_md = content_md
    row.missing_sections = missing_sections
    row.status = STATUS_INCOMPLETE if missing_sections else STATUS_SUCCESS
    row.queue_status = QUEUE_SUCCESS
    row.stage = "done"
    row.ai_status = ai_status
    row.ai_model = ai_model
    row.ai_degraded = bool(ai_degraded)
    row.ai_generated = ai_status == "success"
    row.template_id = template_id
    row.template_version = template_version
    row.prompt_snapshot = prompt_snapshot
    # 周期标签 / 完成数 / 标题**在同一事务里写**：它们在 render 之前算好，
    # 若等到后面再单独 commit，中途任何一次 `db.commit()` 都可能把旧快照刷回去（踩过）。
    if period_label is not None:
        row.period_label = period_label
    if done_count is not None:
        row.done_count = int(done_count)
    if title is not None:
        row.title = title
    now = now_utc()
    row.finished_at = now
    row.error_code = None
    row.error_msg = None
    row.rerun_requested = False
    if row.started_at is not None:
        row.duration_ms = int(max((now - row.started_at).total_seconds(), 0) * 1000)
    db.flush()
    if row.job_id:
        refresh_job_progress(db, row.job_id)
    db.commit()
    return row


def mark_failed(db: Session, row: Report, *, error_code: str, error_msg: str) -> Report:
    now = now_utc()
    row.queue_status = QUEUE_FAILED
    row.status = "failed"
    row.stage = "done"
    row.error_code = error_code
    row.error_msg = (error_msg or "")[:500]
    row.finished_at = now
    row.rerun_requested = False
    if row.started_at is not None:
        row.duration_ms = int(max((now - row.started_at).total_seconds(), 0) * 1000)
    db.flush()
    if row.job_id:
        refresh_job_progress(db, row.job_id)
    db.commit()
    return row


def maybe_rerun(db: Session, row: Report) -> bool:
    """生成过程中被点了「重新生成」→ 立刻再排一次（`rerun_requested`）。"""
    if not row.rerun_requested:
        return False
    row.queue_status = QUEUE_QUEUED
    row.status = STATUS_QUEUED
    row.stage = None
    row.queued_at = now_utc()
    row.started_at = None
    row.finished_at = None
    row.rerun_requested = False
    row.attempt = int(row.attempt or 0) + 1
    db.flush()
    return True


def queue_position(db: Session, row: Report) -> int | None:
    """「排队第 N 位」：同批次内 `queued_at` 早于我（含同刻 id 更小）的 queued 条数 +1。"""
    if row.queue_status != QUEUE_QUEUED:
        return None
    stmt = select(func.count()).select_from(Report).where(
        Report.queue_status == QUEUE_QUEUED,
        or_(
            Report.queued_at < (row.queued_at or now_utc()),
            and_(
                Report.queued_at == (row.queued_at or now_utc()),
                Report.id < row.id,
            ),
        ),
    )
    ahead = int(db.execute(stmt).scalar() or 0)
    return ahead + 1


def retry_failed(db: Session, job_id: int) -> int:
    """批次内失败项重新入队。返回重排条数。"""
    job = get_job_or_404(db, job_id)
    rows = list(
        db.execute(select(Report).where(Report.job_id == job.id, Report.queue_status == QUEUE_FAILED)).scalars().all()
    )
    now = now_utc()
    for row in rows:
        row.queue_status = QUEUE_QUEUED
        row.status = STATUS_QUEUED
        row.stage = None
        row.queued_at = now
        row.started_at = None
        row.finished_at = None
        row.rerun_requested = False
        row.attempt = int(row.attempt or 0) + 1
    db.flush()
    refresh_job_progress(db, job.id)
    return len(rows)


def cancel_report(db: Session, row: Report) -> None:
    row.queue_status = QUEUE_CANCELLED
    row.status = "failed"
    row.error_code = "CANCELLED"
    row.error_msg = "已取消"
    db.flush()


__all__ = [
    "create_job",
    "get_job_or_404",
    "refresh_job_progress",
    "serialize_job",
    "list_jobs",
    "enqueue_report",
    "enqueue_batch",
    "claim_one",
    "requeue_stale",
    "release_on_shutdown",
    "finish_report",
    "mark_success",
    "mark_failed",
    "maybe_rerun",
    "queue_position",
    "retry_failed",
    "cancel_report",
    "find_report",
]
