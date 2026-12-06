"""通知渠道（docs/06 §5）。

渠道：
- `inapp`   站内信：落 `notify_log`（recipient_id 收件人，read_at 已读）
- `wecom`   企业微信群机器人 webhook（Markdown）
- `dingtalk` 钉钉群机器人 webhook（Markdown）
- `email`   SMTP 邮件（未配置则跳过）

**所有发送都 try/except**：失败只写 `notify_log.status=failed` + error（脱敏），
绝不影响预警/巡检主流程（`send()` 自身不抛异常）。

配置来源（优先级从高到低）：
1. `sys_notify_config` 表（由 `app/modules/notify/service.py` 维护，接口 `/system/notify-config`）
2. `settings.NOTIFY_*` 环境变量（app/core/config.py）
"""
from __future__ import annotations

import json
import smtplib
from dataclasses import dataclass, field
from datetime import datetime
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.cache import get_json, set_json
from app.core.errors import validation_error
from app.core.logging import get_logger
from app.core.security import encrypt_secret, mask_secret
from app.core.timeutil import as_iso, now_utc
from app.db.base import Base
from app.modules.alert.models import NotifyLog
from app.core.dbtypes import PK_TYPE

logger = get_logger(__name__)

CH_INAPP = "inapp"
CH_WECOM = "wecom"
CH_DINGTALK = "dingtalk"
CH_EMAIL = "email"
CHANNELS = [CH_INAPP, CH_WECOM, CH_DINGTALK, CH_EMAIL]
CHANNEL_LABELS = {"inapp": "站内信", "wecom": "企业微信", "dingtalk": "钉钉", "email": "邮件"}

CONFIG_CACHE_KEY = "notify:config"
CONFIG_TIMEOUT_SEC = 5
TRIAL_MODE_ERROR = "trial_mode"


# ------------------------------------------------------------------ 配置表
class SysNotifyConfig(Base):
    """通知渠道配置：每个渠道一行（inapp/wecom/dingtalk/email，按 `channel` 唯一）。

    `secret_json` 存加密后的凭据（webhook 地址 / SMTP 密码），接口永不回显明文。
    """

    __tablename__ = "sys_notify_config"

    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True, comment="主键")
    # 单行配置：4 个渠道各一行（inapp/wecom/dingtalk/email），unique 防重复
    channel: Mapped[str] = mapped_column(String(16), nullable=False, unique=True, comment="inapp/wecom/dingtalk/email")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否启用")
    config_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="非敏感配置（host/port/from/quiet_hours 等）"
    )
    secret_json: Mapped[str | None] = mapped_column(Text, nullable=True, comment="加密凭据（webhook/password）")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="更新人")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="更新时间(UTC)"
    )


@dataclass
class ChannelConfig:
    channel: str
    enabled: bool = True
    config: dict[str, Any] = field(default_factory=dict)
    secret: str = ""  # 解密后的 webhook / smtp password


@dataclass
class NotifyMessage:
    title: str
    content: str
    level: str = "warning"  # info/warning/danger
    link: str | None = None
    biz_type: str = "alert"
    biz_id: int = 0
    recipients: list[dict[str, Any]] = field(default_factory=list)  # [{id, name, email}]
    extra: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ 配置读写
def _defaults_from_settings() -> dict[str, ChannelConfig]:
    from app.core.config import settings

    out = {
        CH_INAPP: ChannelConfig(CH_INAPP, True, {}),
        CH_WECOM: ChannelConfig(CH_WECOM, bool(getattr(settings, "NOTIFY_WECOM_WEBHOOK", "")), {},
                                getattr(settings, "NOTIFY_WECOM_WEBHOOK", "") or ""),
        CH_DINGTALK: ChannelConfig(CH_DINGTALK, bool(getattr(settings, "NOTIFY_DINGTALK_WEBHOOK", "")), {},
                                   getattr(settings, "NOTIFY_DINGTALK_WEBHOOK", "") or ""),
        CH_EMAIL: ChannelConfig(
            CH_EMAIL,
            bool(getattr(settings, "NOTIFY_SMTP_HOST", "")),
            {
                "host": getattr(settings, "NOTIFY_SMTP_HOST", ""),
                "port": int(getattr(settings, "NOTIFY_SMTP_PORT", 25) or 25),
                "ssl": False,
                "user": getattr(settings, "NOTIFY_SMTP_USER", ""),
                "mail_from": getattr(settings, "NOTIFY_MAIL_FROM", "") or getattr(settings, "NOTIFY_SMTP_USER", ""),
            },
            getattr(settings, "NOTIFY_SMTP_PASSWORD", "") or "",
        ),
    }
    return out


