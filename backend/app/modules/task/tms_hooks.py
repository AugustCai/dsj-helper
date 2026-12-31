"""本地任务动作 → TMS outbox 的钩子（docs/34 §5.4 / §7.3）。

约束：
- 只在**本地事务内写 `task_tms_sync_log`（pending）**，不做任何网络请求；
- 任何异常都吞掉（返回 None），绝不反噬本地建单 / 流转；
- 真正投递由 `tms_sync.kick_deliver_async`（请求提交后短延迟）与 worker 兜底重试完成。
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import local_date_of, now_utc
from app.modules.task import tms_config, tms_mapping, tms_sync, tms_usermap
from app.modules.task.models import (
    TASK_STATUS_PENDING_RECEIVE,
    TMS_LOG_DUPLICATE,
    TMS_LOG_FAILED,
    TMS_LOG_PENDING,
    TMS_LOG_SUCCESS,
    TMS_STATE_SYNCING,
    Task,
)
from app.modules.task.tms_models import TaskTmsSyncLog

logger = get_logger(__name__)


def _progress_percent(db: Session, row: Task) -> int:
    try:
        from app.modules.task import service as _svc

        return int(_svc.compute_progress(row, None).get("percent") or 0)
    except Exception:  # noqa: BLE001
        return 0


def enqueue_progress(
    db: Session,
    row: Task,
    action: str,
    user: Any,
    *,
    content: str | None = None,
    reason: str | None = None,
) -> int | None:
    """本地流转动作 → 写一条进度 outbox（pending）。返回 log_id 或 None（未入队）。"""
    try:
        if not tms_mapping.local_action_needs_progress(action):
            return None
        if not row.tms_task_id:
            return None  # 未关联任务不攒 outbox（避免表膨胀）
        config = tms_config.get_config(db)
        if not (config.get("enabled") and config.get("configured") and config.get("progress_push_enabled", True)):
            return None
        uid = getattr(user, "id", None)
        display = getattr(user, "display_name", None) or getattr(user, "username", None)
        actor_tms = tms_usermap.resolve_tms_name(db, uid, display_name=display) if uid else None
        percent = _progress_percent(db, row)
        payload = tms_mapping.build_progress_payload(
            action,
            percent=percent,
            content=content,
            reason=reason,
            actor_tms_name=actor_tms,
        )
        if not payload:
            return None
        # 本地前置幂等：同任务同日同 content 已成功/重复汇报过 → 不再入队
        today = local_date_of(now_utc())
        if payload.get("content") and payload.get("statusAfter") is None:
            recent = (
                db.execute(
                    select(TaskTmsSyncLog)
                    .where(
                        TaskTmsSyncLog.task_id == row.id,
                        TaskTmsSyncLog.action == "progress",
                        TaskTmsSyncLog.status.in_([TMS_LOG_SUCCESS, TMS_LOG_DUPLICATE, TMS_LOG_PENDING]),
                    )
                    .order_by(TaskTmsSyncLog.id.desc())
                    .limit(10)
                )
                .scalars()
                .all()
            )
            for r in recent:
                if r.created_at and local_date_of(r.created_at) != today:
                    continue
                try:
                    old = json.loads(r.request_payload or "{}")
                except (TypeError, ValueError):
                    continue
                if old.get("content") == payload.get("content") and old.get("statusAfter") == payload.get("statusAfter"):
                    return None
        log = TaskTmsSyncLog(
            direction="out",
            action="progress",
            task_id=row.id,
            tms_task_id=row.tms_task_id,
            trigger="hook",
            local_action=action,
            status=TMS_LOG_PENDING,
            attempts=0,
            request_payload=json.dumps(payload, ensure_ascii=False, default=str),
            operator_id=uid,
        )
        db.add(log)
        db.flush()
        return int(log.id)
    except Exception as exc:  # noqa: BLE001 - 钩子绝不影响本地流程
        logger.warning("TMS 进度入队失败（task=%s action=%s）：%s", getattr(row, "id", None), action, exc)
        return None


def enqueue_task_create(db: Session, row: Task, user: Any) -> int | None:
    """新建任务勾选「同步到三方」→ 写一条 task_create outbox。"""
    try:
        config = tms_config.get_config(db)
        if not (config.get("enabled") and config.get("configured")):
            return None
        snap = tms_sync.task_to_snapshot(db, row, config)
        log = TaskTmsSyncLog(
            direction="out",
            action="task_create",
            task_id=row.id,
            tms_task_id=None,
            trigger="hook",
            status=TMS_LOG_PENDING,
            attempts=0,
            request_payload=json.dumps(snap, ensure_ascii=False, default=str),
            operator_id=getattr(user, "id", None),
        )
        db.add(log)
        db.flush()
        return int(log.id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("TMS 建单同步入队失败（task=%s）：%s", getattr(row, "id", None), exc)
        return None


def tms_brief(db: Session, row: Task, user: Any = None) -> dict[str, Any]:
    """详情页 `tms` 状态块（docs/34 §8.2）；判定全在后端。读取失败降级为不可推送。"""
    try:
        config = tms_config.get_config(db)
        enabled = bool(config.get("enabled") and config.get("configured"))
        linked = row.tms_task_id is not None
        pending_local = False
        if linked:
            try:
                snap = tms_sync.task_to_snapshot(db, row, config)
                pending_local = bool(row.tms_sync_hash) and tms_sync.hash_snapshot(snap) != row.tms_sync_hash
            except Exception:  # noqa: BLE001
                pending_local = False
        reason = ""
        can_push = True
        if not enabled:
            can_push = False
            reason = "三方对接未开启" if not config.get("enabled") else "三方对接未配置"
        elif row.tms_sync_state == TMS_STATE_SYNCING:
            can_push = False
            reason = "该任务正在同步中"
        elif row.status == TASK_STATUS_PENDING_RECEIVE:
            can_push = True  # 待接收任务也允许推送（TMS 侧为未启动）
        state = row.tms_sync_state or ("linked" if linked else "")
        return {
            "enabled": enabled,
            "configured": bool(config.get("configured")),
            "linked": linked,
            "tms_task_id": row.tms_task_id,
            "tms_seq_no": row.tms_seq_no,
            "tms_status": row.tms_status,
            "tms_status_label": tms_mapping.tms_status_label(row.tms_status) if row.tms_status else "",
            "tms_progress_percent": row.tms_progress_percent,
            "origin": row.tms_origin or "",
            "synced_at": row.tms_synced_at,
            "state": state,
            "error": row.tms_sync_error,
            "pending_local_change": pending_local,
            "conflict_fields": [],
            "can_push": can_push,
            "can_push_reason": reason,
            "can_resolve": bool(enabled and row.tms_sync_state == "conflict"),
        }
    except Exception as exc:  # noqa: BLE001 - 绝不弄挂详情接口
        logger.warning("读取 TMS 状态失败（task=%s）：%s", getattr(row, "id", None), exc)
        return {
            "enabled": False,
            "configured": False,
            "linked": bool(getattr(row, "tms_task_id", None)),
            "tms_task_id": getattr(row, "tms_task_id", None),
            "tms_seq_no": getattr(row, "tms_seq_no", None),
            "tms_status": getattr(row, "tms_status", None),
            "tms_status_label": "",
            "tms_progress_percent": getattr(row, "tms_progress_percent", None),
            "origin": getattr(row, "tms_origin", "") or "",
            "synced_at": None,
            "state": "",
            "error": None,
            "pending_local_change": False,
            "conflict_fields": [],
            "can_push": False,
            "can_push_reason": "状态读取失败",
            "can_resolve": False,
        }


def meta(db: Session) -> dict[str, Any]:
    """`/tasks/tms/meta`：只下发布尔状态，不泄露配置值。"""
    config = tms_config.get_config(db)
    enabled = bool(config.get("enabled") and config.get("configured"))
    return {
        "configured": bool(config.get("configured")),
        "enabled": enabled,
        "can_sync": enabled,
        "can_push": enabled,
        "category_map_ready": True,
    }
