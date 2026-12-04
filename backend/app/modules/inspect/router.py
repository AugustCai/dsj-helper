"""巡检模块 HTTP 路由（docs/10 §6）。

路径（统一 `/api/v1` 前缀由 main 注入）：
- `GET/POST/PUT/DELETE /inspect/plans`、`POST /inspect/plans/{id}/run`
- `GET /inspect/jobs`、`GET /inspect/overview`、`GET /inspect/cron-preview`
- `GET /resources/{id}/timeline`、`GET /resources/{id}/series`、`GET /resources/{id}/partitions`
- `POST /resources/{id}/check-now`   ← **本模块实现（backend-2 拥有）**；
  backend-1 的 `/resources` 路由请**不要**再注册这三个子路径与 check-now，避免重复注册冲突
  （见 UNIT-backend-2.md「需要他人配合」）。
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import PageParams, make_page, parse_page
from app.core.permissions import CurrentUser, require_perm
from app.core.timeutil import now_utc
from app.db.session import get_db
from app.modules.inspect import service
from app.modules.inspect.schemas import (
    CheckNowOut,
    CronPreviewIn,
    JobOut,
    OverviewOut,
    PartitionsOut,
    PlanCreate,
    PlanOut,
    PlanUpdate,
    SeriesOut,
    TimelineItem,
)

router = APIRouter()


def _params(page: int, page_size: int, sort: str) -> PageParams:
    return parse_page(page=page, page_size=page_size, sort=sort)


def _parse_dt(value: str | None) -> datetime | None:
    """ISO8601（可带 Z / 时区）→ naive UTC；不带时区的按 UTC 兼容处理。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise validation_error(f"时间格式不合法：{value}") from exc
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise validation_error(f"日期格式不合法：{value}") from exc


# ---------------------------------------------------------------- 计划
@router.get("/inspect/plans")
def list_plans(
    keyword: str | None = None,
    enabled: bool | None = None,
    resource_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-id",
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    params = _params(page, page_size, sort)
    items, total = service.list_plans(
        db, user=user, keyword=keyword, enabled=enabled, resource_id=resource_id, params=params
    )
    return make_page(items, total, params)


@router.post("/inspect/plans", status_code=201)
def create_plan(
    body: PlanCreate,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("inspect:plan", "resource:write")),
):
    plan = service.create_plan(db, body.model_dump(), user)
    db.commit()
    resource = service.load_resource(db, plan.resource_id)
    return service.plan_dict(plan, resource)


@router.put("/inspect/plans/{plan_id}")
def update_plan(
    plan_id: int,
    body: PlanUpdate,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("inspect:plan", "resource:write")),
):
    plan = service.update_plan(db, plan_id, body.model_dump(exclude_unset=True), user)
    db.commit()
    resource = service.load_resource(db, plan.resource_id)
    return service.plan_dict(plan, resource)


@router.delete("/inspect/plans/{plan_id}")
def delete_plan(
    plan_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("inspect:plan", "resource:write")),
):
    service.delete_plan(db, plan_id, user)
    db.commit()
    return {"ok": True}


@router.post("/inspect/plans/{plan_id}/run", response_model=CheckNowOut)
def run_plan(
    plan_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("inspect:run_now", "resource:read")),
):
    job = service.run_plan_now(db, plan_id, user)
    db.commit()
    return CheckNowOut(job_id=job.id, status=job.status, resource_id=job.resource_id, plan_id=job.plan_id)


# ---------------------------------------------------------------- 任务与概览
@router.get("/inspect/jobs")
def list_jobs(
    status: str | None = None,
    error_type: str | None = None,
    resource_id: int | None = None,
    ds_id: int | None = None,
    plan_id: int | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-due_at",
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    params = _params(page, page_size, sort)
    items, total = service.list_jobs(
        db,
        user=user,
        status=status,
        error_type=error_type,
        resource_id=resource_id,
        ds_id=ds_id,
        plan_id=plan_id,
        from_dt=_parse_dt(from_),
        to_dt=_parse_dt(to),
        params=params,
    )
    return make_page([JobOut(**it).model_dump() for it in items], total, params)


@router.get("/inspect/overview")
def inspect_overview(
    hours: int = 24,
    ds_id: int | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    data = service.overview(db, user=user, hours=hours, ds_id=ds_id)
    data = dict(data)
    data["from_"] = data.pop("from", None)
    return OverviewOut(**data).model_dump(by_alias=True)


@router.post("/inspect/cron-preview")
def cron_preview(
    body: CronPreviewIn,
    _: CurrentUser = Depends(require_perm("inspect:plan")),
):
    """cron 下次执行时间预览（前端计划编辑用；不落库、不访问数据源）。"""
    times = []
    base = now_utc()
    for _i in range(body.count):
        nxt = service.next_run_time(body.cron_expr, base)
        times.append(service.plan_time_iso(nxt))
        base = nxt
    return {"cron_expr": body.cron_expr, "next_runs": times}


# ---------------------------------------------------------------- 资源维度（本模块拥有）
@router.get("/resources/{resource_id}/timeline")
def resource_timeline(
    resource_id: int,
    days: int | None = None,
    changed_only: bool = False,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-checked_at",
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    params = _params(page, page_size, sort)
    items, total = service.get_timeline(
        db, resource_id, user=user, days=days, changed_only=changed_only, params=params
    )
    out = [TimelineItem(**it).model_dump() for it in items]
    page_obj = make_page(out, total, params)
    page_obj["events"] = service.resource_events(db, resource_id, limit=20)
    return page_obj


@router.get("/resources/{resource_id}/series", response_model=SeriesOut)
def resource_series(
    resource_id: int,
    days: int = 30,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    return SeriesOut(**service.get_series(db, resource_id, days=days, user=user))


@router.get("/resources/{resource_id}/partitions", response_model=PartitionsOut)
def resource_partitions(
    resource_id: int,
    date: str | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    return PartitionsOut(**service.get_partitions(db, resource_id, user=user, day=_parse_date(date)))


@router.post("/resources/{resource_id}/check-now", response_model=CheckNowOut)
def resource_check_now(
    resource_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("inspect:run_now", "resource:read")),
):
    """立即巡检一次（入队 queued 任务，由 worker 执行；同资源已有排队任务时复用）。"""
    job = service.check_now(db, resource_id, user)
    db.commit()
    return CheckNowOut(job_id=job.id, status=job.status, resource_id=job.resource_id, plan_id=job.plan_id)
