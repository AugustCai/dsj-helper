"""预警事件（批次）接口 + 试运行模式开关（docs/10 §7）。

路由（`/api/v1` 前缀由 main 注入）：

- `GET  /alert-events`                 事件（批次）列表（默认视图）：筛选 status/category/ds_id/from/to
- `GET  /alert-events/{id}`            事件详情 + 子预警（分页）
- `POST /alert-events/{id}/ack`        认领整个事件（**连带认领其下全部子预警**）
- `POST /alert-events/{id}/to-task`    事件级转任务（一条任务关联全部子预警）
- `GET  /system/trial-mode`            试运行模式状态
- `PUT  /system/trial-mode`            开启/关闭试运行模式（**写审计**，见 docs/06 §9）

两层结构见 docs/06 §4.0：`alert_event_batch`（事件/批次，**通知的单位**）→ `alert`（单资源预警）。

⚠️ 本模块由 root 在 `app/modules/registry.py` 注册（`("app.modules.alert.event_router", "router", "/api/v1", "alert-event")`），
本文件**不**修改 registry.py。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import conflict, not_found, not_implemented, validation_error
from app.core.logging import get_logger
from app.core.pagination import apply_sort, make_page, parse_page
from app.core.permissions import CurrentUser, require_perm
from app.core.timeutil import as_iso, local_day_start_utc, now_utc, today_local
from app.db.session import get_db
from app.modules.alert import batch as batch_mod
from app.modules.alert import service as alert_service
from app.modules.alert.models import (
    BATCH_RESOLVED,
    BATCH_STATUSES,
    STATUS_RESOLVED,
    Alert,
    AlertEventBatch,
)
from app.modules.alert.schemas import ToTaskIn

logger = get_logger(__name__)

router = APIRouter()

ALERT_READ = require_perm("resource:read")
SORTABLE_BATCH_FIELDS = {"id", "batch_no", "severity", "status", "first_fired_at", "last_fired_at", "alert_count", "created_at"}


# ====================================================================== 入参
class BatchAckIn(BaseModel):
    note: str | None = Field(default=None, max_length=255)


class TrialModeIn(BaseModel):
    enabled: bool = Field(description="是否开启试运行（只记录不通知）")
    scope: dict[str, Any] | None = Field(default=None, description="{all:true} 或 {all:false, ds_ids:[], category_ids:[]}")


def _parse_dt(value: str | None, what: str = "时间") -> datetime | None:
    """ISO8601（可带 Z / 时区；也接受纯日期 YYYY-MM-DD）→ naive UTC。与 `alert/router.py` 一致。"""
    if not value:
        return None
    text = str(value).strip()
    try:
        if len(text) == 10:
            return datetime.strptime(text, "%Y-%m-%d")
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise validation_error(f"{what}格式不合法：{value}") from exc
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ====================================================================== 事件列表 / 详情
def _batch_query(
    db: Session,
    user: CurrentUser | None,
    *,
    status: str | None = None,
    category: str | None = None,
    ds_id: int | None = None,
    severity: str | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
):
    stmt = select(AlertEventBatch)
    if user is not None:
        # 数据范围：只看"我可见资源所属批次"（batch.ds_id 无法直接按资源过滤，走子查询）
        from app.core.permissions import visible_resource_ids_subquery

        model = alert_service.resource_model()
        sub = visible_resource_ids_subquery(db, user)
        if sub is not None and model is not None:
            stmt = stmt.where(
                AlertEventBatch.id.in_(
                    select(Alert.batch_id).where(
                        Alert.batch_id.is_not(None),
                        Alert.resource_id.in_(sub),
                    )
                )
            )
    statuses = _split(status)
    if statuses:
        bad = [s for s in statuses if s not in BATCH_STATUSES]
        if bad:
            raise validation_error(f"非法事件状态：{','.join(bad)}")
        stmt = stmt.where(AlertEventBatch.status.in_(statuses))
    categories = _split(category)
    if categories:
        stmt = stmt.where(AlertEventBatch.category.in_(categories))
    severities = _split(severity)
    if severities:
        stmt = stmt.where(AlertEventBatch.severity.in_(severities))
    if ds_id:
        stmt = stmt.where(AlertEventBatch.ds_id == int(ds_id))
    if from_ is not None:
        stmt = stmt.where(AlertEventBatch.last_fired_at >= from_)
    if to is not None:
        stmt = stmt.where(AlertEventBatch.first_fired_at <= to)
    return stmt


def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def list_alert_events(
    db: Session,
    params: Any,
    *,
    user: CurrentUser | None = None,
    status: str | None = None,
    category: str | None = None,
    ds_id: int | None = None,
    severity: str | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """事件（批次）列表（分页）。返回批次摘要：`alert_count/open_count/notified_at` 等。"""
    if days:
        from_ = from_ or (now_utc() - __import__("datetime").timedelta(days=int(days)))
    stmt = _batch_query(db, user, status=status, category=category, ds_id=ds_id, severity=severity, from_=from_, to=to)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    sort = getattr(params, "sort", None) or "-last_fired_at"
    stmt = apply_sort(stmt, AlertEventBatch, sort, allowed=SORTABLE_BATCH_FIELDS)
    if "order by" not in str(stmt).lower():
        stmt = stmt.order_by(AlertEventBatch.last_fired_at.desc(), AlertEventBatch.id.desc())
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())
    ds_names = alert_service._ds_name_map(db, [b.ds_id for b in rows])
    items = [batch_mod.batch_dict(b, ds_name=ds_names.get(int(b.ds_id)) if b.ds_id else None) for b in rows]
    return make_page(items, total, params)


def get_alert_event(db: Session, batch_id: int, *, user: CurrentUser | None = None) -> AlertEventBatch:
    row = db.get(AlertEventBatch, int(batch_id))
    if row is None:
        raise not_found("预警事件")
    if user is not None:
        # 数据范围：至少有一条子预警的资源对我可见
        try:
            from app.core.permissions import visible_resource_ids_subquery

            sub = visible_resource_ids_subquery(db, user)
            if sub is not None:
                visible = db.execute(
                    select(Alert.id).where(Alert.batch_id == row.id, Alert.resource_id.in_(sub)).limit(1)
                ).scalar()
                if visible is None:
                    raise not_found("预警事件")
        except Exception as exc:  # noqa: BLE001
            from app.core.errors import AppError

            if isinstance(exc, AppError):
                raise
    return row


def get_alert_event_detail(db: Session, batch_id: int, params: Any, *, user: CurrentUser | None = None) -> dict[str, Any]:
    """事件详情 + **子预警分页**（`{items,total,page,page_size,pages}`）。"""
    row = get_alert_event(db, batch_id, user=user)
    ds_name = alert_service._ds_name_map(db, [row.ds_id]).get(int(row.ds_id)) if row.ds_id else None
    data = batch_mod.batch_dict(row, ds_name=ds_name)

    stmt = select(Alert).where(Alert.batch_id == row.id)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = stmt.order_by(Alert.last_fired_at.desc(), Alert.id.desc()).offset(params.offset).limit(params.limit)
    children = list(db.execute(stmt).scalars().all())
    resources = alert_service._resource_map(db, [a.resource_id for a in children])
    ds_names = alert_service._ds_name_map(db, [getattr(r, "ds_id", None) for r in resources.values()])
    names = alert_service._name_map(db, [a.assignee_id for a in children])
    data["alerts"] = [
        alert_service.alert_dict(a, resource=resources.get(a.resource_id), ds_names=ds_names, names=names) for a in children
    ]
    data["children"] = data["alerts"]
    data["total"] = total
    data["page"] = params.page
    data["page_size"] = params.page_size
    data["pages"] = (total + params.page_size - 1) // params.page_size if params.page_size else 0
    return data


# ====================================================================== 动作
def ack_alert_event(db: Session, batch_id: int, user: CurrentUser, note: str | None = None) -> dict[str, Any]:
    """**认领整个事件**（连带认领其下所有子预警）。"""
    row = get_alert_event(db, batch_id, user=user)
    if row.status == BATCH_RESOLVED:
        raise conflict("EVENT_CLOSED", "事件已关闭，无法认领")
    affected = batch_mod.ack_batch(db, row, user.id)
    for alert_id in db.execute(select(Alert.id).where(Alert.batch_id == row.id)).scalars().all():
        alert_service.add_event(db, int(alert_id), "ack", operator_id=user.id, content=note or "认领整个事件")
    db.flush()
    return {"id": row.id, "status": row.status, "message": f"已认领事件，连带 {affected} 条子预警", "affected": affected}


def resolve_alert_event(db: Session, batch_id: int, user: CurrentUser, resolution: str) -> dict[str, Any]:
    """关闭整个事件（连带关闭其下子预警）。"""
    row = get_alert_event(db, batch_id, user=user)
    if not (resolution or "").strip():
        raise validation_error("请填写关闭原因")
    affected = batch_mod.resolve_batch(db, row, operator_id=user.id, resolution=resolution)
    return {"id": row.id, "status": row.status, "message": f"已关闭事件，连带 {affected} 条子预警", "affected": affected}


def alert_event_to_task(db: Session, batch_id: int, user: CurrentUser, payload: dict[str, Any]) -> dict[str, Any]:
    """**事件级转任务**：一条任务关联批次下**全部子预警**（docs/06 §4.1「批次级转任务」）。

    实现方式：用批次代表预警（最严重的一条）调 `task.service.create_task_from_alert` 建单，
    再为其余子预警补写 `task_alert` 关联 + `alert.service.mark_task_created` 回写。

    TODO(task 模块对齐)：task 模块目前**只提供单预警**入参的 `create_task_from_alert(alert)`，
    没有 `create_task_from_alert_batch(batch, alerts=[...])` 这类批量入参。若后续 task 模块补上
    批量关联接口，这里应改为一次调用，避免逐条 flush。当前做法已能把全部子预警关联到同一条任务。
    """
    row = get_alert_event(db, batch_id, user=user)
    children = list(
        db.execute(
            select(Alert).where(Alert.batch_id == row.id).order_by(Alert.last_fired_at.desc(), Alert.id.desc())
        ).scalars().all()
    )
    if not children:
        raise not_found("预警事件的子预警")
    # 已经有任务关联 → 幂等返回
    for child in children:
        if child.task_id:
            return {
                "task_id": int(child.task_id),
                "task_no": None,
                "alert_id": child.id,
                "batch_id": row.id,
                "linked_alert_ids": [int(a.id) for a in children if a.task_id],
                "message": "事件已关联任务",
                "status": child.status,
            }
    try:
        from app.modules.task import service as task_service
    except ImportError as exc:
        raise not_implemented("任务模块（task）尚未就绪，无法转为运维任务") from exc
    fn = getattr(task_service, "create_task_from_alert", None)
    if fn is None:
        raise not_implemented("任务模块未提供 create_task_from_alert 接口")

    children.sort(key=lambda a: (0 if (a.severity or "") == "P1" else 1, a.id or 0))
    rep = children[0]
    rep.title = rep.title or row.title
    try:
        task = fn(
            db,
            rep,
            user,
            template_code=payload.get("template_code"),
            priority=(payload.get("priority") or row.severity or "P2"),
            collaborator_ids=[int(i) for i in (payload.get("collaborator_ids") or []) if i],
            due_at=alert_service._parse_dt(payload.get("due_at")),
            title=f"{row.title}（事件 {row.batch_no}，{len(children)} 条预警）"[:255],
        )
    except Exception as exc:  # noqa: BLE001
        from app.core.errors import AppError

        if isinstance(exc, AppError):
            raise
        logger.warning("事件转任务失败（batch=%s）：%s", row.id, type(exc).__name__)
        raise not_implemented(f"任务模块暂不可用：{type(exc).__name__}") from exc

    task_id = int(getattr(task, "id", 0) or 0)
    linked: list[int] = []
    try:
        from app.modules.task.models import TaskAlert

        for child in children:
            alert_service.mark_task_created(db, alert_id=child.id, task_id=task_id)
            if child.id == rep.id:
                continue
            exists = db.execute(
                select(TaskAlert.task_id).where(TaskAlert.task_id == task_id, TaskAlert.alert_id == child.id)
            ).scalar()
            if exists is None:
                db.add(TaskAlert(task_id=task_id, alert_id=child.id))
            linked.append(int(child.id))
        db.flush()
    except Exception as exc:  # noqa: BLE001 - 关联失败不影响主任务
        logger.warning("事件子预警关联失败（task=%s）：%s", task_id, type(exc).__name__)

    row.assignee_id = getattr(task, "owner_id", None) or row.assignee_id
    db.flush()
    return {
        "task_id": task_id,
        "task_no": getattr(task, "task_no", None),
        "alert_id": rep.id,
        "batch_id": row.id,
        "linked_alert_ids": [int(rep.id), *linked],
        "status": getattr(task, "status", None),
        "content_md": getattr(task, "content_md", None),
        "ai_generated": False,
        "edit_lock": None,
    }


# ====================================================================== 试运行模式
def get_trial_mode(db: Session) -> dict[str, Any]:
    """试运行模式当前状态（顶栏黄色横幅读它）。"""
    from app.modules.notify import service as notify_service

    return notify_service.trial_mode(db)


def save_trial_mode(db: Session, payload: dict[str, Any], user: CurrentUser) -> dict[str, Any]:
    """开启/关闭试运行模式（**只能手动关闭**；关闭不补发，docs/06 §9）。"""
    from app.modules.notify import service as notify_service

    enabled = bool(payload.get("enabled"))
    scope = payload.get("scope")
    if scope is not None and not isinstance(scope, dict):
        raise validation_error("scope 必须是对象：{all:true} 或 {all:false, ds_ids:[], category_ids:[]}")
    return notify_service.set_trial_mode(db, enabled=enabled, scope=scope, user_id=user.id)


# ====================================================================== 路由（静态路径在前）
@router.get("/alert-events", response_model=None)
def api_list_alert_events(
    page: int = 1,
    page_size: int = 20,
    sort: str = "-last_fired_at",
    status: str | None = Query(default=None, description="open,acknowledged,resolved,silenced（逗号分隔）"),
    category: str | None = Query(default=None, description="NO_UPDATE,VOLUME_ABNORMAL,CHECK_FAILED,RECOVERED"),
    severity: str | None = Query(default=None, description="P1,P2,P3"),
    ds_id: int | None = None,
    from_: str | None = Query(default=None, alias="from", description="最近发生时间 >= from"),
    to: str | None = None,
    days: int | None = Query(default=None, ge=1, le=3650),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(ALERT_READ),
):
    params = parse_page(page=page, page_size=page_size, sort=sort)
    return list_alert_events(
        db,
        params,
        user=user,
        status=status,
        category=category,
        severity=severity,
        ds_id=ds_id,
        from_=_parse_dt(from_),
        to=_parse_dt(to),
        days=days,
    )


@router.get("/alert-events/{batch_id}", response_model=None)
def api_get_alert_event(
    batch_id: int,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(ALERT_READ),
):
    params = parse_page(page=page, page_size=page_size, sort="last_fired_at")
    return get_alert_event_detail(db, batch_id, params, user=user)


@router.post("/alert-events/{batch_id}/ack")
def api_ack_alert_event(
    batch_id: int,
    body: BatchAckIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert:ack", "alert:resolve")),
):
    result = ack_alert_event(db, batch_id, user, note=(body.note if body else None))
    db.commit()
    return result


@router.post("/alert-events/{batch_id}/resolve")
def api_resolve_alert_event(
    batch_id: int,
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert:resolve")),
):
    result = resolve_alert_event(db, batch_id, user, str(body.get("resolution") or ""))
    db.commit()
    return result


@router.post("/alert-events/{batch_id}/to-task")
def api_alert_event_to_task(
    batch_id: int,
    body: ToTaskIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("task:create", "alert:resolve")),
):
    payload = (body or ToTaskIn()).model_dump()
    result = alert_event_to_task(db, batch_id, user, payload)
    db.commit()
    return result


@router.get("/system/trial-mode")
def api_get_trial_mode(db: Session = Depends(get_db), _: CurrentUser = Depends(ALERT_READ)):
    return get_trial_mode(db)


@router.put("/system/trial-mode")
def api_save_trial_mode(
    body: TrialModeIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("system:config")),
):
    result = save_trial_mode(db, body.model_dump(), user)
    db.commit()
    return result


__all__ = [
    "router",
    "ack_alert_event",
    "alert_event_to_task",
    "get_alert_event",
    "get_alert_event_detail",
    "get_trial_mode",
    "list_alert_events",
    "resolve_alert_event",
    "save_trial_mode",
]
