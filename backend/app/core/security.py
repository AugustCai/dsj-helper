"""密码哈希、JWT、凭据加解密。"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from typing import Any

import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings
from app.core.errors import unauthorized


# ---------------------------------------------------------------- 密码
def hash_password(raw: str) -> str:
    return bcrypt.hashpw(raw.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")


def verify_password(raw: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(raw.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def gen_random_password(length: int = 14) -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#$"
    return "".join(secrets.choice(alphabet) for _ in range(length))


# ---------------------------------------------------------------- JWT
ALGORITHM = "HS256"


def create_token(subject: str, token_type: str, expires_seconds: int, **claims: Any) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        **claims,
        "sub": str(subject),
        "type": token_type,
        "iat": now,
        "exp": now + expires_seconds,
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str, expected_type: str | None = None) -> dict[str, Any]:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise unauthorized("登录已过期，请重新登录") from exc
    except jwt.InvalidTokenError as exc:
        raise unauthorized("无效的登录凭证") from exc
    if expected_type and payload.get("type") != expected_type:
        raise unauthorized("无效的登录凭证")
    return payload


def create_access_token(user_id: int, token_version: int = 0, **extra: Any) -> str:
    """签发 access 令牌。

    - `ver`：签发时的应用版本（`settings.APP_VERSION`）——版本更新后旧令牌整体失效；
    - `tv`：用户的令牌版本（`sys_user.token_version`）——管理员强制下线/重置密码/禁用时 +1。
    """
    extra.setdefault("ver", settings.APP_VERSION)
    extra.setdefault("tv", int(token_version or 0))
    return create_token(str(user_id), "access", settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60, **extra)


def create_refresh_token(user_id: int, jti: str | None = None, token_version: int = 0) -> tuple[str, str]:
    """返回 (token, jti)。jti 落库/缓存以支持吊销。同样携带 `ver` / `tv`。"""
    jti = jti or secrets.token_hex(16)
    return (
        create_token(
            str(user_id),
            "refresh",
            settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
            jti=jti,
            ver=settings.APP_VERSION,
            tv=int(token_version or 0),
        ),
        jti,
    )


# ---------------------------------------------------------------- 凭据加密（Fernet）
def _fernet() -> Fernet:
    key = hashlib.sha256(settings.MASTER_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(plain: str) -> bytes:
    return _fernet().encrypt(plain.encode("utf-8")) if plain else b""


def decrypt_secret(cipher: bytes | None) -> str:
    if not cipher:
        return ""
    try:
        return _fernet().decrypt(bytes(cipher)).decode("utf-8")
    except InvalidToken as exc:  # MASTER_KEY 变更后无法解密
        raise ValueError("凭据解密失败：MASTER_KEY 可能已变更") from exc


def mask_secret(value: str, keep: int = 3) -> str:
    if not value:
        return ""
    if len(value) <= keep * 2:
        return "***"
    return f"{value[:keep]}***{value[-keep:]}"


# ---------------------------------------------------------------- 分享令牌
def new_share_token() -> tuple[str, str]:
    """返回 (明文 token, sha256 摘要)。明文只返回给用户一次。"""
    token = secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode("utf-8")).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