def ensure_rows(db: Session) -> list[SysNotifyConfig]:
    """确保 4 个渠道各有一行配置（首次访问时用环境变量初始化）。"""
    rows = list(db.execute(select(SysNotifyConfig)).scalars().all())
    have = {r.channel for r in rows}
    defaults = _defaults_from_settings()
    created = False
    for ch in CHANNELS:
        if ch in have:
            continue
        d = defaults[ch]
        secret = encrypt_secret(d.secret).decode("utf-8") if d.secret else None
        row = SysNotifyConfig(channel=ch, enabled=d.enabled, config_json=d.config, secret_json=secret)
        db.add(row)
        rows.append(row)
        created = True
    if created:
        db.flush()
    return sorted(rows, key=lambda r: CHANNELS.index(r.channel) if r.channel in CHANNELS else 99)


def load_configs(db: Session, use_cache: bool = True) -> dict[str, ChannelConfig]:
    """读取渠道配置；结果缓存 60s（Redis 不可用时自动跳过）。"""
    if use_cache:
        cached = get_json(CONFIG_CACHE_KEY)
        if isinstance(cached, dict):
            return {
                k: ChannelConfig(k, bool(v.get("enabled", True)), v.get("config") or {}, v.get("secret") or "")
                for k, v in cached.items()
            }
    from app.core.security import decrypt_secret

    try:
        rows = ensure_rows(db)
    except Exception:  # noqa: BLE001 - 表不存在等情况：退回环境变量
        return _defaults_from_settings()
    out: dict[str, ChannelConfig] = {}
    for row in rows:
        secret = ""
        if row.secret_json:
            try:
                secret = decrypt_secret(row.secret_json.encode("utf-8"))
            except Exception:  # noqa: BLE001
                secret = ""
        out[row.channel] = ChannelConfig(row.channel, bool(row.enabled), dict(row.config_json or {}), secret)
    try:
        set_json(
            CONFIG_CACHE_KEY,
            {k: {"enabled": v.enabled, "config": v.config, "secret": v.secret} for k, v in out.items()},
            ttl=60,
        )
    except Exception:  # noqa: BLE001
        pass
    return out


def invalidate_config_cache() -> None:
    try:
        from app.core.cache import delete

        delete(CONFIG_CACHE_KEY)
    except Exception:  # noqa: BLE001
        pass


