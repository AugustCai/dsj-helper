"""运维任务超期兜底提醒（docs/18 §4.8，决策 D6）。

规则：`status='resolved'`（待确认）且 `submitted_at < now - N 天` 且 `reminder_sent_at IS NULL`
→ 通知**接收人所属组织的组长 + 管理员**，然后把 `reminder_sent_at` 写now，**只发一次**。

为什么需要：
- 接收人可能休假、离职、调岗，或就是忘了确认；
- 任务会无限期卡在 `resolved`，但 `resolved` 在统计口径上通常算"已处理"，问题被掩盖；
- 反馈方等不到闭环，会重复找上门。

约束：
- **不自动关闭**，仅提醒。责任仍在接收人/组长；
- **不改变业务状态**，只写 `reminder_sent_at`；
- 遵守全局试运行模式（`notify.trial_active()`）——静默时仍写 `reminder_sent_at`（已提醒过，不再重复骚扰）；
- 阈值读 `system_config: task.confirm_reminder_days`，默认 7，便于调整而不发版。

组长解析复用 `ops/leave_service.org_leader_map()`，口径与请假审批完全一致（§4.8.4）。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.modules.task.models import TASK_STATUS_RESOLVED, Task

logger = get_logger(__name__)

DEFAULT_REMINDER_DAYS = 7
CONFIG_KEY = "task.confirm_reminder_days"


def reminder_days(db: Session) -> int:
    """阈值（天）：`system_config: task.confirm_reminder_days`，默认 7，最小 1。"""
    try:
        from app.modules.audit.router import get_config

        raw = get_config(db, CONFIG_KEY)
    except Exception:  # noqa: BLE001 - 配置表缺失时用默认值
        raw = None
    try:
        days = int(raw) if raw not in (None, "") else DEFAULT_REMINDER_DAYS
    except (TypeError, ValueError):
        days = DEFAULT_REMINDER_DAYS
    return max(days, 1)


def _admin_ids(db: Session) -> list[int]:
    try:
        from app.modules.user.models import SysUser

        rows = db.execute(select(SysUser.id).where(SysUser.is_admin.is_(True), SysUser.status == 1)).all()
        return [int(r[0]) for r in rows]
    except Exception:  # noqa: BLE001
        return []


def _receiver_org_map(db: Session, user_ids: set[int]) -> dict[int, int | None]:
    if not user_ids:
        return {}
    try:
        from app.modules.user.models import SysUser

        rows = db.execute(select(SysUser.id, SysUser.org_id).where(SysUser.id.in_(list(user_ids)))).all()
        return {int(r[0]): (int(r[1]) if r[1] else None) for r in rows}
    except Exception:  # noqa: BLE001
        return {}


def _leader_map(db: Session, org_ids: set[int]) -> dict[int, int]:
    if not org_ids:
        return {}
    try:
        from app.modules.ops.leave_service import org_leader_map

        return {int(k): int(v) for k, v in (org_leader_map(db, sorted(org_ids)) or {}).items() if v}
    except Exception:  # noqa: BLE001
        return {}


def tick(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """扫描 resolved 超期未确认的任务，通知组长兜底（只发一次）。返回 `{scanned, reminded, skipped_trial, errors}`。"""
    now = now or now_utc()
    days = reminder_days(db)
    threshold = now - timedelta(days=days)
    result: dict[str, Any] = {"scanned": 0, "reminded": 0, "skipped_trial": 0, "errors": 0, "days": days}

    try:
        rows = list(
            db.execute(
                select(Task).where(
                    Task.status == TASK_STATUS_RESOLVED,
                    Task.submitted_at.isnot(None),
                    Task.submitted_at < threshold,
                    Task.reminder_sent_at.is_(None),
                )
            )
            .scalars()
            .all()
        )
    except Exception as exc:  # noqa: BLE001 - 表缺失/字段缺失都不该让 worker 挂掉
        logger.warning("task_reminder 扫描失败：%s", exc)
        result["errors"] = 1
        return result

    result["scanned"] = len(rows)
    if not rows:
        return result

    # 批量解析组织与组长，避免 N+1
    receiver_ids = {int(r.received_by) for r in rows if r.received_by}
    org_map = _receiver_org_map(db, receiver_ids)
    leaders = _leader_map(db, {oid for oid in org_map.values() if oid})
    admin_ids = set(_admin_ids(db))

    silent = False
    try:
        from app.modules.notify.service import trial_active

        silent = bool(trial_active(db))
    except Exception:  # noqa: BLE001 - 通知模块不可用时按"不静默"处理，但下面发送会失败并记 error
        silent = False

    from app.modules.task.service import _notify  # noqa: PLC0415 - 延迟导入，避免 worker 启动时加载任务模块

    for row in rows:
        try:
            targets: set[int] = set(admin_ids)
            if row.received_by:
                org_id = org_map.get(int(row.received_by))
                if org_id and leaders.get(org_id):
                    targets.add(leaders[org_id])
            targets.discard(None)  # type: ignore[arg-type]
            link = f"/task/{row.id}"
            submitted = as_iso(row.submitted_at)
            if silent:
                result["skipped_trial"] += 1
            else:
                _notify(
                    db,
                    user_ids=sorted(int(t) for t in targets if t),  # type: ignore[arg-type]
                    title=f"任务超期待确认：{row.task_no}",
                    content=f"任务「{row.title}」已提交处理结果满 {days} 天仍未确认（提交时间 {submitted}），请跟进确认或打回。",
                    biz_id=row.id,
                    link=link,
                )
                result["reminded"] += 1
            # 幂等：无论是否静默都写标记，避免试运行结束后集中轰炸
            row.reminder_sent_at = now
            db.flush()
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其它任务
            result["errors"] += 1
            logger.warning("task_reminder 处理失败（task=%s）：%s", getattr(row, "id", "?"), exc)
    return result


def cycle(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """一次完整周期：tick + 心跳（`sys_heartbeat`，便于监控，docs/18 §6.6）。"""
    result = tick(db, now=now)
    try:
        from app.worker import heartbeat

        heartbeat(db, "task_reminder", status="ok" if not result.get("errors") else "degraded", detail=result)
    except Exception:  # noqa: BLE001
        pass
    return result


def run_forever(rt: Any = None, interval: float = 1800.0) -> None:
    """提醒循环（线程/主循环目标）：默认每 30 分钟一次（docs/18 §6.6）。"""
    from app.db.session import SessionLocal
    from app.worker import runtime as _runtime

    rt = rt or _runtime
    logger.info("task_reminder 启动（instance=%s, interval=%ss）", getattr(rt, "instance", "-"), interval)
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            stats = cycle(db)
            try:
                rt.stats["task_reminder"] = stats
            except Exception:  # noqa: BLE001
                pass
            db.commit()
            if stats.get("reminded") or stats.get("skipped_trial"):
                logger.info("任务超期提醒：扫描 %s / 提醒 %s / 试运行静默 %s", stats.get("scanned"), stats.get("reminded"), stats.get("skipped_trial"))
        except Exception:  # noqa: BLE001 - 循环体吞异常
            db.rollback()
            logger.exception("task_reminder 周期失败")
        finally:
            db.close()
        if rt.stopping.wait(interval):
            break
    logger.info("task_reminder 已停止")
