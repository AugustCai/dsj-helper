"""审计日志服务。

**关键约束（给所有模块用）**：`record()` 必须 **try/except 安全**，任何异常都不能影响业务流程。
因此它：
1. 自己开独立事务（独立 Session，若未传入 db）或使用调用方 Session 的 `begin_nested()`；
2. 失败仅记录日志；
3. 对 before/after 做裁剪（不落大段正文，只保留摘要 + hash/长度）。

用法：
    from app.modules.audit.service import record
    record(db, user=current, action="resource.update", target_type="resource", target_id=r.id, before=b, after=a)
"""
from __future__ import annotations

import json
import hashlib
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import now_utc
from app.modules.audit.models import AuditLog

logger = get_logger(__name__)

MAX_TEXT = 4000  # 单个字段最大长度
MAX_KEYS = 40
SENSITIVE_KEYS = {"password", "password_hash", "password_enc", "refresh_token", "access_token", "token", "secret", "api_key"}


# ------------------------------------------------------------------ 工具
def _clean(value: Any) -> Any:
    """裁剪 before/after：去掉敏感字段，长文本转摘要，超大结构截断。"""
    if value is None:
        return None
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= MAX_KEYS:
                out["__truncated__"] = True
                break
            if str(k).lower() in SENSITIVE_KEYS:
                out[str(k)] = "***"
                continue
            out[str(k)] = _clean(v)
        return out
    if isinstance(value, (list, tuple)):
        items = [_clean(v) for v in list(value)[:MAX_KEYS]]
        if len(value) > MAX_KEYS:
            items.append("__truncated__")
        return items
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            return {
                "__text_summary__": True,
                "len": len(value),
                "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
                "preview": value[:200],
            }
        return value
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:  # pragma: no cover
            return str(value)
    if isinstance(value, (int, float, bool)):
        return value
    return str(value)


def _actor(user: Any) -> tuple[int | None, str | None]:
    if user is None:
        return None, None
    if isinstance(user, dict):
        return user.get("id"), user.get("username")
    return getattr(user, "id", None), getattr(user, "username", None)


# ------------------------------------------------------------------ 写入
def record(
    db: Session | None,
    user: Any = None,
    action: str = "",
    target_type: str | None = None,
    target_id: Any = None,
    before: Any = None,
    after: Any = None,
    extra: Any = None,
    *,
    ip: str | None = None,
    method: str | None = None,
    path: str | None = None,
    result: str = "success",
) -> int | None:
    """记录一条审计。**任何异常都被吞掉**，返回日志 id（失败返回 None）。

    使用调用方 `db` 时，本函数直接 `db.add()`（随调用方事务提交，保证"业务成功才留痕"）；
    未传 db 时自建会话并立即提交（用于登录失败等独立场景）。
    """
    try:
        user_id, username = _actor(user)
        log = AuditLog(
            user_id=user_id,
            username=username,
            ip=(ip or None),
            method=(method or None),
            path=(path[:255] if path else None),
            action=(action or "unknown")[:64],
            target_type=(str(target_type)[:32] if target_type is not None else None),
            target_id=(str(target_id)[:64] if target_id is not None else None),
            before_json=_clean(before),
            after_json=_clean(after),
            extra_json=_clean(extra),
            result=result if result in ("success", "failed") else "success",
            created_at=now_utc(),
        )
        if db is not None:
            db.add(log)
            try:
                db.flush()
            except Exception:
                # flush 失败（如字段超长）只回滚到保存点，不能连带回滚调用方业务事务
                try:
                    db.expunge(log)
                except Exception:  # pragma: no cover
                    pass
                raise
            return log.id
        # 无 session：独立写入
        from app.db.session import SessionLocal

        own = SessionLocal()
        try:
            own.add(log)
            own.commit()
            return log.id
        finally:
            own.close()
    except Exception as exc:  # noqa: BLE001 - 审计失败绝不能影响业务
        logger.warning("审计写入失败（已忽略）：action=%s err=%s", action, exc)
        return None


def record_failed(db: Session | None, user: Any, action: str, target_type: str | None = None, target_id: Any = None, extra: Any = None) -> int | None:
    return record(db, user=user, action=action, target_type=target_type, target_id=target_id, extra=extra, result="failed")


# ------------------------------------------------------------------ 查询
def serialize(log: AuditLog) -> dict[str, Any]:
    from app.core.timeutil import as_iso

    return {
        "id": log.id,
        "user_id": log.user_id,
        "username": log.username,
        "ip": log.ip,
        "method": log.method,
        "path": log.path,
        "action": log.action,
        "target_type": log.target_type,
        "target_id": log.target_id,
        "before": log.before_json,
        "after": log.after_json,
        "extra": log.extra_json,
        "result": log.result,
        "created_at": as_iso(log.created_at),
    }


def query(
    db: Session,
    *,
    user_id: int | None = None,
    username: str | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    result: str | None = None,
    keyword: str | None = None,
    from_dt=None,
    to_dt=None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-created_at",
) -> tuple[list[dict[str, Any]], int]:
    from sqlalchemy import func, or_

    from app.core.pagination import apply_sort

    stmt = select(AuditLog)
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if username:
        stmt = stmt.where(AuditLog.username == username)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if target_type:
        stmt = stmt.where(AuditLog.target_type == target_type)
    if target_id:
        stmt = stmt.where(AuditLog.target_id == str(target_id))
    if result:
        stmt = stmt.where(AuditLog.result == result)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(AuditLog.action.like(like), AuditLog.path.like(like), AuditLog.username.like(like)))
    if from_dt is not None:
        stmt = stmt.where(AuditLog.created_at >= from_dt)
    if to_dt is not None:
        stmt = stmt.where(AuditLog.created_at <= to_dt)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    stmt = apply_sort(stmt, AuditLog, sort, allowed={"id", "created_at", "user_id", "action"})
    if not stmt._order_by_clauses:  # type: ignore[attr-defined]
        stmt = stmt.order_by(AuditLog.id.desc())
    rows = db.execute(stmt.offset((max(page, 1) - 1) * page_size).limit(page_size)).scalars().all()
    return [serialize(r) for r in rows], total