def config_public(db: Session) -> dict[str, Any]:
    """接口返回：脱敏后的渠道配置（**永不回显 webhook/SMTP 密码明文**）。"""
    rows = ensure_rows(db)
    by_ch = {r.channel: r for r in rows}
    from app.core.security import decrypt_secret

    items = []
    for ch in CHANNELS:
        row = by_ch.get(ch)
        cfg = dict(row.config_json or {}) if row else {}
        secret = ""
        if row and row.secret_json:
            try:
                secret = decrypt_secret(row.secret_json.encode("utf-8"))
            except Exception:  # noqa: BLE001
                secret = ""
        if ch in (CH_WECOM, CH_DINGTALK):
            cfg["webhook_masked"] = mask_secret(secret, keep=12) if secret else ""
            cfg["webhook_configured"] = bool(secret)
            cfg["webhook"] = ""  # 前端输入框留空 = 不修改
        if ch == CH_EMAIL:
            cfg.setdefault("username", cfg.get("user") or "")
            cfg.setdefault("from_address", cfg.get("mail_from") or "")
            cfg["user"] = cfg.get("username") or ""
            cfg["password_masked"] = mask_secret(secret, keep=1) if secret else ""
            cfg["password_set"] = bool(secret)
            cfg["configured"] = bool(cfg.get("host"))
        items.append(
            {
                "channel": ch,
                "label": CHANNEL_LABELS[ch],
                "enabled": bool(row.enabled) if row else False,
                "config": cfg,
                "configured": bool(secret or cfg.get("host")) or ch == CH_INAPP,
                "updated_at": as_iso(row.updated_at) if row and row.updated_at else None,
            }
        )
    inapp_cfg = dict(by_ch.get(CH_INAPP).config_json or {}) if by_ch.get(CH_INAPP) else {}
    return {
        "items": items,
        "channels": [{"value": c, "label": CHANNEL_LABELS[c]} for c in CHANNELS],
        "quiet_hours": inapp_cfg.get("quiet_hours"),
        "default_channels": inapp_cfg.get("default_channels"),
        "audience": inapp_cfg.get("audience"),
        "rules": inapp_cfg.get("rules"),
    }


def save_config(db: Session, channel: str, payload: dict[str, Any], user_id: int | None = None) -> dict[str, Any]:
    """保存单渠道配置。`webhook`/`password` 等敏感值加密存储；传入空串表示清空，不传表示不变。"""
    if channel not in CHANNELS:
        raise validation_error(f"未知通知渠道：{channel}")
    payload = normalize_payload(channel, payload)
    rows = ensure_rows(db)
    row = next((r for r in rows if r.channel == channel), None)
    if row is None:
        row = SysNotifyConfig(channel=channel, enabled=True, config_json={})
        db.add(row)
        db.flush()
    cfg = dict(row.config_json or {})
    sensitive_keys = ["webhook", "smtp_password", "password", "password_set", "secret"]
    if "config" in payload and isinstance(payload["config"], dict):
        cfg.update({k: v for k, v in payload["config"].items() if k not in sensitive_keys})
    for key in sensitive_keys:
        cfg.pop(key, None)
    if "enabled" in payload and payload["enabled"] is not None:
        row.enabled = bool(payload["enabled"])
    if "webhook" in payload and payload["webhook"] is not None:
        value = str(payload["webhook"]).strip()
        if value:
            _validate_webhook(value)
            row.secret_json = encrypt_secret(value).decode("utf-8")
        else:
            row.secret_json = None
    if "password" in payload and payload["password"] is not None:
        value = str(payload["password"])
        row.secret_json = encrypt_secret(value).decode("utf-8") if value else None
    if channel == CH_EMAIL:
        port = cfg.get("port")
        if port is not None:
            try:
                cfg["port"] = int(port)
            except (TypeError, ValueError) as exc:
                raise validation_error("SMTP 端口必须是数字") from exc
        # 前端字段名兼容：username ↔ user，from_address ↔ mail_from
        cfg["user"] = cfg.get("username") or cfg.get("user") or ""
    row.config_json = cfg
    row.updated_by = user_id
    row.updated_at = now_utc()
    db.flush()
    invalidate_config_cache()
    return {"channel": channel, "saved": True}


# 前端 `NotifyView.vue` 的字段名 → 本模块内部字段（兼容两套命名，接口对两者都接受）
_KEY_ALIASES: dict[str, str] = {
    "from_address": "mail_from",
    "from_name": "mail_from_name",
    "encryption": "encryption",
    "at_mobiles": "at_mobiles",
    "mention_mobiles": "mention_mobiles",
    "at_all": "at_all",
    "mention_all": "mention_all",
}


