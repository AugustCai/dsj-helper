"""通知模块入参/出参 schema（docs/10 §10）。出参时间统一为 `as_iso()` 字符串。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class NotificationOut(BaseModel):
    id: int
    biz_type: str
    biz_id: int = 0
    is_read: bool = False
    read_at: str | None = None
    title: str | None = None
    content: str | None = None
    link: str | None = None
    level: str = "info"
    channel: str = "inapp"
    status: str = "sent"
    created_at: str | None = None
    recipient_id: int | None = None
    recipient_name: str | None = None


class UnreadCountOut(BaseModel):
    count: int = 0


class MarkReadIn(BaseModel):
    """标记已读：`{ids:[1,2]}` 或 `{all:true}`。"""

    ids: list[int] | None = None
    all: bool = False


class MarkReadOut(BaseModel):
    updated: int = 0
    unread: int = 0


class NotifyTestIn(BaseModel):
    channel: str = "inapp"
    target: str | None = Field(default=None, max_length=255, description="邮件收件人；群机器人忽略")


class NotifyTestOut(BaseModel):
    ok: bool = False
    channel: str = "inapp"
    message: str = ""
    result: dict[str, Any] = Field(default_factory=dict)


class NotifyConfigOut(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)
    channels: list[dict[str, Any]] = Field(default_factory=list)
    quiet_hours: Any = None
    default_channels: Any = None
    audience: Any = None
    rules: Any = None
