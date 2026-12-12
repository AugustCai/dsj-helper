"""应用日志（JSON 结构 + trace_id + 文件落盘）。"""
from __future__ import annotations

import json
import logging
import logging.handlers
import sys
import uuid
from contextvars import ContextVar
from pathlib import Path

from app.core.config import settings

trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")

_configured = False

#: 日志文件名（目录已按容器隔离，文件名无需再区分 api/worker）
LOG_FILE_NAME = "app.log"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": trace_id_var.get(),
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        for key in ("user_id", "path", "method", "status_code", "duration_ms", "module"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload, ensure_ascii=False)


class PlainFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # record 上已由 logger 挂了 trace_id（见 _ensure_record_trace_id）时以它为准，
        # 否则回退到 ContextVar —— handler 在中间件之外执行时 ContextVar 可能已复位。
        if not getattr(record, "trace_id", None):
            record.trace_id = trace_id_var.get()
        return super().format(record)


class _TraceIdFilter(logging.Filter):
    """把 trace_id 挂到每条 record 上（**关键**，见下方说明）。

    ⚠️ 为什么不能只依赖 `trace_id_var.get()`：
    - 中间件在 `finally` 里 `reset()`，而**未捕获异常的 handler 在中间件外层执行**，
      等它打日志时 ContextVar 早已复位 → 日志行没有 trace_id → 用户拿 ID 来搜不到（实测复现）；
    - 所以 `core/errors` 的 handler 会先把 trace_id `extra=` 传进 record；
      本 filter 只负责"没传时用 ContextVar 兜底"，不覆盖已有的值。
    """

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging 约定
        if not getattr(record, "trace_id", None):
            record.trace_id = trace_id_var.get()
        return True


def _build_formatter() -> logging.Formatter:
    if settings.APP_ENV == "prod":
        return JsonFormatter()
    return PlainFormatter("[%(asctime)s] %(levelname)s %(name)s [%(trace_id)s] %(message)s")


def _file_handler() -> logging.Handler | None:
    """写 `LOG_DIR/app.log`（docs/25 P2）。

    - **`LOG_DIR` 由部署侧按容器注入**（api → /app/logs，worker → /app/worker/logs），
      代码不写死任何目录；
    - **用 `WatchedFileHandler` 而不是 `RotatingFileHandler`**：轮转交给宿主机 logrotate
      （`copytruncate`），Python 侧只需"发现文件被换就重开句柄"。用 Rotating 会形成
      "进程内轮转 + logrotate 轮转"双轮转，备份互相覆盖、还可能压缩到正在写的文件；
    - `WatchedFileHandler` 在 **Windows 上等价于普通 FileHandler**（不会崩），
      本地误开 `LOG_TO_FILE` 也没有副作用；
    - **目录不可写 / 创建失败时返回 None 并告警，绝不让日志拖垮服务启动**。
    """
    if not settings.LOG_TO_FILE:
        return None
    try:
        path = Path(settings.LOG_DIR) / LOG_FILE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.WatchedFileHandler(path, encoding="utf-8")
        handler.setFormatter(_build_formatter())
        handler.addFilter(_TraceIdFilter())
        return handler
    except OSError as exc:
        # 用 stderr 原生输出：此时 logger 还没配好，不能走 logger（会递归）
        print(f"[logging] 日志文件不可用（{settings.LOG_DIR}），仅输出到控制台：{exc}", file=sys.stderr)
        return None


def current_log_file() -> str | None:
    """当前进程实际写入的日志文件路径（供健康检查 / 排查自身问题时确认）。"""
    if not settings.LOG_TO_FILE:
        return None
    return str(Path(settings.LOG_DIR) / LOG_FILE_NAME)


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    formatter = _build_formatter()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    console.addFilter(_TraceIdFilter())

    handlers: list[logging.Handler] = [console]
    file_handler = _file_handler()
    if file_handler is not None:
        handlers.append(file_handler)
    db_handler = _db_handler()
    if db_handler is not None:
        handlers.append(db_handler)

    root = logging.getLogger()
    root.handlers = handlers
    root.setLevel(settings.LOG_LEVEL.upper())
    logging.getLogger("apscheduler.executors.default").setLevel("WARNING")
    for noisy in ("uvicorn.access", "apscheduler", "httpx", "urllib3"):
        logging.getLogger(noisy).setLevel("WARNING")
    _configured = True


#: 进程内的 DBLogHandler（供健康检查 / 排查"日志没进表"时查状态）
_db_handler_ref: logging.Handler | None = None


def _db_handler() -> logging.Handler | None:
    """把 WARNING+ 写进 `sys_log` 表（docs/25 P3）。

    - 受 `LOG_TO_DB` 控制（默认开）；**worker 进程受 `LOG_TO_DB_WORKER` 控制（默认关）**，
      见 `_is_worker_process()` 与 docs/25 §4.3.7；
    - 只挂 WARNING+：INFO 由访问日志中间件产生、量极大，进表会拖垮数据库；
    - **延迟导入**：`core.log_db` 依赖 model/session，放顶层会让"配日志"时就要连库。
    """
    global _db_handler_ref
    if not getattr(settings, "LOG_TO_DB", True):
        return None
    if _is_worker_process() and not getattr(settings, "LOG_TO_DB_WORKER", False):
        return None
    try:
        from app.core.log_db import DBLogHandler

        handler = DBLogHandler(level=logging.WARNING, source="worker" if _is_worker_process() else "api")
        handler.addFilter(_TraceIdFilter())
        _db_handler_ref = handler
        return handler
    except Exception as exc:  # noqa: BLE001 - 建 handler 失败绝不能阻断启动
        print(f"[logging] DB 日志 handler 不可用：{type(exc).__name__}: {exc}", file=sys.stderr)
        return None


def _is_worker_process() -> bool:
    """当前进程是否 worker（`python -m app.worker`）。

    用 `sys.argv` 判定而不是环境变量：不需要部署侧额外注入，api / worker 同一份镜像也能区分。
    """
    argv = " ".join(sys.argv).replace("\\", "/")
    return "app.worker" in argv or "app/worker" in argv


def db_handler_status() -> str | None:
    """DBLogHandler 的禁用原因（None = 正常工作或未启用）。"""
    handler = _db_handler_ref
    return getattr(handler, "disabled_reason", None) if handler is not None else None


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def get_logger(name: str) -> logging.Logger:
    setup_logging()
    return logging.getLogger(name)
