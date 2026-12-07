"""预警模块 HTTP 路由（docs/10 §7）。

路径（`/api/v1` 前缀由 main 注入）：
- `GET  /alerts`                         列表（筛选 status/category/severity/resource_id/mine/owner_id/from/to/days/keyword）
- `GET  /alerts/stats`                   统计条 `{open,p1,today,mtta_min,...}`（数据范围受限）
- `GET  /alerts/{id}`                    详情（证据 metric/evidence_series/evidence_threshold + 流转 events + 通知记录）
- `POST /alerts/{id}/ack`                认领
- `POST /alerts/{id}/resolve`            关闭 `{resolution}`
- `POST /alerts/{id}/silence`            静默 `{hours, reason?}`
- `POST /alerts/{id}/to-task`            转运维任务 → `{task_id,...}`（调用 task 模块；不可用 501）
- `POST /alerts/{id}/comment`            备注（流转记录）
- `GET  /alerts/{id}/notify-targets`      通知对象解析过程 `[{user_id,name,layer,reason,phone}]`（"为什么发给他"）
- `GET/POST /alert-rules/templates`、`PUT/DELETE /alert-rules/templates/{id}`
- `GET/PUT  /alert-rules/resource/{resource_id}`、`POST /alert-rules/resource/{resource_id}/simulate`

事件（批次）与试运行模式接口在 `alert/event_router.py`（`/alert-events*`、`/system/trial-mode`）。

数据范围：所有接口都经 `service` 层注入 `apply_resource_scope`（越权返回 404）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, get_current_user, require_perm
from app.db.session import get_db
from app.modules.alert import service
from app.modules.alert.schemas import (
    AckIn,
    AlertActionOut,
    AlertDetail,
    AlertListItem,
    AlertStats,
    ResolveIn,
    ResourceRuleIn,
    ResourceRuleOut,
    RuleTemplateIn,
    RuleTemplateOut,
    RuleTemplateUpdate,
    SilenceIn,
    SimulateIn,
    SimulateOut,
    ToTaskIn,
    ToTaskOut,
)

router = APIRouter()

ALERT_READ = require_perm("resource:read")


def _parse_dt(value: str | None, what: str = "时间") -> datetime | None:
    """ISO8601（可带 Z / 时区；也接受纯日期 YYYY-MM-DD）→ naive UTC。"""
    if not value:
        return None
    text = str(value).strip()
    try:
        if len(text) == 10:  # 纯日期：按 UTC 零点
            return datetime.strptime(text, "%Y-%m-%d")
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise validation_error(f"{what}格式不合法：{value}") from exc
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ====================================================================== 列表 / 统计 / 详情
@router.get("/alerts", response_model=None)
def list_alerts(
    page: int = 1,
    page_size: int = 20,
    sort: str = "-last_fired_at",
    status: str | None = Query(default=None, description="open,acknowledged,tasked,resolved,silenced,closed（逗号分隔）"),
    category: str | None = Query(default=None, description="NO_UPDATE,VOLUME_ABNORMAL,CHECK_FAILED,RECOVERED"),
    severity: str | None = Query(default=None, description="P1,P2,P3（逗号分隔）"),
    resource_id: int | None = None,
    mine: bool = Query(default=False, description="只看我负责的资源/我处理的"),
    owner_id: int | None = Query(default=None, description="按负责人过滤（兼容前端旧参数）"),
    assignee_id: int | None = None,
    ds_id: int | None = None,
    keyword: str | None = None,
    from_: str | None = Query(default=None, alias="from", description="最近发生时间 >= from"),
    to: str | None = Query(default=None, description="首次发生时间 <= to"),
    days: int | None = Query(default=None, ge=1, le=3650, description="最近 N 天（资源详情页用 days=30）"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(ALERT_READ),
):
    params = parse_page(page=page, page_size=page_size, sort=sort)
    data = service.list_alerts(
        db,
        params,
        user=user,
        status=status,
        category=category,
        severity=severity,
        resource_id=resource_id,
        mine=mine,
        owner_id=owner_id,
        assignee_id=assignee_id,
        ds_id=ds_id,
        keyword=keyword,
        from_=_parse_dt(from_),
        to=_parse_dt(to),
        days=days,
    )
    data["items"] = [AlertListItem(**item).model_dump() for item in data["items"]]
    return data


@router.get("/alerts/stats", response_model=AlertStats)
def alert_stats(
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(ALERT_READ),
):
    """统计条：未处理 / P1 / 今日新增 / 平均响应（MTTA）。"""
    return AlertStats(**service.stats(db, user, from_=_parse_dt(from_), to=_parse_dt(to)))


@router.get("/alerts/{alert_id}", response_model=AlertDetail)
def get_alert(
    alert_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(ALERT_READ),
):
    return AlertDetail(**service.get_alert_detail(db, alert_id, user))


# ====================================================================== 动作
@router.post("/alerts/{alert_id}/ack", response_model=AlertActionOut)
def ack_alert(
    alert_id: int,
    body: AckIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert:ack", "alert:resolve")),
):
    result = service.ack_alert(db, alert_id, user, note=(body.note if body else None))
    db.commit()
    return AlertActionOut(**result)


@router.post("/alerts/{alert_id}/unack", response_model=AlertActionOut)
def unack_alert(
    alert_id: int,
    body: AckIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert:ack", "alert:resolve")),
):
    """撤销认领（误点「认领」后的回退）：acknowledged → open，可指定新处理人。"""
    result = service.unack_alert(db, alert_id, user, note=(body.note if body else None))
    db.commit()
    return AlertActionOut(**result)


@router.post("/alerts/{alert_id}/resolve", response_model=AlertActionOut)
def resolve_alert(
    alert_id: int,
    body: ResolveIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert:resolve")),
):
    result = service.resolve_alert(db, alert_id, user, body.resolution)
    db.commit()
    return AlertActionOut(**result)


@router.post("/alerts/{alert_id}/silence", response_model=AlertActionOut)
def silence_alert(
    alert_id: int,
    body: SilenceIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert:silence")),
):
    result = service.silence_alert(db, alert_id, user, body.hours, body.reason)
    db.commit()
    return AlertActionOut(**result)


@router.post("/alerts/{alert_id}/comment", response_model=AlertActionOut)
def comment_alert(
    alert_id: int,
    content: str = Body(..., embed=True, max_length=2000),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert:ack", "alert:resolve")),
):
    result = service.add_comment(db, alert_id, user, content)
    db.commit()
    return AlertActionOut(id=result["id"], status=service.get_alert_or_404(db, alert_id, user).status, message=result["message"])


@router.get("/alerts/{alert_id}/notify-targets", response_model=None)
def alert_notify_targets(
    alert_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(ALERT_READ),
):
    """**通知对象解析过程**（docs/10 §7、docs/06 §5.2、docs/17 §5.2）。

    返回 `{alert_id, notify_targets:[{user_id,name,layer,reason,phone}], chain:[str], batched:bool}`：
    - `notify_targets` 是详情页要展示的快照（通知谁 + 命中哪层 + 为什么）；
    - `chain` 是本次**重新解析**的逐人判定说明（"张三 → 休假中"/"李四 → 可通知"），便于排查"为什么发给他"；
    - `layer ∈ resource_owner / category_a / category_b / on_duty / leader_admin`。
    """
    alert = service.get_alert_or_404(db, alert_id, user)
    chain, targets = service.resolve_notify_targets(db, alert, {}, at=None)
    db.commit()
    return {
        "alert_id": alert.id,
        "batch_id": alert.batch_id,
        "batched": alert.batch_id is not None,
        "notify_targets": targets,
        "chain": chain,
    }


@router.post("/alerts/{alert_id}/to-task", response_model=ToTaskOut)
def alert_to_task(
    alert_id: int,
    body: ToTaskIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("task:create", "alert:resolve")),
):
    """预警 → 运维任务（本模块只编排，任务写入由 task 模块 service 完成）。"""
    payload = (body or ToTaskIn()).model_dump()
    result = service.to_task(db, alert_id, user, payload)
    db.commit()
    return ToTaskOut(**result)


# ====================================================================== 规则模板
@router.get("/alert-rules/templates", response_model=None)
def list_rule_templates(
    scope: str | None = None,
    enabled: bool | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    """规则模板列表（前端 `RuleTemplateView.vue` 直接渲染数组）。"""
    return service.list_templates(db, scope=scope, enabled=enabled)


@router.post("/alert-rules/templates", status_code=201, response_model=RuleTemplateOut)
def create_rule_template(
    body: RuleTemplateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert_rule:write")),
):
    row = service.create_template(db, body.model_dump(), user)
    db.commit()
    return RuleTemplateOut(**service.template_dict(row))


@router.put("/alert-rules/templates/{template_id}", response_model=RuleTemplateOut)
def update_rule_template(
    template_id: int,
    body: RuleTemplateUpdate,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert_rule:write")),
):
    row = service.update_template(db, template_id, body.model_dump(exclude_unset=True), user)
    db.commit()
    return RuleTemplateOut(**service.template_dict(row))


@router.delete("/alert-rules/templates/{template_id}")
def delete_rule_template(
    template_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert_rule:write")),
):
    service.delete_template(db, template_id)
    db.commit()
    return {"ok": True, "id": template_id}


# ====================================================================== 资源规则
@router.get("/alert-rules/resource/{resource_id}", response_model=ResourceRuleOut)
def get_resource_rule(
    resource_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    return ResourceRuleOut(**service.get_resource_rule(db, resource_id, user))


@router.put("/alert-rules/resource/{resource_id}", response_model=ResourceRuleOut)
def save_resource_rule(
    resource_id: int,
    body: ResourceRuleIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("alert_rule:write", "resource:write")),
):
    """保存资源规则（`rulespec.validate_spec` 归一化校验）并**重置学习期**。"""
    data = service.save_resource_rule(db, resource_id, body.rules_spec, user, enabled=body.enabled)
    db.commit()
    return ResourceRuleOut(**data)


@router.post("/alert-rules/resource/{resource_id}/simulate", response_model=SimulateOut)
def simulate_resource_rule(
    resource_id: int,
    body: SimulateIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
):
    """用历史日指标回放规则，返回 `{days, hits, samples:[str]}`。"""
    payload = body or SimulateIn()
    data = service.simulate(db, resource_id, rules_spec=payload.rules_spec, days=payload.days, user=user)
    return SimulateOut(**data)
