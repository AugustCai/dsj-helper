"""FastAPI 入口。

- 注册全局错误处理、CORS（开发）、请求 trace_id、审计中间件
- 健康检查 /api/v1/healthz
- 各业务模块路由在此统一挂载（新增模块时调用 include_router）
"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse

from app.core.config import settings
from app.core.errors import (
    AppError,
    app_error_handler,
    http_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.core.logging import get_logger, new_trace_id, setup_logging, trace_id_var

logger = get_logger(__name__)

#: 慢请求阈值（毫秒）。超过则访问日志升为 WARNING（docs/25 §4.2.2），
#: P3 起会落 sys_log 表，用于回答"接口为什么慢"。
SLOW_REQUEST_MS = 2000


def _register_routers(app: FastAPI) -> list[str]:
    """按模块注册路由。模块未就绪时跳过（便于分阶段开发）。"""
    from app.modules.registry import ROUTERS

    loaded: list[str] = []
    for module_path, attr, prefix, tags in ROUTERS:
        try:
            mod = __import__(module_path, fromlist=[attr])
            router = getattr(mod, attr, None)
            if router is None:
                continue
            app.include_router(router, prefix=prefix, tags=[tags])
            loaded.append(tags)
        except ImportError:
            continue
    return loaded


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    lifespan=lifespan,
    # 默认 /docs；容器内常见 80 端口会被基础设施拦截，故同时挂 /api/docs 走 Nginx 反代
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.APP_ENV != "prod" else [settings.APP_BASE_URL],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(StarletteHTTPException, http_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)
# docs/25 P1：未捕获异常兜底。**没有它 500 就不带 trace_id**（实测过，排查链路会断在第一步）。
# Starlette 按具体类型优先匹配，所以上面三个 handler 的行为不受影响。
app.add_exception_handler(Exception, unhandled_error_handler)


@app.middleware("http")
async def trace_middleware(request: Request, call_next):
    """请求 trace_id + 访问日志（docs/25 P2.2）。

    两个必须守住的点：
    1. **`trace_id_var` 必须在 finally 里 reset**：否则同一任务上下文里的后续请求会串号；
    2. **响应头在正常路径写**；异常路径由各 error handler 自己写（见 `core/errors._json`）——
       因为异常时 Starlette 用 handler 生成的新 Response 替换，中间件根本拿不到它。
       这里**不要**再假设 `response` 一定存在。

    访问日志只记**一条**（不依赖 uvicorn 原生 access log，字段可控、带 trace_id）。
    - 5xx 或耗时 > `SLOW_REQUEST_MS` 时升为 WARNING（P3 起会落 sys_log，便于查"为什么慢"）；
    - 其余 INFO（只进控制台/文件，不进表，避免刷库）。
    """
    token = trace_id_var.set(new_trace_id())
    trace_id = trace_id_var.get()
    request.state.trace_id = trace_id
    started = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        trace_id_var.reset(token)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    response.headers["X-Trace-Id"] = trace_id

    # 访问日志：健康检查太吵，跳过
    if not request.url.path.endswith("/healthz"):
        status = response.status_code
        level = logging.WARNING if (status >= 500 or elapsed_ms >= SLOW_REQUEST_MS) else logging.INFO
        logger.log(
            level,
            "HTTP %s %s -> %s (%dms)",
            request.method,
            request.url.path,
            status,
            elapsed_ms,
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": status,
                "duration_ms": elapsed_ms,
                "trace_id": trace_id,
            },
        )
    return response


_registered = _register_routers(app)


@app.get("/api/v1/healthz", tags=["system"])
def healthz() -> JSONResponse:
    from sqlalchemy import text

    from app.core.cache import healthy as redis_health
    from app.core.storage import store_health
    from app.db.session import engine

    checks: dict[str, str] = {}
    status = "ok"
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as exc:  # pragma: no cover
        checks["db"] = f"fail: {exc.__class__.__name__}"
        status = "degraded"
    checks["redis"] = redis_health()
    checks["storage"] = store_health()
    return JSONResponse(
        {
            "status": status,
            "version": settings.APP_VERSION,
            "modules": _registered,
            "checks": checks,
        }
    )
