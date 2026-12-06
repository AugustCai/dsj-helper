"""预警引擎 ORM（docs/04 §6、docs/06）。

表：
- `alert_rule_template`  规则模板（全局/项目/资源默认）
- `alert_rule`           资源级规则实例（覆盖模板；含学到的基线 baseline_json）
- `alert`                预警（dedup_key + 同日去重，见 service.upsert_alert）
- `alert_event`          预警流转日志（fire/ack/assign/task/resolve/silence/reopen/notify/escalate）
- `notify_log`           通知记录（站内信也落此表；限频/追踪送达）
- `sys_heartbeat`        系统心跳（调度/评估/清理任务的心跳与最后成功时间）

规则 JSON 结构见 `app/modules/alert/rulespec.py`（与前端 RuleEditor.vue 完全一致）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, PkMixin, TimestampMixin, utcnow_default
from app.core.dbtypes import PK_TYPE

# ---------------------------------------------------------------- 预警类目（docs/06 §1）
CATEGORY_NO_UPDATE = "NO_UPDATE"
CATEGORY_VOLUME = "VOLUME_ABNORMAL"
CATEGORY_CHECK_FAILED = "CHECK_FAILED"
CATEGORY_RECOVERED = "RECOVERED"
ALERT_CATEGORIES = [CATEGORY_NO_UPDATE, CATEGORY_VOLUME, CATEGORY_CHECK_FAILED, CATEGORY_RECOVERED]

# 子类型
SUB_LATE = "late"
SUB_STALE_ALL = "stale_all"
SUB_ZERO = "zero"
SUB_DROP = "drop"
SUB_SPIKE = "spike"
SUB_YOY_DEV = "yoy_dev"
SUB_TOTAL_DROP = "total_drop"
SUB_TOTAL_SPIKE = "total_spike"
SUB_PARTITION_MISSING = "partition_missing"
SUB_PARTITION_STALE = "partition_stale"
SUB_CHECK_FAILED = "check_failed"

CATEGORY_SUB_TYPES: dict[str, list[str]] = {
    CATEGORY_NO_UPDATE: [SUB_LATE, SUB_STALE_ALL],
    CATEGORY_VOLUME: [
        SUB_ZERO,
        SUB_DROP,
        SUB_SPIKE,
        SUB_YOY_DEV,
        SUB_TOTAL_DROP,
        SUB_TOTAL_SPIKE,
        SUB_PARTITION_MISSING,
        SUB_PARTITION_STALE,
    ],
    CATEGORY_CHECK_FAILED: [SUB_CHECK_FAILED],
    CATEGORY_RECOVERED: [SUB_LATE, SUB_ZERO, SUB_DROP, SUB_SPIKE, SUB_YOY_DEV, SUB_CHECK_FAILED],
}

# ---------------------------------------------------------------- 预警状态（docs/06 §4）
STATUS_OPEN = "open"
STATUS_ACKNOWLEDGED = "acknowledged"
STATUS_TASKED = "tasked"
STATUS_RESOLVED = "resolved"
STATUS_SILENCED = "silenced"
STATUS_CLOSED = "closed"
ALERT_STATUSES = [STATUS_OPEN, STATUS_ACKNOWLEDGED, STATUS_TASKED, STATUS_RESOLVED, STATUS_SILENCED, STATUS_CLOSED]
ACTIVE_STATUSES = [STATUS_OPEN, STATUS_ACKNOWLEDGED, STATUS_TASKED, STATUS_SILENCED]

SEVERITIES = ["P1", "P2", "P3"]

# ---------------------------------------------------------------- 流转动作
ACTION_FIRE = "fire"
ACTION_ACK = "ack"
ACTION_ASSIGN = "assign"
ACTION_TASK = "task"
ACTION_COMMENT = "comment"
ACTION_RESOLVE = "resolve"
ACTION_SILENCE = "silence"
ACTION_REOPEN = "reopen"
ACTION_NOTIFY = "notify"
ACTION_ESCALATE = "escalate"

# ---------------------------------------------------------------- 模板 scope
SCOPE_GLOBAL = "global"
SCOPE_PROJECT = "project"
SCOPE_RESOURCE_DEFAULT = "resource_default"
TEMPLATE_SCOPES = [SCOPE_GLOBAL, SCOPE_PROJECT, SCOPE_RESOURCE_DEFAULT]


class AlertRuleTemplate(PkMixin, TimestampMixin, Base):
    __tablename__ = "alert_rule_template"
    __table_args__ = (Index("idx_alert_rule_template_scope", "scope", "enabled"),)

    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="模板名")
    scope: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SCOPE_GLOBAL, server_default=SCOPE_GLOBAL, comment="global/project/resource_default"
    )
    project_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="scope=project 时所属专项")
    # 适用选择：按更新模式/资源级别自动套用（如 {"update_mode":["B"],"resource_level":["important"]}）
    match_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="自动套用条件")
    rules_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, comment="规则 JSON（见 rulespec）")
    notify_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="通知渠道/升级/静默")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否默认模板")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否启用")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="说明")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")


class AlertRule(PkMixin, TimestampMixin, Base):
    __tablename__ = "alert_rule"
    __table_args__ = (UniqueConstraint("resource_id", name="uk_alert_rule_resource"),)

    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id（一资源一条）")
    template_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="来源模板")
    rules_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, comment="规则 JSON（覆盖模板）")
    baseline_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="学习到的基线")
    learn_start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="学习期起点(UTC)")
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="learning", server_default="learning", comment="learning/active/reset"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否启用")
    last_eval_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近评估(UTC)")


# ---------------------------------------------------------------- 批次（docs/06 §4.0）
BATCH_OPEN = "open"
BATCH_ACKNOWLEDGED = "acknowledged"
BATCH_RESOLVED = "resolved"
BATCH_SILENCED = "silenced"
BATCH_STATUSES = [BATCH_OPEN, BATCH_ACKNOWLEDGED, BATCH_RESOLVED, BATCH_SILENCED]
BATCH_ACTIVE_STATUSES = [BATCH_OPEN, BATCH_ACKNOWLEDGED, BATCH_SILENCED]

# 哪些类别参与合并（CHECK_FAILED 默认不合并：每张表失败原因可能不同）
MERGE_EXCLUDED_CATEGORIES = [CATEGORY_CHECK_FAILED]


class AlertEventBatch(PkMixin, TimestampMixin, Base):
    """告警合并批次（事件层，docs/06 §4.0）。

    **一条批次 = 一次事故**：按 数据源 + 类别 + 时间窗 聚合。
    **同一批次窗口内只通知一次**（`notified_at` 非空即不再通知），后到的预警只挂批次不重复通知。
    """

    __tablename__ = "alert_event_batch"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uk_alert_batch_dedup"),
        Index("idx_alert_batch_status_time", "status", "last_fired_at"),
        Index("idx_alert_batch_ds", "ds_id", "category"),
    )

    batch_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, comment="展示单号 EVT-20261205-0001")
    ds_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="合并维度：数据源（默认）")
    category: Mapped[str] = mapped_column(String(24), nullable=False, comment="合并维度：预警类别")
    window_key: Mapped[str] = mapped_column(String(32), nullable=False, comment="时间窗标识（如 2026120514）")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="批次标题，如 'Doris-数仓库 87 张表未更新'")
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="P2", server_default="P2", comment="批次内最高级别")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=BATCH_OPEN, server_default=BATCH_OPEN, comment="open/acknowledged/resolved/silenced"
    )
    alert_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="子预警数量")
    open_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="仍活跃的子预警数")
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="批次通知时间（非空=已通知过）")
    p1_notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="P1 单独升级通知时间（不受窗口抑制）")
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="ds+category+window")
    first_fired_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_default, comment="首次发生(UTC)")
    last_fired_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_default, comment="最近发生(UTC)")
    assignee_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="事件处理人（认领批次=认领全部子预警）")
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="认领时间")
    acknowledged_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="认领人")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="关闭时间")


class Alert(PkMixin, TimestampMixin, Base):
    __tablename__ = "alert"
    __table_args__ = (
        UniqueConstraint("dedup_key", "status", name="uk_alert_dedup_open"),
        Index("idx_alert_res_status", "resource_id", "status"),
        Index("idx_alert_first_fired", "first_fired_at"),
        Index("idx_alert_status_sev", "status", "severity"),
        Index("idx_alert_category", "category", "sub_type"),
        Index("idx_alert_batch", "batch_id", "status"),
    )

    alert_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, comment="展示单号 ALT-20261203-0001")
    batch_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="所属合并批次（NULL=独立预警）")
    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id")
    plan_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="关联巡检计划")
    rule_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="命中的规则实例")
    category: Mapped[str] = mapped_column(String(24), nullable=False, comment="NO_UPDATE/VOLUME_ABNORMAL/CHECK_FAILED/RECOVERED")
    sub_type: Mapped[str | None] = mapped_column(String(24), nullable=True, comment="late/zero/drop/spike/yoy_dev/...")
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="P2", server_default="P2", comment="P1/P2/P3")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="标题")
    message: Mapped[str] = mapped_column(Text, nullable=False, comment="详情文案")
    metric_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="证据：观测值/基线/阈值")
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="去重键 md5(resource+category+sub_type+window)")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=STATUS_OPEN, server_default=STATUS_OPEN, comment="open/acknowledged/tasked/resolved/silenced"
    )
    assignee_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="处理人")
    first_fired_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_default, comment="首次发生(UTC)")
    last_fired_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_default, comment="最近发生(UTC)")
    fire_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="触发次数")
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="认领时间")
    acknowledged_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="认领人")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="关闭时间")
    resolution: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="关闭原因/自动恢复说明")
    task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="转任务后的任务 id")
    silenced_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="静默截止(UTC)")
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="升级时间")
    notify_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="通知状态（冷却/已通知渠道）")
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近通知(UTC)")
    # 通知对象快照（docs/17 §5.2）：[{user_id, name, layer, reason, phone}]
    # 由 ops.resolve_owner_chain 算出，详情页展示"通知谁 + 命中哪层 + 为什么"
    notify_targets: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True, comment="通知对象解析快照")


class AlertEvent(PkMixin, Base):
    __tablename__ = "alert_event"
    __table_args__ = (Index("idx_alert_event_alert", "alert_id", "created_at"),)

    alert_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="预警 id")
    action: Mapped[str] = mapped_column(String(24), nullable=False, comment="fire/ack/assign/task/resolve/silence/reopen/notify")
    operator_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="操作人（NULL=系统）")
    content: Mapped[str | None] = mapped_column(String(2000), nullable=True, comment="内容")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, server_default=text("CURRENT_TIMESTAMP"), comment="时间(UTC)"
    )


class NotifyLog(PkMixin, Base):
    """通知记录。站内信（channel=inapp）也落此表：recipient_id 即收件人，read_at 标记已读。"""

    __tablename__ = "notify_log"
    __table_args__ = (
        Index("idx_notify_log_biz", "biz_type", "biz_id"),
        Index("idx_notify_log_recipient", "recipient_id", "read_at"),
        Index("idx_notify_log_created", "created_at"),
    )

    biz_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="alert/task/report/notice/system")
    biz_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0", comment="业务 id")
    channel: Mapped[str] = mapped_column(String(16), nullable=False, comment="inapp/wecom/dingtalk/email")
    recipient_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="收件人 user id（站内信必填）")
    target: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="投递目标（邮箱/群名，脱敏）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="sent", server_default="sent", comment="sent/failed/skipped")
    error: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="失败原因（脱敏）")
    title: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="标题（站内信展示）")
    content: Mapped[str | None] = mapped_column(Text, nullable=True, comment="正文（站内信/Markdown）")
    link: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="跳转链接")
    level: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="info/warning/danger")
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="已读时间(UTC)")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, server_default=text("CURRENT_TIMESTAMP"), comment="创建时间(UTC)"
    )


class SysHeartbeat(Base):
    """系统心跳：worker 各组件（scheduler/runner/evaluator/retention）定时写心跳。

    预警引擎据此判断"采集链路是否活着"（docs/06 §3.1：引擎超过 N 分钟未收到事件 → 系统心跳异常）。
    """

    __tablename__ = "sys_heartbeat"

    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True, comment="主键")
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="组件名")
    instance: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="实例 id（host:pid）")
    beat_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, server_default=text("CURRENT_TIMESTAMP"), comment="最近心跳(UTC)"
    )
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近成功时间(UTC)")
    detail_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="附加统计")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok", server_default="ok", comment="ok/degraded/error")
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True, comment="最近错误（脱敏）")
