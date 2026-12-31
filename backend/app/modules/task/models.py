"""运维任务与协作 ORM（docs/04 §7、docs/07）。

表：
- task              任务主表（Markdown 定式正文）
- task_alert        任务-预警多对多
- task_version      保存版本的全文快照（可回滚/对比）
- task_member       协作者
- task_edit_lock    编辑锁（独占写，90s 心跳续期）
- task_edit_log     细粒度编辑记录（每次自动保存/保存版本都写一条）
- task_comment      评论
- task_activity     活动流（粗粒度）
- task_share        免登录分享（只存 token 的 sha256）
- task_urge_log     催办记录（每任务每日一条，手动/系统自动共用额度）
- task_category     任务分类（docs/22：原「任务模板」升级为两级分类，替代已删除的 task_template）

约定：不使用物理外键（`task.category_id → task_category.id` 是**唯一例外**，由迁移 0013 显式建
FK 兜住脏数据，模型侧不声明 ForeignKey）；时间列存 UTC naive。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键（BigInteger 在 SQLite 不自增）
from app.core.dbtypes import PK_TYPE

# ------------------------------------------------------------------ 枚举常量
# ---------------------------------------------------------------- 任务分类（docs/18 §3）
TASK_TYPE_OPS = "ops"          # 运维任务（本期）：7 态工单闭环 + 结构化表单 + 处理记录（D13）
TASK_TYPE_PROJECT = "project"  # 专项任务（下期）：沿用旧 6 态 + Markdown 编辑器 + 编辑锁
TASK_TYPES = [TASK_TYPE_OPS, TASK_TYPE_PROJECT]

# ---------------------------------------------------------------- 旧状态（专项任务沿用，**新流程废弃**）
# 注意：`open / in_progress / pending` 仅存在于 task_type=project 的任务上；ops 任务在 0005 迁移中
# 已统一映射为 pending_receive / processing（D3）。不要在新代码里用这三个常量判断 ops 任务。
TASK_STATUS_DRAFT = "draft"
TASK_STATUS_OPEN = "open"                    # 废弃（ops）：→ pending_receive
TASK_STATUS_IN_PROGRESS = "in_progress"      # 废弃（ops）：→ processing
TASK_STATUS_PENDING = "pending"              # 废弃（ops）：→ processing
TASK_STATUS_RESOLVED = "resolved"
TASK_STATUS_CLOSED = "closed"
LEGACY_TASK_STATUSES = [
    TASK_STATUS_DRAFT,
    TASK_STATUS_OPEN,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_PENDING,
    TASK_STATUS_RESOLVED,
    TASK_STATUS_CLOSED,
]

# ---------------------------------------------------------------- 运维任务 7 态（docs/18 §4.1）
TASK_STATUS_PENDING_RECEIVE = "pending_receive"  # 待接收：已反馈，等运维接单
TASK_STATUS_RECEIVED = "received"                # 已接收：有人认领，待决定谁处理
TASK_STATUS_ASSIGNED = "assigned"                # 已派发：已指派给处理人
TASK_STATUS_PROCESSING = "processing"            # 处理中
# 挂起（第 13 轮需求 5）：临时停摆，**未闭环**；挂起后列表里自动排到最后。
# 它不是闭环态（`status != closed` 才算闭环），恢复后回到挂起前的状态（`task.resume_status`）。
TASK_STATUS_SUSPENDED = "suspended"
# resolved / closed 两类任务共用（含义一致）
OPS_STATUSES = [
    TASK_STATUS_PENDING_RECEIVE,
    TASK_STATUS_RECEIVED,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_PROCESSING,
    TASK_STATUS_SUSPENDED,
    TASK_STATUS_RESOLVED,
    TASK_STATUS_CLOSED,
]

# 全部合法状态（ops ∪ project）
TASK_STATUSES = list(dict.fromkeys([*OPS_STATUSES, *LEGACY_TASK_STATUSES]))

# 看板/统计口径：尚未闭环的状态（两类任务合并；`resolved` 视为已处理完，docs/18 §4.8.2）
# 挂起（suspended）也算**未闭环**：它只是"暂停一下"，责任还在、迟早要恢复，
# 因此必须继续出现在「我的待办 / 漏斗 / 进度分桶」里，否则挂起 = 变相消失。
TASK_STATUS_ACTIVE = [
    TASK_STATUS_OPEN,            # project 旧态
    TASK_STATUS_IN_PROGRESS,     # project 旧态
    TASK_STATUS_PENDING,         # project 旧态
    TASK_STATUS_PENDING_RECEIVE, # ops
    TASK_STATUS_RECEIVED,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_PROCESSING,
    TASK_STATUS_SUSPENDED,
]

# ---------------------------------------------------------------- 子任务（实施步骤，docs/19 §2）
SUBTASK_STATUS_TODO = "todo"           # 待开始
SUBTASK_STATUS_DOING = "doing"         # 进行中
SUBTASK_STATUS_DONE = "done"           # 已完成
SUBTASK_STATUS_CANCELED = "canceled"   # 已取消（不删，保留痕迹）
SUBTASK_STATUSES = [SUBTASK_STATUS_TODO, SUBTASK_STATUS_DOING, SUBTASK_STATUS_DONE, SUBTASK_STATUS_CANCELED]

SUBTASK_SOURCE_AI = "ai"       # AI 从「问题描述」拆解生成
SUBTASK_SOURCE_MANUAL = "manual"  # 接收人手工添加

# ---------------------------------------------------------------- AI 评审问题描述（docs/19 §3.7.1）
# 澄清状态落在 `task.problem_review_status`：评审是**可选的辅助**，未评审不影响任何流程。
PROBLEM_REVIEW_STATUS_NONE = "none"
PROBLEM_REVIEW_STATUS_COMPLETED = "completed"

# 评审会话状态
REVIEW_SESSION_ACTIVE = "active"      # 正在问答
REVIEW_SESSION_DONE = "done"          # AI 判定清晰（或达轮次上限），待用户决定是否并入
REVIEW_SESSION_APPLIED = "applied"    # 已并入问题描述（唯一写入 content_md 的路径）
REVIEW_SESSION_CANCELED = "canceled"  # 用户放弃

# 运维流程动作名词（docs/18 §4.4 / §6.3）
ACT_RECEIVE = "receive"
ACT_ASSIGN = "assign"
ACT_START = "start"
ACT_PROCESS = "process"   # 纯补记（不改状态）
ACT_SUBMIT = "submit"
ACT_CONFIRM = "confirm"
ACT_REJECT = "reject"
ACT_REOPEN = "reopen"
ACT_CANCEL = "cancel"
# 停止（第 13 轮需求 4）：责任人或创建人可直接关闭任务 → closed（与"确认完成"同为 closed，
# 但记 `task.stop_reason` 区分口径，报告/看板不会把它算成"确认通过"）。
ACT_STOP = "stop"
# 挂起 / 恢复（第 13 轮需求 5）：责任人或组长可挂起，挂起后列表自动排到最后。
ACT_SUSPEND = "suspend"
ACT_RESUME = "resume"
FLOW_ACTIONS = [
    ACT_RECEIVE, ACT_ASSIGN, ACT_START, ACT_PROCESS, ACT_SUBMIT, ACT_CONFIRM,
    ACT_REJECT, ACT_REOPEN, ACT_CANCEL, ACT_STOP, ACT_SUSPEND, ACT_RESUME,
]

# 待接收/已接收 不允许直接跳到 resolved/closed（docs/18 §4.4 关键约束，对应差距 G5）——
# 唯一例外是创建人对 pending_receive 的 cancel。

# 任务优先级：**内部码仍为 P1 / P2 / P3**（DB 存量值、接口、排序、预警映射均按内部码流转），
# 界面上统一展示为「高 / 中 / 低」。所有面向用户的文案必须经 `priority_label()` 转成中文名，
# 不要把 P1/P2/P3 直接渲染给用户。
PRIORITIES = ["P1", "P2", "P3"]
PRIORITY_LABELS: dict[str, str] = {"P1": "高", "P2": "中", "P3": "低"}
_PRIORITY_ALIASES: dict[str, str] = {
    "高": "P1",
    "中": "P2",
    "低": "P3",
    "高优先级": "P1",
    "中优先级": "P2",
    "低优先级": "P3",
    "HIGH": "P1",
    "MEDIUM": "P2",
    "LOW": "P3",
}


def parse_priority(value: Any, default: str | None = None) -> str | None:
    """把入参（内部码 P1/P2/P3 或中文名 高/中/低）归一为内部码；非法返回 default。"""
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    upper = text.upper()
    if upper in PRIORITY_LABELS:
        return upper
    return _PRIORITY_ALIASES.get(text) or _PRIORITY_ALIASES.get(upper) or default


def priority_label(value: Any) -> str:
    """内部码 → 界面展示名（高/中/低）；未知值原样返回，避免吞信息。"""
    code = parse_priority(value)
    if code in PRIORITY_LABELS:
        return PRIORITY_LABELS[code]
    return "" if value is None else str(value)


def priority_filter_codes(value: Any) -> list[str]:
    """筛选参数（逗号分隔，支持 P1/P2/P3 或 高/中/低）→ 内部码列表。"""
    out: list[str] = []
    for part in str(value or "").split(","):
        code = parse_priority(part)
        if code and code not in out:
            out.append(code)
    return out

# ---------------------------------------------------------------- 任务分类（docs/22 §3）：一级 = task_type
# 二级分类的编码/名称/正文模板见 `app/modules/task/categories.py` 的 BUILTIN_TASK_CATEGORIES；
# 任务上的 `category_id` 非空（迁移 0013 回填后改 NOT NULL），存量任务归入「其他工作」。
TASK_CATEGORY_TYPE_PROJECT = TASK_TYPE_PROJECT   # 专项任务
TASK_CATEGORY_TYPE_OPS = TASK_TYPE_OPS           # 运维任务

SAVE_TYPE_AUTOSAVE = "autosave"
SAVE_TYPE_MANUAL = "manual"
SAVE_TYPE_AI_GENERATE = "ai_generate"
SAVE_TYPE_AI_POLISH = "ai_polish"
SAVE_TYPE_RESTORE = "restore"
SAVE_TYPES = [SAVE_TYPE_AUTOSAVE, SAVE_TYPE_MANUAL, SAVE_TYPE_AI_GENERATE, SAVE_TYPE_AI_POLISH, SAVE_TYPE_RESTORE]

MEMBER_ROLE_OWNER = "owner"
MEMBER_ROLE_COLLABORATOR = "collaborator"
MEMBER_ROLE_FOLLOWER = "follower"
MEMBER_ROLE_VIEWER = "viewer"

ACT_CREATE = "create"
ACT_EDIT = "edit"
ACT_SAVE_VERSION = "save_version"
ACT_STATUS = "status"
ACT_MEMBER = "member"
ACT_COMMENT = "comment"
ACT_SHARE = "share"
ACT_AI_GENERATE = "ai_generate"
ACT_RESTORE = "restore"
ACT_LOCK = "lock"

# 催办来源（task_urge_log.source）：manual=负责人手动 / auto=系统超期自动（每天 08:00）
URGE_SOURCE_MANUAL = "manual"
URGE_SOURCE_AUTO = "auto"
URGE_SOURCES = [URGE_SOURCE_MANUAL, URGE_SOURCE_AUTO]

# ---------------------------------------------------------------- 三方任务系统（TMS，docs/34）
# 处理记录的两个"三方"动作（task_progress.action 列为 String(16)，够用）：
ACT_TMS_PROGRESS = "tms_progress"   # 由三方系统拉回的进度汇报
ACT_TMS_IMPORT = "tms_import"       # 由三方系统首次导入入库的说明行
# 进度来源（task_progress.source）
PROGRESS_SOURCE_LOCAL = "local"
PROGRESS_SOURCE_TMS = "tms"
# 任务侧同步状态（task.tms_sync_state）
TMS_STATE_NONE = ""
TMS_STATE_LINKED = "linked"
TMS_STATE_CONFLICT = "conflict"
TMS_STATE_FAILED = "failed"
TMS_STATE_MISSING = "missing"
TMS_STATE_SYNCING = "syncing"
# 任务来源（task.tms_origin）
TMS_ORIGIN_PUSH = "push"
TMS_ORIGIN_PULL = "pull"
# 同步日志状态（task_tms_sync_log.status）
TMS_LOG_PENDING = "pending"
TMS_LOG_SUCCESS = "success"
TMS_LOG_FAILED = "failed"
TMS_LOG_SKIPPED = "skipped"
TMS_LOG_DUPLICATE = "duplicate"
TMS_LOG_CONFLICT = "conflict"


class Task(PkMixin, TimestampMixin, Base):
    __tablename__ = "task"
    __table_args__ = (
        UniqueConstraint("task_no", name="uk_task_no"),
        Index("idx_task_owner_status", "owner_id", "status"),
        Index("idx_task_project", "project_id", "status"),
        Index("idx_task_phase", "task_phase_id"),
        Index("idx_task_resource", "resource_id"),
        Index("idx_task_status_updated", "status", "updated_at"),
        Index("idx_task_status_submitted", "status", "submitted_at"),
        Index("idx_task_received", "received_by", "status"),
        Index("idx_task_assignee", "assignee_id", "status"),
        # 任务分类（docs/22 §7.1）：分类统计 / 列表按分类筛选的主查询索引
        Index("idx_task_category", "category_id", "status"),
        # 挂起（第 13 轮）：列表「挂起恒排最后」与挂起池筛选
        Index("idx_task_suspended", "status", "suspended_at"),
        # 三方任务系统（docs/34）：TMS 主键唯一 + 同步状态筛选
        UniqueConstraint("tms_task_id", name="uk_task_tms_task_id"),
        Index("idx_task_tms_state", "tms_sync_state"),
    )

    task_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="展示单号 TSK-20261203-0001")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="标题")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=TASK_STATUS_PENDING_RECEIVE,
        server_default=TASK_STATUS_PENDING_RECEIVE,
        comment="ops: pending_receive/received/assigned/processing/resolved/closed；project: draft/open/in_progress/pending/resolved/closed",
    )
    priority: Mapped[str] = mapped_column(String(8), nullable=False, default="P3", server_default="P3", comment="内部码 P1/P2/P3（展示为高/中/低）")
    # 任务分类（docs/22 §3.3）：业务以 id 为准，名称/说明走 join 实时取（管理员改了分类名要立刻生效）。
    # 迁移 0013 回填后 NOT NULL（DB 层兜底「分类必填」）；此处不声明 ForeignKey——FK 由迁移显式建，
    # 避免 SQLite 单测 create_all 时的外键顺序问题（与本项目其它表一致）。
    category_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务分类（必填，迁移时回填）")
    # 旧「模板选择」降级为**审计快照**：新建任务时写入该分类的 code，便于历史追溯与回滚。
    template_code: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="任务分类 code 快照（不再作为模板选择）"
    )
    resource_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="关联资源")
    project_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="关联专项")
    # 所属"期"（里程碑，docs/20 §3.2/§3.11）：NULL = 落在专项未分期池。
    # 列由迁移 `0012_project_center` 建立；这里同步声明，保证 create_all（SQLite 单测）与迁移一致。
    task_phase_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="所属期(里程碑)id")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual", server_default="manual", comment="manual/alert/ai")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="主文档（定式 Markdown）")
    content_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已保存版本号（自动保存不增）")
    ai_generated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否 AI 生成")
    ai_model: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="生成/润色所用模型")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="主责人")
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="截止时间(UTC)")
    # ---- 置顶（任务列表）：按用户维度，每人在列表里置顶自己关心的任务 ----
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="置顶时间(UTC)，空=未置顶")
    pinned_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="置顶人（每个用户独立置顶）")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="解决时间(UTC)")
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="关闭时间(UTC)")
    risk_level: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="风险等级")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")

    # ------------------------------------------------ docs/18 流程改造新增列
    task_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TASK_TYPE_OPS, server_default=TASK_TYPE_OPS, comment="ops=运维任务 / project=专项任务"
    )
    reporter_name: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="反馈人姓名/昵称（三方人员自由输入，必填）"
    )
    reporter_org: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="反馈人所属（如“交易组”）")
    reporter_contact: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="反馈人联系方式（电话/企微/群名）")
    reporter_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="反馈人系统用户 id（可空，三方人员为空）")
    received_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="接收人（负责最终确认，D1）")
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="接收时间(UTC)")
    assignee_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="处理人")
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="派发时间(UTC)")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="提交完成时间(UTC)")
    confirmed_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="确认人（默认=接收人，D1）")
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="确认时间(UTC)")
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="被打回次数")
    reminder_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="超期兜底提醒已发送时间（D6，幂等用，只发一次）"
    )

    # ------------------------------------------------ docs/19 §3.7.1 AI 评审问题描述
    problem_review_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="问题描述澄清状态 none/completed（空=历史数据，视同 none）"
    )
    problem_review_applied_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="最近一次把评审结果并入问题描述的时间(UTC)"
    )

    # ------------------------------------------------ 第 13 轮：挂起 / 停止
    # 挂起：`status=suspended` 时记录挂起前后信息；恢复时读 `resume_status` 回到挂起前的状态
    # （按开启挂起时的状态决定，不回落到 assigned，避免"处理中的单恢复后变回已派发"）。
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="挂起时间(UTC)，空=未挂起")
    suspended_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="挂起人")
    resume_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="挂起前的状态（恢复时回到这里；空=processing）"
    )
    # 停止：`closed` 的两种来源——`confirm`（负责人确认通过）/ `stop`（责任人/创建人直接停止）。
    # 为什么单独记：报告里「本期完成 = 确认通过」，被停止的单不该算成"做完的事"，但确实闭环了。
    stop_reason: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="closed 的来源：confirm 确认完成 / stop 直接停止 / cancel 撤销（空=历史数据）"
    )

    # ------------------------------------------------ 三方任务系统 TMS 对接（docs/34）
    tms_task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="TMS 任务主键（save 返回 task.taskId）")
    tms_seq_no: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="TMS 任务编号")
    tms_origin: Mapped[str] = mapped_column(String(8), nullable=False, default="", server_default="", comment="push=本地建单推送 / pull=三方拉取入库 / 空=未关联")
    tms_sync_state: Mapped[str] = mapped_column(String(16), nullable=False, default="", server_default="", comment="linked/conflict/failed/missing/syncing/空")
    tms_status: Mapped[str | None] = mapped_column(String(24), nullable=True, comment="TMS 侧状态码 NOT_STARTED/DOING/BLOCKED/PENDING_CONFIRM/DONE/CANCELED")
    tms_progress_percent: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="TMS 侧进度百分比（仅展示，不覆盖本地口径）")
    tms_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近一次成功同步时间(UTC)")
    tms_sync_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最近一次双方一致的映射字段指纹 sha256")
    tms_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="最近一次双方一致的映射字段快照（三向合并 base）")
    tms_sync_error: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="最近一次失败/冲突原因（中文）")
    tms_received_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="TMS 任务接收日")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Task {self.id} {self.task_no} {self.task_type}/{self.status}>"


class TaskProgress(PkMixin, Base):
    """节点处理记录（docs/18 §13.3）：运维任务的核心内容载体。

    与 `task_activity` 的分工：本表记**业务动作 + 人工填写说明 + 截图**（面向用户的处理时间线），
    `task_activity` 继续记系统事件（获取编辑权、分享等，审计用），两者并存。
    """

    __tablename__ = "task_progress"
    __table_args__ = (
        Index("idx_task_progress_task_created", "task_id", "created_at"),
        Index("idx_task_progress_action", "task_id", "action"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    actor_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="操作人")
    action: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="receive/assign/start/process/submit/confirm/reject/reopen/cancel/stop/suspend/resume",
    )
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="动作前状态")
    to_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="动作后状态（补记为 NULL）")
    content: Mapped[str | None] = mapped_column(Text, nullable=True, comment="处理说明")
    file_ids: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="本条记录附件 file_id 列表（≤20，图片/文件均可）")
    rejected_from: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="仅 reject：被打回的上一条记录 id")
    # ---- 三方任务系统 TMS（docs/34）
    source: Mapped[str] = mapped_column(
        String(8), nullable=False, default=PROGRESS_SOURCE_LOCAL, server_default=PROGRESS_SOURCE_LOCAL, comment="local 本地 / tms 三方拉取"
    )
    tms_ref: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="入站去重指纹 sha1（本地记录为空）")
    tms_author: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="三方汇报人原始显示名")
    tms_percent: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="该条进展同时汇报的进度（0~98）")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")

    __table_args__ = (
        Index("idx_task_progress_task_created", "task_id", "created_at"),
        Index("idx_task_progress_action", "task_id", "action"),
        Index("idx_task_progress_tms_ref", "task_id", "tms_ref"),
    )


class TaskAlert(Base):
    __tablename__ = "task_alert"
    __table_args__ = (Index("idx_task_alert_alert", "alert_id"),)

    task_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="任务 id")
    alert_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="预警 id")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="关联时间(UTC)")


class TaskSubtask(PkMixin, TimestampMixin, Base):
    """子任务 / 实施步骤（docs/19）。

    运维任务被接收后，接收人可把「问题描述」拆成若干实施步骤并逐条指派。
    - `assignee_id` 是**子任务自己的**处理人；指派时会把他加入主任务协作者（可见 + 收通知）；
    - 子任务完成不直接驱动主任务状态（主任务仍由 7 态流程控制），但会体现在流程图右侧与详情页；
    - 删除采用物理删除（接收人可删），取消用 `status=canceled` 保留痕迹。
    """

    __tablename__ = "task_subtask"
    __table_args__ = (
        Index("idx_task_subtask_task", "task_id", "sort"),
        Index("idx_task_subtask_assignee", "assignee_id", "status"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="主任务 id")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="步骤标题")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True, comment="步骤说明（可空）")
    note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注（处理过程中的补充说明，可随时改）")
    file_ids: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="附件 file_id 列表（≤10）")
    assignee_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="子任务处理人（**单个**，兼容旧数据；多实施人见 assignee_ids）"
    )
    assignee_ids: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="子任务实施人 id 列表（多选，v1.4）；与 assignee_id 双写，assignee_id=首个"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SUBTASK_STATUS_TODO, server_default=SUBTASK_STATUS_TODO, comment="todo/doing/done/canceled"
    )
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序（升序）")
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SUBTASK_SOURCE_MANUAL, server_default=SUBTASK_SOURCE_MANUAL, comment="ai/manual"
    )
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="完成时间(UTC)")


class TaskVersion(PkMixin, Base):
    __tablename__ = "task_version"
    __table_args__ = (
        UniqueConstraint("task_id", "version", name="uk_task_version"),
        Index("idx_task_version_task", "task_id", "version"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    version: Mapped[int] = mapped_column(Integer, nullable=False, comment="版本号（从 1 递增）")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, comment="全文快照")
    editor_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="编辑人")
    summary: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="保存说明")
    diff_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="与上一版本 diff 摘要 {added,removed,summary}")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskMember(Base):
    __tablename__ = "task_member"
    __table_args__ = (Index("idx_task_member_user", "user_id"),)

    task_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="任务 id")
    user_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="用户 id")
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default=MEMBER_ROLE_COLLABORATOR, server_default=MEMBER_ROLE_COLLABORATOR, comment="owner/collaborator/follower/viewer"
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="加入时间(UTC)")


class TaskEditLock(Base):
    __tablename__ = "task_edit_lock"

    task_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="任务 id（一任务一把锁）")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="持锁人")
    lock_token: Mapped[str] = mapped_column(String(64), nullable=False, comment="锁令牌")
    acquired_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="获取时间(UTC)")
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="最近心跳(UTC)")
    expire_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="过期时间(UTC)")


class TaskEditLog(PkMixin, Base):
    __tablename__ = "task_edit_log"
    __table_args__ = (Index("idx_task_edit_log_task_time", "task_id", "created_at"),)

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="操作人")
    save_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="autosave/manual/ai_generate/ai_polish/restore")
    new_version: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="若为保存版本，对应 task_version.version")
    old_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="变更前内容 sha256")
    new_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="变更后内容 sha256")
    old_len: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="变更前长度")
    new_len: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="变更后长度")
    added_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="新增行数")
    removed_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="删除行数")
    summary: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="变更摘要")
    diff_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="unified diff（自动保存存此）")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="请求 IP")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskComment(PkMixin, Base):
    __tablename__ = "task_comment"
    __table_args__ = (Index("idx_task_comment_task", "task_id", "created_at"),)

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="评论人")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="纯文本/受限 Markdown")
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="父评论")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskActivity(PkMixin, Base):
    __tablename__ = "task_activity"
    __table_args__ = (Index("idx_task_activity_task", "task_id", "created_at"),)

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="操作人（系统为空）")
    action: Mapped[str] = mapped_column(String(32), nullable=False, comment="create/edit/save_version/status/member/comment/share/ai_generate")
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="附加信息")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskShare(PkMixin, Base):
    __tablename__ = "task_share"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uk_task_share_token"),
        Index("idx_task_share_task", "task_id"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, comment="sha256(token)，明文不落库")
    token_prefix: Mapped[str] = mapped_column(String(8), nullable=False, comment="token 前缀（展示用）")
    passcode_hash: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="访问口令 bcrypt 哈希")
    include_comments: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否包含评论")
    mask_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="脱敏")
    watermark: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="水印")
    allow_download: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="允许下载")
    expire_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="过期时间(UTC)，空=永久")
    max_views: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="最大访问次数")
    view_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="访问次数")
    visit_log: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否记录访问 IP/UA")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="撤销时间(UTC)")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskCategory(PkMixin, TimestampMixin, Base):
    """任务分类（docs/22 §3.1，原「任务模板」升级而来）。

    一级 = `task_type`（`project` 专项 / `ops` 运维，沿用 `task.task_type` 的码值），
    二级 = `code`（内置项固定、全局唯一；自定义项由后端生成 `c_<uuid8>`，用户不填编码）。

    设计要点：
    - 建单时**先选分类**，系统把 `content_template`（正文模板）铺进「问题描述」（运维任务）
      或「正文」（专项任务）；`variables_json` 是用户需要填的 **≤5 个业务变量**；
    - 模板里的系统变量（`{{title}} {{today}} {{reporter}} {{due_date}}`）不需要声明；
    - 内置分类（`is_system=True`）可改模板/说明/启用/排序、可「恢复默认」，**不可删除**、code 不可改；
    - 分类**不做物理删除**（有任务在用 → 只能停用），从根上避免 `task.category_id` 孤儿数据。
    """

    __tablename__ = "task_category"
    __table_args__ = (
        UniqueConstraint("task_type", "code", name="uk_task_category_type_code"),
        Index("idx_task_category_type_sort", "task_type", "sort"),
    )

    task_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TASK_TYPE_OPS, server_default=TASK_TYPE_OPS, comment="一级分类 project 专项 / ops 运维"
    )
    code: Mapped[str] = mapped_column(String(32), nullable=False, comment="二级分类编码（内置项固定；自定义 c_<uuid8>）")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="二级分类名称（如“数据接入”）")
    description: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="一句话说明（≤120 字，新建任务下拉副标题）"
    )
    content_template: Mapped[str] = mapped_column(
        Text, nullable=False, default="", comment="正文模板（Jinja2 {{变量}}，≤60 行 / ≤3000 字，可空）"
    )
    variables_json: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="业务变量 [{name,label,type,required,placeholder}]，≤5 个"
    )
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", comment="内置分类：可改模板/说明，不可删除，code 不可改"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1", comment="停用后不在新建任务下拉出现，存量任务照常显示"
    )
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="同 task_type 内排序")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<TaskCategory {self.id} {self.task_type}/{self.code} {self.name}>"


class TaskProblemReview(PkMixin, TimestampMixin, Base):
    """AI 评审「问题描述」的问答会话（docs/19 §3.7.1）。

    设计要点：
    - **每任务同时最多 1 条 active**（`start` 幂等复用，避免重复调 AI）；
    - `turns` 存整段问答（JSON），供面板回放；全量 prompt/响应另有 `ai_call_log` 可查；
    - 唯一写入 `task.content_md` 的路径是 `apply`（`status=applied`），问答过程**绝不改任务**；
    - `original_text` 快照评审前的问题描述，便于追溯「AI 补了什么」。
    """

    __tablename__ = "task_problem_review"
    __table_args__ = (
        Index("idx_problem_review_task", "task_id", "created_at"),
        Index("idx_problem_review_status", "task_id", "status"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="主任务 id")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=REVIEW_SESSION_ACTIVE,
        server_default=REVIEW_SESSION_ACTIVE,
        comment="active/done/applied/canceled",
    )
    turn: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已完成的问答轮次")
    original_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="评审开始时的 content_md 快照")
    turns: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="问答记录 [{turn, questions:[{id,text,why,options,allow_text}], answers:{qid:{choices,text}}, at}]"
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="AI 给出的澄清摘要（done 时）")
    merged_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="建议的新问题描述全文（done 时，供「一键并入」预览）")
    ai_model: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最后一次调用的模型")
    degraded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否曾降级")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="发起人")
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="结束时间(UTC)")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<TaskProblemReview {self.id} task={self.task_id} {self.status} turn={self.turn}>"


class TaskUrgeLog(PkMixin, Base):
    """任务催办记录（手动催办 + 超期自动催办）。

    为什么单独建表而不是只靠 `notify_log` 去重：
    - `notify_log` 是按收件人一条，无法原子表达"这个任务今天已经催办过"；
      并发双击 / worker 多实例 / 重跑时，唯一键 `(task_id, urge_date)` 是**唯一幂等保证**；
    - 手动催办与系统超期自动催办**共用同一额度**（每任务每自然日 1 次，Asia/Shanghai），
      避免同一天被手动 + 系统各通知一遍；
    - 记录实际操作人 / 实际通知人（去重后）便于详情展示与追溯。
    """

    __tablename__ = "task_urge_log"
    __table_args__ = (
        UniqueConstraint("task_id", "urge_date", name="uk_task_urge_task_date"),
        Index("idx_task_urge_task_created", "task_id", "created_at"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    urge_date: Mapped[date] = mapped_column(Date, nullable=False, comment="催办业务日（Asia/Shanghai 自然日）")
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=URGE_SOURCE_MANUAL, server_default=URGE_SOURCE_MANUAL, comment="manual/auto"
    )
    operator_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="手动催办人；系统自动为空")
    recipient_ids: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="实际通知的收件人 id（去重后）")
    recipient_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="实际通知人数")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="催办时间(UTC)")


# 三方对接表（docs/34）：放在独立文件，导入即注册到 Base.metadata
from app.modules.task import tms_models  # noqa: E402,F401