def normalize_payload(channel: str, payload: dict[str, Any]) -> dict[str, Any]:
    """把前端的嵌套/扁平 payload 归一为 `{enabled, webhook, password, config}`。

    - 已是内部结构 → 原样返回；
    - 前端结构（按渠道对象 + 可能额外包了一层 `{wecom:{...}}`）→ 展开。
    """
    payload = dict(payload or {})
    if channel in payload and isinstance(payload[channel], dict):
        payload = dict(payload[channel])
    elif channel == CH_EMAIL and isinstance(payload.get("smtp"), dict):
        payload = dict(payload["smtp"])
    elif channel == CH_WECOM and isinstance(payload.get("wecom"), dict):
        payload = dict(payload["wecom"])
    elif channel == CH_DINGTALK and isinstance(payload.get("dingtalk"), dict):
        payload = dict(payload["dingtalk"])
    payload.pop("secret", None)  # 加签密钥 V1 不实现，忽略（不报错）
    config = dict(payload.get("config") or {}) if isinstance(payload.get("config"), dict) else {}
    for key, value in payload.items():
        if key in ("enabled", "webhook", "password", "config"):
            continue
        if key in ("password_set", "webhook_configured", "webhook_masked", "password_masked"):
            continue
        config[_KEY_ALIASES.get(key, key)] = value
    out: dict[str, Any] = {"config": config}
    if "enabled" in payload:
        out["enabled"] = bool(payload["enabled"])
    if "webhook" in payload:
        out["webhook"] = payload["webhook"]
    if "password" in payload:
        out["password"] = payload["password"]
    elif channel == CH_EMAIL and payload.get("smtp_password") is not None:
        out["password"] = payload.get("smtp_password")
    return out


def snapshot(db: Session) -> dict[str, Any]:
    """告警详情里的"通知配置快照"（脱敏；表不存在时返回默认值，绝不抛异常）。"""
    try:
        return config_public(db)
    except Exception:  # noqa: BLE001
        try:
            return {
                "items": [
                    {"channel": ch, "label": CHANNEL_LABELS[ch], "enabled": cfg.enabled, "config": cfg.config}
                    for ch, cfg in _defaults_from_settings().items()
                ]
            }
        except Exception:  # noqa: BLE001
            return {"items": []}


def recipients_of(db: Session, user_ids: list[int] | None = None) -> list[dict[str, Any]]:
    """把 user id 展开为通知接收人 `[{id, name, email}]`（查不到用户时按 id 占位）。"""
    ids = [int(u) for u in (user_ids or []) if u]
    if not ids:
        return []
    out: dict[int, dict[str, Any]] = {u: {"id": u, "name": None, "email": None} for u in ids}
    try:
        from app.modules.user.models import SysUser

        rows = db.execute(select(SysUser.id, SysUser.display_name, SysUser.email).where(SysUser.id.in_(ids))).all()
        for uid, name, email in rows:
            out[int(uid)] = {"id": int(uid), "name": name, "email": email}
    except Exception:  # noqa: BLE001 - user 模块未就绪时退化为 id 占位
        pass
    return list(out.values())


def _validate_webhook(url: str) -> None:
    if not (url.startswith("https://") or url.startswith("http://")):
        raise validation_error("webhook 必须是 http(s) 地址")
    if any(x in url.lower() for x in ("javascript:", "<script", "\n", "\r")):
        raise validation_error("webhook 地址包含非法字符")
    if len(url) > 1024:
        raise validation_error("webhook 地址过长")


# ------------------------------------------------------------------ 发送
def _log(
    db: Session | None,
    msg: NotifyMessage,
    channel: str,
    status: str,
    *,
    recipient_id: int | None = None,
    target: str | None = None,
    error: str | None = None,
) -> None:
    if db is None:
        return
    try:
        db.add(
            NotifyLog(
                biz_type=msg.biz_type,
                biz_id=int(msg.biz_id or 0),
                channel=channel,
                recipient_id=recipient_id,
                target=(target or "")[:255] or None,
                status=status,
                error=(error or "")[:512] or None,
                title=(msg.title or "")[:255],
                content=msg.content,
                link=msg.link,
                level=msg.level,
                read_at=None if status == "sent" and channel == CH_INAPP else None,
            )
        )
        db.flush()
    except Exception as exc:  # noqa: BLE001 - 记录失败也不能影响主流程
        logger.warning("notify_log 写入失败：%s", type(exc).__name__)


