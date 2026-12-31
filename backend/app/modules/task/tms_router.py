"""三方任务系统（TMS）对接路由（docs/34 §8）。

独立 router（不并入 task/router.py）：`/tasks/tms/meta`、`/tasks/tms/sync` 为静态路径，
必须在 `app/modules/registry.py` 中排在 `task.router` 之前，否则会被 `/tasks/{task_id}` 抢去。
注意本文件内静态路径也要先于动态（`/system/tms-api-logs/meta` 先于 `/{log_id}`）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, not_found
from app.core.permissions import CurrentUser, require_action, require_page
from app.core.timeutil import as_iso, now_utc
from app.db.session import get_db
from app.modules.task import tms_config, tms_sync, tms_usermap
from app.modules.task.models import Task
from app.modules.task.tms_models import TaskTmsApiLog, TaskTmsSyncLog
from app.modules.task.tms_hooks import meta as tms_meta

router = APIRouter()


# ====================================================================== schemas（编辑类一律 extra=forbid）
class TmsConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    base_url: str | None = None
    secret: str | None = None
    timeout_seconds: int | None = None
    auto_sync_enabled: bool | None = None
    sync_mode: str | None = None
    sync_interval_minutes: int | None = None
    sync_times: str | None = None
    sync_lookback_days: int | None = None
    first_sync_from: str | None = None
    inbound_enabled: bool | None = None
    pull_only_mapped: bool | None = None
    auto_push_enabled: bool | None = None
    conflict_policy: str | None = None
    progress_push_enabled: bool | None = None
    strict_user_check: bool | None = None
    fallback_owner_user_id: int | None = None
    default_category_id: int | None = None
    category_map: list[dict[str, Any]] | None = None
    urgency_map: dict[str, str] | None = None
    requirement_type_map: dict[str, str] | None = None


class TmsTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str | None = None
    secret: str | None = None


class TmsSyncNowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    push: bool | None = None
    start: str | None = None
    end: str | None = None


class TmsUserMapItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int
    tms_name: str


class TmsUserMapsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[TmsUserMapItem] = Field(default_factory=list)


class TmsTaskSyncIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str | None = Field(default="pull", description="pull 仅拉取 / both 拉取并回推本地修改")
    start: str | None = None
    end: str | None = None
    push: bool | None = None


class TmsTaskPushIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolve: str | None = Field(default=None, description="冲突解决 / 重建：local | remote | recreate")


def _parse_ymd(value: str | None, label: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise AppError("VALIDATION_ERROR", f"{label}格式应为 YYYY-MM-DD", 422) from exc


def _as_dt(value: Any) -> str | None:
    if not isinstance(value, datetime):
        return as_iso(value) if value else None
    return as_iso(value)


# ====================================================================== 系统设置 → 工作任务
@router.get("/system/tms-config")
def get_tms_config(db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.tms.config"))):
    cfg = tms_config.public_config(db)
    state = tms_config.get_state(db)
    pending = db.execute(
        select(func.count()).select_from(TaskTmsSyncLog).where(TaskTmsSyncLog.status.in_(["pending", "failed"]))
    ).scalar() or 0
    conflicts = db.execute(select(func.count()).select_from(Task).where(Task.tms_sync_state == "conflict")).scalar() or 0
    state_out = {
        "last_sync_at": state.get("last_sync_at"),
        "last_sync_status": state.get("last_sync_status"),
        "last_sync_error": state.get("last_sync_error"),
        "last_sync_stats": state.get("last_sync_stats"),
        "next_run_at": state.get("next_run_at"),
        "last_run_at": state.get("last_run_at"),
        "last_slot": state.get("last_slot"),
        "auth_error": bool(state.get("auth_error")),
        "known_users_count": len(state.get("known_users") or []),
        "known_categories": list(state.get("known_categories") or []),
        "known_urgencies": list(state.get("known_urgencies") or []),
        "pending_outbox": int(pending),
        "conflict_count": int(conflicts),
    }
    return {"config": cfg, "state": state_out}


@router.put("/system/tms-config")
def put_tms_config(
    payload: TmsConfigIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.tms.config")),
):
    data = payload.model_dump(exclude_unset=True)
    saved = tms_config.save_config(db, data, user_id=current.id)
    db.commit()
    return {"ok": True, "config": saved}


@router.post("/system/tms-config/test")
def test_tms_config(
    payload: TmsTestIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.tms.config")),
):
    p = payload or TmsTestIn()
    out = tms_sync.test_connection(db, base_url=p.base_url, secret=p.secret, operator_id=current.id)
    db.commit()
    return out


@router.post("/system/tms-config/sync-now")
def sync_now(
    payload: TmsSyncNowIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.tms.config")),
):
    p = payload or TmsSyncNowIn()
    start = _parse_ymd(p.start, "开始日期")
    end = _parse_ymd(p.end, "结束日期")
    stats = tms_sync.pull(db, start=start, end=end, trigger="manual", operator_id=current.id, push=p.push)
    db.commit()
    return stats


@router.get("/system/tms-config/logs")
def list_sync_logs(
    direction: str | None = None,
    action: str | None = None,
    status: str | None = None,
    task_id: int | None = None,
    keyword: str | None = None,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    page: int = 1,
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.tms.config")),
):
    stmt = select(TaskTmsSyncLog)
    count_stmt = select(func.count()).select_from(TaskTmsSyncLog)
    conds = []
    if direction:
        conds.append(TaskTmsSyncLog.direction == direction)
    if action:
        conds.append(TaskTmsSyncLog.action == action)
    if status:
        conds.append(TaskTmsSyncLog.status == status)
    if task_id:
        conds.append(TaskTmsSyncLog.task_id == int(task_id))
    if keyword:
        like = f"%{keyword.strip()}%"
        conds.append(
            or_(
                TaskTmsSyncLog.error_msg.like(like),
                TaskTmsSyncLog.trace_id.like(like),
                TaskTmsSyncLog.request_payload.like(like),
                TaskTmsSyncLog.action.like(like),
            )
        )
    d1 = _parse_ymd(date_from, "开始日期")
    d2 = _parse_ymd(date_to, "结束日期")
    if d1:
        conds.append(TaskTmsSyncLog.created_at >= datetime(d1.year, d1.month, d1.day))
    if d2:
        conds.append(TaskTmsSyncLog.created_at <= datetime(d2.year, d2.month, d2.day, 23, 59, 59))
    for c in conds:
        stmt = stmt.where(c)
        count_stmt = count_stmt.where(c)
    total = int(db.execute(count_stmt).scalar() or 0)
    rows = (
        db.execute(stmt.order_by(TaskTmsSyncLog.id.desc()).offset((max(page, 1) - 1) * page_size).limit(page_size))
        .scalars()
        .all()
    )
    items = []
    for r in rows:
        d = tms_sync.log_to_dict(r)
        d["created_at"] = _as_dt(d.get("created_at"))
        d["updated_at"] = _as_dt(d.get("updated_at"))
        items.append(d)
    return {"total": total, "items": items, "page": page, "page_size": page_size}


@router.get("/system/tms-config/user-maps")
def get_user_maps(
    keyword: str | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.tms.config")),
):
    state = tms_config.get_state(db)
    return {"items": tms_usermap.list_user_maps(db, keyword=keyword), "known_users_count": len(state.get("known_users") or [])}


@router.put("/system/tms-config/user-maps")
def put_user_maps(
    payload: TmsUserMapsIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.tms.config")),
):
    try:
        out = tms_usermap.save_user_maps(db, [i.model_dump() for i in payload.items], operator_id=current.id)
    except AppError as exc:
        if exc.code == "VALIDATION_ERROR":
            raise AppError("TMS_USER_MAP_DUPLICATE" if "重复" in exc.message or "唯一" in exc.message else exc.code, exc.message, 409 if ("重复" in exc.message or "只能映射一个" in exc.message) else 422, exc.detail) from exc
        raise
    db.commit()
    return out


@router.post("/system/tms-config/user-maps/verify")
def verify_user_maps(db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.tms.config"))):
    out = tms_usermap.verify_user_maps(db)
    db.commit()
    return out


# ====================================================================== 系统日志 → 三方接口日志
def _api_log_filters(
    *,
    keyword: str | None,
    endpoint: str | None,
    http_status: int | None,
    biz_code: int | None,
    error_kind: str | None,
    result: str | None,
    task_id: int | None,
    sync_log_id: int | None,
    date_from: str | None,
    date_to: str | None,
) -> list[Any]:
    conds: list[Any] = []
    if keyword:
        like = f"%{keyword.strip()}%"
        conds.append(
            or_(
                TaskTmsApiLog.url.like(like),
                TaskTmsApiLog.trace_id.like(like),
                TaskTmsApiLog.error_msg.like(like),
                TaskTmsApiLog.request_body.like(like),
                TaskTmsApiLog.response_body.like(like),
            )
        )
    if endpoint:
        conds.append(TaskTmsApiLog.endpoint == endpoint)
    if http_status is not None:
        conds.append(TaskTmsApiLog.http_status == int(http_status))
    if biz_code is not None:
        conds.append(TaskTmsApiLog.biz_code == int(biz_code))
    if error_kind:
        conds.append(TaskTmsApiLog.error_kind == error_kind)
    if result == "ok":
        conds.append(TaskTmsApiLog.ok.is_(True))
    elif result == "fail":
        conds.append(TaskTmsApiLog.ok.is_(False))
    if task_id:
        conds.append(TaskTmsApiLog.task_id == int(task_id))
    if sync_log_id:
        conds.append(TaskTmsApiLog.sync_log_id == int(sync_log_id))
    d1 = _parse_ymd(date_from, "开始日期")
    d2 = _parse_ymd(date_to, "结束日期")
    if d1:
        conds.append(TaskTmsApiLog.created_at >= datetime(d1.year, d1.month, d1.day))
    if d2:
        conds.append(TaskTmsApiLog.created_at <= datetime(d2.year, d2.month, d2.day, 23, 59, 59))
    return conds


def _api_log_item(row: TaskTmsApiLog, *, full: bool = False, task_no: str | None = None) -> dict[str, Any]:
    body = {
        "id": row.id,
        "time": as_iso(row.created_at),
        "created_at": as_iso(row.created_at),
        "endpoint": row.endpoint,
        "method": row.method,
        "url": row.url,
        "httpStatus": row.http_status,
        "bizCode": row.biz_code,
        "ok": bool(row.ok),
        "errorKind": row.error_kind,
        "durationMs": row.duration_ms,
        "taskId": row.task_id,
        "taskNo": task_no,
        "traceId": row.trace_id,
        "errorMsg": row.error_msg,
        "trigger": row.trigger,
        "syncLogId": row.sync_log_id,
        "operatorId": row.operator_id,
    }
    if full:
        body["requestBody"] = row.request_body
        body["responseBody"] = row.response_body
    else:
        body["requestBody"] = (row.request_body or "")[:200]
        body["responseBody"] = (row.response_body or "")[:200]
    return body


@router.get("/system/tms-api-logs/meta")
def tms_api_logs_meta(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.log.read", "sys.tms.config")),
):
    since = now_utc().replace(microsecond=0)
    # 近 24h 统计
    from datetime import timedelta

    since = since - timedelta(hours=24)
    total_24h = int(db.execute(select(func.count()).select_from(TaskTmsApiLog).where(TaskTmsApiLog.created_at >= since)).scalar() or 0)
    failed_24h = int(
        db.execute(select(func.count()).select_from(TaskTmsApiLog).where(TaskTmsApiLog.created_at >= since, TaskTmsApiLog.ok.is_(False))).scalar() or 0
    )
    return {
        "endpoints": ["query", "save", "progress"],
        "httpStatuses": [200, 201, 400, 401, 403, 404, 409, 500, 502, 503],
        "bizCodes": [0, 40001, 40002, 40301, 40401, 40902],
        "recent24h": {"total": total_24h, "failed": failed_24h},
    }


@router.get("/system/tms-api-logs")
def list_tms_api_logs(
    keyword: str | None = None,
    endpoint: str | None = None,
    http_status: int | None = None,
    biz_code: int | None = None,
    error_kind: str | None = None,
    result: str | None = None,
    task_id: int | None = None,
    sync_log_id: int | None = None,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    page: int = 1,
    page_size: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.log.read", "sys.tms.config")),
):
    conds = _api_log_filters(
        keyword=keyword, endpoint=endpoint, http_status=http_status, biz_code=biz_code, error_kind=error_kind,
        result=result, task_id=task_id, sync_log_id=sync_log_id, date_from=date_from, date_to=date_to,
    )
    stmt = select(TaskTmsApiLog)
    count_stmt = select(func.count()).select_from(TaskTmsApiLog)
    for c in conds:
        stmt = stmt.where(c)
        count_stmt = count_stmt.where(c)
    total = int(db.execute(count_stmt).scalar() or 0)
    rows = db.execute(stmt.order_by(TaskTmsApiLog.id.desc()).offset((max(page, 1) - 1) * page_size).limit(page_size)).scalars().all()
    task_ids = {r.task_id for r in rows if r.task_id}
    nos: dict[int, str] = {}
    if task_ids:
        for tid, tno in db.execute(select(Task.id, Task.task_no).where(Task.id.in_(task_ids))).all():
            nos[int(tid)] = tno
    return {
        "total": total,
        "items": [_api_log_item(r, task_no=nos.get(r.task_id) if r.task_id else None) for r in rows],
        "page": page,
        "page_size": page_size,
    }


@router.get("/system/tms-api-logs/{log_id}")
def get_tms_api_log(
    log_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.log.read", "sys.tms.config")),
):
    row = db.get(TaskTmsApiLog, int(log_id))
    if row is None:
        raise not_found("接口日志")
    tno = None
    if row.task_id:
        t = db.get(Task, int(row.task_id))
        tno = t.task_no if t is not None else None
    return _api_log_item(row, full=True, task_no=tno)


# ====================================================================== 任务侧
@router.get("/tasks/tms/meta")
def get_tasks_tms_meta(db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    return tms_meta(db)


@router.post("/tasks/tms/sync")
def sync_tasks_from_tms(
    payload: TmsTaskSyncIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("task.list.tms_sync")),
):
    p = payload or TmsTaskSyncIn()
    mode = p.mode or "pull"
    if mode not in ("pull", "both"):
        raise AppError("VALIDATION_ERROR", "同步方式只能是 pull 或 both", 422)
    start = _parse_ymd(p.start, "开始日期")
    end = _parse_ymd(p.end, "结束日期")
    do_push = bool(p.push) if p.push is not None else (mode == "both")
    stats = tms_sync.pull(db, start=start, end=end, trigger="manual", operator_id=current.id, push=do_push)
    db.commit()
    return stats


@router.post("/tasks/{task_id}/tms/refresh")
def refresh_single_task(
    task_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("task.list.tms_sync")),
):
    """刷新三方状态：按 taskId 查询一次 TMS 并走三向合并（不回推）。"""
    from app.modules.task import service as task_service

    row = task_service.get_task_or_404(db, task_id, current)
    out = tms_sync.refresh_task(db, row, operator_id=current.id)
    db.commit()
    return out


@router.post("/tasks/{task_id}/tms/sync")
def sync_single_task(
    task_id: int,
    payload: TmsTaskPushIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("task.list.tms_sync")),
):
    from app.modules.task import service as task_service

    row = task_service.get_task_or_404(db, task_id, current)
    p = payload or TmsTaskPushIn()
    if p.resolve == "remote":
        out = tms_sync.resolve_remote(db, row, operator_id=current.id)
        db.commit()
        return out
    if p.resolve == "recreate":
        row.tms_task_id = None
        row.tms_seq_no = None
        row.tms_sync_state = ""
    out = tms_sync.push_task(db, row, operator_id=current.id, trigger="manual")
    if out.get("ok"):
        row.tms_sync_error = None
        db.commit()
        return out
    db.commit()
    return out
