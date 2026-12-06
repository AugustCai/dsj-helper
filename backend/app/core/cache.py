"""Redis 缓存封装（可选）。Redis 不可用时全部降级为进程内 TTL 缓存。"""
from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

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


_mem_locks: dict[str, float] = {}


@contextmanager
def mutex(key: str, ttl: int = 15, timeout: float = 5.0, poll: float = 0.05) -> Iterator[bool]:
    """跨进程互斥锁（乐观 SetNX，Redis 优先，自动降级进程内）。

    用于「先查后写」类业务校验的串行化，例如请假重叠检查：并发两次提交时，
    两个请求都查不到重叠记录、双双插入成功，产生重复数据。

    yield 的布尔值表示**是否成功拿到锁**：
    - True：进入临界区，退出时自动释放；
    - False：在 `timeout` 内没抢到（说明另一个请求正在处理同一业务），
      调用方应据此返回 409/稍后重试，**不要**继续写库。

    :param ttl: 锁的自动过期时间（秒），防止进程崩溃导致死锁；
    :param timeout: 最长等待时间（秒）；
    :param poll: 重试间隔（秒）。
    """
    token = f"{os.getpid()}-{threading.get_ident()}-{time.time()}"
    redis_key = _key(key)
    deadline = time.time() + timeout
    acquired = False
    c = _client()

    while True:
        if c is not None:
            try:
                acquired = bool(c.set(redis_key, token, nx=True, ex=ttl))
            except Exception:  # pragma: no cover - Redis 抖动时降级
                c = None
                acquired = False
        if c is None:
            # 进程内降级
            now = time.time()
            with _mem_lock:
                held_until = _mem_locks.get(key, 0)
                if held_until < now:
                    _mem_locks[key] = now + ttl
                    acquired = True
                else:
                    acquired = False
        if acquired or time.time() >= deadline:
            break
        time.sleep(poll)

    try:
        yield acquired
    finally:
        if acquired:
            if c is not None:
                try:
                    # 只删自己的锁（Lua 保证原子），避免误删他人的
                    c.eval(
                        "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
                        1,
                        redis_key,
                        token,
                    )
                except Exception:  # pragma: no cover
                    pass
            with _mem_lock:
                _mem_locks.pop(key, None)