def send(
    db: Session | None,
    channels: list[str],
    msg: NotifyMessage,
    *,
    configs: dict[str, ChannelConfig] | None = None,
) -> dict[str, Any]:
    """向指定渠道发送通知。**永不抛异常**；返回各渠道结果摘要。

    - **试运行模式（docs/06 §9）：全渠道静默**，每个渠道只写一条
      `notify_log(status='skipped', error='trial_mode')`，不发任何外发（含站内信）；
    - 站内信必须配置了接收人（`msg.recipients`），每人一条 notify_log；
    - webhook/邮件失败只记 failed，不影响其它渠道。
    """
    configs = configs or (_defaults_from_settings() if db is None else load_configs(db))
    if trial_silenced(db):
        return _send_trial_silenced(db, channels, msg)
    results: dict[str, Any] = {}
    for ch in channels or [CH_INAPP]:
        if ch not in CHANNELS:
            results[ch] = {"status": "skipped", "error": "未知渠道"}
            continue
        cfg = configs.get(ch) or ChannelConfig(ch, False)
        try:
            if not cfg.enabled:
                results[ch] = {"status": "skipped", "error": "渠道未启用"}
                _log(db, msg, ch, "skipped", error="渠道未启用")
                continue
            if ch == CH_INAPP:
                results[ch] = _send_inapp(db, msg)
            elif ch in (CH_WECOM, CH_DINGTALK):
                results[ch] = _send_webhook(db, ch, cfg, msg)
            elif ch == CH_EMAIL:
                results[ch] = _send_email(db, cfg, msg)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            logger.warning("通知渠道 %s 发送异常：%s", ch, err)
            results[ch] = {"status": "failed", "error": err[:512]}
            _log(db, msg, ch, "failed", error=err)
    return results


def _send_inapp(db: Session | None, msg: NotifyMessage) -> dict[str, Any]:
    if db is None:
        return {"status": "skipped", "error": "无 DB 会话"}
    if trial_silenced(db):
        return _send_trial_silenced(db, [CH_INAPP], msg).get(CH_INAPP, {"status": "skipped", "error": "trial_mode"})
    if not msg.recipients:
        _log(db, msg, CH_INAPP, "skipped", error="无接收人")
        return {"status": "skipped", "error": "无接收人"}
    sent = 0
    for r in msg.recipients:
        rid = r.get("id")
        if not rid:
            continue
        _log(db, msg, CH_INAPP, "sent", recipient_id=int(rid))
        sent += 1
    return {"status": "sent" if sent else "skipped", "count": sent}


# ------------------------------------------------------------------ 试运行静默（docs/06 §9）
def trial_silenced(db: Session | None) -> bool:
    """试运行模式是否生效（延迟导入避免与 service 循环依赖；判定异常时不静默，保证不漏报）。"""
    if db is None:
        return False
    try:
        from app.modules.notify import service as notify_service

        fn = getattr(notify_service, "trial_active", None)
        return bool(fn(db)) if fn is not None else False
    except Exception:  # noqa: BLE001
        return False


def _send_trial_silenced(db: Session | None, channels: list[str], msg: NotifyMessage) -> dict[str, Any]:
    """试运行：所有渠道一律不发，只落 `notify_log(status='skipped', error='trial_mode')` 留痕。"""
    results: dict[str, Any] = {}
    for ch in channels or [CH_INAPP]:
        results[ch] = {"status": "skipped", "error": TRIAL_MODE_ERROR}
        try:
            if ch == CH_INAPP and msg.recipients:
                for r in msg.recipients:
                    if r.get("id"):
                        _log(db, msg, CH_INAPP, "skipped", recipient_id=int(r["id"]), error=TRIAL_MODE_ERROR)
            else:
                _log(db, msg, ch, "skipped", error=TRIAL_MODE_ERROR)
        except Exception as exc:  # noqa: BLE001
            logger.warning("试运行留痕失败：%s", type(exc).__name__)
    return results



