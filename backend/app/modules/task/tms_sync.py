"""TMS 同步引擎（docs/34 §7）：拉取（三向合并 / 导入建单 / 进度入库）、推送任务、进度 outbox 投递与重试。"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError, validation_error
from app.core.logging import get_logger
from app.core.timeutil import local_date_of, local_day_start_utc, local_tz, now_utc, today_local
from app.modules.task import tms_config, tms_mapping, tms_usermap
from app.modules.task.models import (
    ACT_TMS_IMPORT,
    ACT_TMS_PROGRESS,
    PROGRESS_SOURCE_TMS,
    TASK_STATUS_CLOSED,
    TASK_STATUS_PENDING_RECEIVE,
    TASK_STATUS_PROCESSING,
    TASK_STATUS_RESOLVED,
    TASK_STATUS_SUSPENDED,
    TMS_LOG_CONFLICT,
    TMS_LOG_DUPLICATE,
    TMS_LOG_FAILED,
    TMS_LOG_PENDING,
    TMS_LOG_SKIPPED,
    TMS_LOG_SUCCESS,
    TMS_ORIGIN_PULL,
    TMS_ORIGIN_PUSH,
    TMS_STATE_CONFLICT,
    TMS_STATE_FAILED,
    TMS_STATE_LINKED,
    TMS_STATE_MISSING,
    TMS_STATE_SYNCING,
    TASK_TYPE_OPS,
    Task,
    TaskCategory,
    TaskProgress,
    TaskSubtask,
)
from app.modules.task.tms_client import TmsClient, TmsResult, client_from_config
from app.modules.task.tms_models import TaskTmsSyncLog
from app.modules.user.models import SysUser

logger = get_logger(__name__)

SNAPSHOT_KEYS = (
    "title",
    "categoryName",
    "urgencyName",
    "ownerName",
    "reporterName",
    "assigneeNames",
    "receivedDate",
    "planStartDate",
    "planEndDate",
    "requirement",
    "requirementType",
)

# 重试退避（秒）：30s / 2m / 10m / 30m / 1h
RETRY_BACKOFF = [30, 120, 600, 1800, 3600]
MAX_ATTEMPTS = 5


# ====================================================================== 错误
def _err(code: str, msg: str, status: int = 422, detail: dict[str, Any] | None = None) -> AppError:
    return AppError(code, msg, status, detail or {})


def ensure_enabled(config: dict[str, Any]) -> None:
    if not config.get("configured"):
        raise _err("TMS_NOT_CONFIGURED", "三方任务系统未配置（请先在 系统设置 → 工作任务 填 Base URL 与秘钥）")
    if not config.get("enabled"):
        raise _err("TMS_DISABLED", "三方对接未开启（请先在 系统设置 → 工作任务 打开「开启三方」）")


def translate_error(res: TmsResult) -> str:
    """把 TMS 返回翻译成可读中文（尽量点名问题）。"""
    kind = res.error_kind or ""
    http = res.http_status
    if kind == "timeout":
        return res.error_msg or "请求三方系统超时"
    if kind == "network":
        return res.error_msg or "连接三方系统失败"
    if kind == "parse":
        return res.error_msg or "三方接口返回无法解析"
    if res.biz_code == 40301 or http == 403:
        return "三方系统秘钥错误或未配置（请联系 TMS 管理员核对秘钥）"
    if res.biz_code == 40902 or http == 409:
        return "重复汇报（三方已收到相同内容，视为成功）"
    if res.biz_code == 40401 or http == 404:
        return f"三方任务不存在（可能已被删除）：{res.msg}" if res.msg else "三方任务不存在（可能已被删除）"
    if res.biz_code == 40002:
        return f"三方业务规则拒绝：{res.msg}"
    if res.biz_code == 40001:
        return f"三方参数校验失败：{res.msg}"
    if res.msg:
        return res.msg
    return f"三方接口返回异常（HTTP {http}）"


# ====================================================================== 日志
def create_log(
    db: Session,
    *,
    direction: str,
    action: str,
    task_id: int | None = None,
    tms_task_id: int | None = None,
    trigger: str = "manual",
    local_action: str | None = None,
    status: str = TMS_LOG_PENDING,
    payload: Any = None,
    operator_id: int | None = None,
) -> TaskTmsSyncLog:
    row = TaskTmsSyncLog(
        direction=direction,
        action=action,
        task_id=task_id,
        tms_task_id=tms_task_id,
        trigger=trigger,
        local_action=local_action,
        status=status,
        attempts=0,
        request_payload=json.dumps(payload, ensure_ascii=False, default=str) if payload is not None else None,
        operator_id=operator_id,
    )
    db.add(row)
    db.flush()
    return row


def _fill_log_from_result(log: TaskTmsSyncLog, res: TmsResult, *, status: str, error_msg: str | None = None) -> None:
    log.status = status
    log.http_status = res.http_status
    log.biz_code = res.biz_code
    log.trace_id = res.trace_id
    log.duration_ms = res.duration_ms
    log.response_summary = (res.response_text or "")[:4000] or None
    log.error_msg = (error_msg or None) and str(error_msg)[:500]
    log.updated_at = now_utc()


def log_to_dict(row: TaskTmsSyncLog) -> dict[str, Any]:
    payload = None
    if row.request_payload:
        try:
            payload = json.loads(row.request_payload)
        except (TypeError, ValueError):
            payload = None
    return {
        "id": row.id,
        "direction": row.direction,
        "action": row.action,
        "task_id": row.task_id,
        "tms_task_id": row.tms_task_id,
        "trigger": row.trigger,
        "local_action": row.local_action,
        "status": row.status,
        "attempts": int(row.attempts or 0),
        "http_status": row.http_status,
        "biz_code": row.biz_code,
        "trace_id": row.trace_id,
        "request_payload": payload,
        "response_summary": row.response_summary,
        "error_msg": row.error_msg,
        "duration_ms": row.duration_ms,
        "operator_id": row.operator_id,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


# ====================================================================== 分类 / 人员 / 快照
def _category_name_of(db: Session, category_id: int | None) -> str | None:
    if not category_id:
        return None
    cat = db.get(TaskCategory, int(category_id))
    return cat.name if cat is not None else None


def category_local_to_tms(db: Session, row: Task, config: dict[str, Any]) -> str | None:
    """本地分类 → TMS 大类名：category_map 覆盖优先，其次同名（本地分类名）。"""
    for item in config.get("category_map") or []:
        try:
            if int(item.get("category_id")) == int(row.category_id):
                return str(item.get("tms_name") or "").strip() or None
        except (TypeError, ValueError):
            continue
    return _category_name_of(db, row.category_id)


def tms_category_to_local_id(db: Session, name: str | None, config: dict[str, Any], *, task_type: str | None = None) -> int | None:
    n = (name or "").strip()
    if not n:
        return _fallback_category_id(db, config)
    for item in config.get("category_map") or []:
        if str(item.get("tms_name") or "").strip() == n:
            try:
                return int(item.get("category_id"))
            except (TypeError, ValueError):
                break
    rows = db.execute(select(TaskCategory).where(TaskCategory.name == n)).scalars().all()
    if rows:
        if task_type:
            for r in rows:
                if r.task_type == task_type:
                    return int(r.id)
        enabled = [r for r in rows if r.enabled]
        return int((enabled or rows)[0].id)
    return _fallback_category_id(db, config)


def _fallback_category_id(db: Session, config: dict[str, Any]) -> int | None:
    if config.get("default_category_id"):
        try:
            return int(config["default_category_id"])
        except (TypeError, ValueError):
            pass
    row = db.execute(select(TaskCategory).where(TaskCategory.task_type == TASK_TYPE_OPS, TaskCategory.code == "ops_other")).scalar_one_or_none()
    if row is not None:
        return int(row.id)
    row = db.execute(select(TaskCategory).where(TaskCategory.name == "其他工作")).scalars().first()
    return int(row.id) if row is not None else None


def _display_names(db: Session, ids: list[int | None]) -> dict[int, str]:
    wanted = [int(i) for i in ids if i]
    if not wanted:
        return {}
    rows = db.execute(select(SysUser.id, SysUser.display_name).where(SysUser.id.in_(set(wanted)))).all()
    return {int(r[0]): (r[1] or "") for r in rows}


def _subtask_assignee_ids(db: Session, task_id: int) -> list[int]:
    try:
        subs = db.execute(select(TaskSubtask).where(TaskSubtask.task_id == task_id)).scalars().all()
    except Exception:  # noqa: BLE001
        return []
    out: list[int] = []
    for s in subs:
        if (s.status or "") == "canceled":
            continue
        ids = list(s.assignee_ids or [])
        if s.assignee_id:
            ids.append(s.assignee_id)
        for i in ids:
            try:
                v = int(i)
            except (TypeError, ValueError):
                continue
            if v and v not in out:
                out.append(v)
    return out


def _markdown_to_plain(text: str | None) -> str:
    s = str(text or "")
    s = re.sub(r"```.*?```", "", s, flags=re.S)
    s = re.sub(r"^#{1,6}\s*", "", s, flags=re.M)
    s = re.sub(r"[*_`>]+", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def task_to_snapshot(db: Session, row: Task, config: dict[str, Any]) -> dict[str, Any]:
    """本地任务 → 映射字段快照（参与同步的 11 个键；空值统一为 '' / None）。"""
    owner_uid = row.received_by or row.owner_id
    assignee_ids: list[int] = []
    if row.assignee_id:
        assignee_ids.append(int(row.assignee_id))
    for sid in _subtask_assignee_ids(db, row.id):
        if sid not in assignee_ids:
            assignee_ids.append(sid)
    uids = [owner_uid, row.reporter_user_id, *assignee_ids]
    names = _display_names(db, uids)

    def tms_name_of(uid: int | None) -> str | None:
        if not uid:
            return None
        return tms_usermap.resolve_tms_name(db, int(uid), display_name=names.get(int(uid)))

    owner_name = tms_name_of(owner_uid)
    assignee_names = [tms_usermap.resolve_tms_name(db, i, display_name=names.get(i)) for i in assignee_ids]
    assignee_names = [n for n in assignee_names if n]
    reporter_name_raw = (row.reporter_name or "").strip()
    reporter_name = reporter_name_raw if reporter_name_raw and tms_usermap.known_user_exists(db, reporter_name_raw) else None
    received = row.tms_received_date or local_date_of(row.created_at) or today_local()
    plan_start = local_date_of(row.received_at) or received
    plan_end = local_date_of(row.due_at)
    requirement = tms_mapping.truncate_text(_markdown_to_plain(row.content_md), 5000, suffix="…（已截断）")
    rt_map = config.get("requirement_type_map") or {}
    req_type = rt_map.get("alert") if (row.source == "alert" and rt_map.get("alert")) else rt_map.get("default", "新增需求")
    return {
        "title": (row.title or "").strip(),
        "categoryName": category_local_to_tms(db, row, config) or "",
        "urgencyName": tms_mapping.urgency_of(row.priority, config.get("urgency_map")),
        "ownerName": owner_name or "",
        "reporterName": reporter_name or "",
        "assigneeNames": tms_mapping.join_names(assignee_names),
        "receivedDate": received.isoformat() if received else "",
        "planStartDate": plan_start.isoformat() if plan_start else "",
        "planEndDate": plan_end.isoformat() if plan_end else "",
        "requirement": requirement,
        "requirementType": req_type or "新增需求",
    }


def snapshot_from_item(item: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """TMS query item → 同一口径的映射字段快照。"""
    return {
        "title": str(item.get("title") or "").strip(),
        "categoryName": str(item.get("categoryName") or "").strip(),
        "urgencyName": str(item.get("urgencyName") or "").strip(),
        "ownerName": str(item.get("ownerName") or "").strip(),
        "reporterName": str(item.get("reporterName") or "").strip(),
        "assigneeNames": tms_mapping.join_names(tms_mapping.split_names(item.get("assigneeNames"))),
        "receivedDate": str(item.get("receivedDate") or "")[:10],
        "planStartDate": str(item.get("planStartDate") or "")[:10],
        "planEndDate": str(item.get("planEndDate") or "")[:10],
        "requirement": str(item.get("requirement") or "").strip(),
        "requirementType": str(item.get("requirementType") or "新增需求").strip(),
    }


def hash_snapshot(snap: dict[str, Any] | None) -> str:
    data = snap or {}
    norm = {k: (data.get(k) or "") for k in SNAPSHOT_KEYS}
    raw = json.dumps(norm, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _norm(val: Any) -> str:
    return str(val if val is not None else "").strip()


# ====================================================================== 推送任务
def _validate_outbound(db: Session, config: dict[str, Any], snap: dict[str, Any]) -> None:
    title = snap.get("title") or ""
    if not (2 <= len(title) <= 120):
        raise _err("TMS_TITLE_INVALID", f"任务标题长度需在 2~120 字之间（当前 {len(title)} 字，三方系统上限 120 字）", detail={"length": len(title)})
    owner = (snap.get("ownerName") or "").strip()
    if not owner:
        raise _err("TMS_USER_NOT_MAPPED", "任务负责人未配置三方系统显示名，请在 系统设置 → 工作任务 → 用户名称映射 配置", detail={"field": "ownerName"})
    if config.get("strict_user_check"):
        known_ok = bool(config.get("known_categories"))
        cat = (snap.get("categoryName") or "").strip()
        if not cat:
            raise _err("TMS_CATEGORY_NOT_MAPPED", "任务分类未映射到三方大类，请在 系统设置 → 工作任务 → 字段映射 配置")
        if known_ok:
            state = tms_config.get_state(db)
            cats = {str(x).strip() for x in (state.get("known_categories") or []) if str(x).strip()}
            if cats and cat not in cats:
                raise _err(
                    "TMS_CATEGORY_NOT_MAPPED",
                    f"本地分类「{cat}」在三方系统不存在同名大类，请修改本地分类名或在 系统设置 → 工作任务 配置大类覆盖",
                    detail={"category": cat},
                )
        for field, name in [("ownerName", owner), *[("assigneeNames", n) for n in tms_mapping.split_names(snap.get("assigneeNames"))]]:
            if not tms_usermap.known_user_exists(db, name):
                raise _err(
                    "TMS_USER_NOT_FOUND",
                    f"用户「{name}」在三方系统不存在，请到 系统设置 → 工作任务 → 用户名称映射 修正（或先点测试连接刷新三方用户名单）",
                    detail={"field": field, "name": name},
                )


def _apply_push_success(db: Session, row: Task, res: TmsResult, snap: dict[str, Any], *, created: bool) -> None:
    data = res.data if isinstance(res.data, dict) else {}
    task_obj = data.get("task") if isinstance(data.get("task"), dict) else {}
    tid = res.task_id
    if tid is not None:
        row.tms_task_id = int(tid)
    seq = task_obj.get("seqNo", data.get("seqNo"))
    if seq is not None:
        row.tms_seq_no = str(seq)[:32]
    if not row.tms_origin:
        row.tms_origin = TMS_ORIGIN_PUSH
    row.tms_sync_state = TMS_STATE_LINKED
    row.tms_status = str(task_obj.get("status") or row.tms_status or "NOT_STARTED")
    if task_obj.get("progressPercent") is not None:
        try:
            row.tms_progress_percent = int(task_obj["progressPercent"])
        except (TypeError, ValueError):
            pass
    row.tms_snapshot = dict(snap)
    row.tms_sync_hash = hash_snapshot(snap)
    row.tms_synced_at = now_utc()
    row.tms_sync_error = None


def push_task(
    db: Session,
    row: Task,
    *,
    operator_id: int | None = None,
    trigger: str = "manual",
    log: TaskTmsSyncLog | None = None,
) -> dict[str, Any]:
    """把本地任务推送到 TMS（未关联 → create；已关联 → update）。失败抛出 AppError 或返回 error 字段。"""
    config = tms_config.get_config(db)
    ensure_enabled(config)
    if row.tms_sync_state == TMS_STATE_SYNCING:
        raise _err("TMS_SYNC_BUSY", "该任务正在同步中，请稍后再试", 409)
    snap = task_to_snapshot(db, row, config)
    _validate_outbound(db, config, snap)
    creating = row.tms_task_id is None
    action = "task_create" if creating else "task_update"
    if log is None:
        log = create_log(
            db, direction="out", action=action, task_id=row.id, tms_task_id=row.tms_task_id,
            trigger=trigger, status=TMS_LOG_PENDING, payload=snap, operator_id=operator_id,
        )
    else:
        log.action = action
        log.request_payload = json.dumps(snap, ensure_ascii=False, default=str)
    row.tms_sync_state = TMS_STATE_SYNCING
    db.flush()

    payload: dict[str, Any] = {k: v for k, v in snap.items() if v not in (None, "")}
    if not creating:
        payload["taskId"] = int(row.tms_task_id)

    client = client_from_config(config, db=db, log_ctx={"sync_log_id": log.id, "task_id": row.id, "operator_id": operator_id, "trigger": trigger})
    res = client.save(payload)
    if res.ok:
        _apply_push_success(db, row, res, snap, created=creating)
        _fill_log_from_result(log, res, status=TMS_LOG_SUCCESS)
        log.tms_task_id = row.tms_task_id
        log.attempts = int(log.attempts or 0) + 1
        log.next_retry_at = None
        db.flush()
        return {"ok": True, "action": "create" if creating else "update", "tms_task_id": row.tms_task_id, "tms_seq_no": row.tms_seq_no, "tms_status": row.tms_status, "log_id": log.id}
    # 失败
    msg = translate_error(res)
    row.tms_sync_state = TMS_STATE_MISSING if res.error_kind == "not_found" else TMS_STATE_FAILED
    row.tms_sync_error = msg[:500]
    _fill_log_from_result(log, res, status=TMS_LOG_SKIPPED if res.error_kind in ("param", "biz", "not_found", "auth") else TMS_LOG_FAILED, error_msg=msg)
    log.attempts = int(log.attempts or 0) + 1
    if res.error_kind in ("timeout", "network") or (res.http_status or 0) >= 500:
        log.status = TMS_LOG_FAILED
        log.next_retry_at = now_utc() + timedelta(seconds=RETRY_BACKOFF[min(int(log.attempts or 1), len(RETRY_BACKOFF)) - 1]) if int(log.attempts or 0) < MAX_ATTEMPTS else None
    if res.error_kind == "auth":
        tms_config.patch_state(db, auth_error=True)
    db.flush()
    return {"ok": False, "action": "create" if creating else "update", "tms_task_id": row.tms_task_id, "error": msg, "log_id": log.id, "error_kind": res.error_kind, "http_status": res.http_status, "biz_code": res.biz_code}


# ====================================================================== 进度 outbox 投递
def deliver_log(db: Session, log_id: int) -> str | None:
    """投递一条 outbox 日志（progress / task_create / task_update）。返回最新状态。"""
    log = db.get(TaskTmsSyncLog, int(log_id))
    if log is None:
        return None
    if log.status not in (TMS_LOG_PENDING, TMS_LOG_FAILED):
        if log.status != TMS_LOG_FAILED:
            return log.status
        # failed 仅在到点重试时进入
        if log.next_retry_at is not None and log.next_retry_at > now_utc():
            return log.status
    config = tms_config.get_config(db)
    if not config.get("enabled") or not config.get("configured"):
        log.status = TMS_LOG_SKIPPED
        log.error_msg = "三方对接未开启或未配置"
        log.next_retry_at = None
        db.flush()
        return log.status
    if log.action in ("task_create", "task_update"):
        row = db.get(Task, int(log.task_id)) if log.task_id else None
        if row is None:
            log.status = TMS_LOG_SKIPPED
            log.error_msg = "任务不存在"
            log.next_retry_at = None
            db.flush()
            return log.status
        try:
            out = push_task(db, row, operator_id=log.operator_id, trigger=log.trigger, log=log)
            if out.get("ok"):
                log.status = TMS_LOG_SUCCESS
            # 失败状态由 push_task 写入同一行
            db.flush()
            return log.status
        except AppError as exc:
            log.status = TMS_LOG_SKIPPED
            log.error_msg = exc.message[:500]
            log.next_retry_at = None
            db.flush()
            return log.status
    if log.action != "progress":
        return log.status
    row = db.get(Task, int(log.task_id)) if log.task_id else None
    if row is None:
        log.status = TMS_LOG_SKIPPED
        log.error_msg = "任务不存在"
        log.next_retry_at = None
        db.flush()
        return log.status
    if not row.tms_task_id:
        log.status = TMS_LOG_SKIPPED
        log.error_msg = "任务未关联三方任务"
        log.next_retry_at = None
        db.flush()
        return log.status
    payload: dict[str, Any] = {}
    try:
        payload = json.loads(log.request_payload or "{}")
    except (TypeError, ValueError):
        payload = {}
    body = dict(payload)
    body["taskId"] = int(row.tms_task_id)
    client = client_from_config(config, db=db, log_ctx={"sync_log_id": log.id, "task_id": row.id, "operator_id": log.operator_id, "trigger": log.trigger})
    res = client.progress(body)
    log.attempts = int(log.attempts or 0) + 1
    if res.ok:
        _fill_log_from_result(log, res, status=TMS_LOG_SUCCESS)
        log.next_retry_at = None
        data = res.data if isinstance(res.data, dict) else {}
        t = data.get("task") if isinstance(data.get("task"), dict) else None
        if t:
            if t.get("status"):
                row.tms_status = str(t["status"])[:24]
            if t.get("progressPercent") is not None:
                try:
                    row.tms_progress_percent = int(t["progressPercent"])
                except (TypeError, ValueError):
                    pass
        row.tms_synced_at = now_utc()
        if row.tms_sync_state in (TMS_STATE_FAILED, ""):
            row.tms_sync_state = TMS_STATE_LINKED
        db.flush()
        return log.status
    msg = translate_error(res)
    kind = res.error_kind
    if kind == "duplicate":
        _fill_log_from_result(log, res, status=TMS_LOG_DUPLICATE, error_msg=None)
        log.next_retry_at = None
    elif kind in ("param", "biz", "not_found", "auth"):
        _fill_log_from_result(log, res, status=TMS_LOG_SKIPPED, error_msg=msg)
        log.next_retry_at = None
        if kind == "auth":
            tms_config.patch_state(db, auth_error=True)
        if kind == "not_found":
            row.tms_sync_state = TMS_STATE_MISSING
            row.tms_sync_error = msg[:500]
    else:
        _fill_log_from_result(log, res, status=TMS_LOG_FAILED, error_msg=msg)
        if int(log.attempts or 0) >= MAX_ATTEMPTS:
            log.next_retry_at = None
        else:
            delay = RETRY_BACKOFF[min(int(log.attempts or 1), len(RETRY_BACKOFF)) - 1]
            log.next_retry_at = now_utc() + timedelta(seconds=delay)
    db.flush()
    return log.status


def deliver_pending(db: Session, *, limit: int = 30) -> dict[str, int]:
    """worker 兜底：扫 pending / 到期 failed 的 outbox 行并投递。"""
    now = now_utc()
    rows = (
        db.execute(
            select(TaskTmsSyncLog)
            .where(
                TaskTmsSyncLog.status.in_([TMS_LOG_PENDING, TMS_LOG_FAILED]),
                TaskTmsSyncLog.action.in_(["progress", "task_create", "task_update"]),
                (TaskTmsSyncLog.next_retry_at.is_(None)) | (TaskTmsSyncLog.next_retry_at <= now),
                TaskTmsSyncLog.attempts < MAX_ATTEMPTS,
            )
            .order_by(TaskTmsSyncLog.id.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    stats = {"scanned": len(rows), "delivered": 0, "failed": 0}
    for log in rows:
        try:
            st = deliver_log(db, log.id)
            if st == TMS_LOG_SUCCESS or st == TMS_LOG_DUPLICATE:
                stats["delivered"] += 1
            elif st == TMS_LOG_FAILED:
                stats["failed"] += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不拖垮其它
            logger.warning("TMS outbox 投递失败（log=%s）：%s", log.id, exc)
            stats["failed"] += 1
    db.flush()
    return stats


def kick_deliver_async(log_id: int, delay: float = 0.15) -> None:
    """业务请求提交后尽快投递（后台短延迟线程；worker 每分钟兜底重试）。测试环境不启动线程。"""
    import os

    if os.environ.get("APP_ENV", "") == "test" or os.environ.get("PYTEST_CURRENT_TEST"):
        return

    def _run() -> None:
        try:
            from app.db.session import SessionLocal

            s = SessionLocal()
            try:
                deliver_log(s, log_id)
                s.commit()
            finally:
                s.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("TMS 异步投递失败（由 worker 兜底）：%s", exc)

    t = threading.Timer(delay, _run)
    t.daemon = True
    t.start()


# ====================================================================== 拉取 / 导入 / 三向合并
def _parse_tms_utc(value: Any) -> datetime | None:
    """TMS 时间串（本地时间 YYYY-MM-DD HH:mm:ss）→ UTC naive。"""
    if not value:
        return None
    s = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:19], fmt)
            return dt.replace(tzinfo=local_tz()).astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            continue
    return None


def _parse_ymd(value: Any) -> date | None:
    s = str(value or "").strip()[:10]
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _due_from_ymd(d: date | None) -> datetime | None:
    if d is None:
        return None
    dt = datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=local_tz())
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _fallback_owner_id(db: Session, config: dict[str, Any], operator_id: int | None) -> int | None:
    for cand in (config.get("fallback_owner_user_id"), operator_id):
        if cand:
            u = db.get(SysUser, int(cand))
            if u is not None and int(getattr(u, "status", 1) or 0) == 1:
                return int(u.id)
    u = db.execute(select(SysUser).where(SysUser.status == 1).order_by(SysUser.id.asc())).scalars().first()
    if u is not None:
        return int(u.id)
    return None


def _collect_known(db: Session, items: list[dict[str, Any]]) -> None:
    users: set[str] = set()
    cats: set[str] = set()
    urgs: set[str] = set()
    for it in items:
        for key in ("ownerName", "reporterName"):
            if it.get(key):
                users.add(str(it[key]).strip())
        for n in tms_mapping.split_names(it.get("assigneeNames")):
            users.add(n)
        if it.get("categoryName"):
            cats.add(str(it["categoryName"]).strip())
        if it.get("urgencyName"):
            urgs.add(str(it["urgencyName"]).strip())
    if not (users or cats or urgs):
        return
    state = tms_config.get_state(db)
    for key, new in (("known_users", users), ("known_categories", cats), ("known_urgencies", urgs)):
        cur = [str(x) for x in (state.get(key) or []) if str(x).strip()]
        seen = set(cur)
        for x in new:
            if x and x not in seen:
                cur.append(x)
                seen.add(x)
        state[key] = cur[-2000:]
    tms_config.set_state(db, state)


def _apply_remote_field(db: Session, row: Task, key: str, value: str, config: dict[str, Any]) -> None:
    v = str(value or "").strip()
    if key == "title":
        if v:
            row.title = v[:255]
    elif key == "categoryName":
        cid = tms_category_to_local_id(db, v, config)
        if cid:
            row.category_id = cid
    elif key == "urgencyName":
        if v:
            row.priority = tms_mapping.priority_of_urgency(v)
    elif key == "ownerName":
        uid = tms_usermap.resolve_local_user(db, v)
        if uid:
            row.owner_id = uid
            if row.status != TASK_STATUS_PENDING_RECEIVE:
                row.received_by = uid
    elif key == "assigneeNames":
        for n in tms_mapping.split_names(v):
            uid = tms_usermap.resolve_local_user(db, n)
            if uid:
                row.assignee_id = uid
                break
    elif key == "reporterName":
        row.reporter_name = v[:64]
        uid = tms_usermap.resolve_local_user(db, v)
        if uid:
            row.reporter_user_id = uid
    elif key == "receivedDate":
        d = _parse_ymd(v)
        if d:
            row.tms_received_date = d
    elif key == "planEndDate":
        d = _parse_ymd(v)
        if d:
            row.due_at = _due_from_ymd(d)
    elif key == "requirement":
        row.content_md = v
    # planStartDate / requirementType 本地无独立字段：仅入快照


def _import_progresses(db: Session, row: Task, item: dict[str, Any], fallback_actor_id: int) -> int:
    progresses = item.get("progresses")
    if not isinstance(progresses, list):
        return 0
    added = 0
    for p in progresses:
        if not isinstance(p, dict):
            continue
        content = str(p.get("content") or "").strip()
        if not content:
            continue
        created_raw = str(p.get("createdAt") or "")
        author = str(p.get("authorName") or "").strip()
        ref = hashlib.sha1(f"{row.id}|{created_raw}|{author}|{content}".encode("utf-8")).hexdigest()
        exists = db.execute(
            select(TaskProgress.id).where(TaskProgress.task_id == row.id, TaskProgress.tms_ref == ref)
        ).first()
        if exists:
            continue
        actor = tms_usermap.resolve_local_user(db, author) or fallback_actor_id
        try:
            pct = int(p.get("percent")) if p.get("percent") is not None else None
        except (TypeError, ValueError):
            pct = None
        db.add(
            TaskProgress(
                task_id=row.id,
                actor_id=actor,
                action=ACT_TMS_PROGRESS,
                from_status=None,
                to_status=None,
                content=content[:2000],
                file_ids=None,
                source=PROGRESS_SOURCE_TMS,
                tms_ref=ref,
                tms_author=author or None,
                tms_percent=pct,
                created_at=_parse_tms_utc(created_raw) or now_utc(),
            )
        )
        added += 1
    return added


def create_local_from_tms(db: Session, item: dict[str, Any], config: dict[str, Any], *, operator_id: int | None = None) -> Task:
    """从 TMS query item 导入新建本地任务（docs/34 §7.1）。"""
    from app.core.ids import next_no

    tid = item.get("id")
    snap = snapshot_from_item(item, config)
    tms_status = str(item.get("status") or "NOT_STARTED").upper()
    local_status = tms_mapping.map_tms_status_to_local(tms_status)
    owner_uid = tms_usermap.resolve_local_user(db, snap.get("ownerName")) or _fallback_owner_id(db, config, operator_id)
    if owner_uid is None:
        raise validation_error("无法确定导入任务的责任人（本地无任何可用用户）")
    assignee_uid = None
    for n in tms_mapping.split_names(snap.get("assigneeNames")):
        uid = tms_usermap.resolve_local_user(db, n)
        if uid:
            assignee_uid = uid
            break
    cat_id = tms_category_to_local_id(db, snap.get("categoryName"), config)
    cat = db.get(TaskCategory, int(cat_id)) if cat_id else None
    task_type = cat.task_type if cat is not None else TASK_TYPE_OPS
    title = (snap.get("title") or f"TMS 任务 #{tid}")[:255]
    now = now_utc()
    received_date = _parse_ymd(snap.get("receivedDate"))
    actual_start = _parse_tms_utc(item.get("actualStartAt"))
    actual_end = _parse_tms_utc(item.get("actualEndAt"))

    row = Task(
        task_no=next_no(db, Task, Task.task_no, "TSK"),
        title=title,
        status=local_status,
        priority=tms_mapping.priority_of_urgency(snap.get("urgencyName")),
        category_id=int(cat_id) if cat_id else _fallback_category_id(db, config),
        template_code=(cat.code if cat is not None else ""),
        source="tms",
        task_type=task_type,
        content_md=str(item.get("requirement") or "")[:5000],
        owner_id=int(owner_uid),
        created_by=int(owner_uid),
        reporter_name=(snap.get("reporterName") or "三方系统")[:64],
        reporter_user_id=tms_usermap.resolve_local_user(db, snap.get("reporterName")),
        received_by=int(owner_uid) if local_status not in (TASK_STATUS_PENDING_RECEIVE,) else None,
        received_at=(actual_start or _due_from_ymd(received_date) or now) if local_status not in (TASK_STATUS_PENDING_RECEIVE,) else None,
        assignee_id=assignee_uid,
        due_at=_due_from_ymd(_parse_ymd(snap.get("planEndDate"))) or _due_from_ymd(received_date) or now,
        created_at=now,
        updated_at=now,
        tms_task_id=int(tid) if tid is not None else None,
        tms_seq_no=str(item.get("seqNo") or tid or "")[:32] or None,
        tms_origin=TMS_ORIGIN_PULL,
        tms_sync_state=TMS_STATE_LINKED,
        tms_status=tms_status if tms_status in tms_mapping.TMS_STATUS_LABELS else None,
        tms_snapshot=snap,
        tms_sync_hash=hash_snapshot(snap),
        tms_synced_at=now,
        tms_received_date=received_date,
    )
    try:
        row.tms_progress_percent = int(item.get("progressPercent")) if item.get("progressPercent") is not None else None
    except (TypeError, ValueError):
        pass
    if local_status == TASK_STATUS_PROCESSING:
        row.received_by = int(owner_uid)
        row.received_at = actual_start or now
        if not row.assignee_id:
            row.assignee_id = int(owner_uid)
    elif local_status == TASK_STATUS_SUSPENDED:
        row.resume_status = TASK_STATUS_PROCESSING
        row.suspended_at = _parse_tms_utc(item.get("updatedAt")) or now
        row.suspended_by = int(owner_uid)
    elif local_status == TASK_STATUS_RESOLVED:
        row.submitted_at = _parse_tms_utc(item.get("updatedAt")) or now
    elif local_status == TASK_STATUS_CLOSED:
        if tms_status == "DONE":
            row.stop_reason = "confirm"
            row.confirmed_at = actual_end or now
            row.confirmed_by = int(owner_uid)
        else:
            row.stop_reason = "cancel"
        row.closed_at = actual_end or now
        row.resolved_at = row.resolved_at or actual_end or now
    db.add(row)
    db.flush()
    # 导入说明行 + 三方进度记录
    db.add(
        TaskProgress(
            task_id=row.id,
            actor_id=int(owner_uid),
            action=ACT_TMS_IMPORT,
            from_status=None,
            to_status=None,
            content=f"由三方系统 TMS 导入（TMS #{tid}，状态 {tms_mapping.tms_status_label(tms_status)}）",
            file_ids=None,
            source=PROGRESS_SOURCE_TMS,
            created_at=now,
        )
    )
    try:
        _import_progresses(db, row, item, int(owner_uid))
    except Exception as exc:  # noqa: BLE001
        logger.warning("导入 TMS 进度失败（task=%s）：%s", row.id, exc)
    db.flush()
    return row


def _merge_existing(db: Session, row: Task, item: dict[str, Any], config: dict[str, Any], *, operator_id: int | None = None) -> dict[str, Any]:
    """已关联任务三向合并。返回 {updated, conflicts, local_dirty, progress_added}。"""
    base = row.tms_snapshot if isinstance(row.tms_snapshot, dict) else {}
    local_snap = task_to_snapshot(db, row, config)
    remote_snap = snapshot_from_item(item, config)
    out = {"updated": False, "conflicts": [], "local_dirty": False, "progress_added": 0}
    dirty_keys: list[str] = []
    remote_changed = False
    for key in SNAPSHOT_KEYS:
        lv, bv, rv = _norm(local_snap.get(key)), _norm(base.get(key)), _norm(remote_snap.get(key))
        if rv != bv:
            remote_changed = True
        if lv != bv:
            dirty_keys.append(key)
        if rv == bv:
            continue
        if lv == bv:
            _apply_remote_field(db, row, key, rv, config)
            out["updated"] = True
        elif lv != rv:
            out["conflicts"].append({"field": key, "local": lv, "remote": rv})
    out["local_dirty"] = bool(dirty_keys)

    policy = config.get("conflict_policy") or "local_first"
    if out["conflicts"]:
        if policy == "remote_first":
            for c in out["conflicts"]:
                _apply_remote_field(db, row, c["field"], c["remote"], config)
            out["updated"] = True
            out["conflicts_resolved"] = "remote_first"
        elif policy == "skip":
            row.tms_sync_state = TMS_STATE_CONFLICT
            desc = "；".join(f"{c['field']}（本地：{c['local'] or '空'} / 三方：{c['remote'] or '空'}）" for c in out["conflicts"][:4])
            row.tms_sync_error = f"存在冲突：{desc}"[:500]
        else:  # local_first：本地胜出 → 入 outbox 回推
            desc = "；".join(f"{c['field']}（本地：{c['local'] or '空'} / 三方：{c['remote'] or '空'}）" for c in out["conflicts"][:4])
            row.tms_sync_error = f"冲突已按本地优先处理：{desc}"[:500]
            if config.get("enabled") and config.get("auto_push_enabled", True):
                create_log(db, direction="out", action="task_update", task_id=row.id, tms_task_id=row.tms_task_id, trigger="auto", status=TMS_LOG_PENDING, operator_id=operator_id)

    # 更新 TMS 侧状态/进度/接收日（仅展示）
    if item.get("status"):
        st = str(item["status"]).upper()
        row.tms_status = st if st in tms_mapping.TMS_STATUS_LABELS else row.tms_status
    if item.get("progressPercent") is not None:
        try:
            row.tms_progress_percent = int(item["progressPercent"])
        except (TypeError, ValueError):
            pass
    rd = _parse_ymd(item.get("receivedDate"))
    if rd:
        row.tms_received_date = rd
    row.tms_synced_at = now_utc()

    # 决定 base 的推进
    if not out["conflicts"] or policy == "remote_first":
        if dirty_keys and not remote_changed:
            # 仅本地有改动：base 保持（等本地回推/手动推送）
            if config.get("enabled") and config.get("auto_push_enabled", True):
                create_log(db, direction="out", action="task_update", task_id=row.id, tms_task_id=row.tms_task_id, trigger="auto", status=TMS_LOG_PENDING, operator_id=operator_id)
            row.tms_sync_state = row.tms_sync_state if row.tms_sync_state == TMS_STATE_CONFLICT else TMS_STATE_LINKED
        else:
            row.tms_snapshot = remote_snap
            row.tms_sync_hash = hash_snapshot(remote_snap)
            if row.tms_sync_state != TMS_STATE_CONFLICT:
                row.tms_sync_state = TMS_STATE_LINKED
            row.tms_sync_error = None if not out["conflicts"] else row.tms_sync_error
            # 冲突按本地优先时不推进 base（避免把本地改动标记为已同步）
            if out["conflicts"] and policy == "local_first":
                row.tms_snapshot = {**(base or {}), **{k: _norm(remote_snap.get(k)) for k in SNAPSHOT_KEYS if _norm(local_snap.get(k)) == _norm(base.get(k))}}
                row.tms_sync_hash = hash_snapshot(row.tms_snapshot)
    try:
        out["progress_added"] = _import_progresses(db, row, item, int(row.owner_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("合并导入 TMS 进度失败（task=%s）：%s", row.id, exc)
    db.flush()
    return out


def _window_default(config: dict[str, Any]) -> tuple[date, date]:
    end = today_local()
    lookback = int(config.get("sync_lookback_days") or 30)
    start = end - timedelta(days=max(lookback - 1, 0))
    first = _parse_ymd(config.get("first_sync_from"))
    if first and first < start:
        start = first
    return start, end


def pull(
    db: Session,
    *,
    start: date | None = None,
    end: date | None = None,
    trigger: str = "manual",
    operator_id: int | None = None,
    push: bool | None = None,
) -> dict[str, Any]:
    """拉取 TMS 任务入库/合并 + 进度入库（手动同步 / 自动同步 / 设置页立即同步共用）。"""
    config = tms_config.get_config(db)
    ensure_enabled(config)
    default_start, default_end = _window_default(config)
    start = start or default_start
    end = end or default_end
    if end < start:
        raise validation_error("同步结束日期不能早于开始日期")
    log = create_log(db, direction="in", action="pull", trigger=trigger, status=TMS_LOG_PENDING, payload={"taskStartFrom": start.isoformat(), "taskStartTo": end.isoformat()}, operator_id=operator_id)

    client = client_from_config(config, db=db, log_ctx={"sync_log_id": log.id, "operator_id": operator_id, "trigger": trigger})
    res = client.query({"taskStartFrom": start.isoformat(), "taskStartTo": end.isoformat()})
    stats: dict[str, Any] = {
        "ok": False,
        "total": 0,
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "conflicts": 0,
        "progress_imported": 0,
        "skipped": 0,
        "errors": 0,
        "pushed": {"success": 0, "failed": 0},
        "duration_ms": None,
        "log_id": log.id,
        "window": {"start": start.isoformat(), "end": end.isoformat()},
    }
    if not res.ok:
        msg = translate_error(res)
        _fill_log_from_result(log, res, status=TMS_LOG_FAILED, error_msg=msg)
        log.attempts = int(log.attempts or 0) + 1
        tms_config.patch_state(
            db,
            last_sync_at=now_utc().isoformat(),
            last_sync_status="failed",
            last_sync_error=msg,
            last_sync_stats={"total": 0, "created": 0, "updated": 0, "conflicts": 0, "errors": 1},
            auth_error=(res.error_kind == "auth"),
        )
        db.flush()
        stats["error"] = msg
        stats["trace_id"] = res.trace_id
        return stats
    data = res.data if isinstance(res.data, dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else (res.data if isinstance(res.data, list) else [])
    stats["total"] = len(items)
    _collect_known(db, items)
    for item in items:
        if not isinstance(item, dict):
            continue
        tid = item.get("id")
        if tid is None:
            stats["skipped"] += 1
            continue
        try:
            with db.begin_nested():
                row = db.execute(select(Task).where(Task.tms_task_id == int(tid))).scalar_one_or_none()
                if row is None:
                    if not config.get("inbound_enabled", True):
                        stats["skipped"] += 1
                        continue
                    if config.get("pull_only_mapped"):
                        if tms_usermap.resolve_local_user(db, item.get("ownerName")) is None:
                            stats["skipped"] += 1
                            continue
                    row = create_local_from_tms(db, item, config, operator_id=operator_id)
                    stats["created"] += 1
                    stats["progress_imported"] += len((item.get("progresses") or []))
                else:
                    m = _merge_existing(db, row, item, config, operator_id=operator_id)
                    stats["progress_imported"] += int(m.get("progress_added") or 0)
                    if m["conflicts"]:
                        stats["conflicts"] += 1
                    if m["updated"]:
                        stats["updated"] += 1
                    elif not m.get("local_dirty"):
                        stats["unchanged"] += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响整批
            stats["errors"] += 1
            logger.warning("TMS 拉取处理任务 %s 失败：%s", tid, exc)
    # 可选回推（立即同步 / 手动同步 both / 自动同步）
    do_push = config.get("auto_push_enabled", True) if push is None else bool(push)
    if do_push and config.get("enabled"):
        pending_rows = (
            db.execute(
                select(TaskTmsSyncLog)
                .where(
                    TaskTmsSyncLog.status == TMS_LOG_PENDING,
                    TaskTmsSyncLog.action.in_(["task_update", "task_create"]),
                )
                .order_by(TaskTmsSyncLog.id.asc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        for plog in pending_rows:
            try:
                with db.begin_nested():
                    st = deliver_log(db, plog.id)
                if st in (TMS_LOG_SUCCESS, TMS_LOG_DUPLICATE):
                    stats["pushed"]["success"] += 1
                elif st == TMS_LOG_FAILED:
                    stats["pushed"]["failed"] += 1
            except Exception as exc:  # noqa: BLE001
                stats["pushed"]["failed"] += 1
                logger.warning("TMS 回推失败（log=%s）：%s", plog.id, exc)
    stats["ok"] = True
    stats["duration_ms"] = res.duration_ms
    _fill_log_from_result(log, res, status=TMS_LOG_SUCCESS if stats["errors"] == 0 else TMS_LOG_FAILED)
    log.response_summary = json.dumps({k: stats[k] for k in ("total", "created", "updated", "unchanged", "conflicts", "progress_imported", "skipped", "errors")}, ensure_ascii=False)
    log.error_msg = None if stats["errors"] == 0 else f"{stats['errors']} 条任务处理失败"[:500]
    ok_state = "success" if stats["errors"] == 0 else "partial"
    tms_config.patch_state(
        db,
        last_sync_at=now_utc().isoformat(),
        last_sync_status=ok_state,
        last_sync_error=None if stats["errors"] == 0 else f"{stats['errors']} 条任务处理失败",
        last_sync_stats={k: stats[k] for k in ("total", "created", "updated", "unchanged", "conflicts", "progress_imported", "skipped", "errors")},
        last_run_at=now_utc().isoformat(),
        auth_error=False,
    )
    db.flush()
    return stats


# ====================================================================== 测试连接
def test_connection(db: Session, *, base_url: str | None = None, secret: str | None = None, operator_id: int | None = None) -> dict[str, Any]:
    """试连：用传入草稿（若给出）或已保存配置拉近 7 天任务，顺便采样字典/用户名单。"""
    config = tms_config.get_config(db)
    url = base_url or config.get("base_url") or ""
    key = secret if (secret and tms_config._MASK_MARK not in secret and "***" not in secret and secret.strip()) else (config.get("secret") or "")
    if not (url and key):
        return {"ok": False, "error": "请先填写 Base URL 与接口秘钥"}
    try:
        norm = tms_config.normalize_base_url(url)
    except AppError as exc:
        return {"ok": False, "error": exc.message}
    client = TmsClient(norm, key, timeout=min(float(config.get("timeout_seconds") or 10), 15), db=db, log_ctx={"operator_id": operator_id, "trigger": "test"})
    end = today_local()
    start = end - timedelta(days=6)
    res = client.query({"taskStartFrom": start.isoformat(), "taskStartTo": end.isoformat()})
    log = create_log(db, direction="in", action="config_test", trigger="test", status=TMS_LOG_PENDING, payload={"taskStartFrom": start.isoformat(), "taskStartTo": end.isoformat()}, operator_id=operator_id)
    if not res.ok:
        msg = translate_error(res)
        _fill_log_from_result(log, res, status=TMS_LOG_FAILED, error_msg=msg)
        tms_config.patch_state(db, auth_error=(res.error_kind == "auth"))
        db.flush()
        return {"ok": False, "error": msg, "http_status": res.http_status, "biz_code": res.biz_code, "trace_id": res.trace_id, "log_id": log.id}
    data = res.data if isinstance(res.data, dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    _collect_known(db, items)
    cats = sorted({str(i.get("categoryName")) for i in items if i.get("categoryName")})
    urgs = sorted({str(i.get("urgencyName")) for i in items if i.get("urgencyName")})
    users: set[str] = set()
    for i in items:
        for k in ("ownerName", "reporterName"):
            if i.get(k):
                users.add(str(i[k]))
        for n in tms_mapping.split_names(i.get("assigneeNames")):
            users.add(n)
    _fill_log_from_result(log, res, status=TMS_LOG_SUCCESS)
    tms_config.patch_state(db, auth_error=False)
    db.flush()
    return {
        "ok": True,
        "total": int(data.get("total") or len(items)),
        "duration_ms": res.duration_ms,
        "sample_categories": cats[:50],
        "sample_urgencies": urgs[:20],
        "sample_users": sorted(users)[:100],
        "log_id": log.id,
    }

def refresh_task(db: Session, row: Task, *, operator_id: int | None = None) -> dict[str, Any]:
    """刷新单个任务的三方状态：按 taskId 查询一次 TMS，走三向合并（不回推）。"""
    config = tms_config.get_config(db)
    ensure_enabled(config)
    if not row.tms_task_id:
        raise _err("TMS_TASK_NOT_LINKED", "任务未关联三方任务，无法刷新三方状态")
    log = create_log(
        db, direction="in", action="pull", task_id=row.id, tms_task_id=row.tms_task_id,
        trigger="manual", status=TMS_LOG_PENDING, payload={"taskId": int(row.tms_task_id)}, operator_id=operator_id,
    )
    client = client_from_config(config, db=db, log_ctx={"sync_log_id": log.id, "task_id": row.id, "operator_id": operator_id, "trigger": "manual"})
    res = client.query({"taskId": int(row.tms_task_id)})
    if not res.ok:
        msg = translate_error(res)
        _fill_log_from_result(log, res, status=TMS_LOG_FAILED, error_msg=msg)
        log.attempts = int(log.attempts or 0) + 1
        db.flush()
        return {"ok": False, "error": msg, "trace_id": res.trace_id, "log_id": log.id}
    data = res.data if isinstance(res.data, dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    if not items:
        msg = "三方未返回该任务（可能已被删除）"
        row.tms_sync_state = TMS_STATE_MISSING
        row.tms_sync_error = msg
        _fill_log_from_result(log, res, status=TMS_LOG_SKIPPED, error_msg=msg)
        db.flush()
        return {"ok": False, "error": msg, "log_id": log.id}
    item = items[0]
    _collect_known(db, [item])
    m = _merge_existing(db, row, item, config, operator_id=operator_id)
    _fill_log_from_result(log, res, status=TMS_LOG_SUCCESS)
    log.response_summary = json.dumps(
        {"taskId": row.tms_task_id, "updated": m["updated"], "conflicts": len(m["conflicts"]), "progress_added": m["progress_added"]},
        ensure_ascii=False,
    )
    db.flush()
    return {
        "ok": True,
        "updated": bool(m["updated"]),
        "conflicts": m["conflicts"],
        "progress_added": int(m["progress_added"] or 0),
        "tms_status": row.tms_status,
        "tms_progress_percent": row.tms_progress_percent,
        "log_id": log.id,
    }

def resolve_remote(db: Session, row: Task, *, operator_id: int | None = None) -> dict[str, Any]:
    """冲突解决：用单任务 query 拉取三方当前值，覆盖本地字段并推进 base（docs/34 §7.1 冲突策略）。"""
    config = tms_config.get_config(db)
    ensure_enabled(config)
    if not row.tms_task_id:
        raise _err("TMS_TASK_NOT_LINKED", "任务未关联三方任务，无法拉取三方值")
    log = create_log(db, direction="in", action="pull", task_id=row.id, tms_task_id=row.tms_task_id, trigger="manual", status=TMS_LOG_PENDING, payload={"taskId": int(row.tms_task_id)}, operator_id=operator_id)
    client = client_from_config(config, db=db, log_ctx={"sync_log_id": log.id, "task_id": row.id, "operator_id": operator_id, "trigger": "manual"})
    res = client.query({"taskId": int(row.tms_task_id)})
    if not res.ok:
        msg = translate_error(res)
        _fill_log_from_result(log, res, status=TMS_LOG_FAILED, error_msg=msg)
        log.attempts = int(log.attempts or 0) + 1
        db.flush()
        return {"ok": False, "error": msg}
    data = res.data if isinstance(res.data, dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    if not items:
        _fill_log_from_result(log, res, status=TMS_LOG_SKIPPED, error_msg="三方未返回该任务")
        db.flush()
        return {"ok": False, "error": "三方未返回该任务（可能已被删除）"}
    item = items[0]
    remote = snapshot_from_item(item, config)
    for key in SNAPSHOT_KEYS:
        _apply_remote_field(db, row, key, remote.get(key) or "", config)
    row.tms_snapshot = remote
    row.tms_sync_hash = hash_snapshot(remote)
    row.tms_sync_state = TMS_STATE_LINKED
    row.tms_sync_error = None
    if item.get("status"):
        st = str(item["status"]).upper()
        row.tms_status = st if st in tms_mapping.TMS_STATUS_LABELS else row.tms_status
    if item.get("progressPercent") is not None:
        try:
            row.tms_progress_percent = int(item["progressPercent"])
        except (TypeError, ValueError):
            pass
    row.tms_synced_at = now_utc()
    try:
        _import_progresses(db, row, item, int(row.owner_id))
    except Exception:  # noqa: BLE001
        pass
    _fill_log_from_result(log, res, status=TMS_LOG_SUCCESS)
    log.response_summary = json.dumps({"resolved": "remote", "taskId": row.tms_task_id}, ensure_ascii=False)
    db.flush()
    return {"ok": True, "action": "resolve", "tms_task_id": row.tms_task_id, "tms_seq_no": row.tms_seq_no, "tms_status": row.tms_status, "log_id": log.id}
