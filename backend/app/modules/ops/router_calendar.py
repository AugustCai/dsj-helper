"""运维日历 HTTP 路由（docs/10 §13.1、docs/17 §9）。

**路由顺序（强制）**：静态子路径必须定义在 `/calendar/{entry_id}` 之前，否则
`/calendar/year-status` 会被当成 `entry_id` 解析 → 422（AGENTS.md §1 路由约定）。
本文件顺序：月视图 → days/{date} → year-status → export → import/template → **最后** {entry_id}。

权限：读 `calendar:view`，写 `calendar:manage`；写操作全部调用 `audit.service.record()`。
DELETE 为**软删**（`enabled=0`），保留审计与历史。
"""
from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.permissions import CurrentUser, require_action, require_page
from app.core.timeutil import today_local
from app.db.session import get_db
from app.modules.audit.service import record
from app.modules.ops import calendar_service

router = APIRouter()

_VIEW = "calendar:view"
_MANAGE = "calendar:manage"

CSV_MEDIA_TYPE = "text/csv; charset=utf-8"


def _parse_date(value: str, field: str = "date") -> date:
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError as exc:
        raise validation_error(f"{field} 必须是 YYYY-MM-DD 格式：{value}") from exc


def _year_query(year: int | None) -> int:
    return year if year is not None else today_local().year


# ================================================================== 读：月视图
@router.get("/calendar", response_model=dict)
def get_calendar(
    year: int | None = Query(default=None, ge=2000, le=2100, description="年份，默认今年"),
    month: int | None = Query(default=None, ge=1, le=12, description="月份；不传则返回全年"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.calendar")),
) -> dict[str, Any]:
    """月视图：阳历 + 农历 + 节日 + 条目 + 休假 + 值班 + 冲突提示（docs/10 §13.1）。"""
    return calendar_service.month_view(db, _year_query(year), month)


# ================================================================== 读：某日详情（静态前缀，需在 {entry_id} 之前）
@router.get("/calendar/days/{day}", response_model=dict)
def get_calendar_day(
    day: str = Path(description="日期 YYYY-MM-DD"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.calendar")),
) -> dict[str, Any]:
    """某日详情（右侧面板）：条目、休假、值班、资源分类 A/B 角、冲突提示。"""
    return calendar_service.day_detail(db, _parse_date(day, "day"))


# ================================================================== 读：按年状态（静态路径，前置）
@router.get("/calendar/year-status", response_model=dict)
def get_year_status(
    year: int | None = Query(default=None, ge=2000, le=2100, description="年份，默认今年"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.calendar")),
) -> dict[str, Any]:
    """某年节假日录入状态：`{year, holiday_count, workday_count, complete, reminder}`。

    用于日历页顶部/管理员工作台的黄色提醒（docs/17 §3.4：每年 10/1 起提醒补录下一年）。
    """
    return calendar_service.year_status(db, _year_query(year))


# ================================================================== 读：CSV 导出（静态路径，前置）
@router.get("/calendar/export")
def export_calendar(
    year: int | None = Query(default=None, ge=2000, le=2100, description="年份，默认今年"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.calendar")),
) -> Response:
    """导出某年日历（CSV，UTF-8 BOM，Excel 直接打开不乱码）。"""
    y = _year_query(year)
    data = calendar_service.export_csv(db, y)
    return Response(
        content=data,
        media_type=CSV_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="calendar-{y}.csv"'},
    )


# ================================================================== 读：导入模板（静态路径，前置）
@router.get("/calendar/import/template")
def download_import_template(
    user: CurrentUser = Depends(require_action("ops.calendar.holiday")),
) -> Response:
    """下载节假日导入模板 CSV（task-5 的异步导入共用此格式）。"""
    return Response(
        content=calendar_service.import_template_csv(),
        media_type=CSV_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="holiday-import-template.csv"'},
    )


@router.get("/calendar/entries", response_model=dict)
def list_calendar_entries(
    year: int | None = Query(default=None, ge=2000, le=2100),
    kind: Annotated[list[str] | None, Query(description="可重复，如 kind=holiday&kind=workday")] = None,
    include_disabled: bool = Query(default=False, description="是否包含已软删条目"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.calendar")),
) -> dict[str, Any]:
    """条目列表（维护节假日页用）。**静态路径，必须定义在 `{entry_id}` 之前。**"""
    rows = calendar_service.list_entries(
        db,
        year=year,
        kinds=kind or None,
        include_disabled=include_disabled,
    )
    return {"items": [calendar_service.entry_snapshot(r) for r in rows], "total": len(rows)}


# ================================================================== 写：CRUD
@router.post("/calendar", response_model=dict, status_code=201)
def create_calendar_entry(
    data: dict[str, Any],
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.calendar.holiday")),
) -> dict[str, Any]:
    """新增日历条目（法定节假日 / 调休补班 / 计划维护 / 月结 / 自定义）。"""
    row = calendar_service.create_entry(db, data or {}, user)
    snapshot = calendar_service.entry_snapshot(row)
    record(
        db,
        user=user,
        action="calendar.create",
        target_type="ops_calendar",
        target_id=row.id,
        after=snapshot,
        ip=_client_ip(request),
        method=request.method,
        path=request.url.path,
    )
    db.commit()
    return snapshot


@router.put("/calendar/{entry_id}", response_model=dict)
def update_calendar_entry(
    entry_id: int,
    data: dict[str, Any],
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.calendar.holiday")),
) -> dict[str, Any]:
    """修改条目（审计记录前后值）。"""
    before = calendar_service.entry_snapshot(calendar_service.get_entry(db, entry_id))
    row = calendar_service.update_entry(db, entry_id, data or {}, user)
    after = calendar_service.entry_snapshot(row)
    record(
        db,
        user=user,
        action="calendar.update",
        target_type="ops_calendar",
        target_id=entry_id,
        before=before,
        after=after,
        ip=_client_ip(request),
        method=request.method,
        path=request.url.path,
    )
    db.commit()
    return after


@router.delete("/calendar/{entry_id}", response_model=dict)
def delete_calendar_entry(
    entry_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.calendar.holiday")),
) -> dict[str, Any]:
    """删除条目（**软删** `enabled=0`，保留审计与历史，docs/17 §3.4）。"""
    before = calendar_service.entry_snapshot(calendar_service.get_entry(db, entry_id))
    calendar_service.delete_entry(db, entry_id, user)
    record(
        db,
        user=user,
        action="calendar.delete",
        target_type="ops_calendar",
        target_id=entry_id,
        before=before,
        after={**before, "enabled": False},
        ip=_client_ip(request),
        method=request.method,
        path=request.url.path,
    )
    db.commit()
    return {"ok": True, "id": entry_id}


# ================================================================== 工具
def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.client.host if request.client else None


__all__ = ["router"]
