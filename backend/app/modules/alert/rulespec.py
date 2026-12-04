"""预警规则 JSON 规范（与前端 `web/src/views/resource/RuleEditor.vue` 完全一致）。

标准结构：
```json
{"no_update":{"enabled":true,"expected_interval_minutes":1440,"tolerance_factor":1.5,"severity":"P2"},
 "volume":{"enabled":true,"baseline":{"method":"yoy","compare_unit":"day","learn_days":7,"fallback":"rolling"},
           "deviation_factor_low":0.3,"deviation_factor_high":2.0,"min_abs_rows":1000,"zero_days":2},
 "check_failed":{"enabled":true,"consecutive":2,"severity":"P2"}}
```
兼容 docs/06 §2.2 的扩展字段（`metric`、`active_window`、`consecutive_misses`、`rules[]`、`notify`），
未提供时使用默认值；`validate_spec()` 会把任意输入（缺字段/类型错/越界）归一为合法结构并给出告警列表。
"""
from __future__ import annotations

import copy
from typing import Any

from app.modules.alert.models import SEVERITIES

COMPARE_UNITS = ["day", "week", "month", "same_weekday_last_week"]
BASELINE_METHODS = ["yoy", "rolling", "fixed"]
BASELINE_FALLBACKS = ["rolling", "fixed", "none"]
VOLUME_METRICS = ["daily_delta", "delta_rows", "row_count"]
NOTIFY_CHANNELS = ["inapp", "wecom", "dingtalk", "email"]
RECIPIENTS = ["owner_primary", "owner_secondary", "team_leader", "admin"]

DEFAULT_SPEC: dict[str, Any] = {
    "no_update": {
        "enabled": True,
        "expected_interval_minutes": 1440,
        "tolerance_factor": 1.5,
        "severity": "P2",
        "active_window": None,
        "consecutive_misses": 1,
    },
    "volume": {
        "enabled": True,
        "metric": "daily_delta",
        "baseline": {
            "method": "yoy",
            "compare_unit": "day",
            "learn_days": 7,
            "fallback": "rolling",
            "rolling_days": 14,
            "robust_k": 3,
            "low_rows": None,
            "high_rows": None,
        },
        "deviation_factor_low": 0.3,
        "deviation_factor_high": 2.0,
        "min_abs_rows": 1000,
        "zero_days": 2,
        "total_drop_pct": 0.05,
        "total_spike_pct": 1.0,
        "rules": [],
        "severity": "P2",
    },
    "check_failed": {"enabled": True, "consecutive": 2, "severity": "P2"},
    "notify": {
        "channels": ["inapp"],
        "recepients": ["owner_primary"],
        "escalate_after_minutes": 60,
        "silence_during_quiet_hours": False,
        "cooldown_minutes": 60,
    },
}

