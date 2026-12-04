"""FastAPI 入口。

- 注册全局错误处理、CORS（开发）、请求 trace_id、审计中间件
- 健康检查 /api/v1/healthz
- 各业务模块路由在此统一挂载（新增模块时调用 include_router）
"""
from __future__ import annotations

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
    validation_error_handler,
)
from app.core.logging import new_trace_id, setup_logging, trace_id_var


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
    version="1.0.0",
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


@app.middleware("http")
async def trace_middleware(request: Request, call_next):
    token = trace_id_var.set(new_trace_id())
    request.state.trace_id = trace_id_var.get()
    try:
        response = await call_next(request)
    finally:
        trace_id_var.reset(token)
    response.headers["X-Trace-Id"] = request.state.trace_id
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
            "version": "1.0.0",
            "modules": _registered,
            "checks": checks,
        }
    )
