"""Redis 缓存封装（可选）。Redis 不可用时全部降级为进程内 TTL 缓存。"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_mem: dict[str, tuple[float, Any]] = {}
_mem_lock = threading.Lock()
_redis_client = None
_redis_checked = False


def _client():
    global _redis_client, _redis_checked
    if _redis_checked:
        return _redis_client
    _redis_checked = True
    if not settings.REDIS_URL:
        return None
    try:
        import redis

        c = redis.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=1, decode_responses=True)
        c.ping()
        _redis_client = c
        logger.info("redis connected: %s", settings.REDIS_URL)
    except Exception as exc:  # pragma: no cover - 依赖外部
        logger.warning("redis unavailable, fallback to in-process cache: %s", exc)
        _redis_client = None
    return _redis_client


def _key(key: str) -> str:
    return f"{settings.REDIS_KEY_PREFIX}{key}"


def get_json(key: str) -> Any | None:
    c = _client()
    if c is not None:
        try:
            raw = c.get(_key(key))
            return json.loads(raw) if raw else None
        except Exception:  # pragma: no cover
            pass
    with _mem_lock:
        item = _mem.get(key)
        if item and item[0] > time.time():
            return item[1]
        _mem.pop(key, None)
    return None


def set_json(key: str, value: Any, ttl: int = 60) -> None:
    c = _client()
    if c is not None:
        try:
            c.setex(_key(key), ttl, json.dumps(value, ensure_ascii=False, default=str))
            return
        except Exception:  # pragma: no cover
            pass
    with _mem_lock:
        _mem[key] = (time.time() + ttl, value)


def delete(key: str) -> None:
    c = _client()
    if c is not None:
        try:
            c.delete(_key(key))
        except Exception:  # pragma: no cover
            pass
    with _mem_lock:
        _mem.pop(key, None)


def incr_window(key: str, window_sec: int) -> int:
    """滑窗计数（限流用）：返回窗口内次数。"""
    c = _client()
    if c is not None:
        try:
            k = _key(key)
            pipe = c.pipeline()
            pipe.incr(k)
            pipe.expire(k, window_sec, nx=True)
            n, _ = pipe.execute()
            return int(n)
        except Exception:  # pragma: no cover
            pass
    now = time.time()
    with _mem_lock:
        ts, cnt = _mem.get(key, (now + window_sec, 0))
        if ts < now:
            ts, cnt = now + window_sec, 0
        _mem[key] = (ts, cnt + 1)
        return cnt + 1


def healthy() -> str:
    if not settings.REDIS_URL:
        return "disabled"
    return "ok" if _client() is not None else "degraded"
