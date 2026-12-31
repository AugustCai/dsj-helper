"""TMS 对接配置（docs/34 §4.6 / §8.1）。

- 配置存 `system_config` 的 `task.tms.config`（secret 加密存 `secret_enc`，明文永不落库/回显）
- 运行态存 `task.tms.state`（最近同步、下次调度、已知名单等）
- 提供纯函数 `normalize_base_url / due / redact_payload` 便于单测
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.security import decrypt_secret, encrypt_secret, mask_secret
from app.core.timeutil import now_utc, to_local
from app.modules.audit.models import SystemConfig

CONFIG_KEY = "task.tms.config"
STATE_KEY = "task.tms.state"

# 紧急程度默认映射（已确认）：高→紧急优先 / 中→每日盯办 / 低→重要任务（可切常规排期）
DEFAULT_URGENCY_MAP: dict[str, str] = {"P1": "紧急优先", "P2": "每日盯办", "P3": "重要任务"}
URGENCY_REVERSE: dict[str, str] = {
    "紧急优先": "P1",
    "每日盯办": "P2",
    "重要任务": "P3",
    "常规排期": "P3",
}
DEFAULT_REQUIREMENT_TYPE_MAP: dict[str, str] = {"default": "新增需求", "alert": "问题报障"}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "base_url": "",
    "timeout_seconds": 10,
    "auto_sync_enabled": False,
    "sync_mode": "interval",
    "sync_interval_minutes": 30,
    "sync_times": "08:00",
    "sync_lookback_days": 30,
    "first_sync_from": None,
    "inbound_enabled": True,
    "pull_only_mapped": False,
    "auto_push_enabled": True,
    "conflict_policy": "local_first",
    "progress_push_enabled": True,
    "strict_user_check": True,
    "fallback_owner_user_id": None,
    "default_category_id": None,
    "category_map": [],
    "urgency_map": dict(DEFAULT_URGENCY_MAP),
    "requirement_type_map": dict(DEFAULT_REQUIREMENT_TYPE_MAP),
}

DEFAULT_STATE: dict[str, Any] = {
    "last_sync_at": None,
    "last_sync_status": None,
    "last_sync_error": None,
    "last_sync_stats": None,
    "next_run_at": None,
    "last_run_at": None,
    "last_slot": None,
    "known_users": [],
    "known_categories": [],
    "known_urgencies": [],
    "auth_error": False,
}

# 可编辑字段（PUT 时按白名单取；secret 单独处理）
EDITABLE_FIELDS = [k for k in DEFAULT_CONFIG if k != "secret"]

_SECRET_KEY_RE = re.compile(r"(secret|token|password|pwd|authorization|api[_-]?key|apikey)", re.I)
_MASK_MARK = "••"


# ------------------------------------------------------------------ 通用读写
def _get_json(db: Session, key: str, default: Any) -> Any:
    row = db.get(SystemConfig, key)
    if row is None or row.config_value is None:
        return default
    try:
        val = json.loads(row.config_value)
    except (TypeError, ValueError):
        return default
    return val if isinstance(val, type(default)) else default


def _set_json(db: Session, key: str, value: Any, *, user_id: int | None = None, description: str | None = None) -> None:
    text = json.dumps(value, ensure_ascii=False)
    ts = now_utc()
    row = db.get(SystemConfig, key)
    if row is None:
        db.add(SystemConfig(config_key=key, config_value=text, description=description, updated_by=user_id, updated_at=ts))
    else:
        row.config_value = text
        if description is not None:
            row.description = description
        row.updated_by = user_id
        row.updated_at = ts
    db.flush()


# ------------------------------------------------------------------ 配置
def normalize_base_url(value: str | None) -> str:
    """把用户填的 Base URL 统一成 `{origin}/api/v1/integration`。

    接受：`http://host:3000`、`.../api/v1`、`.../api/v1/integration`、`.../api/v1/openapi`。
    校验：仅 http/https、不允许 userinfo/query/fragment。
    """
    raw = (value or "").strip()
    if not raw:
        return ""
    if not raw.lower().startswith(("http://", "https://")):
        raise validation_error("Base URL 必须以 http:// 或 https:// 开头")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise validation_error("Base URL 格式不正确（示例：http://10.0.0.8:3000/api/v1/integration）")
    if parsed.username or parsed.password:
        raise validation_error("Base URL 不允许包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise validation_error("Base URL 不允许包含查询参数或 # 片段")
    path = (parsed.path or "").rstrip("/")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if "/api/v1" in path:
        prefix = path.split("/api/v1", 1)[0]
        return f"{origin}{prefix}/api/v1/integration"
    return f"{origin}/api/v1/integration"


def _parse_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise validation_error("日期格式应为 YYYY-MM-DD") from exc


def _parse_times(value: Any) -> list[str]:
    out: list[str] = []
    for part in str(value or "").split(","):
        t = part.strip()
        if not t:
            continue
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            raise validation_error(f"自动同步时刻格式应为 HH:MM（24 小时制），收到：{t}")
        if t not in out:
            out.append(t)
    return sorted(out)


def get_config(db: Session) -> dict[str, Any]:
    """读取完整配置（含解密后的 secret；仅内部使用，不回给前端）。"""
    stored = _get_json(db, CONFIG_KEY, {})
    cfg = {**DEFAULT_CONFIG, **{k: v for k, v in stored.items() if k in DEFAULT_CONFIG}}
    cfg["urgency_map"] = {**DEFAULT_URGENCY_MAP, **(stored.get("urgency_map") or {})}
    cfg["requirement_type_map"] = {**DEFAULT_REQUIREMENT_TYPE_MAP, **(stored.get("requirement_type_map") or {})}
    cfg["category_map"] = list(stored.get("category_map") or [])
    secret_enc = stored.get("secret_enc") or ""
    secret = ""
    if secret_enc:
        try:
            secret = decrypt_secret(secret_enc.encode("utf-8") if isinstance(secret_enc, str) else secret_enc)
        except Exception:  # noqa: BLE001 - 密钥更换/损坏时视为未配置
            secret = ""
    cfg["secret"] = secret
    cfg["secret_enc"] = secret_enc
    cfg["configured"] = bool(cfg["base_url"] and secret)
    return cfg


def public_config(db: Session) -> dict[str, Any]:
    cfg = get_config(db)
    out = {k: cfg[k] for k in EDITABLE_FIELDS}
    out["configured"] = cfg["configured"]
    out["secret_configured"] = bool(cfg["secret"])
    out["secret_masked"] = mask_secret(cfg["secret"]) if cfg["secret"] else ""
    out["enabled"] = bool(cfg["enabled"])
    return out


def validate_and_normalize(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """校验 PUT 入参，返回可落库的字段（不含 secret）。"""
    from app.modules.task.models import TaskCategory

    out: dict[str, Any] = {}
    if "base_url" in payload:
        out["base_url"] = normalize_base_url(payload.get("base_url"))
    if "enabled" in payload:
        out["enabled"] = bool(payload.get("enabled"))
    if "timeout_seconds" in payload:
        try:
            t = int(payload.get("timeout_seconds") or 10)
        except (TypeError, ValueError):
            raise validation_error("超时时间应为整数秒")
        if not 5 <= t <= 60:
            raise validation_error("超时时间应在 5~60 秒之间")
        out["timeout_seconds"] = t
    for key in ("auto_sync_enabled", "inbound_enabled", "pull_only_mapped", "auto_push_enabled", "progress_push_enabled", "strict_user_check"):
        if key in payload:
            out[key] = bool(payload.get(key))
    if "sync_mode" in payload:
        mode = str(payload.get("sync_mode") or "interval")
        if mode not in ("interval", "daily"):
            raise validation_error("同步频率模式只能是「每隔 N 分钟」或「每天固定时刻」")
        out["sync_mode"] = mode
    if "sync_interval_minutes" in payload:
        try:
            iv = int(payload.get("sync_interval_minutes") or 30)
        except (TypeError, ValueError):
            raise validation_error("同步间隔应为整数分钟")
        if not 5 <= iv <= 1440:
            raise validation_error("同步间隔应在 5~1440 分钟之间")
        out["sync_interval_minutes"] = iv
    if "sync_times" in payload:
        times = _parse_times(payload.get("sync_times"))
        if not times:
            raise validation_error("每天固定时刻至少填一个 HH:MM")
        if len(times) > 6:
            raise validation_error("每天固定时刻最多 6 个")
        out["sync_times"] = ",".join(times)
    if "sync_lookback_days" in payload:
        try:
            d = int(payload.get("sync_lookback_days") or 30)
        except (TypeError, ValueError):
            raise validation_error("回溯天数应为整数")
        if not 1 <= d <= 365:
            raise validation_error("回溯天数应在 1~365 天之间")
        out["sync_lookback_days"] = d
    if "first_sync_from" in payload:
        dt = _parse_date(payload.get("first_sync_from"))
        out["first_sync_from"] = dt.isoformat() if dt else None
    if "conflict_policy" in payload:
        cp = str(payload.get("conflict_policy") or "local_first")
        if cp not in ("local_first", "remote_first", "skip"):
            raise validation_error("冲突策略只能是 local_first / remote_first / skip")
        out["conflict_policy"] = cp
    if "fallback_owner_user_id" in payload:
        uid = payload.get("fallback_owner_user_id")
        if uid in (None, ""):
            out["fallback_owner_user_id"] = None
        else:
            from app.modules.user.models import SysUser

            u = db.get(SysUser, int(uid))
            if u is None or int(getattr(u, "status", 1) or 0) != 1:
                raise validation_error("兜底负责人不存在或已停用")
            out["fallback_owner_user_id"] = int(uid)
    if "default_category_id" in payload:
        cid = payload.get("default_category_id")
        if cid in (None, ""):
            out["default_category_id"] = None
        else:
            cat = db.get(TaskCategory, int(cid))
            if cat is None:
                raise validation_error("兜底分类不存在")
            out["default_category_id"] = int(cid)
    if "category_map" in payload:
        maps: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in payload.get("category_map") or []:
            if not isinstance(item, dict):
                raise validation_error("category_map 项应为 {tms_name, category_id}")
            name = str(item.get("tms_name") or "").strip()
            cid = item.get("category_id")
            if not name or cid in (None, ""):
                raise validation_error("category_map 每项需同时填 tms_name 与 category_id")
            if db.get(TaskCategory, int(cid)) is None:
                raise validation_error(f"大类映射引用了不存在的任务分类：{cid}")
            if name in seen:
                raise validation_error(f"大类映射重复：{name}")
            seen.add(name)
            maps.append({"tms_name": name, "category_id": int(cid)})
        out["category_map"] = maps
    if "urgency_map" in payload:
        um = payload.get("urgency_map") or {}
        if not isinstance(um, dict):
            raise validation_error("urgency_map 应为 {P1/P2/P3: 三方紧急程度名}")
        clean: dict[str, str] = {}
        for p in ("P1", "P2", "P3"):
            v = str(um.get(p) or "").strip()
            if not v:
                raise validation_error(f"紧急程度映射缺少 {p}")
            clean[p] = v
        out["urgency_map"] = clean
    if "requirement_type_map" in payload:
        rm = payload.get("requirement_type_map") or {}
        if not isinstance(rm, dict):
            raise validation_error("requirement_type_map 应为对象")
        out["requirement_type_map"] = {
            "default": str(rm.get("default") or "新增需求").strip() or "新增需求",
            "alert": str(rm.get("alert") or "问题报障").strip() or "问题报障",
        }
    # 时间字段统一字符串
    if "first_sync_from" in out and out["first_sync_from"] is None:
        out.pop("first_sync_from")
        out["first_sync_from"] = None
    return out


def save_config(db: Session, payload: dict[str, Any], *, user_id: int | None = None) -> dict[str, Any]:
    """保存配置；secret 传入非空且非掩码时加密覆盖，否则保留原值。"""
    stored = _get_json(db, CONFIG_KEY, {})
    new_vals = validate_and_normalize(db, payload)
    secret_raw = payload.get("secret")
    if isinstance(secret_raw, str) and secret_raw.strip() and _MASK_MARK not in secret_raw and "***" not in secret_raw:
        enc = encrypt_secret(secret_raw.strip())
        new_vals["secret_enc"] = enc.decode("utf-8") if isinstance(enc, bytes) else str(enc)
    stored.update(new_vals)
    _set_json(db, CONFIG_KEY, stored, user_id=user_id, description="工作任务对接三方 TMS 配置")
    # 配置变更 → 清掉鉴权失败标记（等下次调用重新判定）
    state = get_state(db)
    state["auth_error"] = False
    set_state(db, state)
    return public_config(db)


# ------------------------------------------------------------------ 运行态
def get_state(db: Session) -> dict[str, Any]:
    stored = _get_json(db, STATE_KEY, {})
    return {**DEFAULT_STATE, **stored}


def set_state(db: Session, state: dict[str, Any]) -> None:
    _set_json(db, STATE_KEY, state, description="工作任务对接三方 TMS 运行态")


def patch_state(db: Session, **kw: Any) -> dict[str, Any]:
    state = get_state(db)
    state.update(kw)
    set_state(db, state)
    return state


# ------------------------------------------------------------------ 调度判定（纯函数）
def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None) if "+" in str(value) else datetime.fromisoformat(str(value))
    except ValueError:
        return None


def due(now: datetime, config: dict[str, Any], state: dict[str, Any]) -> bool:
    """自动同步是否到点（纯函数，便于单测）。

    - `interval`：距上次执行 >= sync_interval_minutes；
    - `daily`：sync_times 中某时刻已到且该 (日期, HH:MM) 未执行过（`state.last_slot`）。
    两模式都要求 `enabled && auto_sync_enabled && configured`。
    """
    if not (config.get("enabled") and config.get("auto_sync_enabled") and config.get("configured", bool(config.get("base_url") and config.get("secret")))):
        return False
    last_run = _parse_iso(state.get("last_run_at"))
    mode = config.get("sync_mode") or "interval"
    if mode == "interval":
        if last_run is None:
            return True
        minutes = int(config.get("sync_interval_minutes") or 30)
        return now >= last_run + timedelta(minutes=minutes)
    # daily
    local_now = to_local(now)
    slot_date = local_now.date().isoformat()
    for t in _parse_times(config.get("sync_times") or "08:00"):
        hh, mm = (int(x) for x in t.split(":"))
        if (local_now.hour, local_now.minute) >= (hh, mm):
            slot = f"{slot_date} {t}"
            if state.get("last_slot") != slot:
                return True
    return False


def current_slot(now: datetime, config: dict[str, Any]) -> str | None:
    """daily 模式下当前应执行的槽位（用于成功后写入 state.last_slot）。"""
    if (config.get("sync_mode") or "interval") != "daily":
        return None
    local_now = to_local(now)
    chosen: str | None = None
    for t in _parse_times(config.get("sync_times") or "08:00"):
        hh, mm = (int(x) for x in t.split(":"))
        if (local_now.hour, local_now.minute) >= (hh, mm):
            chosen = f"{local_now.date().isoformat()} {t}"
    return chosen


# ------------------------------------------------------------------ 脱敏 / 截断
def redact_payload(value: Any) -> Any:
    """递归把敏感键（secret/token/password/authorization/api_key…）替换为 ***。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if _SECRET_KEY_RE.search(str(k)):
                out[k] = "***"
            else:
                out[k] = redact_payload(v)
        return out
    if isinstance(value, list):
        return [redact_payload(x) for x in value]
    return value


def redact_text(text: str, limit: int = 4000) -> str:
    """字符串脱敏（URL 里的 secret=xxx / JSON 里的 secret 字段）+ 截断。"""
    s = str(text or "")
    s = re.sub(r"(?i)(secret=)([^&\s]+)", r"\1***", s)
    s = re.sub(r'(?i)("(?:secret|secret_enc|password|token|authorization|api[_-]?key)"\s*:\s*")([^"]*)(")', r"\1***\3", s)
    if len(s) > limit:
        s = s[:limit] + "…（已截断）"
    return s


def dumps_redacted(obj: Any, limit: int = 4000) -> str:
    try:
        text = json.dumps(redact_payload(obj), ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(obj)
    return redact_text(text, limit)
