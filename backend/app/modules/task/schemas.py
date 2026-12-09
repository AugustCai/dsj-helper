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
    # 归属的"期"（里程碑，docs/20 §3.2）：在专项里建任务时可直接落进某一期
    phase_id: int | None = None
    owner_id: int | None = None
    collaborator_ids: list[int] = Field(default_factory=list)
    due_at: datetime | None = Field(default=None, description="截止时间；运维任务必填，不传默认当日 23:59")
    description: str | None = Field(default=None, description="补充说明 / 运维任务的「问题描述」")
    status: str | None = Field(default=None, description="仅专项任务可指定；运维任务由 receive_by_self 决定")
    from_alert_id: int | None = None
    ai_generate: bool = False
    content_md: str | None = None
    source: str = "manual"
    # ---------------- docs/18 流程改造入参
    task_type: str = Field(default="ops", description="ops=运维任务 / project=专项任务")
    reporter_name: str = Field(default="", max_length=64, description="反馈人姓名（必填，三方人员直接输入）")
    reporter_org: str | None = Field(default=None, max_length=128, description="反馈人所属")
    reporter_contact: str | None = Field(default=None, max_length=128, description="联系方式")
    reporter_user_id: int | None = Field(default=None, description="反馈人是系统用户时可选关联")
    receive_by_self: bool = Field(default=True, description="「由我负责处理」（D5）：默认勾选")
    assignee_id: int | None = Field(default=None, description="建单时直接指派处理人")
    # 附件（v1.8）：不再只限图片，与详情页「问题描述附件」同口径（≤10）
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="问题描述附件（≤10，图片/文件均可）")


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
    # docs/18 §6.5 / §6.7：图片识别建任务默认建成运维任务（操作人即接收人）
    task_type: str = Field(default="ops", description="ops / project")
    receive_by_self: bool = Field(default=True, description="「由我负责处理」（D5）")
    reporter_org: str | None = Field(default=None, max_length=128, description="反馈人所属")
    reporter_contact: str | None = Field(default=None, max_length=128, description="反馈人联系方式")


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
    action: str | None = Field(default=None, description="运维任务必填其一：receive/assign/start/submit/confirm/reject/reopen/cancel")


# ====================================================================== 运维流程动作（docs/18 §6.3）
class FlowReceiveIn(BaseModel):
    receive_and_start: bool = Field(default=False, description="接收并直接开始处理")
    content: str | None = Field(default=None, max_length=5000)
    file_ids: list[int] = Field(default_factory=list, max_length=5)


class FlowAssignIn(BaseModel):
    assignee_id: int = Field(description="处理人")
    due_at: datetime | None = None
    content: str | None = Field(default=None, max_length=5000)
    file_ids: list[int] = Field(default_factory=list, max_length=5)


class FlowContentIn(BaseModel):
    """start / confirm / reopen 等「说明可选」的动作。"""

    content: str | None = Field(default=None, max_length=5000)
    file_ids: list[int] = Field(default_factory=list, max_length=5)


class FlowSubmitIn(BaseModel):
    summary: str = Field(min_length=1, max_length=5000, description="处理说明（必填）")
    file_ids: list[int] = Field(default_factory=list, max_length=5)


class FlowRejectIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000, description="打回理由（必填）")
    file_ids: list[int] = Field(default_factory=list, max_length=5)


class FlowReopenIn(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)
    file_ids: list[int] = Field(default_factory=list, max_length=5)


class FlowCancelIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000, description="撤销理由（必填）")


# ---------------------------------------------------------------- 置顶 / 批量（需求 v2.1）
class TaskPinIn(BaseModel):
    """置顶 / 取消置顶。"""

    pinned: bool = Field(description="true=置顶，false=取消置顶")


class BatchFlowIn(BaseModel):
    """批量处理：同时作用于勾选的多条任务（逐单独立校验，单条失败不影响其它条）。"""

    action: str = Field(description="receive / assign / confirm / reject")
    task_ids: list[int] = Field(min_length=1, max_length=100, description="勾选的任务 id")
    assignee_id: int | None = Field(default=None, description="批量派发时的处理人（action=assign 必填）")
    reason: str | None = Field(default=None, max_length=2000, description="批量打回理由（action=reject 必填）")
    comment: str | None = Field(default=None, max_length=5000, description="批量确认时的说明（可选）")


