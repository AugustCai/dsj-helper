"""值班排班 HTTP 路由（docs/10 §13.3、docs/17 §5.1）。

**路由顺序（强制）**：`/duty-shifts/fill` 是静态子路径，必须定义在 `/duty-shifts/{shift_id}`
之前，否则 `fill` 会被当成 id 解析 → 422（AGENTS.md §1 路由约定）。

权限：查询 `calendar:view`；排班写操作 `duty:manage`（组长排本组 / 管理员排全部）。
**值班只有一整天，没有班次**，因此本模块不提供任何 `/duty-config`。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.permissions import CurrentUser, require_action, require_page
from app.db.session import get_db
from app.modules.audit.service import record
from app.modules.ops import duty_service

router = APIRouter()

_VIEW = "calendar:view"
_MANAGE = "duty:manage"


def _parse_date(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise validation_error(f"{field} 必须是 YYYY-MM-DD 格式：{value}") from exc


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.client.host if request.client else None


def _audit(db: Session, request: Request, user: CurrentUser, action: str, target_id: Any, **kwargs: Any) -> None:
    record(
        db,
        user=user,
        action=action,
        target_type="ops_duty_shift",
        target_id=target_id,
        ip=_client_ip(request),
        method=request.method,
        path=request.url.path,
        **kwargs,
    )


# ================================================================== 读
@router.get("/duty-shifts", response_model=dict)
def list_duty_shifts(
    from_: str | None = Query(default=None, alias="from", description="起始日期（含），默认今天"),
    to: str | None = Query(default=None, description="结束日期（含），默认 from+30 天"),
    user_id: int | None = Query(default=None, description="只看某人的班"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.duty")),
) -> dict[str, Any]:
    """排班查询：`{items, by_date, total, from, to, warnings}`。

    `warnings` 为休假冲突提示：`level=warning`（当天大部分时间不在岗）/ `level=hint`（只请上午）。
    """
    return duty_service.list_shifts(
        db,
        start=_parse_date(from_, "from"),
        end=_parse_date(to, "to"),
        user_id=user_id,
    )


# ================================================================== 写：批量填充（静态路径，必须在 {shift_id} 之前）
@router.post("/duty-shifts/fill", response_model=dict, status_code=201)
def fill_duty_shifts(
    request: Request,
    data: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.duty.manage")),
) -> dict[str, Any]:
    """批量填充 `{from, to, weekdays:[1..7], user_ids:[], interval:1, note?}`。

    `interval` = 每 N 周在 `user_ids` 之间交替（1 = 每周轮换新的人，2 = 两人每两周交替）。
    """
    body = data or {}
    result = duty_service.fill_shifts(
        db,
        start=body.get("from") or body.get("start") or body.get("start_date"),
        end=body.get("to") or body.get("end") or body.get("end_date"),
        weekdays=body.get("weekdays"),
        user_ids=body.get("user_ids") or [],
        interval=int(body.get("interval") or 1),
        note=body.get("note"),
        operator=user,
        skip_conflicts=bool(body.get("skip_conflicts", True)),
    )
    _audit(db, request, user, "duty.fill", None, after={k: v for k, v in result.items() if k != "items"})
    db.commit()
    from app.modules.ops import directory_service

    directory_service.invalidate_all()
    return result


# ================================================================== 写：批量新增
@router.post("/duty-shifts", response_model=dict, status_code=201)
def create_duty_shifts(
    request: Request,
    data: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.duty.manage")),
) -> dict[str, Any]:
    """新增/批量排班 `{dates:[], user_ids:[], note?}`（**一整天，无班次**；同日可多人）。

    - 同人同日重复 → 409 `DUTY_CONFLICT`；
    - 排班人当天**整天/下午休假** → 保存并返回 `warnings`（`level=warning`，前端标红）；
      只请上午 → `warnings` 里 `level=hint`（黄色小点，不阻断）。
    """
    body = data or {}
    result = duty_service.create_shifts(
        db,
        dates=body.get("dates") or ([body["date"]] if body.get("date") else []),
        user_ids=body.get("user_ids") or ([body["user_id"]] if body.get("user_id") else []),
        note=body.get("note"),
        operator=user,
    )
    _audit(db, request, user, "duty.create", None, after={k: v for k, v in result.items() if k != "items"})
    db.commit()
    from app.modules.ops import directory_service

    directory_service.invalidate_all()
    return result


# ================================================================== 写：换人 / 取消
@router.put("/duty-shifts/{shift_id}", response_model=dict)
def update_duty_shift(
    shift_id: int,
    request: Request,
    data: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.duty.manage")),
) -> dict[str, Any]:
    """换人 / 改日期 / 改备注。换到已有排班的（同日同人）→ 409 `DUTY_CONFLICT`。"""
    before = duty_service.serialize(db, duty_service.get_shift(db, shift_id))
    result = duty_service.update_shift(db, shift_id, data or {}, operator=user)
    _audit(db, request, user, "duty.update", shift_id, before=before, after=result.get("item"))
    db.commit()
    from app.modules.ops import directory_service

    directory_service.invalidate_all()
    return result


@router.delete("/duty-shifts/{shift_id}", response_model=dict)
def delete_duty_shift(
    shift_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.duty.manage")),
) -> dict[str, Any]:
    """取消某条值班安排。"""
    before = duty_service.serialize(db, duty_service.get_shift(db, shift_id))
    result = duty_service.delete_shift(db, shift_id)
    _audit(db, request, user, "duty.delete", shift_id, before=before)
    db.commit()
    from app.modules.ops import directory_service

    directory_service.invalidate_all()
    return result


__all__ = ["router"]
