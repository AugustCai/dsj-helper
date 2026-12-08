"""通知模块 HTTP 路由（docs/10 §10）。

路径（`/api/v1` 前缀由 main 注入）：
- `GET  /notifications`              我的站内信（分页，`unread_only/biz_type`）
- `GET  /notifications/unread-count` 未读数（顶栏铃铛轮询，30s）
- `POST /notifications/read`         标记已读（`{ids?:[...] , all:true}`）
- `GET  /notifications/{id}`         单条（点击后自动置已读）
- `GET  /system/notify-config`       渠道配置（脱敏；前端 NotifyView 同时吃嵌套与扁平两套字段）
- `PUT  /system/notify-config`       保存（支持单渠道与整包两种 body）
- `POST /system/notify-config/test`  发送测试消息（失败 200 + `ok:false` + `message`）

⚠️ 与 backend-3 的 `app/modules/system/router.py`（`/system/ai-config` 等）路径不冲突；
若 system 模块也注册了 `/system/notify-config`，以本模块为准（见 UNIT-backend-2.md「需要他人配合」）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.core.pagination import make_page, parse_page
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.db.session import get_db
from app.modules.notify import service
from app.modules.notify.schemas import (
    MarkReadIn,
    MarkReadOut,
    NotificationOut,
    NotifyConfigOut,
    NotifyTestIn,
    NotifyTestOut,
    UnreadCountOut,
)

router = APIRouter()


# ---------------------------------------------------------------- 站内信
@router.get("/notifications", response_model=None)
def list_notifications(
    page: int = 1,
    page_size: int = 20,
    sort: str = "-created_at",
    unread_only: bool = False,
    biz_type: str | None = Query(default=None, description="alert/task/report/notice/system"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    params = parse_page(page=page, page_size=page_size, sort=sort)
    data = service.list_notifications(db, user.id, params, unread_only=unread_only, biz_type=biz_type)
    data["items"] = [NotificationOut(**item).model_dump() for item in data["items"]]
    return data


@router.get("/notifications/unread-count", response_model=UnreadCountOut)
def unread_count(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    return UnreadCountOut(count=service.unread_count(db, user.id))


@router.post("/notifications/read", response_model=MarkReadOut)
def mark_read(
    body: MarkReadIn | None = Body(default=None),
    ids: list[int] | None = Query(default=None, description="兼容 query 传参：?ids=1&ids=2"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    payload = body or MarkReadIn()
    wanted = payload.ids if payload.ids is not None else ids
    updated = service.mark_read(db, user.id, ids=wanted, all_=bool(payload.all))
    db.commit()
    return MarkReadOut(updated=updated, unread=service.unread_count(db, user.id))


@router.get("/notifications/{notification_id}", response_model=NotificationOut)
def get_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    """读取单条站内信并置已读（前端点击通知时的取详情接口）。"""
    data = service.read_and_get(db, user.id, notification_id)
    db.commit()
    return NotificationOut(**data)


# ---------------------------------------------------------------- 渠道配置
@router.get("/system/notify-config", response_model=NotifyConfigOut)
def get_notify_config(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("sys.notify.write")),
):
    return NotifyConfigOut(**service.get_config(db))


@router.put("/system/notify-config")
def save_notify_config(
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("sys.notify.write")),
):
    result = service.save_config(db, body, user_id=user.id)
    db.commit()
    return result


@router.post("/system/notify-config/test", response_model=NotifyTestOut)
def test_notify_config(
    body: NotifyTestIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("sys.notify.write")),
):
    payload = body or NotifyTestIn()
    result = service.test_config(db, channel=payload.channel, target=payload.target, user_id=user.id)
    db.commit()
    return NotifyTestOut(**result)
