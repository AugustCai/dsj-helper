"""备份业务：入队 / 认领 / 完成 / 列表 / 删除 / 保留策略 / 磁盘保护（docs/29 §5.5）。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import now_utc
from app.modules.backup import dumper
from app.modules.backup.models import (
    SOURCE_MANUAL,
    SOURCE_SCHEDULED,
    SOURCE_UPGRADE,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCESS,
    SysBackupJob,
)

logger = get_logger(__name__)

# 卡在 running 超过这个时长视为 worker 已死（与 report 的 STALE_RUNNING_MINUTES 同量级，
# 但要大于单次备份超时，避免把正在跑的大库备份误判为卡死）
STALE_RUNNING_MINUTES = 40


class BackupBusy(Exception):
    """已有备份在进行中（手动触发返回 409；定时任务改为排队，不抛这个）。"""


# ====================================================================== 入队
def active_backup(db: Session) -> SysBackupJob | None:
    """当前正在跑的备份（没有则 None）。"""
    return (
        db.execute(
            select(SysBackupJob)
            .where(SysBackupJob.status == STATUS_RUNNING)
            .order_by(SysBackupJob.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def enqueue(
    db: Session,
    *,
    triggered_by: int | None = None,
    source: str = SOURCE_MANUAL,
    note: str | None = None,
    allow_duplicate: bool = False,
) -> SysBackupJob:
    """入队一次备份。

    - `allow_duplicate=False`（手动）：已有 running/queued 时抛 `BackupBusy` → 路由层转 409；
    - `allow_duplicate=True`（定时/升级脚本）：排队即可，由 worker 串行执行。
    """
    if not allow_duplicate:
        existing = active_backup(db)
        if existing is None:
            existing = (
                db.execute(select(SysBackupJob).where(SysBackupJob.status == STATUS_QUEUED).limit(1))
                .scalars()
                .first()
            )
        if existing is not None:
            raise BackupBusy(existing.filename)

    row = SysBackupJob(
        filename=dumper.new_filename(),
        status=STATUS_QUEUED,
        triggered_by=triggered_by,
        trigger_source=source,
        note=(note or None) and str(note)[:255],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    logger.info("备份已入队：id=%s filename=%s source=%s by=%s", row.id, row.filename, source, triggered_by)
    return row


def claim_one(db: Session, *, worker_id: str | None = None) -> SysBackupJob | None:
    """领取一条 queued → running。**全局并发 1**：已有 running 时返回 None。"""
    running = int(
        db.execute(select(func.count()).select_from(SysBackupJob).where(SysBackupJob.status == STATUS_RUNNING)).scalar()
        or 0
    )
    if running > 0:
        return None

    stmt = (
        select(SysBackupJob)
        .where(SysBackupJob.status == STATUS_QUEUED)
        .order_by(SysBackupJob.id.asc())
        .limit(1)
    )
    try:
        if db.get_bind().dialect.name == "mysql":
            stmt = stmt.with_for_update(skip_locked=True)
    except Exception:  # noqa: BLE001
        pass
    row = db.execute(stmt).scalars().first()
    if row is None:
        return None

    row.status = STATUS_RUNNING
    row.started_at = now_utc()
    row.worker_id = worker_id
    backup_id = int(row.id)
    # 认领必须单独提交（与 report.claim_one 一致），否则长任务会长期持有行锁
    db.commit()
    db.expire_all()
    return db.get(SysBackupJob, backup_id)


def mark_success(db: Session, row: SysBackupJob, *, size_bytes: int, duration_ms: int, filename: str | None = None) -> None:
    row.status = STATUS_SUCCESS
    row.size_bytes = int(size_bytes)
    row.duration_ms = int(duration_ms)
    row.finished_at = now_utc()
    row.error_msg = None
    if filename:
        row.filename = filename
    db.commit()


def mark_failed(db: Session, row: SysBackupJob, error_msg: str) -> None:
    row.status = STATUS_FAILED
    row.error_msg = str(error_msg)[:500]
    row.finished_at = now_utc()
    db.commit()


def requeue_stale(db: Session, *, minutes: int = STALE_RUNNING_MINUTES, now: datetime | None = None) -> int:
    """回收卡死的 running。**置 failed 而不是重新排队**：

    半截 dump 没有意义，重排会让"备份一直失败"被状态掩盖；判 failed 并写明原因，
    管理员在列表里能直接看到（与 report 的 requeue 语义不同，这里刻意如此）。
    """
    now = now or now_utc()
    threshold = now - timedelta(minutes=minutes)
    try:
        rows = (
            db.execute(
                select(SysBackupJob).where(
                    SysBackupJob.status == STATUS_RUNNING,
                    (SysBackupJob.started_at.is_(None)) | (SysBackupJob.started_at < threshold),
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            row.status = STATUS_FAILED
            row.error_msg = f"执行超时（超过 {minutes} 分钟无响应，可能 worker 异常退出）"
            row.finished_at = now
            dumper.remove_file(row.filename)
        if rows:
            db.commit()
            logger.warning("回收 %s 条卡死的备份任务", len(rows))
        return len(rows)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("回收卡死备份任务失败：%s", exc)
        return 0


def release_on_shutdown(db: Session) -> int:
    """worker 退出时把 running 还给队列（重启后立刻继续，不必等 40 分钟）。"""
    try:
        res = db.execute(
            update(SysBackupJob)
            .where(SysBackupJob.status == STATUS_RUNNING)
            .values(status=STATUS_QUEUED, started_at=None, worker_id=None)
        )
        db.commit()
        return int(res.rowcount or 0)
    except Exception:  # noqa: BLE001
        db.rollback()
        return 0


# ====================================================================== 执行
def execute(db: Session, row: SysBackupJob, *, timeout: int | None = None, runner: Any = None) -> dict[str, Any]:
    """执行一条已认领的备份（供 worker 与 CLI 共用）。

    失败**不抛异常**，而是把 `error_msg` 落库 —— 调用方（worker 线程 / CLI）
    需要的是"这条失败了"，不是让整个循环挂掉。
    """
    from app.core.config import settings

    timeout = int(timeout or getattr(settings, "BACKUP_TIMEOUT_SECONDS", 1800))
    prev = previous_success_size(db)
    try:
        result = dumper.run(
            timeout=timeout,
            filename=row.filename,
            expected_bytes=prev,
            **({"runner": runner} if runner is not None else {}),
        )
    except dumper.BackupError as exc:
        mark_failed(db, row, str(exc))
        return {"id": row.id, "status": STATUS_FAILED, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - 意外异常也要落库，不能让任务永远停在 running
        logger.exception("备份执行异常：id=%s", row.id)
        mark_failed(db, row, f"{type(exc).__name__}: {exc}")
        return {"id": row.id, "status": STATUS_FAILED, "error": str(exc)}

    mark_success(db, row, size_bytes=result.size_bytes, duration_ms=result.duration_ms, filename=result.filename)
    try:
        pruned = prune(db)
    except Exception:  # noqa: BLE001
        logger.warning("保留策略执行失败（不影响本次备份结果）")
        pruned = 0
    return {
        "id": row.id,
        "status": STATUS_SUCCESS,
        "filename": result.filename,
        "size_bytes": result.size_bytes,
        "duration_ms": result.duration_ms,
        "pruned": pruned,
    }


# ====================================================================== 查询
def _base_query(db: Session):
    return select(SysBackupJob)


def list_backups(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
) -> tuple[list[SysBackupJob], int]:
    stmt = _base_query(db)
    count_stmt = select(func.count()).select_from(SysBackupJob)
    if status:
        stmt = stmt.where(SysBackupJob.status == status)
        count_stmt = count_stmt.where(SysBackupJob.status == status)
    total = int(db.execute(count_stmt).scalar() or 0)
    rows = (
        db.execute(
            stmt.order_by(SysBackupJob.created_at.desc(), SysBackupJob.id.desc())
            .offset(max(0, (page - 1) * page_size))
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return list(rows), total


def get(db: Session, backup_id: int) -> SysBackupJob | None:
    return db.get(SysBackupJob, backup_id)


def latest_success(db: Session) -> SysBackupJob | None:
    return (
        db.execute(
            select(SysBackupJob)
            .where(SysBackupJob.status == STATUS_SUCCESS)
            .order_by(SysBackupJob.created_at.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def previous_success_size(db: Session) -> int | None:
    row = latest_success(db)
    return int(row.size_bytes) if row and row.size_bytes else None


def meta(db: Session) -> dict[str, Any]:
    """页面顶部信息：磁盘余量 + 统计 + 下一次定时执行时间。"""
    from app.modules.backup import config_service

    try:
        total, free = dumper._dir_usage(dumper.backup_dir())  # noqa: SLF001 - 同模块内部工具
    except Exception:  # noqa: BLE001
        total, free = 0, 0
    counts = {
        s: int(db.execute(select(func.count()).select_from(SysBackupJob).where(SysBackupJob.status == s)).scalar() or 0)
        for s in (STATUS_QUEUED, STATUS_RUNNING, STATUS_SUCCESS, STATUS_FAILED)
    }
    sched = config_service.load_schedule(db)
    nxt = config_service.next_run_at(sched)
    latest = latest_success(db)
    return {
        "disk_total_bytes": total,
        "disk_free_bytes": free,
        "counts": counts,
        "keep": sched.keep,
        "last_success": _row_brief(latest) if latest else None,
        "next_scheduled_at": nxt.isoformat() if nxt else None,
    }


def _row_brief(row: SysBackupJob) -> dict[str, Any]:
    return {
        "id": row.id,
        "filename": row.filename,
        "size_bytes": row.size_bytes,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


# ====================================================================== 删除 / 保留
def delete_one(db: Session, row: SysBackupJob) -> bool:
    """删记录 + 文件。**文件删不掉也照样删记录**（否则界面会留一条永远失败的条目）。"""
    removed = dumper.remove_file(row.filename)
    db.delete(row)
    db.commit()
    return removed


def prune(db: Session, *, keep: int | None = None) -> int:
    """保留最近 N 份成功的备份，其余删掉。返回删除数量。

    **硬保护**：
    1. 最新一份成功备份永不删（哪怕 keep 配成 0/1）；
    2. `trigger_source='upgrade'` 的最新一份永不删 —— 升级前那张安全网必须留住。

    失败记录不参与保留策略（它们没有文件，且是故障线索，交给管理员手工清理）。
    """
    from app.modules.backup import config_service

    keep = int(keep if keep is not None else config_service.load_schedule(db).keep)
    keep = max(1, keep)

    rows = list(
        db.execute(
            select(SysBackupJob)
            .where(SysBackupJob.status.in_((STATUS_SUCCESS, STATUS_FAILED)))
            .order_by(SysBackupJob.created_at.desc(), SysBackupJob.id.desc())
        )
        .scalars()
        .all()
    )
    success_rows = [r for r in rows if r.status == STATUS_SUCCESS]
    keep_ids: set[int] = set()
    # 保护 1：最新成功
    if success_rows:
        keep_ids.add(success_rows[0].id)
    # 保护 2：最新的升级前备份
    upgrade_rows = [r for r in success_rows if r.trigger_source == SOURCE_UPGRADE]
    if upgrade_rows:
        keep_ids.add(upgrade_rows[0].id)

    victims: list[SysBackupJob] = []
    # 受保护的两份已经占掉名额，其余按"最新优先"最多再留 max(0, keep-1) 份。
    # ⚠️ 早先写成"边遍历边计数"会把受保护的也计进名额，导致 keep=10 时实际只留 9 份；
    #    这里改成"先排除受保护的、再按剩余额度截断"，语义与界面上的「保留 N 份」一致。
    remaining_quota = max(0, keep - len(keep_ids))
    for r in success_rows:
        if r.id in keep_ids:
            continue
        if remaining_quota > 0:
            remaining_quota -= 1
            continue
        victims.append(r)

    if not victims:
        return 0
    for r in victims:
        dumper.remove_file(r.filename)
        db.delete(r)
    db.commit()
    logger.info("保留策略清理 %s 份旧备份（keep=%s）", len(victims), keep)
    return len(victims)


def purge_all(db: Session) -> int:  # pragma: no cover - 仅测试/极端场景
    db.execute(delete(SysBackupJob))
    db.commit()
    return 0
