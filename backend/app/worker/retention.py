"""数据清理（docs/05 §6、docs/13）。

保留策略来自配置，可被 `/system/preferences` 覆盖（读取失败时用环境变量默认值）：
- inspect_job：`RETENTION_JOB_DAYS`
- inspect_snapshot：`RETENTION_SNAPSHOT_DAYS`
- notify_log：`RETENTION_NOTIFY_DAYS`
- audit_log：`RETENTION_AUDIT_DAYS`
- task_edit_log 的自动保存记录：保留 1 年后按天合并（V1 只做删除）
- 异步导入：临时文件 30 天、失败明细 90 天（`importer.service.purge_old_jobs`）

所有步骤独立 try/except：某张表不存在（分阶段开发）不影响其它清理。
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.core.timeutil import now_utc

logger = get_logger(__name__)


def _retention_days(db: Session, key: str, default: int) -> int:
    """优先读 system_config 的 pref.retain_*（由 audit 模块写入）。"""
    try:
        from app.modules.audit.models import SystemConfig  # type: ignore[attr-defined]

        row = db.execute(select(SystemConfig).where(SystemConfig.config_key == f"pref.{key}")).scalars().first()
        if row is not None and row.config_value:
            return int(row.config_value)
    except Exception:  # 模型不存在或表不存在 → 用默认值
        db.rollback()
    return default


def purge_old_rows(db: Session, *, now=None) -> dict[str, int]:
    now = now or now_utc()
    result: dict[str, int] = {}

    # 1) 检查任务
    try:
        from app.modules.inspect.models import InspectJob

        cutoff = now - timedelta(days=_retention_days(db, "retain_job_days", settings.RETENTION_JOB_DAYS))
        n = db.execute(delete(InspectJob).where(InspectJob.due_at < cutoff)).rowcount or 0
        result["inspect_job"] = int(n)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("清理 inspect_job 失败")

    # 2) 检查明细（分区表：优先 DROP PARTITION，失败回退 DELETE）
    try:
        from app.modules.inspect.models import InspectSnapshot

        cutoff_date = (now - timedelta(days=settings.RETENTION_SNAPSHOT_DAYS)).date()
        n = db.execute(delete(InspectSnapshot).where(InspectSnapshot.check_date < cutoff_date)).rowcount or 0
        result["inspect_snapshot"] = int(n)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("清理 inspect_snapshot 失败")

    # 3) 通知记录
    try:
        from app.modules.alert.models import NotifyLog

        cutoff = now - timedelta(days=settings.RETENTION_NOTIFY_DAYS)
        n = db.execute(delete(NotifyLog).where(NotifyLog.created_at < cutoff)).rowcount or 0
        result["notify_log"] = int(n)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("清理 notify_log 失败")

    # 4) 审计日志
    try:
        from app.modules.audit.models import AuditLog

        cutoff = now - timedelta(days=_retention_days(db, "retain_audit_days", settings.RETENTION_AUDIT_DAYS))
        n = db.execute(delete(AuditLog).where(AuditLog.created_at < cutoff)).rowcount or 0
        result["audit_log"] = int(n)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("清理 audit_log 失败")

    # 5) 运行日志（docs/25 P3）：默认 7 天。它写入频率远高于审计日志，
    #    而价值密度随时间快速衰减 —— 30 天会把表撑大且几乎没人查第 8 天的堆栈。
    try:
        from app.modules.audit.service import prune_sys_log

        n = prune_sys_log(db, days=_retention_days(db, "retain_log_days", settings.RETENTION_LOG_DAYS))
        result["sys_log"] = int(n)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("清理 sys_log 失败")

    # 6) 过期分享令牌标记（不物理删除，便于审计；此处仅统计）
    try:
        from app.modules.task.models import TaskShare

        n = db.execute(select(TaskShare.id).where(TaskShare.expire_at.isnot(None), TaskShare.expire_at < now)).scalars().all()
        result["expired_shares"] = len(n)
    except Exception:
        db.rollback()

    # 7) 异步导入：临时文件 30 天 / 失败明细 90 天（docs/10 §14 约束 5）
    try:
        from app.modules.importer.service import purge_old_jobs

        purged = purge_old_jobs(db, now=now)
        if purged.get("files") or purged.get("error_files"):
            result["import_files"] = int(purged.get("files") or 0) + int(purged.get("error_files") or 0)
    except Exception:
        db.rollback()
        logger.exception("清理导入临时文件失败")

    # 8) 三方接口调用日志（docs/34）：保留 90 天（与接口请求日志 / 推送记录同口径）
    try:
        from app.modules.task.tms_models import TaskTmsApiLog

        cutoff = now - timedelta(days=90)
        n = db.execute(delete(TaskTmsApiLog).where(TaskTmsApiLog.created_at < cutoff)).rowcount or 0
        result["tms_api_log"] = int(n)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("清理 task_tms_api_log 失败")

    if any(result.get(k) for k in ("inspect_job", "inspect_snapshot", "notify_log", "audit_log", "sys_log", "import_files", "tms_api_log")):
        logger.info("数据清理完成：%s", result)
    return result


def run_forever(rt=None, interval_sec: int = 3600) -> None:
    """每小时清理一次。"""
    import time

    from app.db.session import SessionLocal
    from app.worker import runtime as _runtime

    rt = rt or _runtime
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            purge_old_rows(db)
        except Exception:  # pragma: no cover
            logger.exception("清理循环异常")
            db.rollback()
        finally:
            db.close()
        time.sleep(min(interval_sec, 5) if rt.stopping.is_set() else interval_sec)


__all__ = ["purge_old_rows", "run_forever"]
