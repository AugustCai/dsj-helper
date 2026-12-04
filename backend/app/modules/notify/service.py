"""通知模块业务层（docs/10 §10 / docs/06 §5）。

两件事：
1. **站内信**：复用 `alert.notify_log`（`channel='inapp'`，`recipient_id` = 收件人，`read_at` = 已读）。
   - `list_notifications` 分页；`unread_count`；`mark_read`（指定 ids 或全部）。
2. **渠道配置**：`sys_notify_config`（`channels.SysNotifyConfig`）+ 测试发送。

**硬约束**：本模块的任何函数都不允许把异常抛给预警/巡检主流程以外的调用方；
`send_alert_notify()` 全程 try/except，只记录日志。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.errors import not_found
from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, now_utc
from app.modules.alert.models import NotifyLog
from app.modules.notify import channels as ch

logger = get_logger(__name__)

BIZ_ALERT = "alert"
BIZ_TASK = "task"
BIZ_REPORT = "report"
BIZ_NOTICE = "notice"
BIZ_SYSTEM = "system"
BIZ_TYPES = [BIZ_ALERT, BIZ_TASK, BIZ_REPORT, BIZ_NOTICE, BIZ_SYSTEM]

LEVELS = ["info", "warning", "danger"]


# ------------------------------------------------------------------ 序列化
def _user_name_map(db: Session, ids: Iterable[int | None]) -> dict[int, str]:
    wanted = {int(i) for i in ids if i}
    if not wanted:
        return {}
    try:
        from app.modules.user.models import SysUser

        rows = db.execute(select(SysUser.id, SysUser.display_name).where(SysUser.id.in_(wanted))).all()
        return {int(uid): name for uid, name in rows}
    except Exception:  # noqa: BLE001 - user 模块未就绪
        return {}


def notification_dict(row: NotifyLog, name_map: dict[int, str] | None = None) -> dict[str, Any]:
    name_map = name_map or {}
    return {
        "id": row.id,
        "biz_type": row.biz_type,
        "biz_id": row.biz_id,
        # 前端 DefaultLayout.vue 用 `is_read` 与 `created_at/title/content/link/level`
        "is_read": row.read_at is not None,
        "read_at": as_iso(row.read_at),
        "title": row.title,
        "content": row.content,
        "link": row.link,
        "level": row.level or "info",
        "channel": row.channel,
        "status": row.status,
        "created_at": as_iso(row.created_at),
        "recipient_id": row.recipient_id,
        "recipient_name": name_map.get(int(row.recipient_id)) if row.recipient_id else None,
    }


# ------------------------------------------------------------------ 站内信
def list_notifications(
    db: Session,
    user_id: int,
    params: PageParams,
    *,
    unread_only: bool = False,
    biz_type: str | None = None,
) -> dict[str, Any]:
    """我的站内信（分页，倒序）。"""
    stmt = select(NotifyLog).where(NotifyLog.channel == ch.CH_INAPP, NotifyLog.recipient_id == int(user_id))
    if unread_only:
        stmt = stmt.where(NotifyLog.read_at.is_(None))
    if biz_type:
        stmt = stmt.where(NotifyLog.biz_type == biz_type)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, NotifyLog, params.sort or "-created_at", allowed={"id", "created_at", "read_at", "biz_type"})
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())
    names = _user_name_map(db, [r.recipient_id for r in rows])
    return make_page([notification_dict(r, names) for r in rows], total, params)


def unread_count(db: Session, user_id: int) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(NotifyLog)
            .where(
                NotifyLog.channel == ch.CH_INAPP,
                NotifyLog.recipient_id == int(user_id),
                NotifyLog.read_at.is_(None),
            )
        ).scalar()
        or 0
    )


def mark_read(db: Session, user_id: int, *, ids: list[int] | None = None, all_: bool = False) -> int:
    """标记已读；返回受影响条数（只允许操作自己的站内信）。"""
    stmt = update(NotifyLog).where(
        NotifyLog.channel == ch.CH_INAPP,
        NotifyLog.recipient_id == int(user_id),
        NotifyLog.read_at.is_(None),
    )
    if not all_:
        wanted = [int(i) for i in (ids or []) if i]
        if not wanted:
            return 0
        stmt = stmt.where(NotifyLog.id.in_(wanted))
    result = db.execute(stmt.values(read_at=now_utc()))
    db.flush()
    return int(result.rowcount or 0)


def get_notification(db: Session, user_id: int, notification_id: int) -> dict[str, Any]:
    row = db.get(NotifyLog, int(notification_id))
    if row is None or row.recipient_id != int(user_id) or row.channel != ch.CH_INAPP:
        raise not_found("站内信")
    return notification_dict(row, _user_name_map(db, [row.recipient_id]))


def read_and_get(db: Session, user_id: int, notification_id: int) -> dict[str, Any]:
    """读取单条站内信；未读则置为已读（前端点开通知时调用）。"""
    row = db.get(NotifyLog, int(notification_id))
    if row is None or row.recipient_id != int(user_id) or row.channel != ch.CH_INAPP:
        raise not_found("站内信")
    if row.read_at is None:
        row.read_at = now_utc()
        db.flush()
    return notification_dict(row, _user_name_map(db, [row.recipient_id]))


def send_inapp(
    db: Session,
    user_ids: Iterable[int | None],
    *,
    title: str,
    content: str,
    link: str | None = None,
    level: str = "info",
    biz_type: str = BIZ_NOTICE,
    biz_id: int = 0,
) -> int:
    """给若干用户发站内信（直接写 notify_log，不经过渠道配置）。

    与 `channels.send()` 的区别：这里**不受"渠道启用/接收人策略"影响**，用于服务端内部的通知
    （如"规则已重置学习期"）。返回写入条数。
    """
    sent = 0
    for uid in {int(u) for u in user_ids if u}:
        try:
            db.add(
                NotifyLog(
                    biz_type=biz_type if biz_type in BIZ_TYPES else BIZ_NOTICE,
                    biz_id=int(biz_id or 0),
                    channel=ch.CH_INAPP,
                    recipient_id=uid,
                    status="sent",
                    title=(title or "")[:255],
                    content=content,
                    link=link,
                    level=level if level in LEVELS else "info",
                )
            )
            sent += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("站内信写入失败（user=%s）：%s", uid, type(exc).__name__)
    db.flush()
    return sent


# ------------------------------------------------------------------ 渠道配置
def get_config(db: Session) -> dict[str, Any]:
    return ch.config_public(db)


def _looks_like_grouped(payload: dict[str, Any]) -> bool:
    """前端 `NotifyView.vue` 一次提交整份配置：{wecom:{},dingtalk:{},smtp:{},inapp:{},rules:{}}。"""
    return any(isinstance(payload.get(k), dict) for k in ("wecom", "dingtalk")) or (
        isinstance(payload.get("inapp"), dict) or isinstance(payload.get("rules"), dict)
    ) and not isinstance(payload.get("enabled"), bool)


def save_config(db: Session, payload: dict[str, Any], user_id: int | None = None) -> dict[str, Any]:
    """保存通知配置。支持两种 body：

    1. 单渠道：`{channel, enabled?, webhook?/password?, config?}`
    2. 整包（前端 NotifyView）：`{wecom:{...}, dingtalk:{...}, smtp:{...}, inapp:{...}, rules:{...}}`
    """
    saved: list[str] = []
    payload = payload or {}
    if "items" in payload and isinstance(payload["items"], list):  # 兼容 GET 的结构回写
        for item in payload["items"]:
            if isinstance(item, dict) and item.get("channel"):
                ch.save_config(db, item["channel"], item, user_id)
                saved.append(item["channel"])
        return {"ok": True, "saved": saved, "config": get_config(db)}

    if payload.get("channel"):
        ch.save_config(db, str(payload["channel"]), payload, user_id)
        saved.append(str(payload["channel"]))
        return {"ok": True, "saved": saved, "config": get_config(db)}

    mapping = [("wecom", ch.CH_WECOM), ("dingtalk", ch.CH_DINGTALK), ("smtp", ch.CH_EMAIL), ("email", ch.CH_EMAIL)]
    for key, channel in mapping:
        body = payload.get(key)
        if isinstance(body, dict):
            ch.save_config(db, channel, body, user_id)
            saved.append(channel)
    # 站内信：接收人策略/免打扰时段/推送规则存 inapp 行（不影响渠道启用状态）
    inapp_body = payload.get("inapp") if isinstance(payload.get("inapp"), dict) else None
    rules_body = payload.get("rules") if isinstance(payload.get("rules"), dict) else None
    if inapp_body is not None or rules_body is not None:
        merged: dict[str, Any] = {}
        if inapp_body is not None:
            merged.update(
                {k: v for k, v in inapp_body.items() if k in ("enabled", "audience", "quiet_hours", "default_channels")}
            )
        if rules_body is not None:
            merged["rules"] = rules_body
        if merged:
            ch.save_config(db, ch.CH_INAPP, merged, user_id)
            if ch.CH_INAPP not in saved:
                saved.append(ch.CH_INAPP)
    return {"ok": True, "saved": saved, "config": get_config(db)}


def test_config(db: Session, *, channel: str = "inapp", target: str | None = None, user_id: int | None = None) -> dict[str, Any]:
    """发送测试消息。失败返回 `{ok:false, message}`（HTTP 200），不抛异常。"""
    if channel not in ch.CHANNELS:
        return {"ok": False, "channel": channel, "message": f"未知渠道：{channel}"}
    if channel == ch.CH_EMAIL and not target:
        # 未指定收件人时用配置的默认收件人/发件人
        cfg = ch.load_configs(db).get(ch.CH_EMAIL)
        default_to = (cfg.config.get("default_to") if cfg else None) or []
        if isinstance(default_to, str):
            default_to = [default_to]
        mail_from = (cfg.config.get("mail_from") if cfg else None) or ""
        target = (default_to[0] if default_to else None) or mail_from or None
    if channel == ch.CH_WECOM or channel == ch.CH_DINGTALK:
        target = None  # 群机器人测试消息不接受备注参数
    try:
        result = ch.test_channel(db, channel, user_id=user_id, to=target)
    except Exception as exc:  # noqa: BLE001
        logger.warning("通知渠道测试异常：%s", type(exc).__name__)
        return {"ok": False, "channel": channel, "message": f"发送失败：{type(exc).__name__}"}
    result.setdefault("channel", channel)
    return result


def config_snapshot(db: Session) -> dict[str, Any]:
    """告警详情页"通知配置"快照（脱敏，永不抛异常）。"""
    return ch.snapshot(db)


# ------------------------------------------------------------------ 预警通知（供 evaluator 调用）
def _format_body(alert: Any, resource_name: str | None) -> str:
    sev = getattr(alert, "severity", None) or "P2"
    title = getattr(alert, "title", "") or ""
    lines = [f"**[{sev}] {title}**", ""]
    if resource_name:
        lines.append(f"> 资源：{resource_name}")
    lines.append(f"> 单号：{getattr(alert, 'alert_no', '')}")
    first = getattr(alert, "first_fired_at", None)
    if first is not None:
        lines.append(f"> 首次发生：{as_iso(first)}")
    message = getattr(alert, "message", None)
    if message:
        lines += ["", str(message)[:800]]
    return "\n".join(lines)


def send_alert_notify(
    db: Session,
    alert: Any,
    *,
    channels: list[str] | None = None,
    recipient_ids: list[int] | None = None,
    resource_name: str | None = None,
    link: str | None = None,
    title_prefix: str = "",
) -> dict[str, Any]:
    """发送一条预警通知（多渠道）。**永不抛异常**，返回各渠道结果。"""
    try:
        sev = getattr(alert, "severity", "P2")
        title = f"{title_prefix}[{sev}] {getattr(alert, 'title', '')}"
        msg = ch.NotifyMessage(
            title=title[:250],
            content=_format_body(alert, resource_name),
            level="danger" if sev == "P1" else ("warning" if sev == "P2" else "info"),
            link=link,
            biz_type=BIZ_ALERT,
            biz_id=int(getattr(alert, "id", 0) or 0),
            recipients=ch.recipients_of(db, recipient_ids),
        )
        selected = [c for c in (channels or [ch.CH_INAPP]) if c in ch.CHANNELS]
        if ch.CH_INAPP not in selected:
            selected.insert(0, ch.CH_INAPP)
        results = ch.send(db, selected, msg)
        try:
            from app.modules.alert.models import AlertEvent

            db.add(
                AlertEvent(
                    alert_id=int(getattr(alert, "id", 0) or 0),
                    action="notify",
                    operator_id=None,
                    content="；".join(f"{k}:{v.get('status')}" for k, v in results.items())[:2000],
                )
            )
            db.flush()
        except Exception:  # noqa: BLE001
            pass
        return results
    except Exception as exc:  # noqa: BLE001 - 通知失败绝不影响预警落库
        logger.warning("预警通知发送失败（alert=%s）：%s", getattr(alert, "id", None), type(exc).__name__)
        return {"inapp": {"status": "failed", "error": type(exc).__name__}}


def is_quiet_now(db: Session, now: datetime | None = None) -> bool:
    """当前是否处于站内信免打扰时段（`quiet_hours=["22:00","08:00"]`，支持跨天）。"""
    try:
        cfg = ch.load_configs(db).get(ch.CH_INAPP)
        window = (cfg.config.get("quiet_hours") if cfg else None) or []
        if not isinstance(window, (list, tuple)) or len(window) != 2:
            return False
        from app.core.timeutil import to_local

        current = to_local(now or now_utc()).strftime("%H:%M")
        start, end = str(window[0]), str(window[1])
        if start <= end:
            return start <= current < end
        return current >= start or current < end
    except Exception:  # noqa: BLE001
        return False
