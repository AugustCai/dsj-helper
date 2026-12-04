"""预警评估器（docs/06 §3、§4）。

每个资源一次评估（由 `evaluate_all` 循环全量资源）：

```
读资源 + 规则 spec(默认←模板←资源覆盖)
  ├─ 日指标窗口（resource_daily_metric，学习期/基线回退/同比）
  ├─ 最新快照 + 连续失败次数
  ├─ engine.evaluate_no_update / evaluate_volume / evaluate_total_change /
  │  evaluate_partitions / evaluate_check_failed
  ├─ 去重落库（service.upsert_alert，同 dedup_key 只累加 fire_count）
  ├─ 通知（service.notify_alert，含冷却/静默/接收人解析，try/except）
  └─ 自动恢复（engine.is_recovered → service.recover_alert）
```

另外：静默到期恢复（`service.resolve_expired_silence`）、P1 未认领升级（`service.escalate`）、
心跳健康自检（`service.heartbeat_health`，引擎自身心跳缺失时不再产生新预警，只写心跳异常事件）。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import as_iso, local_date_of, now_utc, today_local
from app.modules.alert import engine, rulespec
from app.modules.alert import service as alert_service
from app.modules.alert.engine import VolumeObservation
from app.modules.alert.models import (
    ACTIVE_STATUSES,
    CATEGORY_CHECK_FAILED,
    CATEGORY_NO_UPDATE,
    CATEGORY_VOLUME,
    STATUS_SILENCED,
    SUB_CHECK_FAILED,
    SUB_DROP,
    SUB_LATE,
    SUB_PARTITION_MISSING,
    SUB_PARTITION_STALE,
    SUB_SPIKE,
    SUB_TOTAL_DROP,
    SUB_TOTAL_SPIKE,
    SUB_YOY_DEV,
    SUB_ZERO,
    Alert,
    AlertRule,
)
from app.modules.inspect.models import (
    EVENT_BACKOFF,
    InspectSnapshot,
    ResourceDailyMetric,
    ResourceStateEvent,
)
from app.worker import heartbeat, runtime

logger = get_logger(__name__)

WINDOW_DAYS = 60


# ------------------------------------------------------------------ 数据加载
def load_series(db: Session, resource_id: int, today: date, days: int = WINDOW_DAYS) -> list[VolumeObservation]:
    start = today - timedelta(days=days)
    try:
        rows = db.execute(
            select(ResourceDailyMetric.stat_date, ResourceDailyMetric.delta_rows, ResourceDailyMetric.row_count_end)
            .where(
                ResourceDailyMetric.resource_id == int(resource_id),
                ResourceDailyMetric.stat_date >= start,
                ResourceDailyMetric.stat_date <= today,
            )
            .order_by(ResourceDailyMetric.stat_date.asc())
        ).all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("读取日指标失败（resource=%s）：%s", resource_id, type(exc).__name__)
        return []
    return [VolumeObservation(stat_date=d, delta=int(delta or 0), row_count=rc) for d, delta, rc in rows]


def first_metric_date(db: Session, resource_id: int) -> date | None:
    try:
        return db.execute(
            select(func.min(ResourceDailyMetric.stat_date)).where(ResourceDailyMetric.resource_id == int(resource_id))
        ).scalar()
    except Exception:  # noqa: BLE001
        return None


def latest_metrics(db: Session, resource_id: int, limit: int = 5) -> list[InspectSnapshot]:
    """最近几条成功快照（倒序）。"""
    try:
        return list(
            db.execute(
                select(InspectSnapshot)
                .where(InspectSnapshot.resource_id == int(resource_id), InspectSnapshot.error_type.is_(None))
                .order_by(InspectSnapshot.checked_at.desc(), InspectSnapshot.id.desc())
                .limit(limit)
            ).scalars().all()
        )
    except Exception:  # noqa: BLE001
        return []


def consecutive_failures(db: Session, resource_id: int, limit: int = 10) -> tuple[int, str | None, str | None]:
    """最近连续失败次数 + 最后一次失败类型/信息（按检查时间倒序数到第一条成功为止）。"""
    try:
        rows = list(
            db.execute(
                select(InspectSnapshot.error_type, InspectSnapshot.error_msg)
                .where(InspectSnapshot.resource_id == int(resource_id))
                .order_by(InspectSnapshot.checked_at.desc(), InspectSnapshot.id.desc())
                .limit(limit)
            ).all()
        )
    except Exception:  # noqa: BLE001
        return 0, None, None
    count = 0
    last_type = last_msg = None
    for err_type, err_msg in rows:
        if err_type is None:
            break
        count += 1
        if last_type is None:
            last_type, last_msg = err_type, err_msg
    return count, last_type, last_msg


def consecutive_zero_days(series: list[VolumeObservation], today: date) -> int:
    """截至今天（不含）的连续零增量天数。"""
    streak = 0
    for obs in reversed([o for o in series if o.stat_date < today]):
        if int(obs.delta) == 0:
            streak += 1
        else:
            break
    return streak


def _partition_expectations(snapshot: InspectSnapshot | None, today: date) -> tuple[list[str], bool]:
    """按"最近分区名里的日期"推算应有哪些分区（默认昨日~今日，T+1 口径）。"""
    if snapshot is None or not snapshot.newest_partition:
        return [], False
    try:
        from app.adapters.base import inferred_expected_partitions

        required = [today.strftime("%Y%m%d"), (today - timedelta(days=1)).strftime("%Y%m%d")]
        expected = inferred_expected_partitions(snapshot.newest_partition, required_days=2)
        if not expected:
            return [], False
        names = {str(p.get("name") or "") for p in (snapshot.partition_summary or [])}
        if not names:
            names = set()
        missing = [p for p in expected if not any(p in n for n in names)] if names else []
        # 最新分区落后于昨日 → stale
        newest = snapshot.newest_partition
        yday = (today - timedelta(days=1)).strftime("%Y%m%d")
        stale = bool(expected) and yday not in newest and len(newest) >= 8
        return missing, stale
    except Exception:  # noqa: BLE001
        return [], False


# ------------------------------------------------------------------ 单资源评估
def evaluate_resource(
    db: Session,
    resource,
    *,
    now=None,
    notify: bool = True,
    today: date | None = None,
) -> dict[str, Any]:
    """评估一个资源，返回 `{hits:[...], created:[], resumed:[], recovered:[], skipped}`。"""
    from app.modules.alert.service import resolve_spec

    now = now or now_utc()
    today = today or local_date_of(now) or today_local()
    resource_id = int(getattr(resource, "id"))
    out: dict[str, Any] = {"resource_id": resource_id, "hits": [], "created": [], "resumed": [], "recovered": [], "note": None}

    rule = alert_service.get_rule(db, resource_id)
    if rule is not None and not rule.enabled:
        out["note"] = "规则已停用"
        return out
    spec, rule, template = resolve_spec(db, resource_id, rule=rule)
    if rule is None and template is None:
        out["note"] = "无规则"
        return out
    name = alert_service.resource_display_name(resource) or f"资源#{resource_id}"
    series = load_series(db, resource_id, today)
    first_date = first_metric_date(db, resource_id)
    snaps = latest_metrics(db, resource_id, limit=2)
    latest = snaps[0] if snaps else None
    prev = snaps[1] if len(snaps) > 1 else None

    hits = []
    # ---- 未更新
    misses = _consecutive_misses(db, resource_id, spec)
    hits += engine.evaluate_no_update(
        spec,
        now,
        getattr(resource, "last_update_time", None),
        consecutive_misses=misses,
        row_count=latest.row_count if latest else None,
        row_count_prev=prev.row_count if prev else None,
        resource_name=name,
    )
    # ---- 同比波动（含零增量）
    hits += engine.evaluate_volume(
        spec,
        series,
        today,
        first_metric_date=first_date,
        consecutive_zero_days=consecutive_zero_days(series, today),
        resource_name=name,
    )
    # ---- 全表骤变
    hits += engine.evaluate_total_change(
        spec,
        latest.row_count if latest else None,
        prev.row_count if prev else None,
        resource_name=name,
    )
    # ---- 分区缺失/滞后
    missing, stale = _partition_expectations(latest, today)
    if missing or stale:
        hits += engine.evaluate_partitions(
            spec,
            latest.newest_partition if latest else None,
            missing,
            stale=stale,
            resource_name=name,
            today=today,
        )
    # ---- 采集失败
    fail_count, err_type, err_msg = consecutive_failures(db, resource_id)
    hits += engine.evaluate_check_failed(
        spec, fail_count, last_error_type=err_type, last_error_msg=err_msg, resource_name=name
    )

    # ---- 学习期状态机
    learn_days = int(spec["volume"]["baseline"].get("learn_days") or 0)
    in_learning = engine.is_in_learning(first_date, today, learn_days)
    if rule is not None and _state_of(rule) == "learning" and not in_learning and first_date is not None:
        rule.state = "active"
        db.flush()

    if in_learning:
        # 学习期内只"采集不告警"（零增量/采集失败属于硬故障，照常触发）
        hits = [h for h in hits if not (h.category in (CATEGORY_VOLUME, CATEGORY_NO_UPDATE))]
        out["note"] = "学习期内，仅观察"

    out["hits"] = [{"category": h.category, "sub_type": h.sub_type, "severity": h.severity} for h in hits]
    if rule is not None:
        rule.last_eval_at = now
        _update_baseline(rule, series, today, method=spec["volume"]["baseline"].get("method") or "yoy")
    db.flush()

    # ---- 去重落库
    hit_by_category: dict[str, bool] = {}
    total_hit = {"volume": [], "total": [], "partition": []}
    for h in hits:
        alert, created = alert_service.upsert_alert(
            db,
            h,
            resource_id=resource_id,
            spec=spec,
            rule_id=rule.id,
            notify=notify,
            resource_name=name,
        )
        (out["created"] if created else out["resumed"]).append(alert.id)
        out.setdefault("alerts", []).append({"id": alert.id, "sub_type": h.sub_type, "created": created})
        hit_by_category[h.sub_type] = True
        if h.sub_type in (SUB_DROP, SUB_SPIKE, SUB_YOY_DEV, SUB_ZERO):
            total_hit["volume"].append(h)
        elif h.sub_type in (SUB_TOTAL_DROP, SUB_TOTAL_SPIKE):
            total_hit["total"].append(h)
        elif h.sub_type in (SUB_PARTITION_MISSING, SUB_PARTITION_STALE):
            total_hit["partition"].append(h)
        if created:
            _emit_rule_hit(db, resource_id, alert)

    # ---- 自动恢复
    out["recovered"] = _auto_recover(
        db,
        resource,
        spec,
        now=now,
        latest=latest,
        today=today,
        volume_hit=bool(total_hit["volume"]),
        total_hit=bool(total_hit["total"]),
        partition_hit=bool(total_hit["partition"]),
        check_ok=fail_count == 0,
        today_delta=_today_delta(series, today),
        no_update_hit=bool(any(h.category == CATEGORY_NO_UPDATE for h in hits)),
        check_failed_hit=bool(any(h.category == CATEGORY_CHECK_FAILED for h in hits)),
    )
    return out


def _state_of(rule: AlertRule) -> str:
    return rule.state or (rule.baseline_json or {}).get("state") or "active"


def _today_delta(series: list[VolumeObservation], today: date) -> int | None:
    for obs in series:
        if obs.stat_date == today:
            return int(obs.delta)
    return None


def _consecutive_misses(db: Session, resource_id: int, spec: dict[str, Any]) -> int:
    """连续"超期"检查次数（模式 A 的 `consecutive_misses` 容忍）：连续多少条成功快照没有推进更新。"""
    try:
        rows = list(
            db.execute(
                select(InspectSnapshot.changed)
                .where(InspectSnapshot.resource_id == int(resource_id), InspectSnapshot.error_type.is_(None))
                .order_by(InspectSnapshot.checked_at.desc(), InspectSnapshot.id.desc())
                .limit(20)
            ).scalars().all()
        )
    except Exception:  # noqa: BLE001
        return 0
    misses = 0
    for changed in rows:
        if changed:
            break
        misses += 1
    return max(0, misses - 1)  # engine 内部对本次判定再 +1


def _update_baseline(rule: AlertRule, series: list[VolumeObservation], today: date, *, method: str) -> None:
    """把基线快照写进 `alert_rule.baseline_json`（看板/详情页展示"当前基线"）。"""
    try:
        baseline = dict(rule.baseline_json or {})
        prev_days = [o for o in series if o.stat_date < today]
        values = [int(o.delta) for o in prev_days[-14:]]
        if values:
            values_sorted = sorted(values)
            median = values_sorted[len(values_sorted) // 2]
            baseline.update(
                {
                    "method": method,
                    "median_14d": median,
                    "last_values": values[-14:],
                    "observed_last": values[-1],
                    "updated_at": as_iso(now_utc()),
                    "state": rule.state or "active",
                }
            )
        baseline.setdefault("state", rule.state or "active")
        baseline.setdefault("learn_days", int(rule.baseline_json.get("learning_days", 7)) if rule.baseline_json else 7)
        rule.baseline_json = baseline
    except Exception as exc:  # noqa: BLE001
        logger.debug("基线更新失败：%s", type(exc).__name__)


def _emit_rule_hit(db: Session, resource_id: int, alert: Alert) -> None:
    try:
        db.add(
            ResourceStateEvent(
                resource_id=int(resource_id),
                event_type="rule_hit",
                detail={"alert_id": alert.id, "alert_no": alert.alert_no, "category": alert.category, "sub_type": alert.sub_type},
                occurred_at=now_utc(),
            )
        )
        db.flush()
    except Exception:  # noqa: BLE001
        pass


def _auto_recover(
    db: Session,
    resource,
    spec: dict[str, Any],
    *,
    now,
    latest: InspectSnapshot | None,
    today: date,
    volume_hit: bool,
    total_hit: bool,
    partition_hit: bool,
    check_ok: bool,
    today_delta: int | None,
    no_update_hit: bool,
    check_failed_hit: bool,
) -> list[int]:
    """满足恢复条件 → 自动关闭并推送恢复通知（docs/06 §4）。"""
    resource_id = int(getattr(resource, "id"))
    try:
        actives = list(
            db.execute(
                select(Alert).where(
                    Alert.resource_id == resource_id,
                    Alert.status.in_([s for s in ACTIVE_STATUSES]),
                )
            ).scalars().all()
        )
    except Exception:  # noqa: BLE001
        return []
    recovered: list[int] = []
    nu_cfg = spec.get("no_update") or {}
    threshold = float(nu_cfg.get("expected_interval_minutes") or 1440) * float(nu_cfg.get("tolerance_factor") or 1.5)
    for alert in actives:
        data = {
            "check_ok": check_ok,
            "last_update_time": getattr(resource, "last_update_time", None),
            "threshold_minutes": threshold,
            "now": now,
            "today_delta": today_delta,
            "volume_hit": volume_hit,
            "total_hit": total_hit,
            "partition_hit": partition_hit,
        }
        if alert.status == STATUS_SILENCED:
            continue  # 静默期内不做自动关闭（静默到期由 resolve_expired_silence 处理）
        try:
            if not engine.is_recovered(alert.sub_type or "", alert.category, data=data):
                continue
        except Exception:  # noqa: BLE001
            continue
        reason = _recover_reason(alert)
        alert_service.recover_alert(db, alert, reason=reason, spec=spec)
        recovered.append(alert.id)
    return recovered


def _recover_reason(alert: Alert) -> str:
    if alert.category == CATEGORY_CHECK_FAILED:
        return "采集已恢复正常"
    if alert.category == CATEGORY_NO_UPDATE:
        return "资源已恢复更新"
    if alert.sub_type == SUB_ZERO:
        return "增量已恢复"
    if alert.sub_type in (SUB_TOTAL_DROP, SUB_TOTAL_SPIKE):
        return "全表行数已恢复平稳"
    if alert.sub_type in (SUB_PARTITION_MISSING, SUB_PARTITION_STALE):
        return "分区已补齐"
    return "同比波动已回到阈值内"


# ------------------------------------------------------------------ 全量评估
def evaluate_all(
    db: Session,
    *,
    limit: int = 500,
    only_resource_id: int | None = None,
    notify: bool = True,
    now=None,
) -> dict[str, Any]:
    """评估全部（或指定）资源。返回汇总统计；单资源异常不影响其它资源。"""
    now = now or now_utc()
    model = alert_service.resource_model()
    if model is None:
        return {"evaluated": 0, "error": "resource 模块未就绪"}
    stmt = select(model)
    if only_resource_id:
        stmt = stmt.where(model.id == int(only_resource_id))
    else:
        stmt = stmt.where(model.enabled.is_(True)) if hasattr(model, "enabled") else stmt
    try:
        resources = list(db.execute(stmt.order_by(model.id.asc()).limit(max(1, limit))).scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取资源列表失败：%s", type(exc).__name__)
        return {"evaluated": 0, "error": type(exc).__name__}

    summary: dict[str, Any] = {
        "evaluated": 0,
        "with_hits": 0,
        "created": 0,
        "resumed": 0,
        "recovered": 0,
        "errors": 0,
        "at": as_iso(now),
    }
    for resource in resources:
        try:
            result = evaluate_resource(db, resource, now=now, notify=notify)
            db.commit()
            summary["evaluated"] += 1
            summary["with_hits"] += 1 if result["hits"] else 0
            summary["created"] += len(result["created"])
            summary["resumed"] += len(result["resumed"])
            summary["recovered"] += len(result["recovered"])
        except Exception as exc:  # noqa: BLE001 - 单资源失败不影响其它
            db.rollback()
            summary["errors"] += 1
            logger.warning("资源 %s 评估失败：%s", getattr(resource, "id", None), type(exc).__name__)
    return summary


def cycle(db: Session, *, notify: bool = True, now=None) -> dict[str, Any]:
    """一个完整评估周期：静默到期恢复 → 心跳健康 → 全量评估 → P1 升级 → 心跳。"""
    result: dict[str, Any] = {}
    try:
        result["silence_reopened"] = alert_service.resolve_expired_silence(db)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        result["silence_error"] = type(exc).__name__
    try:
        health = alert_service.heartbeat_health(db)
        result["heartbeat"] = {"healthy": health.get("healthy"), "stale": health.get("stale")}
    except Exception:  # noqa: BLE001
        result["heartbeat"] = {"healthy": None}
    result.update(evaluate_all(db, notify=notify, now=now))
    try:
        result["escalated"] = alert_service.escalate(db)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        result["escalate_error"] = type(exc).__name__
    heartbeat(db, "evaluator", status="ok" if not result.get("errors") else "degraded", detail=result)
    try:
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    return result


def run_forever(rt=runtime, interval: float = 60.0) -> None:
    """评估循环（线程/主循环目标）。"""
    from app.db.session import SessionLocal

    logger.info("evaluator 启动（instance=%s, interval=%ss）", rt.instance, interval)
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            stats = cycle(db)
            rt.stats["evaluator"] = stats
            if stats.get("created") or stats.get("recovered") or stats.get("resumed"):
                logger.info(
                    "预警评估：新增 %s / 累加 %s / 恢复 %s",
                    stats.get("created"),
                    stats.get("resumed"),
                    stats.get("recovered"),
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("evaluator 循环异常：%s", exc)
            db.rollback()
        finally:
            db.close()
        if rt.wait(interval):
            break
    logger.info("evaluator 已退出")
