"""预警模块入参/出参 schema（docs/10 §7）。

出参时间统一为 `as_iso()` 字符串（naive UTC → `...Z`），枚举为大写/小写代码，与前端
`web/src/views/alert/AlertListView.vue`、`RuleTemplateView.vue`、`resource/RuleEditor.vue` 严格对齐。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


# ---------------------------------------------------------------- 预警
class AlertListItem(BaseModel):
    id: int
    alert_no: str
    resource_id: int
    resource_name: str | None = None  # 库.表
    ds_name: str | None = None
    category: str
    sub_type: str | None = None
    severity: str
    title: str
    message: str | None = None
    status: str
    first_fired_at: str | None = None
    last_fired_at: str | None = None
    fire_count: int = 1
    assignee_id: int | None = None
    assignee_name: str | None = None
    task_id: int | None = None
    silenced_until: str | None = None


class AlertEventOut(BaseModel):
    id: int
    alert_id: int
    action: str
    operator_id: int | None = None
    operator_name: str | None = None
    content: str | None = None
    created_at: str | None = None


class EvidencePoint(BaseModel):
    date: str
    label: str | None = None
    value: float | int | None = None


class NotificationItem(BaseModel):
    id: int
    channel: str
    recipient_id: int | None = None
    receiver_name: str | None = None
    target: str | None = None
    status: str
    error: str | None = None
    title: str | None = None
    created_at: str | None = None


class AlertDetail(AlertListItem):
    plan_id: int | None = None
    rule_id: int | None = None
    dedup_key: str | None = None
    metric: dict[str, Any] = Field(default_factory=dict, description="证据：observed/baseline/threshold/ratio")
    evidence_series: list[EvidencePoint] = Field(default_factory=list, description="近 14 天 [{date,value}]")
    evidence_threshold: float | None = None
    events: list[AlertEventOut] = Field(default_factory=list)
    notifications: list[NotificationItem] = Field(default_factory=list)
    notify_logs: list[NotificationItem] = Field(default_factory=list)  # 兼容前端旧字段
    notify_config: dict[str, Any] = Field(default_factory=dict)
    acknowledged_at: str | None = None
    acknowledged_by: int | None = None
    resolved_at: str | None = None
    resolution: str | None = None
    escalated_at: str | None = None
    last_notified_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class AlertStats(BaseModel):
    open: int = 0
    p1: int = 0
    today: int = 0
    mtta_min: float | None = None
    mttr_min: float | None = None
    acknowledged: int = 0
    total: int = 0
    by_category: list[dict[str, Any]] = Field(default_factory=list)
    by_severity: list[dict[str, Any]] = Field(default_factory=list)


class ResolveIn(BaseModel):
    resolution: str = Field(min_length=1, max_length=255, description="关闭原因（必填）")

    @field_validator("resolution")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("请填写关闭原因")
        return v


class SilenceIn(BaseModel):
    hours: float = Field(gt=0, le=24 * 365, description="静默时长（小时）")
    reason: str | None = Field(default=None, max_length=255)


class AckIn(BaseModel):
    """认领：可选备注（不传即"我来处理"）。"""

    note: str | None = Field(default=None, max_length=255)


class ToTaskIn(BaseModel):
    """预警转任务入参（docs/22 §4.4：任务模板 → 任务分类，传 `category_id`）。

    `category_id` 不传 → 后端按预警类别映射默认分类（`CATEGORY_FOR_ALERT_CATEGORY`）：
    `NO_UPDATE/CHECK_FAILED → 运维/运维巡检`、`VOLUME_ABNORMAL → 运维/数据治理`、
    `STATE_RECOVERED → 运维/其他工作`、`SPECIAL → 专项/其他工作`。
    """

    category_id: int | None = Field(default=None, description="任务分类 id（不传按预警类别映射）")
    priority: str | None = Field(default=None, max_length=8)
    collaborator_ids: list[int] = Field(default_factory=list)
    due_at: str | None = Field(default=None, description="ISO8601，可带 Z")
    ai_generate: bool = False


class ToTaskOut(BaseModel):
    task_id: int
    task_no: str | None = None
    alert_id: int
    status: str | None = None
    content_md: str | None = None
    ai_generated: bool = False
    ai_status: str | None = None
    edit_lock: dict[str, Any] | None = None


class AlertActionOut(BaseModel):
    id: int
    status: str
    message: str = "ok"
    silenced_until: str | None = None
    resolution: str | None = None
    task_id: int | None = None


# ---------------------------------------------------------------- 规则模板
class RuleTemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    scope: str = "global"
    project_id: int | None = None
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    match_json: dict[str, Any] | None = None
    rules_spec: dict[str, Any] = Field(default_factory=dict)
    notify_spec: dict[str, Any] | None = None


class RuleTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    scope: str | None = None
    project_id: int | None = None
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    match_json: dict[str, Any] | None = None
    rules_spec: dict[str, Any] | None = None
    notify_spec: dict[str, Any] | None = None


class RuleTemplateOut(BaseModel):
    id: int
    name: str
    scope: str
    project_id: int | None = None
    description: str | None = None
    enabled: bool = True
    rules_spec: dict[str, Any] = Field(default_factory=dict)
    notify_spec: dict[str, Any] = Field(default_factory=dict)
    match_json: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False
    created_at: str | None = None
    updated_at: str | None = None


# ---------------------------------------------------------------- 资源规则
class ResourceRuleOut(BaseModel):
    id: int | None = None
    resource_id: int
    resource_name: str | None = None
    enabled: bool = True
    rules_spec: dict[str, Any] = Field(default_factory=dict)
    baseline: dict[str, Any] = Field(default_factory=dict)
    template_id: int | None = None
    template_name: str | None = None
    learn_start_at: str | None = None
    state: str = "active"
    last_eval_at: str | None = None
    updated_at: str | None = None
    updated_by_name: str | None = None
    warnings: list[str] = Field(default_factory=list)


class ResourceRuleIn(BaseModel):
    rules_spec: dict[str, Any]
    enabled: bool | None = None


class SimulateIn(BaseModel):
    rules_spec: dict[str, Any] | None = None
    days: int = Field(default=30, ge=3, le=365)


class SimulateOut(BaseModel):
    resource_id: int
    days: int
    hits: int
    samples: list[str] = Field(default_factory=list)
    checked_days: int = 0
    note: str | None = None
