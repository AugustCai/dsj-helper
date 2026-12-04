"""报告路由（docs/10 §9）：`/api/v1/reports*`。"""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, require_perm
from app.db.session import get_db
from app.modules.report import service

router = APIRouter()


class ReportCreateIn(BaseModel):
    report_type: str = Field(default="weekly", description="weekly / monthly")
    scope_type: str = Field(default="user", description="user / team / project / all")
    scope_id: int | None = None
    period_start: date | None = None
    period_end: date | None = None
    title: str | None = None


@router.get("/reports")
def list_reports(
    report_type: str | None = None,
    scope_type: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-created_at",
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("report:view:team", "report:view:all", "system:config", "task:edit")),
):
    params = parse_page(page, page_size, sort)
    return service.list_reports(db, current, params=params, report_type=report_type, scope_type=scope_type)


@router.post("/reports", status_code=201)
async def create_report(
    payload: ReportCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("report:view:team", "report:view:all", "system:config", "task:edit")),
):
    row = await service.create_report(
        db,
        current,
        report_type=payload.report_type,
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        title=payload.title,
    )
    db.commit()
    return service.serialize(row)


@router.get("/reports/{report_id}")
def get_report(report_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("report:view:team", "report:view:all", "system:config", "task:edit"))):
    return service.get_report(db, current, report_id)


@router.delete("/reports/{report_id}")
def delete_report(report_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("report:view:team", "report:view:all", "system:config", "task:edit"))):
    out = service.delete_report(db, current, report_id)
    db.commit()
    return out


@router.get("/reports/{report_id}/export")
def export_report(
    report_id: int,
    format: str = Query(default="md", pattern="^(md|html)$"),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("report:view:team", "report:view:all", "system:config", "task:edit")),
):
    content, media_type, filename = service.export_report(db, current, report_id, format)
    from urllib.parse import quote

    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content=content, media_type=media_type, headers=headers)


@router.get("/reports/preview/stats")
def preview_stats(
    scope_type: str = "user",
    scope_id: int | None = None,
    report_type: str = "weekly",
    period_start: date | None = None,
    period_end: date | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("report:view:team", "report:view:all", "system:config", "task:edit")),
) -> dict[str, Any]:
    """生成前的统计预览（不落库）。"""
    service.check_scope_permission(current, scope_type, scope_id)
    start, end = service.resolve_period(report_type, period_start, period_end)
    return service.collect_stats(db, current, scope_type=scope_type, scope_id=scope_id, start=start, end=end)


__all__ = ["router"]
