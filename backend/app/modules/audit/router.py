"""审计日志 / 系统偏好（system_config）接口（docs/10 §10）。

- `GET /audit-logs` 仅 `audit:view`（管理员）。
- `GET/PUT /system/preferences` **归本模块**（`system_config` 表以 `pref.` 前缀存放）。
  ⚠️ backend-3 也注册了 `app.modules.system.router`（`/system/ai-config`、`/system/notify-config`），
  为避免路径冲突，本模块**不**提供 `/system/notify-config`、`/system/ai-config`。
- 审计中间件不在 `app/main.py` 中注册（无权限修改）；各写接口显式调用 `service.record()`。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import make_page, parse_page
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.core.timeutil import as_iso, now_utc
from app.db.session import get_db
from app.modules.audit import service
from app.modules.audit.models import AuditLog, SystemConfig
from app.modules.audit.schemas import (
    AuditLogOut,
    ConfigItemOut,
    PreferencesIn,
    PreferencesOut,
    TraceTimelineOut,
)

router = APIRouter()

PREF_PREFIX = "pref."
# 允许通过 /system/preferences 读写的键（白名单，防止任意写 config）
PREF_DEFAULT: dict[str, Any] = {
    "brand_name": "运维支撑平台",
    "logo_url": "",
    "timezone": "Asia/Shanghai",
    "retain_snapshot_days": 90,
    "retain_job_days": 30,
    "retain_audit_days": 365,
    "retain_notify_days": 90,
    "retain_log_days": 7,
    "default_page_size": 20,
    "resources_page_size": 50,
}
PREF_DESCRIPTION = {
    "brand_name": "系统名称（登录页/侧边栏）",
    "logo_url": "Logo 地址",
    "timezone": "业务自然日时区",
    "retain_snapshot_days": "检查明细保留天数",
    "retain_job_days": "检查任务保留天数",
    "retain_audit_days": "审计日志保留天数",
    "retain_notify_days": "通知记录保留天数",
    "retain_log_days": "系统日志保留天数",
    "default_page_size": "列表默认每页条数",
    "resources_page_size": "资源列表默认每页条数",
}


# ====================================================================== 审计日志
@router.get("/audit-logs", response_model=dict)
def list_audit_logs(
    user_id: int | None = None,
    username: str | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    result: str | None = None,
    keyword: str | None = None,
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: datetime | None = Query(default=None, alias="to"),
    page: int = 1,
    page_size: int = 20,
    sort: str = "-created_at",
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.audit.read")),
):
    from app.core.timeutil import to_utc

    params = parse_page(page, page_size, sort)
    items, total = service.query(
        db,
        user_id=user_id,
        username=username,
        action=action,
        target_type=target_type,
        target_id=target_id,
        result=result,
        keyword=keyword,
        from_dt=to_utc(from_time) if from_time else None,
        to_dt=to_utc(to_time) if to_time else None,
        page=params.page,
        page_size=params.page_size,
        sort=params.sort,
    )
    return make_page(items, total, params)


@router.get("/audit-logs/actions", response_model=list[str])
def list_audit_actions(db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.audit.read"))):
    return service.list_actions(db)


# ====================================================================== 运行日志（docs/25 P3）
# ⚠️ 路由顺序（本项目硬约束）：**静态子路径必须全部排在 /audit-logs/{log_id} 之外**——
# 这里用的是另一个前缀 `/system/logs`，不与 `{log_id}` 冲突；但 `/system/logs/{id}`
# 必须排在 `/system/logs/recent` / `/system/logs/trace/{trace_id}` **之后**，否则
# `recent` 会被当成 id 解析 → 422。
@router.get("/system/logs", response_model=dict)
def list_sys_logs(
    trace_id: str | None = None,
    level: str | None = None,
    keyword: str | None = None,
    path: str | None = None,
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: datetime | None = Query(default=None, alias="to"),
    page: int = 1,
    page_size: int = 50,
    sort: str = "-created_at",
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.log.read")),
):
    """查运行日志。`trace_id` 支持**直接粘贴整段错误文本**（自动抽取 16 位 hex）。"""
    from app.core.timeutil import to_utc

    params = parse_page(page, page_size, sort)
    wanted = service.extract_trace_id(trace_id)
    if trace_id and not wanted:
        # 粘贴了内容但抽不出 ID：这是"查错了"而不是"没数据"，要明确告诉用户，
        # 否则界面显示空列表，用户以为日志真的没有（实测最容易踩的坑）。
        raise validation_error("没能从输入中识别出 trace_id（应为 16 位十六进制字符），请重新复制错误编号")
    items, total = service.query_sys_log(
        db,
        trace_id=wanted,
        level=level,
        keyword=keyword,
        path=path,
        from_dt=to_utc(from_time) if from_time else None,
        to_dt=to_utc(to_time) if to_time else None,
        page=params.page,
        page_size=params.page_size,
        sort=params.sort,
    )
    # 审计：谁查了日志、查了哪条 trace（docs/25 §4.3.6）
    service.record(
        db,
        user=current,
        action="system.log.query",
        target_type="sys_log",
        target_id=wanted or "",
        extra={"trace_id": wanted, "level": level, "keyword": keyword, "total": total},
    )
    db.commit()
    return make_page(items, total, params)


@router.get("/system/logs/trace/{trace_id}", response_model=TraceTimelineOut)
def get_sys_log_trace(
    trace_id: str,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.log.read")),
):
    """某次请求的完整链路（按时间正序），用于"这次请求到底发生了什么"。"""
    wanted = service.extract_trace_id(trace_id) or trace_id.strip()
    payload = service.trace_timeline(db, wanted)
    service.record(
        db,
        user=current,
        action="system.log.query",
        target_type="sys_log",
        target_id=wanted,
        extra={"trace_id": wanted, "mode": "timeline", "total": payload["total"]},
    )
    db.commit()
    return payload


@router.get("/system/logs/meta", response_model=dict)
def get_sys_log_meta(_: CurrentUser = Depends(require_action("sys.log.read"))):
    """日志页面的下拉项与后端自身状态（含"为什么写不进表"）。"""
    from app.core.logging import db_handler_status

    return {
        "levels": list(service.LOG_LEVELS),
        "db_handler_disabled_reason": db_handler_status(),
    }


@router.get("/audit-logs/{log_id}", response_model=AuditLogOut)
def get_audit_log(log_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.audit.read"))):
    from app.core.errors import not_found

    row = db.get(AuditLog, log_id)
    if row is None:
        raise not_found("审计记录")
    return service.serialize(row)


# ====================================================================== 系统偏好
def _load_prefs(db: Session) -> dict[str, Any]:
    import json

    out = dict(PREF_DEFAULT)
    rows = db.execute(select(SystemConfig).where(SystemConfig.config_key.like(f"{PREF_PREFIX}%"))).scalars().all()
    for row in rows:
        key = row.config_key[len(PREF_PREFIX):]
        if key not in PREF_DEFAULT:
            continue
        raw = row.config_value
        try:
            out[key] = json.loads(raw) if raw is not None else PREF_DEFAULT[key]
        except (TypeError, ValueError):
            out[key] = raw
    return out


def _save_prefs(db: Session, data: dict[str, Any], user_id: int | None) -> dict[str, Any]:
    import json

    ts = now_utc()
    existing = {
        r.config_key: r
        for r in db.execute(select(SystemConfig).where(SystemConfig.config_key.like(f"{PREF_PREFIX}%"))).scalars().all()
    }
    for key, value in data.items():
        if key not in PREF_DEFAULT or value is None:
            continue
        ck = f"{PREF_PREFIX}{key}"
        row = existing.get(ck)
        text = json.dumps(value, ensure_ascii=False)
        if row is None:
            db.add(
                SystemConfig(
                    config_key=ck,
                    config_value=text,
                    encrypted=False,
                    description=PREF_DESCRIPTION.get(key),
                    updated_by=user_id,
                    updated_at=ts,
                )
            )
        else:
            row.config_value = text
            row.updated_by = user_id
            row.updated_at = ts
    db.flush()
    return _load_prefs(db)


@router.get("/system/preferences", response_model=PreferencesOut)
def get_preferences(db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    return _load_prefs(db)


@router.put("/system/preferences", response_model=PreferencesOut)
def update_preferences(
    payload: PreferencesIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.pref.write")),
):
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    if "timezone" in data:
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(data["timezone"])
        except Exception as exc:  # noqa: BLE001
            raise validation_error(f"无效时区：{data['timezone']}") from exc
    before = _load_prefs(db)
    after = _save_prefs(db, data, current.id)
    db.commit()
    service.record(
        db,
        user=current,
        action="system.preferences.update",
        target_type="system_config",
        target_id="preferences",
        before=before,
        after=after,
    )
    db.commit()
    return after


# ====================================================================== 通用 config 读写（供 backend-2/3 复用，不提供 REST 写接口）
def get_config(db: Session, key: str, default: Any = None) -> Any:
    """读取任意 system_config（JSON 解析失败原样返回）。"""
    import json

    row = db.get(SystemConfig, key)
    if row is None:
        return default
    try:
        return json.loads(row.config_value) if row.config_value is not None else default
    except (TypeError, ValueError):
        return row.config_value


def set_config(db: Session, key: str, value: Any, *, description: str | None = None, user_id: int | None = None) -> None:
    """写入任意 system_config（backend-2/3 配置持久化用；不自动 commit）。"""
    import json

    ts = now_utc()
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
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


def list_config(db: Session, prefix: str | None = None) -> list[dict[str, Any]]:
    stmt = select(SystemConfig)
    if prefix:
        stmt = stmt.where(SystemConfig.config_key.like(f"{prefix}%"))
    rows = db.execute(stmt.order_by(SystemConfig.config_key)).scalars().all()
    return [
        {
            "key": r.config_key,
            "value": ("***" if r.encrypted else get_config(db, r.config_key)),
            "description": r.description,
            "updated_at": as_iso(r.updated_at),
        }
        for r in rows
    ]
