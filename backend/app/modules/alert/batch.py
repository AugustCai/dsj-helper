"""告警合并批次（事件层）业务逻辑 —— docs/06 §4.0、AGENTS.md §5.11。

两层结构::

    alert_event_batch（事件/批次）  1 ─────< N  alert（单资源预警）
      ds_id + category + window_key            resource_id + category + sub_type

**批次是通知的单位**：同一批次窗口内只通知一次（`notified_at` 非空即不再通知），
后到的预警只挂到已有批次（`alert_count`/`open_count` 递增），不再触发任何通知。

关键规则（不可改）：
1. 窗口键 `window_key = now.astimezone(local).strftime('%Y%m%d%H')`；窗口长度可配
   （15/30/60 分钟，见 `window_minutes()` / `system_config.alert.batch_window_minutes`）。
   30/15 分钟时窗口键退化为 `YYYYMMDDHHMM`；
2. `dedup_key = f"{ds_id}:{category}:{window_key}"` —— 按它找/建批次；
3. `CHECK_FAILED` **不合并**（`models.MERGE_EXCLUDED_CATEGORIES`）→ `alert.batch_id = NULL`；
4. 窗口内只通知一次：`notified_at` 非空 → 只更新统计字段，**不通知**；
5. 批次内出现 **P1** → 额外通知一次（`p1_notified_at`，不受窗口抑制），P1 不能被合并掩盖；
6. 子预警**全部** resolved → 批次置 resolved + 推送一次恢复汇总。

调用方（`alert/service.py`）：
- `upsert_alert()` 新建预警时调用 `attach_to_batch()`，并在其后按返回结果决定是否通知；
- `recover_alert()` / `resolve_alert()` 关闭预警后调用 `refresh_batch()`（内含恢复汇总通知）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.ids import next_no
from app.core.logging import get_logger
from app.core.timeutil import as_iso, local_date_of, now_utc, to_local, today_local
from app.modules.alert.models import (
    BATCH_ACKNOWLEDGED,
    BATCH_ACTIVE_STATUSES,
    BATCH_OPEN,
    BATCH_RESOLVED,
    BATCH_SILENCED,
    CATEGORY_CHECK_FAILED,
    CATEGORY_NO_UPDATE,
    CATEGORY_RECOVERED,
    CATEGORY_VOLUME,
    MERGE_EXCLUDED_CATEGORIES,
    STATUS_CLOSED,
    STATUS_RESOLVED,
    Alert,
    AlertEventBatch,
)

logger = get_logger(__name__)

# 类别中文名（批次标题用；与前端 utils/constants.ts 的标签一致）
CATEGORY_LABELS: dict[str, str] = {
    CATEGORY_NO_UPDATE: "未更新",
    CATEGORY_VOLUME: "同比波动",
    CATEGORY_CHECK_FAILED: "采集失败",
    CATEGORY_RECOVERED: "已恢复",
}

CONFIG_WINDOW_KEY = "alert.batch_window_minutes"
DEFAULT_WINDOW_MINUTES = 60
SUPPORTED_WINDOW_MINUTES = (15, 30, 60)


# ====================================================================== 窗口
def window_minutes(db: Session | None = None) -> int:
    """批次的合并窗口长度（分钟）。

    读取 `system_config.alert.batch_window_minutes`（缺省 60，只接受 15/30/60）；
    读配置失败（配置表不可用 / 未迁移）时降级为默认值，**绝不抛异常**。
    """
    if db is None:
        return DEFAULT_WINDOW_MINUTES
    try:
        from app.modules.audit.router import get_config

        value = get_config(db, CONFIG_WINDOW_KEY, DEFAULT_WINDOW_MINUTES)
        minutes = int(value)
    except Exception:  # noqa: BLE001 - 配置不可用/值非法都降级
        return DEFAULT_WINDOW_MINUTES
    return minutes if minutes in SUPPORTED_WINDOW_MINUTES else DEFAULT_WINDOW_MINUTES


def window_key(now: datetime | None = None, minutes: int = DEFAULT_WINDOW_MINUTES) -> str:
    """时间窗键。60 分钟 → `2026120514`；30 分钟 → `202612051430`；15 分钟 → `202612051445`。

    `now` 是 **naive UTC**（与库内一致），换算成本地时区后取整到窗口。
    """
    now = now or now_utc()
    local = to_local(now)
    minutes = minutes if minutes in SUPPORTED_WINDOW_MINUTES else DEFAULT_WINDOW_MINUTES
    if minutes >= 60:
        return local.strftime("%Y%m%d%H")
    local = local.replace(minute=(local.minute // minutes) * minutes)
    return local.strftime("%Y%m%d%H%M")


def batch_dedup_key(ds_id: int | None, category: str, key: str) -> str:
    """`{ds_id}:{category}:{window_key}`（`ds_id` 为空时用 `0` 占位，表示"无数据源"）。"""
    return f"{int(ds_id) if ds_id else 0}:{category}:{key}"


def is_mergeable(category: str) -> bool:
    """该类别是否参与合并（`CHECK_FAILED` 默认不合并：每张表失败原因可能不同）。"""
    return category not in MERGE_EXCLUDED_CATEGORIES


def batch_title(ds_name: str | None, category: str, count: int) -> str:
    """`{数据源名} · {类别中文} · {N} 个资源`（docs/06 §4.0 消息形态）。"""
    label = CATEGORY_LABELS.get(category, category)
    return f"{ds_name or '未知数据源'} · {label} · {int(count)} 个资源"[:255]


# ====================================================================== 查询
def _resource_of(db: Session, resource_id: int | None):
    if not resource_id:
        return None
    try:
        from app.modules.resource.models import Resource

        return db.get(Resource, int(resource_id))
    except Exception:  # noqa: BLE001
        return None


def _ds_name(db: Session, ds_id: int | None) -> str | None:
    if not ds_id:
        return None
    try:
        from app.modules.datasource.models import Datasource

        row = db.get(Datasource, int(ds_id))
        return getattr(row, "name", None) if row is not None else None
    except Exception:  # noqa: BLE001
        return None


def find_batch(db: Session, dedup_key: str) -> AlertEventBatch | None:
    try:
        return db.execute(select(AlertEventBatch).where(AlertEventBatch.dedup_key == dedup_key)).scalars().first()
    except Exception:  # noqa: BLE001
        return None


# ====================================================================== 创建 / 挂载
def get_or_create_batch(
    db: Session,
    resource: Any = None,
    *,
    category: str | None = None,
    now: datetime | None = None,
    ds_id: int | None = None,
    resource_id: int | None = None,
) -> AlertEventBatch | None:
    """按 `ds_id + category + window_key` 找/建批次（同窗口内并发安全：唯一键冲突后回查）。

    `resource` 可传 ORM 实例，也可只传 `ds_id` / `resource_id`。
    """
    now = now or now_utc()
    if resource is not None:
        ds_id = getattr(resource, "ds_id", None) or ds_id
        resource_id = getattr(resource, "id", None) or resource_id
    category = category or CATEGORY_NO_UPDATE
    if not is_mergeable(category):
        return None  # CHECK_FAILED 等不合并
    key = batch_dedup_key(ds_id, category, window_key(now, window_minutes(db)))
    existing = find_batch(db, key)
    if existing is not None:
        return existing

    batch = AlertEventBatch(
        batch_no=next_no(db, AlertEventBatch, AlertEventBatch.batch_no, "EVT"),
        ds_id=int(ds_id) if ds_id else None,
        category=category,
        window_key=key.rsplit(":", 1)[-1],
        title=batch_title(_ds_name(db, ds_id), category, 1),
        severity="P2",
        status=BATCH_OPEN,
        alert_count=0,
        open_count=0,
        dedup_key=key,
        first_fired_at=now,
        last_fired_at=now,
    )
    db.add(batch)
    try:
        db.flush()
    except Exception:  # noqa: BLE001 - 并发创建撞唯一键：回滚后回查
        db.rollback()
        dup = find_batch(db, key)
        if dup is None:
            raise
        return dup
    return batch


def attach_to_batch(
    db: Session,
    alert: Alert,
    *,
    resource: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """把**新建**的预警挂到批次上并刷新统计，返回"该不该通知"的决策。

    返回::

        {
          "batch": AlertEventBatch | None,
          "notify_new": bool,     # 批次在该窗口内还没通知过 → 需要发一次批次通知
          "notify_p1": bool,      # 批次内出现 P1 且这轮还没单独通知过 → 需要额外通知一次
          "recovered": bool,      # 批次是"恢复/已解决"状态又被复用（不该发生，兜底）
        }

    只改批次统计，**不改 `notified_at`/`p1_notified_at`**（由调用方在真正发出通知后 `mark_*`）。
    """
    now = now or now_utc()
    decision: dict[str, Any] = {"batch": None, "notify_new": False, "notify_p1": False, "recovered": False}
    if not is_mergeable(alert.category):
        return decision
    batch = get_or_create_batch(db, resource, category=alert.category, now=now, resource_id=alert.resource_id)
    if batch is None:
        return decision
    alert.batch_id = batch.id
    db.flush()

    counts = _child_counts(db, batch.id)
    batch.alert_count = counts["total"]
    batch.open_count = counts["active"]
    batch.severity = _min_severity(db, batch.id) or batch.severity or "P2"
    batch.last_fired_at = now
    if batch.first_fired_at is None:
        batch.first_fired_at = now
    batch.title = batch_title(_ds_name(db, batch.ds_id), batch.category, batch.alert_count)
    if batch.status in (BATCH_RESOLVED,):
        # 批次已关闭却又来新预警（例如窗口内先全恢复再复发）：重新打开
        batch.status = BATCH_OPEN
        batch.resolved_at = None
        decision["recovered"] = True

    decision["batch"] = batch
    decision["notify_new"] = batch.notified_at is None
    decision["notify_p1"] = (alert.severity or "").upper() == "P1" and batch.p1_notified_at is None
    return decision


def mark_notified(db: Session, batch: AlertEventBatch | None, *, p1: bool = False, at: datetime | None = None) -> None:
    """在真正发出批次通知之后调用：打上 `notified_at` / `p1_notified_at` 时间戳。"""
    if batch is None:
        return
    at = at or now_utc()
    if p1:
        batch.p1_notified_at = at
    else:
        batch.notified_at = batch.notified_at or at
    db.flush()


# ====================================================================== 状态刷新 / 恢复
def refresh_batch(db: Session, batch_id: int | None, *, now: datetime | None = None) -> dict[str, Any] | None:
    """按子预警现状刷新批次统计；子预警全部 closed/resolved → 批次 resolved。

    返回 `{batch, resolved_now, active, total}`；批次不存在返回 None。**不发通知**
    （恢复汇总由 `notify_recovery_summary` 负责，保持"是否通知"与"状态刷新"解耦）。
    """
    if not batch_id:
        return None
    batch = db.get(AlertEventBatch, int(batch_id))
    if batch is None:
        return None
    now = now or now_utc()
    counts = _child_counts(db, batch.id)
    batch.alert_count = counts["total"]
    batch.open_count = counts["active"]
    batch.severity = _min_severity(db, batch.id) or batch.severity or "P2"
    batch.title = batch_title(_ds_name(db, batch.ds_id), batch.category, batch.alert_count)
    resolved_now = False
    if counts["total"] and counts["active"] == 0 and batch.status in BATCH_ACTIVE_STATUSES:
        batch.status = BATCH_RESOLVED
        batch.resolved_at = now
        resolved_now = True
    db.flush()
    return {"batch": batch, "resolved_now": resolved_now, "active": counts["active"], "total": counts["total"]}


def _child_counts(db: Session, batch_id: int) -> dict[str, int]:
    try:
        rows = db.execute(
            select(Alert.status, func.count()).where(Alert.batch_id == int(batch_id)).group_by(Alert.status)
        ).all()
    except Exception:  # noqa: BLE001
        return {"total": 0, "active": 0}
    total = sum(int(n) for _s, n in rows)
    closed = sum(int(n) for s, n in rows if s in (STATUS_RESOLVED, STATUS_CLOSED))
    return {"total": total, "active": max(0, total - closed)}


_SEVERITY_ORDER = {"P1": 0, "P2": 1, "P3": 2}


def _min_severity(db: Session, batch_id: int) -> str | None:
    """批次内**最严重**（P1 < P2 < P3）的子预警级别。"""
    try:
        values = db.execute(select(Alert.severity).where(Alert.batch_id == int(batch_id), Alert.status != STATUS_CLOSED)).scalars().all()
    except Exception:  # noqa: BLE001
        return None
    candidates = [v for v in values if v]
    if not candidates:
        return None
    return sorted(candidates, key=lambda v: _SEVERITY_ORDER.get(v, 9))[0]


def effective_severity(batch: AlertEventBatch | None) -> str | None:
    return getattr(batch, "severity", None)


# ====================================================================== 动作（认领/关闭事件）
def ack_batch(db: Session, batch: AlertEventBatch, user_id: int | None, *, now: datetime | None = None) -> int:
    """认领整个事件 = 认领其下全部活跃子预警；返回受影响子预警数。"""
    now = now or now_utc()
    children = list(
        db.execute(select(Alert).where(Alert.batch_id == int(batch.id), Alert.status == "open")).scalars().all()
    )
    for alert in children:
        alert.status = "acknowledged"
        alert.assignee_id = alert.assignee_id or user_id
        alert.acknowledged_at = alert.acknowledged_at or now
        alert.acknowledged_by = alert.acknowledged_by or user_id
    batch.status = BATCH_ACKNOWLEDGED
    batch.acknowledged_at = batch.acknowledged_at or now
    batch.acknowledged_by = batch.acknowledged_by or user_id
    batch.assignee_id = batch.assignee_id or user_id
    db.flush()
    return len(children)


def resolve_batch(
    db: Session,
    batch: AlertEventBatch,
    *,
    operator_id: int | None = None,
    resolution: str = "事件整体关闭",
    active_only: bool = True,
    now: datetime | None = None,
) -> int:
    """关闭整个事件（连带关闭其下子预警）。返回受影响子预警数。"""
    now = now or now_utc()
    stmt = select(Alert).where(Alert.batch_id == int(batch.id))
    if active_only:
        stmt = stmt.where(Alert.status.notin_([STATUS_RESOLVED, STATUS_CLOSED]))
    children = list(db.execute(stmt).scalars().all())
    for alert in children:
        alert.status = STATUS_RESOLVED
        alert.resolved_at = now
        alert.resolution = (resolution or "事件整体关闭")[:255]
        alert.silenced_until = None
    batch.status = BATCH_RESOLVED
    batch.resolved_at = now
    db.flush()
    refresh_batch(db, batch.id, now=now)
    return len(children)


# ====================================================================== 序列化
def batch_dict(batch: AlertEventBatch, *, ds_name: str | None = None) -> dict[str, Any]:
    return {
        "id": batch.id,
        "batch_no": batch.batch_no,
        "ds_id": batch.ds_id,
        "ds_name": ds_name,
        "category": batch.category,
        "category_label": CATEGORY_LABELS.get(batch.category, batch.category),
        "window_key": batch.window_key,
        "title": batch.title,
        "severity": batch.severity,
        "status": batch.status,
        "alert_count": int(batch.alert_count or 0),
        "open_count": int(batch.open_count or 0),
        "notified_at": as_iso(batch.notified_at),
        "notified": batch.notified_at is not None,
        "p1_notified_at": as_iso(batch.p1_notified_at),
        "first_fired_at": as_iso(batch.first_fired_at),
        "last_fired_at": as_iso(batch.last_fired_at),
        "assignee_id": batch.assignee_id,
        "acknowledged_at": as_iso(batch.acknowledged_at),
        "acknowledged_by": batch.acknowledged_by,
        "resolved_at": as_iso(batch.resolved_at),
        "created_at": as_iso(batch.created_at),
        "updated_at": as_iso(batch.updated_at),
    }


__all__ = [
    "CATEGORY_LABELS",
    "DEFAULT_WINDOW_MINUTES",
    "SUPPORTED_WINDOW_MINUTES",
    "ack_batch",
    "attach_to_batch",
    "batch_dedup_key",
    "batch_dict",
    "batch_title",
    "effective_severity",
    "find_batch",
    "get_or_create_batch",
    "is_mergeable",
    "mark_notified",
    "refresh_batch",
    "resolve_batch",
    "window_key",
    "window_minutes",
]