def list_actions(db: Session) -> list[str]:
    return sorted(db.execute(select(AuditLog.action).distinct()).scalars().all())


def json_dumps(value: Any) -> str:  # pragma: no cover - 兼容辅助
    return json.dumps(value, ensure_ascii=False, default=str)


# ====================================================================== 运行日志（docs/25 P3）
#: 从用户粘贴的一整段错误文本里抽 trace_id（16 位 hex）。
#: 用户在群里看到的往往是「系统繁忙…错误编号：a3f8c2d1e4b5a697（已复制，请发给管理员）」整句，
#: 直接拿去精确匹配必然查不到 —— 这个接口的核心输入就是这段文本，所以要自己抽。
_TRACE_ID_RE = re.compile(r"\b([0-9a-fA-F]{16})\b")

#: 允许的级别（封闭集，防止拿任意字符串拼查询）
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def extract_trace_id(text: str | None) -> str | None:
    """从任意文本里抽 trace_id；本身就是 16 位 hex 时原样返回。"""
    if not text:
        return None
    text = text.strip()
    if len(text) == 16 and all(c in "0123456789abcdefABCDEF" for c in text):
        return text.lower()
    m = _TRACE_ID_RE.search(text)
    return m.group(1).lower() if m else None


def serialize_sys_log(row: Any) -> dict[str, Any]:
    from app.core.timeutil import as_iso

    return {
        "id": row.id,
        "trace_id": row.trace_id,
        "level": row.level,
        "logger": row.logger,
        "message": row.message,
        "exc_text": row.exc_text,
        "path": row.path,
        "method": row.method,
        "status_code": row.status_code,
        "duration_ms": row.duration_ms,
        "user_id": row.user_id,
        "created_at": as_iso(row.created_at),
    }


def query_sys_log(
    db: Session,
    *,
    trace_id: str | None = None,
    level: str | None = None,
    keyword: str | None = None,
    path: str | None = None,
    from_dt=None,
    to_dt=None,
    page: int = 1,
    page_size: int = 50,
    sort: str = "-created_at",
) -> tuple[list[dict[str, Any]], int]:
    """查 `sys_log`。

    ⚠️ **只做精确匹配与白名单字段的 LIKE**，不接受任意 SQL / 任意列排序
    （docs/25 §2.2：不做任意查询，安全风险）。
    """
    from sqlalchemy import func, or_

    from app.core.pagination import apply_sort
    from app.modules.audit.models import SysLog

    stmt = select(SysLog)
    if trace_id:
        stmt = stmt.where(SysLog.trace_id == trace_id)
    if level:
        stmt = stmt.where(SysLog.level == level.upper())
    if path:
        stmt = stmt.where(SysLog.path.like(f"%{path.strip()}%"))
    if keyword:
        like = f"%{keyword.strip()}%"
        # 堆栈也要能搜（研发常拿异常类型名来找）
        stmt = stmt.where(
            or_(SysLog.message.like(like), SysLog.exc_text.like(like), SysLog.logger.like(like))
        )
    if from_dt is not None:
        stmt = stmt.where(SysLog.created_at >= from_dt)
    if to_dt is not None:
        stmt = stmt.where(SysLog.created_at <= to_dt)

    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    stmt = apply_sort(stmt, SysLog, sort, allowed={"id", "created_at", "level", "duration_ms"})
    if not stmt._order_by_clauses:  # type: ignore[attr-defined]
        stmt = stmt.order_by(SysLog.id.desc())
    rows = db.execute(stmt.offset((max(page, 1) - 1) * page_size).limit(page_size)).scalars().all()
    return [serialize_sys_log(r) for r in rows], total


def trace_timeline(db: Session, trace_id: str, *, limit: int = 200) -> dict[str, Any]:
    """某个 trace_id 的完整链路，**按时间正序**（形成"这次请求发生了什么"的叙事）。

    与 `query_sys_log` 的区别：那边默认倒序便于"看最近的"，这里专为单次请求回放。
    """
    from app.modules.audit.models import SysLog

    stmt = (
        select(SysLog)
        .where(SysLog.trace_id == trace_id)
        .order_by(SysLog.created_at.asc(), SysLog.id.asc())
        .limit(max(1, min(limit, 500)))
    )
    rows = db.execute(stmt).scalars().all()
    return {"trace_id": trace_id, "items": [serialize_sys_log(r) for r in rows], "total": len(rows)}


def prune_sys_log(db: Session, *, days: int) -> int:
    """按保留天数清理 `sys_log`（供 worker retention 调用）。返回删除行数。"""
    from datetime import timedelta

    from sqlalchemy import delete

    from app.core.timeutil import now_utc
    from app.modules.audit.models import SysLog

    cutoff = now_utc() - timedelta(days=max(days, 1))
    result = db.execute(delete(SysLog).where(SysLog.created_at < cutoff))
    return int(result.rowcount or 0)
