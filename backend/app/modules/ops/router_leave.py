"""请假 HTTP 路由（docs/10 §13.2、docs/17 §4 / §9）。

**路由顺序（强制）**：`/leaves/pending-count` 是静态子路径，必须定义在 `/leaves/{leave_id}`
之前，否则会被当成 id 解析 → 422（AGENTS.md §1 路由约定）。
本文件顺序：列表 → pending-count → 详情 → 提交 → approve/reject/cancel。

权限：读 `leave:view`（缺省放开给有 `leave:apply` 的人，见下），提交/撤回 `leave:apply`，
审核/驳回 `leave:approve`；所有写操作写审计（`audit.service.record`）。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core import cache
from app.core.errors import conflict, not_found, validation_error
from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.db.session import get_db
from app.modules.audit.service import record
from app.modules.ops import leave_service
from app.modules.ops import models as ops_models

router = APIRouter()

_APPLY = "leave:apply"
_APPROVE = "leave:approve"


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


def _audit(
    db: Session,
    request: Request,
    user: CurrentUser,
    action: str,
    leave_id: int | None,
    *,
    before: Any = None,
    after: Any = None,
) -> None:
    record(
        db,
        user=user,
        action=action,
        target_type="ops_leave_request",
        target_id=leave_id,
        before=before,
        after=after,
        ip=_client_ip(request),
        method=request.method,
        path=request.url.path,
    )


# ================================================================== 读：列表
@router.get("/leaves", response_model=dict)
def list_leaves(
    status: str | None = Query(default=None, description="pending/approved/rejected/cancelled"),
    user_id: int | None = Query(default=None),
    from_: str | None = Query(default=None, alias="from", description="起始日期（含）"),
    to: str | None = Query(default=None, description="结束日期（含）"),
    pending_for_me: bool = Query(default=False, description="只看待我审核的"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    sort: str = Query(default="-created_at"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """请假列表（按数据范围：本人 / 本组 / 全部，docs/10 §13.2）。"""
    if status and status not in ops_models.LEAVE_STATUSES:
        raise validation_error(f"status 只能是 {'/'.join(ops_models.LEAVE_STATUSES)}")
    return leave_service.list_leaves(
        db,
        user,
        parse_page(page, page_size, sort),
        status=status,
        user_id=user_id,
        start=_parse_date(from_, "from"),
        end=_parse_date(to, "to"),
        pending_for_me=pending_for_me,
    )


# ================================================================== 读：顶栏角标（静态路径，必须在 {leave_id} 之前）
@router.get("/leaves/pending-count", response_model=dict)
def leaves_pending_count(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """待我审核数量（顶栏角标）`{to_approve, pending_any, my_pending}`。

    管理员口径：`to_approve` = 需要管理员直接处理的（申请人本身是组长 / 所在组无组长）。
    """
    return leave_service.pending_count(db, user)


# ================================================================== 读：详情
@router.get("/leaves/{leave_id}", response_model=dict)
def get_leave(
    leave_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """请假详情（含逐日粒度展开 `daily`，前端画"上半/下半/全斜纹"）。"""
    row = leave_service.get_leave(db, leave_id)
    if not leave_service.can_view(db, user, row):
        raise not_found("请假单")
    payload = leave_service.serialize(db, row)
    payload["daily"] = leave_service.lay_out_periods(row)
    return payload


# ================================================================== 写：提交
@router.post("/leaves", response_model=dict, status_code=201)
def create_leave(
    data: dict[str, Any],
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.leave.apply")),
) -> dict[str, Any]:
    """提交请假 `{leave_type, start_date, start_period, end_date, end_period, reason?, emergency_contact?}`。

    `*_period ∈ {am, pm, full}`：**跨天时区间内部一律 full**，只有首日/末日可半天（docs/17 §4.2.1）；
    与本人已提交（pending/approved）的请假**按半天精度**重叠 → 409 `LEAVE_OVERLAP`
    （同一天上午 vs 下午不算重叠）。

    **并发安全**：互斥锁必须包住到 `db.commit()` 之后——若锁在 service 内就释放，
    下一个请求会在前一个事务尚未提交时进来，重叠检查依然查不到数据，
    从而插入重复请假单（2026-12-06 实测可复现）。
    """
    lock_key = leave_service.submit_lock_key(user.id)
    # timeout=0：抢不到立即失败，**不排队**。
    # 若排队等待，前一个请求提交后本请求才拿到锁，但它的事务快照（MySQL 默认
    # REPEATABLE READ）可能仍看不到刚提交的行，重叠检查照样查不到 → 仍会插重复。
    # 让并发请求直接 409「正在提交中」最安全，用户稍后重试即可。
    with cache.mutex(lock_key, ttl=15, timeout=0) as got:
        if not got:
            raise conflict("LEAVE_SUBMIT_BUSY", "请假正在提交中，请稍后重试")
        row = leave_service.create_leave(db, data or {}, user)
        payload = leave_service.serialize(db, row)
        _audit(db, request, user, "leave.create", row.id, after=payload)
        db.commit()
    payload["daily"] = leave_service.lay_out_periods(row)
    return payload


# ================================================================== 写：审核
@router.post("/leaves/{leave_id}/approve", response_model=dict)
def approve_leave(
    leave_id: int,
    request: Request,
    data: dict[str, Any] | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.leave.approve")),
) -> dict[str, Any]:
    """审核通过（申请人所属组组长；申请人本人是组长 → 管理员）。"""
    before = leave_service.serialize(db, leave_service.get_leave(db, leave_id))
    comment = (data or {}).get("comment") if isinstance(data, dict) else None
    row = leave_service.approve(db, leave_id, user, comment=comment)
    after = leave_service.serialize(db, row)
    _audit(db, request, user, "leave.approve", leave_id, before=before, after=after)
    db.commit()
    from app.modules.ops import directory_service

    directory_service.invalidate_all()
    return after


@router.post("/leaves/{leave_id}/reject", response_model=dict)
def reject_leave(
    leave_id: int,
    request: Request,
    data: dict[str, Any] | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.leave.approve")),
) -> dict[str, Any]:
    """驳回（**理由必填**）`{reason}`。"""
    body = data if isinstance(data, dict) else {}
    before = leave_service.serialize(db, leave_service.get_leave(db, leave_id))
    row = leave_service.reject(db, leave_id, user, reason=body.get("reason"))
    after = leave_service.serialize(db, row)
    _audit(db, request, user, "leave.reject", leave_id, before=before, after=after)
    db.commit()
    from app.modules.ops import directory_service

    directory_service.invalidate_all()
    return after


@router.post("/leaves/{leave_id}/cancel", response_model=dict)
def cancel_leave(
    leave_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.leave.apply")),
) -> dict[str, Any]:
    """申请人撤回（**仅 pending**）。"""
    before = leave_service.serialize(db, leave_service.get_leave(db, leave_id))
    row = leave_service.cancel(db, leave_id, user)
    after = leave_service.serialize(db, row)
    _audit(db, request, user, "leave.cancel", leave_id, before=before, after=after)
    db.commit()
    from app.modules.ops import directory_service

    directory_service.invalidate_all()
    return after


__all__ = ["router"]