def _format_markdown(msg: NotifyMessage) -> str:
    lines = [f"### {msg.title}", "", msg.content or ""]
    if msg.link:
        lines += ["", f"[查看详情]({msg.link})"]
    return "\n".join(lines)


def _dingtalk_signed_url(url: str, secret: str) -> str:
    """钉钉机器人"加签"模式：`access_token` 已嵌入 url，这里追加 timestamp + sign。"""
    import base64
    import hashlib
    import hmac
    import time
    import urllib.parse

    timestamp = str(round(time.time() * 1000))
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}timestamp={timestamp}&sign={sign}"


def _webhook_payload(channel: str, cfg: ChannelConfig, msg: NotifyMessage) -> dict[str, Any]:
    text = _format_markdown(msg)
    mobiles = [str(m) for m in (cfg.config.get("at_mobiles") or cfg.config.get("mention_mobiles") or []) if m]
    if channel == CH_WECOM:
        return {"msgtype": "markdown", "markdown": {"content": text}}
    # 钉钉：markdown 消息（必须含安全设置的关键字，否则会被拦截）
    keyword = str(cfg.config.get("keyword") or "")
    title = msg.title if not keyword or keyword in msg.title else f"{keyword} {msg.title}"
    payload: dict[str, Any] = {"msgtype": "markdown", "markdown": {"title": title, "text": text}}
    if mobiles or cfg.config.get("at_all"):
        payload["at"] = {"atMobiles": mobiles, "isAtAll": bool(cfg.config.get("at_all"))}
    return payload


def _send_webhook(db: Session | None, channel: str, cfg: ChannelConfig, msg: NotifyMessage) -> dict[str, Any]:
    secret = cfg.secret or cfg.config.get("webhook")
    if not secret:
        _log(db, msg, channel, "skipped", error="未配置 webhook")
        return {"status": "skipped", "error": "未配置 webhook"}
    payload = _webhook_payload(channel, cfg, msg)
    url = secret
    if channel == CH_DINGTALK and cfg.config.get("sign_secret"):
        url = _dingtalk_signed_url(secret, str(cfg.config.get("sign_secret")))
    try:
        import httpx

        t0 = now_utc()
        with httpx.Client(timeout=CONFIG_TIMEOUT_SEC) as client:
            resp = client.post(url, json=payload)
        latency = int((now_utc() - t0).total_seconds() * 1000)
        body: Any = {}
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001
            body = {"text": resp.text[:200]}
        if resp.status_code >= 400:
            _log(db, msg, channel, "failed", target=_mask_url(secret), error=f"HTTP {resp.status_code}: {resp.text[:200]}")
            return {"status": "failed", "error": f"HTTP {resp.status_code}"}
        errcode = body.get("errcode") if isinstance(body, dict) else None
        if errcode not in (None, 0):
            err = f"errcode={errcode} errmsg={body.get('errmsg')}"
            _log(db, msg, channel, "failed", target=_mask_url(secret), error=err)
            return {"status": "failed", "error": err}
        _log(db, msg, channel, "sent", target=_mask_url(secret))
        return {"status": "sent", "latency_ms": latency}
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        _log(db, msg, channel, "failed", target=_mask_url(secret), error=err)
        return {"status": "failed", "error": err[:512]}


def _mask_url(url: str) -> str:
    if not url:
        return ""
    try:
        parts = url.split("key=")
        if len(parts) == 2:
            return parts[0] + "key=***"
        return url[:60] + ("..." if len(url) > 60 else "")
    except Exception:  # noqa: BLE001
        return "***"