# 按更新模式的默认覆盖（docs/06 §2.3）
MODE_DEFAULTS: dict[str, dict[str, Any]] = {
    "A": {
        "no_update": {"enabled": True, "expected_interval_minutes": 10, "tolerance_factor": 1.5, "severity": "P2"},
        "volume": {"enabled": False},
        "check_failed": {"enabled": True, "consecutive": 2, "severity": "P2"},
    },
    "B": {
        "no_update": {"enabled": True, "expected_interval_minutes": 1440, "tolerance_factor": 1.5, "severity": "P2"},
        "volume": {"enabled": True, "baseline": {"method": "yoy", "compare_unit": "day", "learn_days": 7}},
        "check_failed": {"enabled": True, "consecutive": 2, "severity": "P2"},
    },
    "C": {
        "no_update": {"enabled": True, "expected_interval_minutes": 10080, "tolerance_factor": 1.5, "severity": "P3"},
        "volume": {"enabled": True, "total_drop_pct": 0.05, "severity": "P2"},
        "check_failed": {"enabled": True, "consecutive": 3, "severity": "P2"},
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    """递归合并：字典合并、其它类型整体覆盖（覆盖为 None 时保留原值，便于"复位"语义）。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        elif v is None:
            continue
        else:
            out[k] = copy.deepcopy(v)
    return out


def default_spec(update_mode: str = "B") -> dict[str, Any]:
    """按更新模式返回默认规则（资源创建时使用）。"""
    base = _deep_merge(DEFAULT_SPEC, MODE_DEFAULTS.get((update_mode or "B").upper()))
    if base["volume"]["baseline"]["method"] == "yoy":
        base["volume"]["baseline"]["fallback"] = "rolling"
    return base


def merge_spec(*overrides: dict[str, Any] | None) -> dict[str, Any]:
    spec = copy.deepcopy(DEFAULT_SPEC)
    for o in overrides:
        if o:
            spec = _deep_merge(spec, o)
    return spec


def _num(value: Any, default: float, *, minimum: float | None = None, maximum: float | None = None) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(default)
    if minimum is not None and v < minimum:
        v = float(minimum)
    if maximum is not None and v > maximum:
        v = float(maximum)
    return v


def _int(value: Any, default: int, *, minimum: int = 0, maximum: int | None = None) -> int:
    try:
        v = int(float(value))
    except (TypeError, ValueError):
        return int(default)
    if v < minimum:
        v = minimum
    if maximum is not None and v > maximum:
        v = maximum
    return v


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def _severity(value: Any, default: str = "P2") -> str:
    v = str(value or "").strip().upper()
    return v if v in SEVERITIES else default


def validate_spec(raw: dict[str, Any] | None, *, strict: bool = False) -> tuple[dict[str, Any], list[str]]:
    """归一化 + 校验规则 JSON。返回 (合法 spec, 警告列表)。`strict=True` 时警告会抛 ValueError。

    校验项：
    - `no_update`：interval>0、tolerance>=1、severity∈{P1,P2,P3}；
    - `volume`：0<=low<=1、high>=1、min_abs_rows>=0、zero_days>=1、learn_days>=0、compare_unit/method/fallback 合法；
    - `check_failed`：consecutive>=1。
    """
    warnings: list[str] = []
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("rules_spec 必须是对象")
    raw = raw or {}
    spec = merge_spec(raw)

    # ---- no_update
    nu = spec["no_update"]
    if "no_update" in raw:
        src = raw["no_update"] or {}
        interval = _int(src.get("expected_interval_minutes"), 1440, minimum=1)
        if "expected_interval_minutes" in src and interval != src.get("expected_interval_minutes"):
            warnings.append("expected_interval_minutes 已校正为 >=1")
        nu["expected_interval_minutes"] = interval
        tol = _num(src.get("tolerance_factor"), 1.5, minimum=1.0, maximum=20.0)
        if "tolerance_factor" in src and tol != _num(src.get("tolerance_factor"), 1.5):
            warnings.append("tolerance_factor 已校正到 [1,20]")
        nu["tolerance_factor"] = tol
    nu["enabled"] = _bool(nu.get("enabled"), True)
    nu["severity"] = _severity(nu.get("severity"), "P2")
    nu["consecutive_misses"] = _int(nu.get("consecutive_misses", 1), 1, minimum=1)
    if nu.get("active_window") and not _valid_cron(str(nu["active_window"])):
        warnings.append("no_update.active_window 不是合法 cron，已忽略")
        nu["active_window"] = None

    # ---- volume
    vol = spec["volume"]
    vol["enabled"] = _bool(vol.get("enabled"), True)
    vol["severity"] = _severity(vol.get("severity"), "P2")
    vol["deviation_factor_low"] = _num(vol.get("deviation_factor_low"), 0.3, minimum=0.0, maximum=1.0)
    vol["deviation_factor_high"] = _num(vol.get("deviation_factor_high"), 2.0, minimum=1.0, maximum=100.0)
    vol["min_abs_rows"] = _int(vol.get("min_abs_rows"), 1000, minimum=0)
    vol["zero_days"] = _int(vol.get("zero_days"), 2, minimum=1)
    vol["total_drop_pct"] = _num(vol.get("total_drop_pct"), 0.05, minimum=0.0, maximum=1.0)
    vol["total_spike_pct"] = _num(vol.get("total_spike_pct"), 1.0, minimum=0.0)
    if vol.get("metric") not in VOLUME_METRICS:
        if "metric" in (raw.get("volume") or {}):
            warnings.append(f"metric 非法，已回退为 daily_delta（原值 {vol.get('metric')!r}）")
        vol["metric"] = "daily_delta"
    base = vol["baseline"]
    if base.get("method") not in BASELINE_METHODS:
        warnings.append("baseline.method 非法，已回退为 yoy")
        base["method"] = "yoy"
    if base.get("compare_unit") not in COMPARE_UNITS:
        warnings.append("baseline.compare_unit 非法，已回退为 day")
        base["compare_unit"] = "day"
    if base.get("fallback") not in BASELINE_FALLBACKS:
        warnings.append("baseline.fallback 非法，已回退为 rolling")
        base["fallback"] = "rolling"
    base["learn_days"] = _int(base.get("learn_days"), 7, minimum=0, maximum=365)
    base["rolling_days"] = _int(base.get("rolling_days"), 14, minimum=3, maximum=365)
    base["robust_k"] = _num(base.get("robust_k"), 3.0, minimum=0.0, maximum=20.0)
    base["low_rows"] = None if base.get("low_rows") in (None, "") else _int(base.get("low_rows"), 0, minimum=0)
    base["high_rows"] = None if base.get("high_rows") in (None, "") else _int(base.get("high_rows"), 0, minimum=0)
    if vol["deviation_factor_high"] <= vol["deviation_factor_low"]:
        warnings.append("deviation_factor_high 应大于 deviation_factor_low")
    rules = vol.get("rules") or []
    vol["rules"] = rules if isinstance(rules, list) else []
    vol["baseline"] = base

    # ---- check_failed
    cf = spec["check_failed"]
    cf["enabled"] = _bool(cf.get("enabled"), True)
    cf["consecutive"] = _int(cf.get("consecutive"), 2, minimum=1, maximum=100)
    cf["severity"] = _severity(cf.get("severity"), "P2")

    # ---- notify
    ntf = spec["notify"]
    channels = [c for c in (ntf.get("channels") or ["inapp"]) if c in NOTIFY_CHANNELS]
    ntf["channels"] = channels or ["inapp"]
    if "inapp" not in ntf["channels"]:
        ntf["channels"] = ["inapp", *ntf["channels"]]
    rec = [r for r in (ntf.get("recepients") or ntf.get("recipients") or ["owner_primary"]) if r in RECIPIENTS]
    ntf["recepients"] = rec or ["owner_primary"]
    ntf["escalate_after_minutes"] = _int(ntf.get("escalate_after_minutes"), 60, minimum=0)
    ntf["cooldown_minutes"] = _int(ntf.get("cooldown_minutes"), 60, minimum=0)
    ntf["silence_during_quiet_hours"] = _bool(ntf.get("silence_during_quiet_hours"), False)

    if strict and warnings:
        raise ValueError("；".join(warnings))
    return spec, warnings


def _valid_cron(expr: str) -> bool:
    try:
        from croniter import croniter

        return bool(croniter.is_valid(expr))
    except Exception:  # noqa: BLE001
        return False


def spec_summary(spec: dict[str, Any]) -> dict[str, Any]:
    """前端/详情页展示用的规则摘要（不含内部字段）。"""
    spec, _ = validate_spec(spec)
    return {
        "no_update": {
            "enabled": spec["no_update"]["enabled"],
            "expected_interval_minutes": spec["no_update"]["expected_interval_minutes"],
            "tolerance_factor": spec["no_update"]["tolerance_factor"],
            "severity": spec["no_update"]["severity"],
        },
        "volume": {
            "enabled": spec["volume"]["enabled"],
            "compare_unit": spec["volume"]["baseline"]["compare_unit"],
            "method": spec["volume"]["baseline"]["method"],
            "learn_days": spec["volume"]["baseline"]["learn_days"],
            "deviation_factor_low": spec["volume"]["deviation_factor_low"],
            "deviation_factor_high": spec["volume"]["deviation_factor_high"],
            "min_abs_rows": spec["volume"]["min_abs_rows"],
            "zero_days": spec["volume"]["zero_days"],
        },
        "check_failed": {
            "enabled": spec["check_failed"]["enabled"],
            "consecutive": spec["check_failed"]["consecutive"],
            "severity": spec["check_failed"]["severity"],
        },
    }
