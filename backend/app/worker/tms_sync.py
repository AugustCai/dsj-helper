"""三方任务系统（TMS）自动同步与 outbox 重试线程（docs/34 §7.4）。

每 60s tick：
1. 投递/重试 outbox（`tms_sync.deliver_pending`，与自动同步开关无关）；
2. 到点（`tms_config.due`：interval 间隔 / daily 固定时刻）且拿到分布式锁时执行一次拉取（+ 可选回推）；
3. 心跳 `tms_sync`。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc

logger = get_logger(__name__)

INTERVAL = 60.0
LOCK_KEY = "dsj:tms_sync"


def tick(db: Any, *, now: datetime | None = None, use_lock: bool = True) -> dict[str, Any]:
    """执行一次 tick：outbox 投递 + 到点自动拉取。返回统计。"""
    from app.modules.task import tms_config, tms_sync as sync_service
    from app.worker import heartbeat, release_lock, try_lock

    now = now or now_utc()
    result: dict[str, Any] = {"outbox": {}, "auto": {"ran": False}}
    # 1) outbox 投递（顺带重试失败）
    try:
        result["outbox"] = sync_service.deliver_pending(db, limit=30)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("TMS outbox tick 失败：%s", exc)
    # 2) 自动同步到点判定
    try:
        cfg = tms_config.get_config(db)
        state = tms_config.get_state(db)
        if tms_config.due(now, cfg, state):
            locked = try_lock(db, LOCK_KEY, 5) if use_lock else True
            if locked:
                try:
                    stats = sync_service.pull(db, trigger="auto", operator_id=None, push=None)
                    db.commit()
                    slot = tms_config.current_slot(now, cfg)
                    tms_config.patch_state(db, last_run_at=now.isoformat(), last_slot=slot or state.get("last_slot"))
                    db.commit()
                    result["auto"] = {"ran": True, "ok": bool(stats.get("ok")), "stats": stats}
                finally:
                    if use_lock:
                        release_lock(db, LOCK_KEY)
            else:
                result["auto"] = {"ran": False, "reason": "lock held by another instance"}
    except Exception as exc:  # noqa: BLE001 - 单次失败不退出循环
        db.rollback()
        logger.exception("TMS 自动同步失败")
        result["auto"] = {"ran": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    try:
        heartbeat(db, "tms_sync", status="ok", detail={**result, "at": as_iso(now)})
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    return result


def run_forever(rt: Any = None, interval: float = INTERVAL) -> None:
    import time

    from app.db.session import SessionLocal
    from app.worker import runtime as _runtime

    rt = rt or _runtime
    logger.info("tms_sync 启动（instance=%s, interval=%ss）", getattr(rt, "instance", "-"), interval)
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            tick(db)
        except Exception:  # pragma: no cover
            logger.exception("tms_sync tick 异常")
            db.rollback()
        finally:
            db.close()
        time.sleep(min(interval, 2) if rt.stopping.is_set() else interval)