def _send_email(db: Session | None, cfg: ChannelConfig, msg: NotifyMessage) -> dict[str, Any]:
    host = cfg.config.get("host")
    if not host:
        _log(db, msg, CH_EMAIL, "skipped", error="未配置 SMTP")
        return {"status": "skipped", "error": "未配置 SMTP"}
    to_list = [r.get("email") for r in msg.recipients if r.get("email")]
    if not to_list:
        _log(db, msg, CH_EMAIL, "skipped", error="接收人无邮箱")
        return {"status": "skipped", "error": "接收人无邮箱"}
    port = int(cfg.config.get("port") or 25)
    user = cfg.config.get("user") or ""
    password = cfg.secret or ""
    mail_from = cfg.config.get("mail_from") or user or "noreply@localhost"
    use_ssl = bool(cfg.config.get("ssl", False))
    use_tls = bool(cfg.config.get("starttls", False))
    html = f"<h3>{_escape(msg.title)}</h3><p>{_escape(msg.content).replace(chr(10), '<br/>')}</p>"
    if msg.link:
        html += f'<p><a href="{_escape(msg.link)}">查看详情</a></p>'
    body = MIMEText(html, "html", "utf-8")
    body["Subject"] = Header(msg.title, "utf-8")
    body["From"] = formataddr((str(Header("DSJ 运维平台", "utf-8")), mail_from))
    body["To"] = ", ".join(to_list)
    try:
        cls = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
        with cls(host, port, timeout=CONFIG_TIMEOUT_SEC) as smtp:
            if use_tls and not use_ssl:
                smtp.starttls()
            if user:
                try:
                    smtp.login(user, password)
                except smtplib.SMTPAuthenticationError as exc:
                    err = "SMTP 认证失败"
                    _log(db, msg, CH_EMAIL, "failed", target=",".join(to_list), error=err)
                    return {"status": "failed", "error": err}
            smtp.sendmail(mail_from, to_list, body.as_string())
        _log(db, msg, CH_EMAIL, "sent", target=",".join(to_list))
        return {"status": "sent", "count": len(to_list)}
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        _log(db, msg, CH_EMAIL, "failed", target=",".join(to_list), error=err)
        return {"status": "failed", "error": err[:512]}


def _escape(text: str | None) -> str:
    s = str(text or "")
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def test_channel(db: Session, channel: str, user_id: int | None = None, to: str | None = None) -> dict[str, Any]:
    """配置页"测试"按钮：发一条测试消息到指定渠道。

    返回统一结构 `{ok, channel, message, result}`：失败时 `ok=False` 且 `message` 给出原因
    （接口层据此返回 200 + ok:false，前端展示原因，不抛 500）。
    """
    if channel not in CHANNELS:
        return {"ok": False, "channel": channel, "message": f"未知渠道：{channel}", "result": {"status": "failed"}}
    msg = NotifyMessage(
        title="[测试] DSJ 运维平台通知配置",
        content=f"这是一条测试消息（渠道：{CHANNEL_LABELS.get(channel, channel)}），收到即说明配置正确。",
        level="info",
        biz_type="system",
        biz_id=int(user_id or 0),
        recipients=[],
    )
    try:
        if channel == CH_INAPP:
            msg.recipients = [{"id": int(user_id or 0), "name": "测试"}] if user_id else []
            result = send(db, [CH_INAPP], msg).get(CH_INAPP, {"status": "skipped"})
        elif channel == CH_EMAIL and to:
            msg.recipients = [{"id": 0, "email": to}]
            result = _send_email(db, load_configs(db).get(CH_EMAIL) or ChannelConfig(CH_EMAIL), msg)
        else:
            result = send(db, [channel], msg).get(channel, {"status": "skipped"})
    except Exception as exc:  # noqa: BLE001 - 测试接口绝不应 500
        logger.warning("通知测试异常（渠道 %s）：%s", channel, type(exc).__name__)
        result = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:512]}
    ok = str(result.get("status") or "").lower() in ("sent", "success", "ok")
    if ok:
        message = "测试消息已发送"
    elif result.get("status") == "skipped":
        message = f"未发送：{result.get('error') or '渠道未启用或未配置'}"
    else:
        message = f"发送失败：{result.get('error') or '未知错误'}"
        ok = False
    return {"ok": ok, "channel": channel, "message": message, "result": result}


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() in ("1", "true", "yes", "on")


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)
