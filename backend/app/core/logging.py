"""应用日志（JSON 结构 + trace_id）。"""
from __future__ import annotations

import json
import logging
import sys
import uuid
from contextvars import ContextVar

from app.core.config import settings

trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")

_configured = False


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
        for key in ("user_id", "path", "method", "duration_ms", "module"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload, ensure_ascii=False)


class PlainFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.trace_id = trace_id_var.get()
        return super().format(record)


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    if settings.APP_ENV == "prod":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(PlainFormatter("[%(asctime)s] %(levelname)s %(name)s [%(trace_id)s] %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.LOG_LEVEL.upper())
    logging.getLogger("apscheduler.executors.default").setLevel("WARNING")
    for noisy in ("uvicorn.access", "apscheduler", "httpx", "urllib3"):
        logging.getLogger(noisy).setLevel("WARNING")
    _configured = True


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def get_logger(name: str) -> logging.Logger:
    setup_logging()
    return logging.getLogger(name)