class ProgressIn(BaseModel):
    """补记：不改状态，仅追加一条处理记录（docs/18 §13.3.3）。"""

    content: str = Field(min_length=1, max_length=5000, description="处理说明")
    file_ids: list[int] = Field(default_factory=list, max_length=5)


# ====================================================================== 问题描述（可编辑 + 附件，docs/19 v1.1）
class ProblemUpdateIn(BaseModel):
    """修改问题描述 / 追加附件 / 删除附件。字段均可选，至少传一个。"""

    content: str | None = Field(default=None, max_length=20000, description="问题描述全文（纯文本）")
    file_ids: list[int] | None = Field(default=None, max_length=20, description="要追加的附件 file_id")
    remove_file_ids: list[int] | None = Field(default=None, max_length=20, description="要移除的附件 file_id")


# ====================================================================== AI 评审问题描述（docs/19 §3.7.1）
class ProblemReviewStartIn(BaseModel):
    """开始评审：已有 active 会话时默认**幂等恢复**（不重复调 AI）。"""

    force: bool = Field(default=False, description="true=放弃现有会话重新开始（会重新调 AI）")


class ReviewAnswerItemIn(BaseModel):
    question_id: str = Field(min_length=1, max_length=16, description="问题 id（来自上一轮 questions[].id）")
    choices: list[str] = Field(default_factory=list, max_length=6, description="选中的可选项")
    text: str = Field(default="", max_length=2000, description="自由作答（补充说明）")


class ProblemReviewAnswerIn(BaseModel):
    session_id: int
    answers: list[ReviewAnswerItemIn] = Field(default_factory=list, max_length=3, description="本轮回答（每题一条）")


class ProblemReviewApplyIn(BaseModel):
    session_id: int


# ====================================================================== 子任务 / 实施步骤（docs/19）
class SubtaskCreateIn(BaseModel):
    title: str = Field(min_length=2, max_length=255, description="步骤标题（动词开头）")
    detail: str | None = Field(default=None, max_length=2000, description="步骤说明 / 验收标准")
    note: str | None = Field(default=None, max_length=5000, description="备注（处理过程补充说明）")
    file_ids: list[int] | None = Field(default=None, max_length=10, description="附件 file_id（≤10）")
    assignee_id: int | None = Field(default=None, description="处理人（单个，兼容旧调用；多选请用 assignee_ids）")
    assignee_ids: list[int] | None = Field(default=None, max_length=10, description="实施人（多选，≤10）；为空表示未指派")


class SubtaskUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=255)
    detail: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=5000, description="备注")
    file_ids: list[int] | None = Field(default=None, max_length=10, description="附件（整体覆盖，传 [] 清空）")
    assignee_id: int | None = Field(default=None, description="传 null 表示取消指派（单个）")
    assignee_ids: list[int] | None = Field(default=None, max_length=10, description="实施人（整体覆盖，传 [] 清空）")
    status: str | None = Field(default=None, description="todo/doing/done/canceled")
    sort: int | None = None


class SubtaskSplitIn(BaseModel):
    """AI 从「问题描述」拆解实施步骤。"""

    replace: bool = Field(default=False, description="替换尚未开始的步骤（避免重复拆分堆叠）")
    assignee_id: int | None = Field(default=None, description="可选：把所有新步骤统一指派给该用户（单个）")
    assignee_ids: list[int] | None = Field(default=None, max_length=10, description="可选：统一指派给这几位实施人")


class SubtaskBatchAssignIn(BaseModel):
    """批量指派实施步骤（把勾选的多个步骤一次性指派给同一批实施人）。"""

    subtask_ids: list[int] = Field(min_length=1, max_length=100, description="勾选的步骤 id")
    assignee_ids: list[int] = Field(min_length=1, max_length=10, description="统一指派给这几位实施人")


class TemplateCreateIn(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_]+$", description="编码（小写字母/数字/下划线，创建后不可改）")
    name: str = Field(min_length=1, max_length=64)
    task_type: str = Field(default="project", description="ops/project（模板主要服务专项任务）")
    content_md: str = Field(default="", description="Jinja2 正文模板")
    variables_json: list[dict[str, Any]] | None = Field(default=None, description="[{name,label,type,required}]")
    enabled: bool = True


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
    task_type: str | None = Field(default=None, description="ops/project")
    variables_json: list[dict[str, Any]] | None = Field(default=None, description="[{name,label,type,required}]")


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
