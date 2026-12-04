"""任务模块 Pydantic 入参（出参统一用 service 里的 dict，方便前端直接消费）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class TaskCreateIn(BaseModel):
    title: str | None = Field(default=None, max_length=255, description="标题（转任务时为空则取预警标题）")
    priority: str = Field(default="P2", description="P1/P2/P3")
    template_code: str = Field(default="inspect_handling")
    category: str = "incident"
    resource_id: int | None = None
    project_id: int | None = None
    owner_id: int | None = None
    collaborator_ids: list[int] = Field(default_factory=list)
    due_at: datetime | None = None
    description: str | None = Field(default=None, description="补充说明（写入概述章节）")
    status: str = "open"
    from_alert_id: int | None = None
    ai_generate: bool = False
    content_md: str | None = None
    source: str = "manual"


class ImageTaskRecognizeIn(BaseModel):
    """图片识别建任务：上传后的 file_id 列表（1~5 张）。"""

    file_ids: list[int] = Field(min_length=1, max_length=5, description="先 POST /files 上传，再传 file_id")
    hint: str | None = Field(default=None, max_length=500, description="补充说明（可选），如：这是交易群聊天记录")


class ImageTaskCreateIn(BaseModel):
    """用识别结果（或人工修正后的表单）创建任务。"""

    title: str = Field(min_length=1, max_length=255)
    info: dict[str, Any] = Field(default_factory=dict, description="识别出的 info（reporter/problem/reported_at/detail/...）")
    file_ids: list[int] = Field(default_factory=list, max_length=5)
    priority: str | None = None
    template_code: str = "inspect_handling"
    resource_id: int | None = None
    project_id: int | None = None
    collaborator_ids: list[int] = Field(default_factory=list)
    due_at: datetime | None = None
    ai_polish: bool = Field(default=True, description="是否用 AI 把识别结果润色为定式正文（AI 不可用时自动降级）")


class TaskUpdateIn(BaseModel):
    """保存版本：需 lock_token + base_version。"""

    content_md: str
    lock_token: str
    base_version: int | None = None
    summary: str | None = Field(default=None, max_length=255)


class TaskMetaIn(BaseModel):
    title: str | None = None
    priority: str | None = None
    category: str | None = None
    owner_id: int | None = None
    due_at: datetime | None = None
    resource_id: int | None = None
    project_id: int | None = None
    risk_level: str | None = None


class AutosaveIn(BaseModel):
    content_md: str
    lock_token: str


class LockHeartbeatIn(BaseModel):
    lock_token: str


class StatusIn(BaseModel):
    status: str
    note: str | None = None


class MembersIn(BaseModel):
    user_ids: list[int]
    role: str = "collaborator"


class CommentIn(BaseModel):
    content: str
    parent_id: int | None = None


class ShareCreateIn(BaseModel):
    expire_hours: int = Field(default=168, ge=0, le=24 * 365, description="0=永久")
    passcode: str | None = Field(default=None, max_length=64)
    mask_sensitive: bool = True
    watermark: bool = True
    allow_download: bool = False
    include_comments: bool = False
    max_views: int | None = Field(default=None, ge=1)


class RestoreIn(BaseModel):
    lock_token: str | None = None


class VersionCreateIn(BaseModel):
    summary: str | None = None


class AiGenerateIn(BaseModel):
    lock_token: str | None = None
    template_code: str | None = None
    instruction: str | None = None
    apply: bool = Field(default=True, description="是否把生成结果写入正文（写 edit_log）")


class AiPolishIn(BaseModel):
    lock_token: str | None = None
    instruction: str | None = None
    content_md: str | None = Field(default=None, description="待润色正文，空则用当前正文")
    apply: bool = True


class AiSummaryIn(BaseModel):
    content_md: str | None = None


class TemplateUpdateIn(BaseModel):
    name: str | None = None
    content_md: str | None = None
    enabled: bool | None = None


class ShareVerifyIn(BaseModel):
    passcode: str | None = None


class PublicShareOut(BaseModel):
    task_no: str
    title: str
    status: str
    priority: str
    owner_name: str | None = None
    created_by_name: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    expire_at: str | None = None
    content_version: int
    content_html: str
    watermark: bool
    extra: dict[str, Any] | None = None
