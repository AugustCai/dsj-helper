"""专项「期 / 里程碑」ORM（docs/20 §3.2）。

独立放一个文件而不是追加到 `models.py`：`models.py` 由另一位同伴改造（新增 `duration_type`
等列），两处同时改同一文件会冲突；本文件只新增 `project_phase` 一张表，互不影响。

约定（与 docs/20 §3 一致）：
- 不建外键（与 task 模块一致，应用层保证一致性）；
- 主键用 `PkMixin`（MySQL `BIGINT` / SQLite `INTEGER` 自增）；
- 时间一律 UTC naive（`TimestampMixin` 的 `created_at/updated_at`）。
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.dbtypes import PK_TYPE
from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin

# ---------------------------------------------------------------- 枚举口径
#: 期类型：执行期 / 维护期（维护期**不参与**"必须达成"约束，也不自动达成）
PHASE_KIND_EXECUTION = "phase"
PHASE_KIND_MAINTENANCE = "maintenance"
PHASE_KINDS = (PHASE_KIND_EXECUTION, PHASE_KIND_MAINTENANCE)

#: 期状态：未开始 / 进行中 / 已达成 / 已关闭
PHASE_STATUS_PLANNED = "planned"
PHASE_STATUS_ACTIVE = "active"
PHASE_STATUS_ACHIEVED = "achieved"
PHASE_STATUS_CLOSED = "closed"
PHASE_STATUSES = (PHASE_STATUS_PLANNED, PHASE_STATUS_ACTIVE, PHASE_STATUS_ACHIEVED, PHASE_STATUS_CLOSED)
#: 只有这两个状态可以"开启下一期"（docs/20 §7.2）
PHASE_STATUS_FINISHED = (PHASE_STATUS_ACHIEVED, PHASE_STATUS_CLOSED)

#: 达成来源：自动（期内任务全部闭环）/ 人工确认
ACHIEVED_SOURCE_AUTO = "auto"
ACHIEVED_SOURCE_MANUAL = "manual"
ACHIEVED_SOURCES = (ACHIEVED_SOURCE_AUTO, ACHIEVED_SOURCE_MANUAL)


class ProjectPhase(PkMixin, TimestampMixin, Base):
    """期 / 里程碑。

    `task_total` / `task_done` / `progress` 是**冗余计数**：任务状态变化时（`phase_service`
    的 `recalc_phase`）以及 worker 每日兜底重算时写回，列表页据此免 N+1 查询。
    ⚠️ 计数只统计 `task.task_phase_id = 本行 id` 的任务；任务挂专项但未归期的不计入。
    """

    __tablename__ = "project_phase"
    __table_args__ = (
        # 同专项内期号唯一（并发建期由 service 的 max+1 + 这把唯一键兜底）
        UniqueConstraint("project_id", "phase_no", name="uk_project_phase_no"),
        Index("idx_project_phase_project", "project_id", "status", "phase_no"),
    )

    project_id: Mapped[int] = mapped_column(PK_TYPE, nullable=False, comment="所属专项")
    phase_no: Mapped[int] = mapped_column(Integer, nullable=False, comment="期号（同专项内唯一，从 1 起）")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="期名称，如「一期」「维护期」")
    goal: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="里程碑目标（做什么算达成）")
    acceptance: Mapped[str | None] = mapped_column(Text, nullable=True, comment="验收标准/达成条件（人读）")
    start_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="计划开始日期")
    end_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="计划结束日期")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PHASE_STATUS_PLANNED, server_default=PHASE_STATUS_PLANNED,
        comment="planned/active/achieved/closed",
    )
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PHASE_KIND_EXECUTION, server_default=PHASE_KIND_EXECUTION,
        comment="phase 执行期 / maintenance 维护期",
    )
    task_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="期内任务总数（冗余）")
    task_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="期内已闭环任务数（冗余）")
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="进度 0~100（无任务=0）")
    achieved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="达成时间(UTC)")
    achieved_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="达成操作人（自动达成时为空）")
    achieved_source: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="auto 全部任务闭环 / manual 人工确认")
    summary_md: Mapped[str | None] = mapped_column(Text, nullable=True, comment="期总结（达成后可编辑）")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
