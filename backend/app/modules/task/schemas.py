"""任务模块 Pydantic 入参（出参统一用 service 里的 dict，方便前端直接消费）。

⚠️ 编辑类 schema 必须 `model_config = ConfigDict(extra="forbid")`（AGENTS.md §1「权限模型三层化」
最后一条）：Pydantic 默认 `extra="ignore"` 会把后端不认识的字段静默丢弃，接口照样 200、
界面提示"保存成功"，实际没改。宁可 422 也不要静默失效；`tests/test_edit_contract.py` 守这条契约。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TaskCreateIn(BaseModel):
    """建任务入参。

    ## 任务类型与分类（docs/22 §4.4）

    **`task_type` 由所选分类的一级决定**：前端选「专项任务 / …」→ `project`，选「运维任务 / …」→ `ops`。
    `category_id` 必填，且 `category.task_type` 必须与 `task_type` 一致，否则 422 `CATEGORY_TYPE_MISMATCH`
    （不传 `task_type` 时后端按分类反查，无需前端重复提交）。

    ## `project_id` / `phase_id`（v1.16：**任务类型不限**）

    `project_id` 表示「这条任务挂在哪个专项下」，与 `task_type`（走哪套状态机/正文形态）
    是**正交**的两件事，**ops 与 project 两类任务都可以归属专项**：

    - `task_type=ops`（运维分类）+ `project_id`：专项里的运维工单（7 态闭环）；
    - `task_type=project`（专项分类）+ `project_id`：专项里的长文档协作任务。
      历史上这里返回 422 `PROJECT_TASK_TYPE`，已放开（不再静默丢弃，也不再拒收）。
    """

    title: str | None = Field(default=None, max_length=255, description="标题（转任务时为空则取预警标题）")
    priority: str = Field(default="P2", description="任务优先级：高/中/低（也兼容内部码 P1/P2/P3；落库统一内部码）")
    # 任务分类（docs/22 §4.4 R5）：**必填**，三处校验之一（另外两处：service 里校验存在/启用，DB 列 NOT NULL）。
    # 只有 `task_type` 与分类一级一致才允许建单（不一致 → 422 CATEGORY_TYPE_MISMATCH）。
    category_id: int = Field(description="任务分类 id（必填，来自 GET /task-categories）")
    resource_id: int | None = None
    project_id: int | None = Field(
        default=None, description="所属专项（两类任务均可传；与 task_type 正交）"
    )
    # 归属的"期"（里程碑，docs/20 §3.2）：在专项里建任务时可直接落进某一期
    phase_id: int | None = Field(default=None, description="所属期（里程碑；两类任务均可传，需先有 project_id）")
    owner_id: int | None = None
    collaborator_ids: list[int] = Field(default_factory=list)
    due_at: datetime | None = Field(default=None, description="截止时间；运维任务必填，不传默认当日 23:59")
    description: str | None = Field(default=None, description="补充说明 / 运维任务的「问题描述」")
    # 分类模板的业务变量填空（§4.3 渲染语义）：`{变量名: 值}`，系统变量不允许覆盖。
    # 不传也不影响建单——模板里没填的业务变量渲染成空占位，用户可在正文里补。
    template_values: dict[str, Any] | None = Field(default=None, description="分类模板业务变量填空（可选）")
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
    # 附件（v1.8 / 第 13 轮）：不再只限图片，与详情页「问题描述附件」同口径（≤20）
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="问题描述附件（≤10，图片/文件均可）")
    # 三方任务系统（docs/34）：勾选「同时同步到三方任务系统」时 true（需 task:tms_sync 操作权限）
    sync_to_tms: bool = Field(default=False, description="创建后是否同步到三方任务系统（TMS）")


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
    # 任务分类（docs/22 §4.4）：不传则落到「运维任务 / 其他工作」（`ops_other`）
    category_id: int | None = Field(default=None, description="任务分类 id；不传 = 运维任务/其他工作")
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
    """元信息局部更新（`PATCH /tasks/{id}`）：只传要改的字段。

    `category_id` 走 `category_service.change_task_category()` 的完整逻辑
    （单向约束 §4.6 + 状态映射 + 活动 + 审计 + 通知），不是简单 setattr。

    **第 13 轮**：
    - `title` 可改（需求 2）；
    - `priority` **只能升级不能降级**（需求 3），降级 422 `PRIORITY_DOWNGRADE`；
    - 协作人**不在这里改**，见 `PUT /tasks/{id}/members`（整体设置，语义更清晰）。
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=255, description="任务标题（可修改）")
    priority: str | None = Field(default=None, description="任务优先级：高/中/低（也兼容内部码 P1/P2/P3）；只能升级（低→中→高），降级 422 PRIORITY_DOWNGRADE")
    category_id: int | None = Field(default=None, description="任务分类 id（受单向约束：ops→project 允许，反向 409 仅例外）")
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
# 附件上限（第 14 轮统一为 **10**）：所有流程动作的 `file_ids` 与 `service.MAX_PROGRESS_ATTACHMENTS` 同口径。
# schema 层只做入参防炸（超了直接 422，别让脏数据进 service），真正的上限以 service 为准。
# ⚠️ 改上限只改 `service.MAX_PROGRESS_ATTACHMENTS` + 这里的字面量 + 前端 `ATTACHMENT_LIMIT`，三处必须一致。
class FlowReceiveIn(BaseModel):
    receive_and_start: bool = Field(default=False, description="接收并直接开始处理")
    content: str | None = Field(default=None, max_length=5000)
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowAssignIn(BaseModel):
    assignee_id: int = Field(description="处理人")
    due_at: datetime | None = None
    content: str | None = Field(default=None, max_length=5000)
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowContentIn(BaseModel):
    """start / confirm / reopen 等「说明可选」的动作。"""

    content: str | None = Field(default=None, max_length=5000)
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowSubmitIn(BaseModel):
    summary: str = Field(min_length=1, max_length=5000, description="处理说明（必填）")
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowRejectIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000, description="打回理由（必填）")
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowReopenIn(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowCancelIn(BaseModel):
    """撤销任务：**仅创建人**、仅待接收可用，理由必填。

    第 13 轮：**支持附件**（撤销也要能自证为什么撤 —— 重复单截图、原单链接截图等）。
    """

    reason: str = Field(min_length=1, max_length=2000, description="撤销理由（必填）")
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowStopIn(BaseModel):
    """停止任务（第 13 轮需求 4）：责任人/创建人直接关闭，**理由必填**。"""

    reason: str = Field(min_length=1, max_length=2000, description="停止原因（必填，写进处理记录）")
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


class FlowSuspendIn(BaseModel):
    """挂起任务（第 13 轮需求 5）：理由必填，恢复时要知道当初为什么停。"""

    reason: str = Field(min_length=1, max_length=2000, description="挂起原因（必填）")
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10）")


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
    """补记：不改状态，仅追加一条处理记录（docs/18 §13.3.3）。

    第 13 轮需求 1：`file_ids` 是**附件**（不再叫截图），上限 20，图片/日志/Excel 均可。
    """

    content: str = Field(min_length=1, max_length=5000, description="处理说明")
    file_ids: list[int] = Field(default_factory=list, max_length=10, description="附件（≤10，图片/文件均可）")


# ====================================================================== 问题描述（可编辑 + 附件，docs/19 v1.1）
class ProblemUpdateIn(BaseModel):
    """修改问题描述 / 追加附件 / 删除附件。字段均可选，至少传一个。"""

    content: str | None = Field(default=None, max_length=20000, description="问题描述全文（纯文本）")
    file_ids: list[int] | None = Field(default=None, max_length=10, description="要追加的附件 file_id")
    remove_file_ids: list[int] | None = Field(default=None, max_length=10, description="要移除的附件 file_id")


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


class SubtaskReorderIn(BaseModel):
    """整体重排实施步骤顺序（拖拽 / 上移下移）。

    `ordered_ids` 必须是该任务**现有全部**子任务 id，按期望的新顺序排列：
    少传/多传/重复都 422（只传变动的两条会在并发下把别人的顺序挤乱）。
    """

    ordered_ids: list[int] = Field(min_length=0, max_length=100, description="该任务全部子任务 id（按新顺序）")


class SubtaskBatchAssignIn(BaseModel):
    """批量指派实施步骤（把勾选的多个步骤一次性指派给同一批实施人）。"""

    subtask_ids: list[int] = Field(min_length=1, max_length=100, description="勾选的步骤 id")
    assignee_ids: list[int] = Field(min_length=1, max_length=10, description="统一指派给这几位实施人")


class MembersIn(BaseModel):
    """协作人入参。

    - `POST`（增量添加）：`user_ids` 非空；
    - `PUT`（整体设置，第 13 轮需求 2）：`user_ids` **允许为空**（= 清空所有协作者，
      主责人仍会被后端保留），因此这里不加 `min_length`，由 service 按场景校验。
    """

    model_config = ConfigDict(extra="forbid")

    user_ids: list[int] = Field(default_factory=list, max_length=200, description="协作人 id 列表")
    role: str = Field(default="collaborator", description="角色（仅 POST 增量添加时生效）")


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
    instruction: str | None = None
    apply: bool = Field(default=True, description="是否把生成结果写入正文（写 edit_log）")


class AiPolishIn(BaseModel):
    lock_token: str | None = None
    instruction: str | None = None
    content_md: str | None = Field(default=None, description="待润色正文，空则用当前正文")
    apply: bool = True


class AiSummaryIn(BaseModel):
    content_md: str | None = None


class ShareVerifyIn(BaseModel):
    passcode: str | None = Field(default=None, max_length=64)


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


# ====================================================================== 任务分类（docs/22 §4.2，替代已删除的「任务模板」）
class CategoryCreateIn(BaseModel):
    """新建任务分类：**用户只填 3 项**（名称 / 一句话说明 / 正文模板），编码由后端生成 `c_<uuid8>`。"""

    model_config = ConfigDict(extra="forbid")

    task_type: str = Field(default="ops", description="一级分类：ops 运维任务 / project 专项任务")
    code: str | None = Field(default=None, max_length=32, description="编码（可选；不传自动生成 c_<uuid8>）")
    name: str = Field(min_length=1, max_length=32, description="二级分类名称，如「数据接入」")
    description: str = Field(default="", max_length=120, description="一句话说明（新建任务下拉副标题）")
    content_template: str = Field(default="", description="正文模板（只能 {{变量}}，禁止 {% %}）")
    variables: list[dict[str, Any]] = Field(default_factory=list, description="业务变量 [{name,label,type,required}]，≤5")
    enabled: bool = True


class CategoryUpdateIn(BaseModel):
    """整条更新（PUT）：可改名称/编码/一级/说明/模板/变量/启用/排序。"""

    model_config = ConfigDict(extra="forbid")

    task_type: str | None = Field(default=None, description="有任务引用时不可改 → 409 CATEGORY_TYPE_LOCKED")
    code: str | None = Field(default=None, description="内置分类不可改 code")
    name: str | None = Field(default=None, min_length=1, max_length=32)
    description: str | None = Field(default=None, max_length=120)
    content_template: str | None = None
    variables: list[dict[str, Any]] | None = None
    enabled: bool | None = None
    sort: int | None = None


class CategoryPatchIn(BaseModel):
    """局部更新（PATCH）：启用/停用 + 排序；其余字段传了也生效（与 PUT 同一实现）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    sort: int | None = None
    task_type: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=32)
    description: str | None = Field(default=None, max_length=120)
    content_template: str | None = None
    variables: list[dict[str, Any]] | None = None


class CategoryAiDraftIn(BaseModel):
    """AI 一键生成分类正文模板（docs/22 §4.7）：**只返回草稿，不落库**。"""

    brief: str = Field(min_length=2, max_length=1000, description="一句话描述想要什么样的任务分类模板")
    task_type: str = Field(default="ops", description="ops / project，决定语气与写作要点")
    category_name: str | None = Field(default=None, max_length=32, description="分类名称（可选，作为提示）")
    current_template: str | None = Field(default=None, description="传入则做「润色/精简」而非从零生成")
    max_variables: int | None = Field(default=None, ge=0, le=5, description="变量上限（固定钳制到 ≤5）")


class TaskAiDraftIn(BaseModel):
    """建单弹窗里的一句话生成（`POST /tasks/ai-draft`）：返回 `{title, content}`，**不落库**。"""

    brief: str = Field(min_length=2, max_length=1000, description="一句话描述这件事")
    category_id: int | None = Field(default=None, description="按该分类的模板生成问题描述；不传用通用骨架")
    task_type: str | None = Field(default=None, description="ops / project（不传则按分类一级或 ops）")


class TaskCategoryChangeIn(BaseModel):
    """变更任务分类（`POST /tasks/{id}/category`，docs/22 §4.6）。"""

    model_config = ConfigDict(extra="forbid")

    category_id: int = Field(description="目标分类 id")
    note: str | None = Field(default=None, max_length=500, description="变更说明（可选，写进活动流）")
