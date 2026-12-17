"""后台 worker 公共设施（docs/05 §4~§7、docs/06 §3）。

- `runtime`      进程级上下文：实例 id、线程池、停止信号、心跳
- `scheduler`    调度 tick：到期计划 → 建 inspect_job → 推进 next_run_at（MySQL `GET_LOCK` 防多实例）
- `runner`       采集执行：claim_jobs → 线程池执行 adapter.probe → 落库 → 失败分类/退避
- `evaluator`    预警评估：日指标 → 规则 → engine → 去重落库 → 通知
- `retention`    数据清理：inspect_job / notify_log / alert 归档
- `importer`     异步导入：消费 `import_job` 队列（500MB 台账，全局并发 1，见 docs/10 §14）
- `task_reminder` 运维任务超期兜底：`resolved` 超 N 天未确认 → 通知组长/管理员（docs/18 §4.8）
- `task_urge`     任务超期自动催办：每天 08:00 通知处理人/协作人/未完成步骤实施人（每任务每日 1 次）

启动：`python -m app.worker`（见 `__main__.py`）。

**设计原则**：
- 所有循环体都**吞异常并记录**，单条数据失败不影响整个 worker；
- 没有真实源库时也能正常运行（采集失败只写 `inspect_job.error_type` + 降级日志）；
- SQLite（测试）与 MySQL（生产）都可用，MySQL 专有能力（`GET_LOCK` / `SKIP LOCKED`）运行时探测。
"""
from __future__ import annotations

import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.core.timeutil import now_utc

logger = get_logger(__name__)

__all__ = ["WorkerRuntime", "runtime", "instance_id", "heartbeat", "try_lock", "run_threads"]


def instance_id() -> str:
    """实例标识 `host:pid`（写入 inspect_job.worker_id / sys_heartbeat.instance）。"""
    try:
        host = socket.gethostname()[:40]
    except Exception:  # noqa: BLE001
        host = "unknown"
    return f"{host}:{os.getpid()}"[:64]


class WorkerRuntime:
    """worker 进程级运行时（测试中可替换为无 sleep 的假实例）。"""

    def __init__(self) -> None:
        self.instance = instance_id()
        self.started_at = now_utc()
        self.stopping = threading.Event()
        self.tick_seconds = max(1, int(getattr(settings, "SCHEDULER_TICK_SECONDS", 30) or 30))
        self._pool: ThreadPoolExecutor | None = None
        self._threads: list[threading.Thread] = []
        self.stats: dict[str, Any] = {"scheduler": {}, "runner": {}, "evaluator": {}, "retention": {}, "importer": {}, "task_reminder": {}, "task_urge": {}, "report_jobs": {}}

    # ---- 线程池（采集任务：每数据源 4 / 全局 16，见 docs/05 §4 保护措施 1） ----
    @property
    def pool(self) -> ThreadPoolExecutor:
        if self._pool is None:
            workers = int(getattr(settings, "COLLECTOR_GLOBAL_CONCURRENCY", 16) or 16)
            self._pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="probe")
        return self._pool

    def stop(self, reason: str = "signal") -> None:
        if not self.stopping.is_set():
            logger.info("worker 收到停止信号（%s），等待当前任务结束…", reason)
        self.stopping.set()

    def wait(self, seconds: float) -> bool:
        """可被停止信号打断的 sleep；返回 True 表示应退出。"""
        return self.stopping.wait(timeout=max(0.0, float(seconds)))

    def shutdown(self, timeout: float = 10.0) -> None:
        self.stopping.set()
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None
        for th in self._threads:
            if th.is_alive():
                th.join(timeout=timeout)
        self._threads.clear()

    def spawn(self, target: Callable[[], None], name: str, *, daemon: bool = True) -> threading.Thread:
        th = threading.Thread(target=target, name=name, daemon=daemon)
        th.start()
        self._threads.append(th)
        return th


runtime = WorkerRuntime()


# ------------------------------------------------------------------ 心跳
def heartbeat(
    db: Session,
    name: str,
    *,
    status: str = "ok",
    detail: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """写组件心跳（失败静默：心跳不能拖垮主循环）。"""
    try:
        from app.modules.alert.service import beat

        beat(db, name, status=status, detail=detail, error=error, instance=instance_id())
    except Exception as exc:  # noqa: BLE001
        logger.debug("心跳写入失败（%s）：%s", name, type(exc).__name__)


# ------------------------------------------------------------------ 分布式锁（MySQL GET_LOCK）
def is_mysql(db: Session) -> bool:
    try:
        return db.get_bind().dialect.name == "mysql"
    except Exception:  # noqa: BLE001
        return False


def try_lock(db: Session, key: str = "dsj:scheduler", timeout: int = 5) -> bool:
    """MySQL：`SELECT GET_LOCK(name, timeout)`；其它方言直接返回 True（单实例场景）。"""
    if not is_mysql(db):
        return True
    try:
        return bool(db.execute(text("SELECT GET_LOCK(:k, :t)"), {"k": key, "t": int(timeout)}).scalar())
    except Exception as exc:  # noqa: BLE001
        logger.warning("获取调度锁失败（按无锁继续）：%s", type(exc).__name__)
        return False


def release_lock(db: Session, key: str = "dsj:scheduler") -> None:
    if not is_mysql(db):
        return
    try:
        db.execute(text("SELECT RELEASE_LOCK(:k)"), {"k": key})
    except Exception as exc:  # noqa: BLE001
        logger.debug("释放调度锁失败：%s", type(exc).__name__)


# ------------------------------------------------------------------ 线程编排
def run_threads(runtime_: WorkerRuntime, jobs: list[tuple[str, Callable[[], None]]]) -> None:
    """启动一组循环线程（守护线程），异常在各自循环内消化。"""
    for name, target in jobs:
        runtime_.spawn(target, name)


def wall_clock() -> datetime:
    return now_utc()


def now_ts() -> float:
    return time.time()
