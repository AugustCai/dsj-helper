"""报告 ORM（docs/04 §8、docs/07 §8、docs/25 报告中心改版）。

## v2（docs/25）与 v1 的区别

| v1 | v2（现行） |
|----|-----------|
| 周报 + **月报** | **只有周报**（月报下线，存量归档为 `archived`） |
| 个人 / 团队 / 专项 / 全体 四种 scope | **只有个人**：一份周报 = 一个人 × 一个自然周 |
| 同步生成（请求里跑 AI） | **异步排队**（`report_job` 批次 + `report.queue_status`） |
| 正文硬编码渲染 | 正文由 `report_template`（管理员可改）渲染；**AI 只写「本周工作总结」一段** |
| 无明细表 | `report_item`：一个任务一行，周报的「本周完成工作」由它渲染 |

三张新表 / 表关系：

```
report_template(1)  ──snapshot(version)──▶  report
report_job(1) ──▶ report(N)  ──▶ report_item(N) ──▶ task
```

**为什么不建物理外键**：全项目惯例（`0015` 同口径），且报告是"快照"性质——
任务/用户被删后，报告里的历史事实仍应可读。
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键

# ====================================================================== 枚举口径
# 报告类型：**只保留周报**。`monthly` 仅为存量数据兼容保留常量，不再允许新建。
REPORT_WEEKLY = "weekly"
REPORT_MONTHLY = "monthly"  # deprecated：仅用于迁移把存量月报归档
REPORT_TYPES = [REPORT_WEEKLY]

# 范围：**只有个人**。`team/project/all` 仅为存量数据兼容。
SCOPE_USER = "user"
SCOPE_TEAM = "team"
SCOPE_PROJECT = "project"
SCOPE_ALL = "all"  # noqa: F811 - 与 core.permissions.SCOPE_ALL 同值；本模块是唯一来源，禁止再从别处导入同名常量
SCOPE_TYPES = [SCOPE_USER]

# 报告状态（对外展示用，与 queue_status 同源）
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCESS = "success"
STATUS_INCOMPLETE = "incomplete"  # 必填章节（`*`）未填：可保存，但列表标黄「待补充」
STATUS_FAILED = "failed"
STATUS_ARCHIVED = "archived"  # 月报 / 团队 / 专项 / 全体等历史报告，只读
STATUSES = [
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCESS,
    STATUS_INCOMPLETE,
    STATUS_FAILED,
    STATUS_ARCHIVED,
]

# 队列状态（worker 消费口径；archived 不在队列语义内）
QUEUE_QUEUED = "queued"
QUEUE_RUNNING = "running"
QUEUE_SUCCESS = "success"
QUEUE_FAILED = "failed"
QUEUE_CANCELLED = "cancelled"
QUEUE_STATUSES = [QUEUE_QUEUED, QUEUE_RUNNING, QUEUE_SUCCESS, QUEUE_FAILED, QUEUE_CANCELLED]
QUEUE_ACTIVE = [QUEUE_QUEUED, QUEUE_RUNNING]

# 生成阶段（前端「生成中」时给一句人话）
STAGE_WAITING = "waiting"
STAGE_COLLECTING = "collecting"
STAGE_AI_GENERATING = "ai_generating"
STAGE_RENDERING = "rendering"
STAGE_DONE = "done"
STAGES = [STAGE_WAITING, STAGE_COLLECTING, STAGE_AI_GENERATING, STAGE_RENDERING, STAGE_DONE]

# 失败原因码
ERROR_AI_FAILED = "AI_FAILED"
ERROR_AI_TIMEOUT = "AI_TIMEOUT"
ERROR_TEMPLATE_INVALID = "TEMPLATE_INVALID"
ERROR_STATS_FAILED = "STATS_FAILED"
ERROR_TIMEOUT = "TIMEOUT"
ERROR_UNKNOWN = "UNKNOWN"

# 批次状态
JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_SUCCESS = "success"
JOB_PARTIAL = "partial"
JOB_FAILED = "failed"
JOB_CANCELLED = "cancelled"
JOB_STATUSES = [JOB_QUEUED, JOB_RUNNING, JOB_SUCCESS, JOB_PARTIAL, JOB_FAILED, JOB_CANCELLED]
JOB_ACTIVE = [JOB_QUEUED, JOB_RUNNING]

# 批次类型 / 触发来源
JOB_TYPE_WEEKLY = "weekly_batch"
JOB_TYPE_SINGLE = "single"
JOB_TYPES = [JOB_TYPE_WEEKLY, JOB_TYPE_SINGLE]

TRIGGER_CRON = "cron"
TRIGGER_MANUAL = "manual"
TRIGGER_CLI = "cli"
TRIGGERS = [TRIGGER_CRON, TRIGGER_MANUAL, TRIGGER_CLI]

# 模板 code（预留多模板扩展，如未来的「团队周报」）
TEMPLATE_WEEKLY_PERSONAL = "weekly_personal"


# ====================================================================== report
class Report(PkMixin, Base):
    """周报（一人一周一份）。

    ⚠️ v1 的唯一键是 `(report_type, period_start, scope_type, scope_id)`，v2 收紧为
    `(report_type, period_start, user_id)` —— 从 DB 层保证「一人一周只有一份」，
    重新生成是**覆盖同一行**（版本另存 `report_version`），不会产生重复报告。
    """

    __tablename__ = "report"
    __table_args__ = (
        UniqueConstraint("report_type", "period_start", "user_id", name="uk_report_user_week"),
        Index("idx_report_user_period", "user_id", "period_start"),
        Index("idx_report_created", "created_at"),
        Index("idx_report_queue", "queue_status", "queued_at"),
        Index("idx_report_job", "job_id"),
    )

    # ---- 周期 / 归属 ----
    report_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="weekly（月报已下线）")
    period_start: Mapped[date] = mapped_column(Date, nullable=False, comment="统计周期开始（自然日，Asia/Shanghai）")
    period_end: Mapped[date] = mapped_column(Date, nullable=False, comment="统计周期结束（含）")
    period_label: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="「十二月第二周」快照（docs/25 §4.5.3）")
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="user（老数据可能有 team/project/all）")
    scope_id: Mapped[int | None] = mapped_column(BigInteger, nullable=False, default=0, comment="= user_id（老数据：org/project id 或 0）")
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="报告归属人（v2 核心列；archived 副本为 NULL）")

    # ---- 内容 ----
    title: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="标题")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="系统生成版正文（Markdown）")
    content_edited_md: Mapped[str | None] = mapped_column(Text, nullable=True, comment="人工编辑版；非空时优先展示，重生成不覆盖")
    stats_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="结构化统计快照")
    next_plan: Mapped[str | None] = mapped_column(Text, nullable=True, comment="下周工作计划（默认「（待填写）」）")
    pain_points: Mapped[str | None] = mapped_column(Text, nullable=True, comment="本周难题与痛点（默认「无」）")
    missing_sections: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="必填章节(`*`)未填清单，如 ['下周工作计划']")
    done_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="本周完成工作条数")

    # ---- 状态 / 队列 ----
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=STATUS_QUEUED, server_default=STATUS_QUEUED,
        comment="queued/running/success/incomplete/failed/archived",
    )
    queue_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="queued/running/success/failed/cancelled（worker 口径；archived 为 NULL）"
    )
    stage: Mapped[str | None] = mapped_column(String(24), nullable=True, comment="waiting/collecting/ai_generating/rendering/done")
    job_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="所属批次 report_job.id")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已尝试次数")
    regen_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="累计「重新生成」次数")
    rerun_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="生成中又被点重生成 → 完成后立即再排队一次")
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="认领该任务的 worker 实例")
    queued_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="入队时间(UTC，FIFO 排序用)")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="开始生成(UTC)")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="生成结束(UTC)")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时(毫秒)")

    # ---- 出错 ----
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="AI_FAILED/AI_TIMEOUT/TEMPLATE_INVALID/STATS_FAILED/TIMEOUT/UNKNOWN")
    error_msg: Mapped[str | None] = mapped_column(String(2000), nullable=True, comment="失败原因（≤500 字）")

    # ---- AI / 模板快照 ----
    ai_generated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="叙述段是否 AI 生成（v1 兼容列）")
    ai_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="success/degraded/failed/skipped")
    ai_model: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="实际使用的模型")
    ai_degraded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="AI 未产出（占位段）")
    template_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="生成时使用的模板 id")
    template_version: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="生成时使用的模板版本")
    prompt_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="实际下发的 system/user 提示词快照")

    # ---- 编辑留痕 ----
    edited_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后编辑人")
    edited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最后编辑时间(UTC，乐观锁用)")
    edit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="编辑次数")

    # ---- 审计 ----
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人（cron 为 NULL）")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


# ====================================================================== report_item
class ReportItem(PkMixin, Base):
    """周报明细：一个任务一行（「本周完成工作」表格由它渲染）。"""

    __tablename__ = "report_item"
    __table_args__ = (
        UniqueConstraint("report_id", "task_id", name="uk_report_item_task"),
        Index("idx_report_item_task", "task_id"),
    )

    report_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属周报")
    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="task.id")
    task_no: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="任务单号快照")
    title: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="任务标题快照")
    category_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="任务分类 id")
    category_path: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="分类路径快照，如「运维任务 / 数据巡检」")
    status: Mapped[str | None] = mapped_column(String(24), nullable=True, comment="生成时任务状态快照")
    priority: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="P1/P2/P3")
    closed_this_week: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否本周闭环（进「已完成」表）")
    outcome: Mapped[str | None] = mapped_column(String(24), nullable=True, comment="done/stopped/cancelled/pending_confirm（结果列）")
    result_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="完成/提交时间(UTC)")
    hours: Mapped[float | None] = mapped_column(Numeric(6, 1), nullable=True, comment="估算工时（处理记录数 × 0.5h）")
    progress_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="本人本周处理记录摘要（AI 素材）")
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="生成时快照的排序")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


# ====================================================================== report_job
class ReportJob(PkMixin, Base):
    """周报生成批次（进度条的数据源：`succeeded / total`）。"""

    __tablename__ = "report_job"
    __table_args__ = (
        Index("idx_report_job_status", "status", "created_at"),
        Index("idx_report_job_period", "period_start"),
    )

    job_type: Mapped[str] = mapped_column(String(24), nullable=False, default=JOB_TYPE_WEEKLY, comment="weekly_batch/single")
    period_start: Mapped[date] = mapped_column(Date, nullable=False, comment="批次覆盖周次（周一）")
    period_end: Mapped[date] = mapped_column(Date, nullable=False, comment="批次覆盖周次（周日）")
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, default=TRIGGER_CRON, comment="cron/manual/cli")
    schedule_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="触发时生效的生成设置（排障用）")
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="计划生成份数")
    succeeded: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="成功份数")
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="失败份数")
    skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="跳过份数（无任务且未开空周报）")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=JOB_QUEUED, server_default=JOB_QUEUED,
        comment="queued/running/success/partial/failed/cancelled",
    )
    message: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="给前端的整批提示")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="触发人（cron 为 NULL）")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="开始(UTC)")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="结束(UTC)")


# ====================================================================== report_template
class ReportTemplate(PkMixin, Base):
    """周报正文模板 + AI 提示词（系统管理员维护，docs/25 §4.3 / §7.6）。"""

    __tablename__ = "report_template"
    __table_args__ = (UniqueConstraint("code", name="uk_report_template_code"),)

    code: Mapped[str] = mapped_column(String(32), nullable=False, comment="weekly_personal（预留多模板）")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="模板名称")
    body_md: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="正文模板（含 {{变量}} 与 `## *必填章节`）")
    prompt_system: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="AI 系统提示词")
    prompt_user: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="AI 用户提示词（可用变量）")
    ai_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否调用 AI 写「本周工作总结」")
    ai_temperature: Mapped[float | None] = mapped_column(Numeric(3, 2), nullable=True, comment="留空=沿用 ai.config.temperature（温度只有一处口径）")
    ai_max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="留空=沿用全局 max_tokens")
    sections_json: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="解析出的章节清单（供前端展示每节由谁填）")
    variables_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="变量白名单 + required_sections")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="每次保存 +1（报告生成时快照）")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="当前生效模板")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后修改人")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="更新时间(UTC)")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


# ====================================================================== report_version
class ReportVersion(PkMixin, Base):
    """周报正文版本（人工编辑留痕，可直接恢复）。

    Markdown 体积小（通常 < 20KB），**直接存全文**，不做 diff 计算——
    diff 是给"任务正文编辑记录"用的（`core/textdiff`），周报场景只需要"回滚到上一版"。
    """

    __tablename__ = "report_version"
    __table_args__ = (Index("idx_report_version_report", "report_id", "version_no"),)

    report_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属周报")
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, comment="版本号（自 1 递增）")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="该版全文")
    save_type: Mapped[str] = mapped_column(String(16), nullable=False, default="manual", comment="manual/ai_generate/restore")
    summary: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="变更摘要（如「补充下周计划」）")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="编辑人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


__all__ = [
    "Report",
    "ReportItem",
    "ReportJob",
    "ReportTemplate",
    "ReportVersion",
    "REPORT_WEEKLY",
    "REPORT_MONTHLY",
    "REPORT_TYPES",
    "SCOPE_USER",
    "SCOPE_TEAM",
    "SCOPE_PROJECT",
    "SCOPE_ALL",
    "SCOPE_TYPES",
    "STATUS_QUEUED",
    "STATUS_RUNNING",
    "STATUS_SUCCESS",
    "STATUS_INCOMPLETE",
    "STATUS_FAILED",
    "STATUS_ARCHIVED",
    "STATUSES",
    "QUEUE_QUEUED",
    "QUEUE_RUNNING",
    "QUEUE_SUCCESS",
    "QUEUE_FAILED",
    "QUEUE_CANCELLED",
    "QUEUE_STATUSES",
    "QUEUE_ACTIVE",
    "STAGE_WAITING",
    "STAGE_COLLECTING",
    "STAGE_AI_GENERATING",
    "STAGE_RENDERING",
    "STAGE_DONE",
    "STAGES",
    "ERROR_AI_FAILED",
    "ERROR_AI_TIMEOUT",
    "ERROR_TEMPLATE_INVALID",
    "ERROR_STATS_FAILED",
    "ERROR_TIMEOUT",
    "ERROR_UNKNOWN",
    "JOB_QUEUED",
    "JOB_RUNNING",
    "JOB_SUCCESS",
    "JOB_PARTIAL",
    "JOB_FAILED",
    "JOB_CANCELLED",
    "JOB_STATUSES",
    "JOB_ACTIVE",
    "JOB_TYPE_WEEKLY",
    "JOB_TYPE_SINGLE",
    "JOB_TYPES",
    "TRIGGER_CRON",
    "TRIGGER_MANUAL",
    "TRIGGER_CLI",
    "TRIGGERS",
    "TEMPLATE_WEEKLY_PERSONAL",
]
