"""运维日历与排班 ORM（docs/17、docs/04 §9）。

表：
- `ops_calendar`        日历条目：法定节假日 / 调休补班 / 计划维护 / 月结日 / 自定义
- `ops_holiday_import`  节假日按年导入记录
- `ops_leave_request`   请假单（pending/approved/rejected/cancelled）
- `ops_duty_shift`      值班排班（**一整天，无班次**；同一日可多人）
- `category_owner`      资源分类 A/B 角（兜底负责人，资源级负责人优先）

设计要点（docs/17）：
- **单部门单租户**：只有一张部门级日历，管理员与组长维护同一张表；
- 节日（阳历/农历）**不落库**，由 `ops/lunar.py` 算法生成；
- 值班只有"一整天"，不存在班次概念（2026-12-05 确认）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Index,
    Integer,
    JSON,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.dbtypes import PK_TYPE
from app.db.base import Base, PkMixin, TimestampMixin, utcnow_default

# ---------------------------------------------------------------- 日历条目类型（docs/17 §3.5）
KIND_HOLIDAY = "holiday"          # 法定节假日（放假）
KIND_WORKDAY = "workday"          # 调休补班（周末上班）
KIND_MAINTENANCE = "maintenance"  # 计划维护/停服窗口
KIND_MONTH_END = "month_end"      # 月结日
KIND_CUSTOM = "custom"            # 其他特殊安排
CALENDAR_KINDS = [KIND_HOLIDAY, KIND_WORKDAY, KIND_MAINTENANCE, KIND_MONTH_END, KIND_CUSTOM]

# 同一天多条时的判定优先级（越大越优先，docs/17 §3.5）
KIND_PRIORITY: dict[str, int] = {
    KIND_MAINTENANCE: 50,
    KIND_HOLIDAY: 40,
    KIND_MONTH_END: 30,
    KIND_WORKDAY: 20,
    KIND_CUSTOM: 10,
}

# 影响策略（docs/17 §6.1）
EFFECT_SKIP = "skip"        # 不判定、不通知，只采集
EFFECT_DEGRADE = "degrade"  # 照常判定但降级 + 只发站内信
EFFECT_NONE = "none"        # 完全不受影响
CALENDAR_EFFECTS = [EFFECT_SKIP, EFFECT_DEGRADE, EFFECT_NONE]

# ---------------------------------------------------------------- 请假（docs/17 §4）
LEAVE_PENDING = "pending"
LEAVE_APPROVED = "approved"
LEAVE_REJECTED = "rejected"
LEAVE_CANCELLED = "cancelled"
LEAVE_STATUSES = [LEAVE_PENDING, LEAVE_APPROVED, LEAVE_REJECTED, LEAVE_CANCELLED]

LEAVE_TYPES = ["annual", "sick", "personal", "compensatory", "business", "training", "other"]
LEAVE_TYPE_LABELS = {
    "annual": "年假",
    "sick": "病假",
    "personal": "事假",
    "compensatory": "调休",
    "business": "出差",
    "training": "培训",
    "other": "其他",
}

# 时长三档（已确认：上午/下午/整天）
PERIOD_AM = "am"
PERIOD_PM = "pm"
PERIOD_FULL = "full"
LEAVE_PERIODS = [PERIOD_AM, PERIOD_PM, PERIOD_FULL]
PERIOD_LABELS = {PERIOD_AM: "上午", PERIOD_PM: "下午", PERIOD_FULL: "整天"}

# 上午/下午的分界（本地时间小时数）：12:00 之后算下午
NOON_HOUR = 12

# ---------------------------------------------------------------- 分类负责人
CATEGORY_ROLE_A = "A"
CATEGORY_ROLE_B = "B"
CATEGORY_ROLES = [CATEGORY_ROLE_A, CATEGORY_ROLE_B]


class OpsCalendar(PkMixin, TimestampMixin, Base):
    """日历条目。一个日期可以有多条（如"国庆假期"+"计划维护"），判定时取影响最大者。"""

    __tablename__ = "ops_calendar"
    __table_args__ = (
        Index("idx_ops_calendar_year_range", "year", "start_date", "end_date"),
        Index("idx_ops_calendar_kind", "kind", "enabled"),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="名称，如 国庆节 / 系统迁移维护 / 月结")
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default=KIND_CUSTOM, server_default=KIND_CUSTOM, comment="holiday/workday/maintenance/month_end/custom"
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False, comment="开始日期（本地日）")
    end_date: Mapped[date] = mapped_column(Date, nullable=False, comment="结束日期（含首尾）")
    year: Mapped[int] = mapped_column(SmallInteger, nullable=False, comment="冗余年份，便于'某年是否已录入'查询")
    effect: Mapped[str] = mapped_column(
        String(16), nullable=False, default=EFFECT_SKIP, server_default=EFFECT_SKIP, comment="skip/degrade/none"
    )
    severity_override: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="degrade 时降级到的级别（默认 P3）")
    threshold_factor: Mapped[float | None] = mapped_column(
        Numeric(6, 2), nullable=True, comment="month_end 等场景的波动阈值放宽系数（默认 5.0）"
    )
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="备注")
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="manual", server_default="manual", comment="manual/import/seed"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否启用")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后修改人")


class OpsHolidayImport(PkMixin, Base):
    """节假日按年导入记录（原始文件 + 结果统计）。"""

    __tablename__ = "ops_holiday_import"
    __table_args__ = (Index("idx_ops_holiday_import_year", "year", "created_at"),)

    year: Mapped[int] = mapped_column(SmallInteger, nullable=False, comment="导入年份")
    file_key: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="原始文件对象 key")
    imported_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="成功条数")
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="失败条数")
    error_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True, comment="[{row, error}]")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="running", server_default="running", comment="running/success/failed"
    )
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="导入人")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, server_default=text("CURRENT_TIMESTAMP"), comment="创建(UTC)"
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="完成时间(UTC)")


class OpsLeaveRequest(PkMixin, TimestampMixin, Base):
    """请假单（docs/17 §4.2）。

    时长三档：`start_period` / `end_period` ∈ {am, pm, full}。
    **跨天时区间内部日期一律按 full 计算**（不落库，查询时推导，见 docs/17 §4.2.1）。
    """

    __tablename__ = "ops_leave_request"
    __table_args__ = (
        Index("idx_ops_leave_user_range", "user_id", "start_date", "end_date"),
        Index("idx_ops_leave_status", "status", "created_at"),
        Index("idx_ops_leave_org", "org_id", "status"),
    )

    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="申请人")
    org_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="冗余所属组")
    leave_type: Mapped[str] = mapped_column(String(16), nullable=False, default="annual", server_default="annual", comment="annual/sick/personal/...")
    start_date: Mapped[date] = mapped_column(Date, nullable=False, comment="首日")
    start_period: Mapped[str] = mapped_column(
        String(8), nullable=False, default=PERIOD_FULL, server_default=PERIOD_FULL, comment="首日时长 am/pm/full"
    )
    end_date: Mapped[date] = mapped_column(Date, nullable=False, comment="末日")
    end_period: Mapped[str] = mapped_column(
        String(8), nullable=False, default=PERIOD_FULL, server_default=PERIOD_FULL, comment="末日时长 am/pm/full"
    )
    reason: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="事由")
    emergency_contact: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="紧急联系人")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=LEAVE_PENDING, server_default=LEAVE_PENDING, comment="pending/approved/rejected/cancelled"
    )
    approver_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="审核人")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="审核时间(UTC)")
    reject_reason: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="驳回理由（必填）")


class OpsDutyShift(PkMixin, TimestampMixin, Base):
    """值班排班（docs/17 §5.1）：**一整天，无班次**；同一日期可多人。"""

    __tablename__ = "ops_duty_shift"
    __table_args__ = (
        UniqueConstraint("duty_date", "user_id", name="uk_ops_duty_date_user"),
        Index("idx_ops_duty_date", "duty_date"),
        Index("idx_ops_duty_user_date", "user_id", "duty_date"),
    )

    duty_date: Mapped[date] = mapped_column(Date, nullable=False, comment="值班日期")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="值班人")
    org_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="冗余所属组")
    note: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="备注")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="排班人")


class CategoryOwner(PkMixin, TimestampMixin, Base):
    """资源分类 A/B 角（resources 级负责人优先，见 docs/17 §7.1）。

    业务约束（应用层）：同一分类必须同时存在 role=A 与 role=B，且为不同用户、账号启用。
    """

    __tablename__ = "category_owner"
    __table_args__ = (
        UniqueConstraint("category_id", "user_id", name="uk_category_owner_user"),
        Index("idx_category_owner_user", "user_id"),
    )

    category_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="resource_category.id")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="负责人")
    role: Mapped[str] = mapped_column(String(8), nullable=False, default=CATEGORY_ROLE_A, server_default=CATEGORY_ROLE_A, comment="A/B")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="设置人")


__all__ = [
    "PK_TYPE",
    "OpsCalendar",
    "OpsHolidayImport",
    "OpsLeaveRequest",
    "OpsDutyShift",
    "CategoryOwner",
    "KIND_HOLIDAY",
    "KIND_WORKDAY",
    "KIND_MAINTENANCE",
    "KIND_MONTH_END",
    "KIND_CUSTOM",
    "CALENDAR_KINDS",
    "KIND_PRIORITY",
    "EFFECT_SKIP",
    "EFFECT_DEGRADE",
    "EFFECT_NONE",
    "CALENDAR_EFFECTS",
    "LEAVE_STATUSES",
    "LEAVE_TYPES",
    "LEAVE_TYPE_LABELS",
    "LEAVE_PERIODS",
    "PERIOD_LABELS",
    "PERIOD_AM",
    "PERIOD_PM",
    "PERIOD_FULL",
    "NOON_HOUR",
    "CATEGORY_ROLES",
]
