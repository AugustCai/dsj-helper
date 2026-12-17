"""任务超期自动催办（每天 08:00，Asia/Shanghai）。

- worker 线程每 60 秒 tick 一次：本地时间过 08:00 且**当天还没跑过**才执行
  `urge.auto_urge_tick()` 扫描超期任务并催办；
- 级联幂等：`task_urge_log` 唯一键 `(task_id, urge_date)`（手动催办与自动催办共用），
  多实例 / 重启 / 手动当天已催办都不会重复通知；
- 08:00 时 worker 不在线：当天启动后会补跑一次；**不补历史日期**（避免集中轰炸）；
- 试运行模式沿用 `send_inapp` 的静默行为（`status='skipped'`），但仍写催办记录，
  避免关闭试运行后集中补发；
- 单条任务失败不影响其它任务；出现失败时下个 tick 重试（仅重试当天还没占位的任务）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.core.timeutil import local_date_of, now_utc, to_local

logger = get_logger(__name__)

URGE_HOUR = 8
INTERVAL = 60.0
_STATE: dict[str, Any] = {}


def should_run(now: datetime, state: dict[str, Any] | None = None) -> bool:
    """当前是否该执行自动催办：本地时间 >= 08:00 且当天还没执行过。"""
    state = _STATE if state is None else state
    local_now = to_local(now)
    if local_now.hour < URGE_HOUR:
        return False
    return state.get("last_date") != local_now.date()


def tick(db: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """执行一次超期扫描 + 自动催办 + 心跳。返回 `{scanned, urged, notified, ...}`。"""
    from app.modules.task.urge import auto_urge_tick

    now = now or now_utc()
    result = auto_urge_tick(db, now=now)
    try:
        from app.worker import heartbeat

        heartbeat(db, "task_urge", status="ok" if not result.get("errors") else "degraded", detail=result)
    except Exception:  # noqa: BLE001 - 心跳失败不影响催办
        pass
    return result


def run_forever(rt: Any = None, interval: float = INTERVAL) -> None:
    """线程目标：每 `interval` 秒检查一次，每天 08:00 后执行一次（按业务日去重）。"""
    from app.db.session import SessionLocal
    from app.worker import runtime as _runtime

    rt = rt or _runtime
    state = _STATE
    logger.info("task_urge 启动（instance=%s, interval=%ss, 每日 %02d:00）", getattr(rt, "instance", "-"), interval, URGE_HOUR)
    while not rt.stopping.is_set():
        now = now_utc()
        if should_run(now, state):
            db = SessionLocal()
            try:
                stats = tick(db, now=now)
                db.commit()
                try:
                    rt.stats["task_urge"] = stats
                except Exception:  # noqa: BLE001
                    pass
                if not stats.get("errors"):
                    state["last_date"] = local_date_of(now)
                if stats.get("urged") or stats.get("errors"):
                    logger.info(
                        "任务超期自动催办：扫描 %s / 催办 %s / 通知 %s 人 / 今日已催办跳过 %s / 无可通知对象 %s / 失败 %s",
                        stats.get("scanned"),
                        stats.get("urged"),
                        stats.get("notified"),
                        stats.get("skipped_today"),
                        stats.get("skipped_no_recipient"),
                        stats.get("errors"),
                    )
            except Exception:  # noqa: BLE001 - 循环体吞异常，等待下个 tick 重试
                db.rollback()
                logger.exception("task_urge 周期失败")
            finally:
                db.close()
        if rt.stopping.wait(interval):
            break
    logger.info("task_urge 已停止")
