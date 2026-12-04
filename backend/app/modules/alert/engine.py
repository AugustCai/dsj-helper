"""预警判定纯函数（docs/06 §3）：不碰数据库，便于单测与模拟。

判定输出统一为 `Hit`，由 `app.modules.alert.service.evaluate_resource` 落库（去重/恢复/静默/升级）。

口径（与 docs/06 一致）：
- 未更新：`now - last_update_time > expected_interval × tolerance`（按 `consecutive_misses` 次容忍）；
- 同比波动：`ratio = today / baseline`，`ratio<=low` 或 `ratio>=high` 且 `|today-baseline|>=min_abs_rows`；
  上期缺失/为 0 → 回退滚动基线；学习期内不告警；
- 零增量：连续 `zero_days` 个自然日 delta==0；
- 采集失败：连续 `consecutive` 次检查失败。
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from app.modules.alert.models import (
    CATEGORY_CHECK_FAILED,
    CATEGORY_NO_UPDATE,
    CATEGORY_VOLUME,
    SUB_CHECK_FAILED,
    SUB_DROP,
    SUB_LATE,
    SUB_PARTITION_MISSING,
    SUB_PARTITION_STALE,
    SUB_SPIKE,
    SUB_STALE_ALL,
    SUB_TOTAL_DROP,
    SUB_TOTAL_SPIKE,
    SUB_YOY_DEV,
    SUB_ZERO,
)


@dataclass
class Hit:
    """一次规则命中。"""

    category: str
    sub_type: str
    severity: str
    title: str
    message: str
    metric: dict[str, Any] = field(default_factory=dict)
    window: str | None = None  # 去重窗口后缀（默认按自然日，见 service._dedup_key）
    resource_local: bool = False


@dataclass
class VolumeObservation:
    stat_date: date
    delta: int
    row_count: int | None = None


# ------------------------------------------------------------------ 基线
def compare_date(today: date, unit: str = "day") -> date:
    """按 `compare_unit` 计算"上期"日期（日历对齐，docs/06 §3.2）。"""
    if unit in ("week", "same_weekday_last_week"):
        return today - timedelta(days=7)
    if unit == "month":
        try:
            return today.replace(month=today.month - 1)
        except ValueError:  # 3/31 → 2/28
            return today.replace(day=1) - timedelta(days=1)
    return today - timedelta(days=1)


def baseline_for(
    series: list[VolumeObservation],
    today: date,
    unit: str = "day",
) -> tuple[int | None, str]:
    """返回 (上期值, 基线来源)。上期缺失按"不存在"处理（由调用方决定回退）。"""
    target = compare_date(today, unit)
    for obs in series:
        if obs.stat_date == target:
            return int(obs.delta), "yoy"
    return None, "missing"


def rolling_baseline(
    series: list[VolumeObservation],
    today: date,
    days: int = 14,
    exclude_days: int = 1,
) -> tuple[float | None, float | None]:
    """滚动中位数基线 + MAD（抗离群），排除今天及 `exclude_days` 天。"""
    start = today - timedelta(days=int(days) + int(exclude_days))
    values = [
        float(o.delta)
        for o in series
        if start <= o.stat_date <= today - timedelta(days=int(exclude_days))
    ]
    if len(values) < 3:
        return None, None
    median = float(statistics.median(values))
    mad = float(statistics.median([abs(v - median) for v in values]))
    return median, mad


def learning_days_elapsed(first_metric_date: date | None, today: date) -> int:
    if first_metric_date is None:
        return 0
    return max(0, (today - first_metric_date).days)


def is_in_learning(first_metric_date: date | None, today: date, learn_days: int) -> bool:
    return learning_days_elapsed(first_metric_date, today) < max(0, int(learn_days))


# ------------------------------------------------------------------ 未更新
def evaluate_no_update(
    spec: dict[str, Any],
    now: datetime,
    last_update_time: datetime | None,
    *,
    consecutive_misses: int = 0,
    row_count: int | None = None,
    row_count_prev: int | None = None,
    resource_name: str = "",
) -> list[Hit]:
    """未更新判定：`now - last_update_time > expected_interval × tolerance`。"""
    cfg = spec.get("no_update") or {}
    if not cfg.get("enabled", True):
        return []
    hits: list[Hit] = []
    expected_min = float(cfg.get("expected_interval_minutes") or 1440)
    tol = float(cfg.get("tolerance_factor") or 1.5)
    threshold_min = expected_min * tol
    severity = cfg.get("severity") or "P2"
    needed = max(1, int(cfg.get("consecutive_misses") or 1))
    if last_update_time is None:
        age_min = None
        overdue = False  # 从未更新过的新资源不直接告警（交给学习期/首次采集）
    else:
        age_min = (now - last_update_time).total_seconds() / 60.0
        overdue = age_min > threshold_min
    if overdue and (consecutive_misses + 1) >= needed:
        hours = round((age_min or 0) / 60.0, 1)
        hits.append(
            Hit(
                category=CATEGORY_NO_UPDATE,
                sub_type=SUB_LATE,
                severity=severity,
                title=f"{resource_name} 已 {hours} 小时未更新",
                message=(
                    f"最近更新时间 {last_update_time.isoformat()}Z，距期望间隔 "
                    f"{expected_min:.0f} 分钟 × 容忍 {tol}（阈值 {threshold_min:.0f} 分钟）已超时 "
                    f"{round((age_min or 0) - threshold_min):.0f} 分钟"
                ),
                metric={
                    "last_update_time": last_update_time.isoformat() + "Z" if last_update_time else None,
                    "age_minutes": round(age_min or 0, 1),
                    "expected_interval_minutes": expected_min,
                    "tolerance_factor": tol,
                    "threshold_minutes": round(threshold_min, 1),
                    "overdue_minutes": round((age_min or 0) - threshold_min, 1),
                },
            )
        )
    # 存量表（模式 C）：行数长期不变
    if (
        row_count is not None
        and row_count_prev is not None
        and row_count == row_count_prev
        and last_update_time is not None
        and ((now - last_update_time).total_seconds() / 60.0) > threshold_min * 3
    ):
        hits.append(
            Hit(
                category=CATEGORY_NO_UPDATE,
                sub_type=SUB_STALE_ALL,
                severity=severity,
                title=f"{resource_name} 存量行数长期无变化",
                message=f"行数连续保持 {row_count} 行，最近更新已超过 {round(((now - last_update_time).total_seconds() / 60.0))} 分钟",
                metric={"row_count": row_count, "last_update_time": last_update_time.isoformat() + "Z"},
            )
        )
    return hits


# ------------------------------------------------------------------ 波动
def evaluate_volume(
    spec: dict[str, Any],
    series: list[VolumeObservation],
    today: date,
    *,
    first_metric_date: date | None = None,
    consecutive_zero_days: int = 0,
    row_count: int | None = None,
    row_count_prev: int | None = None,
    resource_name: str = "",
) -> list[Hit]:
    """当日波动判定（今日增量 vs 上期同口径），含零增量、全量骤变。"""
    cfg = spec.get("volume") or {}
    if not cfg.get("enabled", True):
        return []
    baseline_cfg = cfg.get("baseline") or {}
    learn_days = int(baseline_cfg.get("learn_days") or 0)
    method = baseline_cfg.get("method") or "yoy"
    unit = baseline_cfg.get("compare_unit") or "day"
    fallback = baseline_cfg.get("fallback") or "rolling"
    low = float(cfg.get("deviation_factor_low", 0.3))
    high = float(cfg.get("deviation_factor_high", 2.0))
    min_abs = int(cfg.get("min_abs_rows", 1000))
    zero_days = max(1, int(cfg.get("zero_days", 2)))
    severity = cfg.get("severity") or "P2"
    hits: list[Hit] = []

    today_obs = next((o for o in series if o.stat_date == today), None)
    today_delta = int(today_obs.delta) if today_obs is not None else None

    # ---- 零增量（独立于学习期：连续 N 天为 0 本身就是异常信号）
    zero_hits_streak = consecutive_zero_days
    if today_delta is not None and today_delta == 0:
        zero_hits_streak = max(zero_hits_streak, 1)
    if today_delta is not None and zero_hits_streak >= zero_days:
        hits.append(
            Hit(
                category=CATEGORY_VOLUME,
                sub_type=SUB_ZERO,
                severity=severity,
                title=f"{resource_name} 连续 {zero_hits_streak} 天零增量",
                message=f"当日增量 0，已连续 {zero_hits_streak} 个自然日无新增数据（阈值 {zero_days} 天）",
                metric={
                    "stat_date": today.isoformat(),
                    "delta": today_delta,
                    "consecutive_zero_days": zero_hits_streak,
                    "zero_days": zero_days,
                },
            )
        )

    if today_delta is None:
        return hits

    # ---- 学习期：只采集不告警
    learning = is_in_learning(first_metric_date, today, learn_days)
    if learning:
        return hits

    baseline_value: float | None = None
    source = method
    if method == "fixed":
        lo_rows = baseline_cfg.get("low_rows")
        hi_rows = baseline_cfg.get("high_rows")
        if lo_rows is not None and today_delta < int(lo_rows):
            hits.append(
                Hit(
                    category=CATEGORY_VOLUME,
                    sub_type=SUB_DROP,
                    severity=severity,
                    title=f"{resource_name} 增量低于固定下限",
                    message=f"当日增量 {today_delta} < 固定下限 {lo_rows}",
                    metric={"stat_date": today.isoformat(), "delta": today_delta, "low_rows": lo_rows, "method": "fixed"},
                )
            )
        if hi_rows is not None and today_delta > int(hi_rows):
            hits.append(
                Hit(
                    category=CATEGORY_VOLUME,
                    sub_type=SUB_SPIKE,
                    severity=severity,
                    title=f"{resource_name} 增量高于固定上限",
                    message=f"当日增量 {today_delta} > 固定上限 {hi_rows}",
                    metric={"stat_date": today.isoformat(), "delta": today_delta, "high_rows": hi_rows, "method": "fixed"},
                )
            )
        return hits

    if method == "rolling":
        baseline_value, mad = rolling_baseline(
            series, today, days=int(baseline_cfg.get("rolling_days") or 14), exclude_days=0
        )
        source = "rolling"
        if baseline_value is None:
            return hits
        k = float(baseline_cfg.get("robust_k") or 3)
        # 滚动中位数：低于 baseline×low 或 高于 baseline+max(high×baseline, k×mad)
        robust_high = baseline_value + max(high * baseline_value, k * (mad or 0))
        if today_delta <= baseline_value * low and abs(today_delta - baseline_value) >= min_abs:
            hits.append(_ratio_hit(SUB_DROP, severity, resource_name, today, today_delta, baseline_value, source, low, high, min_abs, "低于"))
        elif today_delta >= robust_high and abs(today_delta - baseline_value) >= min_abs:
            hits.append(_ratio_hit(SUB_SPIKE, severity, resource_name, today, today_delta, baseline_value, source, low, high, min_abs, "高于"))
        return hits

    # ---- 同比（默认）
    baseline_value, source = baseline_for(series, today, unit)
    fallback_used = False
    if baseline_value is None:
        if fallback == "rolling":
            baseline_value, _mad = rolling_baseline(
                series, today, days=int(baseline_cfg.get("rolling_days") or 14), exclude_days=1
            )
            source = "rolling"
            fallback_used = True
        elif fallback == "fixed":
            baseline_value = baseline_cfg.get("low_rows")
            source = "fixed"
            fallback_used = True
    if baseline_value is None:
        return hits  # 基线不足：只记录（service 会写 baseline_json.note），不告警

    if baseline_value == 0:
        # 上期为 0：不做除法，交给"零增量规则"与绝对量保护（docs/06 §7）
        return hits

    ratio = today_delta / baseline_value
    abs_diff = abs(today_delta - baseline_value)
    if abs_diff < min_abs:
        return hits
    if ratio <= low:
        hits.append(
            _ratio_hit(
                SUB_YOY_DEV if not fallback_used else SUB_DROP,
                severity,
                resource_name,
                today,
                today_delta,
                baseline_value,
                source,
                low,
                high,
                min_abs,
                "骤降",
                under=True,
            )
        )
    elif ratio >= high:
        hits.append(
            _ratio_hit(
                SUB_YOY_DEV if not fallback_used else SUB_SPIKE,
                severity,
                resource_name,
                today,
                today_delta,
                baseline_value,
                source,
                low,
                high,
                min_abs,
                "激增",
                under=False,
            )
        )
    return hits


def _ratio_hit(
    sub_type: str,
    severity: str,
    resource_name: str,
    today: date,
    today_delta: int,
    baseline: float,
    source: str,
    low: float,
    high: float,
    min_abs: int,
    direction: str,
    *,
    under: bool = True,
) -> Hit:
    ratio = today_delta / baseline if baseline else None
    pct = round((ratio - 1) * 100, 1) if ratio is not None else None
    label = "同比骤降" if source == "yoy" else ("骤降" if under else "激增")
    return Hit(
        category=CATEGORY_VOLUME,
        sub_type=sub_type,
        severity=severity,
        title=f"{resource_name} 当日增量{label}",
        message=(
            f"{today.isoformat()} 增量 {today_delta}，基线({source}) {baseline:.0f}，"
            f"ratio={ratio:.3f}（{direction}阈值 {'≤'+str(low) if under else '≥'+str(high)}），"
            f"绝对变化 {abs(today_delta - baseline):.0f} 行"
        ),
        metric={
            "stat_date": today.isoformat(),
            "delta": today_delta,
            "baseline": round(baseline, 2),
            "baseline_source": source,
            "ratio": round(ratio, 4) if ratio is not None else None,
            "deviation_pct": pct,
            "deviation_factor_low": low,
            "deviation_factor_high": high,
            "min_abs_rows": min_abs,
            "abs_diff": round(abs(today_delta - baseline), 2),
            "direction": direction,
        },
    )


def evaluate_total_change(
    spec: dict[str, Any],
    row_count: int | None,
    row_count_prev: int | None,
    *,
    resource_name: str = "",
) -> list[Hit]:
    """全表行数骤变（total_drop / total_spike）：误删/覆写/重复灌数。"""
    cfg = spec.get("volume") or {}
    if not cfg.get("enabled", True) or row_count is None or row_count_prev is None or row_count_prev <= 0:
        return []
    severity = cfg.get("severity") or "P2"
    drop_pct = float(cfg.get("total_drop_pct") or 0.05)
    spike_pct = float(cfg.get("total_spike_pct") or 1.0)
    change = row_count - row_count_prev
    ratio = abs(change) / row_count_prev
    if change < 0 and ratio >= drop_pct:
        return [
            Hit(
                category=CATEGORY_VOLUME,
                sub_type=SUB_TOTAL_DROP,
                severity=severity,
                title=f"{resource_name} 全表行数骤减",
                message=f"行数 {row_count_prev} → {row_count}（-{abs(change)}，{ratio*100:.1f}%，阈值 {drop_pct*100:.1f}%）",
                metric={"row_count": row_count, "row_count_prev": row_count_prev, "change": change, "pct": round(ratio, 4)},
            )
        ]
    if change > 0 and ratio >= spike_pct:
        return [
            Hit(
                category=CATEGORY_VOLUME,
                sub_type=SUB_TOTAL_SPIKE,
                severity=severity,
                title=f"{resource_name} 全表行数骤增",
                message=f"行数 {row_count_prev} → {row_count}（+{change}，{ratio*100:.1f}%，阈值 {spike_pct*100:.1f}%）",
                metric={"row_count": row_count, "row_count_prev": row_count_prev, "change": change, "pct": round(ratio, 4)},
            )
        ]
    return []


def evaluate_partitions(
    spec: dict[str, Any],
    newest_partition: str | None,
    missing: Iterable[str] | None,
    *,
    stale: bool = False,
    resource_name: str = "",
    today: date | None = None,
) -> list[Hit]:
    """分区缺失/滞后（T+1 数据未落分区）。"""
    cfg = spec.get("volume") or {}
    if not cfg.get("enabled", True):
        return []
    severity = cfg.get("severity") or "P2"
    hits: list[Hit] = []
    missing = [m for m in (missing or [])]
    if missing:
        hits.append(
            Hit(
                category=CATEGORY_VOLUME,
                sub_type=SUB_PARTITION_MISSING,
                severity=severity,
                title=f"{resource_name} 分区缺失",
                message=f"应有分区 {missing} 未创建（最新分区 {newest_partition}）",
                metric={"missing": missing, "newest_partition": newest_partition},
                window=",".join(missing),
            )
        )
    if stale and newest_partition:
        hits.append(
            Hit(
                category=CATEGORY_VOLUME,
                sub_type=SUB_PARTITION_STALE,
                severity=severity,
                title=f"{resource_name} 最新分区滞后",
                message=f"最新分区 {newest_partition} 落后于预期日期（今天 {today.isoformat() if today else ''}）",
                metric={"newest_partition": newest_partition},
            )
        )
    return hits


# ------------------------------------------------------------------ 采集失败
def evaluate_check_failed(
    spec: dict[str, Any],
    consecutive_fail: int,
    *,
    last_error_type: str | None = None,
    last_error_msg: str | None = None,
    resource_name: str = "",
) -> list[Hit]:
    """连续 N 次采集失败 → CHECK_FAILED（docs/06 §3.3）。"""
    cfg = spec.get("check_failed") or {}
    if not cfg.get("enabled", True):
        return []
    needed = max(1, int(cfg.get("consecutive") or 2))
    if consecutive_fail < needed:
        return []
    severity = cfg.get("severity") or "P2"
    return [
        Hit(
            category=CATEGORY_CHECK_FAILED,
            sub_type=SUB_CHECK_FAILED,
            severity=severity,
            title=f"{resource_name} 采集连续失败 {consecutive_fail} 次",
            message=f"最近错误类型 {last_error_type or 'unknown'}：{last_error_msg or ''}",
            metric={
                "consecutive_fail": consecutive_fail,
                "threshold": needed,
                "error_type": last_error_type,
                "error_msg": last_error_msg,
            },
        )
    ]


# ------------------------------------------------------------------ 恢复判定
def is_recovered(sub_type: str, category: str, *, data: dict[str, Any]) -> bool:
    """给定预警与当前观测，是否已恢复（用于自动 resolve + 恢复通知）。"""
    if category == CATEGORY_CHECK_FAILED:
        return bool(data.get("check_ok"))
    if category == CATEGORY_NO_UPDATE:
        last = data.get("last_update_time")
        threshold = float(data.get("threshold_minutes") or 0)
        if last is None:
            return False
        now = data.get("now")
        if now is None:
            return False
        return (now - last).total_seconds() / 60.0 <= threshold
    if category == CATEGORY_VOLUME:
        if sub_type == SUB_ZERO:
            return int(data.get("today_delta") or 0) > 0
        if sub_type in (SUB_YOY_DEV, SUB_DROP, SUB_SPIKE):
            return not bool(data.get("volume_hit"))
        if sub_type in (SUB_PARTITION_MISSING, SUB_PARTITION_STALE):
            return not bool(data.get("partition_hit"))
        if sub_type in (SUB_TOTAL_DROP, SUB_TOTAL_SPIKE):
            return not bool(data.get("total_hit"))
    return False
