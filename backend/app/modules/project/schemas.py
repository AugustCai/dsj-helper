"""专项请求/响应模型（docs/10 §5）。"""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, Field


class ProjectCreateIn(BaseModel):
    code: str | None = Field(default=None, max_length=32, description="留空自动生成")
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    owner_id: int | None = Field(default=None, gt=0, description="留空为当前用户")
    status: str | None = Field(default=None, description="active/archived")
    start_at: date | None = None
    end_at: date | None = None
    templates_json: dict[str, Any] | None = None
    member_ids: list[int] = Field(default_factory=list)


class ProjectUpdateIn(BaseModel):
    code: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    owner_id: int | None = Field(default=None, gt=0)
    status: str | None = None
    start_at: date | None = None
    end_at: date | None = None
    templates_json: dict[str, Any] | None = None


class ProjectOut(BaseModel):
    id: int
    code: str
    name: str
    description: str | None = None
    owner_id: int
    owner_name: str | None = None
    status: str = "active"
    start_at: date | None = None
    end_at: date | None = None
    resource_count: int = 0
    member_count: int = 0
    templates_json: dict[str, Any] | None = None
    created_at: str | None = None
    updated_at: str | None = None


class MemberAddIn(BaseModel):
    user_ids: list[int] = Field(min_length=1)
    role: str = Field(default="member", description="owner/member")


class ResourceIdsIn(BaseModel):
    resource_ids: list[int] = Field(min_length=1)
