"""统一错误与响应约定。

所有业务错误抛 AppError；全局 handler 转为
    {"code": "...", "message": "...", "detail": {...}, "trace_id": "..."}

**trace_id 是排查的唯一抓手（docs/25）**：
- 每个 handler 返回前都写 `X-Trace-Id` 响应头 —— **包括未捕获异常（500）**；
- 未捕获异常也必须返回 JSON（含 trace_id），否则用户报错时拿不到任何可查的 ID。

⚠️ 为什么头要在每个 handler 里加、而不是只靠中间件：异常时 Starlette 会用 handler 生成的
新 Response 替换，`call_next` 的返回值拿不到它，中间件里后置写头的代码根本执行不到
（历史实现就是这样，导致 500 时既无 body trace_id 也无响应头）。
"""
from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger, trace_id_var

logger = get_logger(__name__)


def _trace_id(request: Request) -> str:
    """取当前请求的 trace_id（中间件写入 `request.state`）。"""
    return getattr(request.state, "trace_id", "") or ""


def _bind_trace(trace_id: str):
    """把 trace_id 重新绑到当前 ContextVar，返回用于恢复的 token。

    ⚠️ **为什么必须重新绑（真实踩到的坑）**：
    中间件在 `finally` 里 `trace_id_var.reset()`，而未捕获异常的 handler 是在**中间件外层**
    （Starlette 的 ServerErrorMiddleware）执行的 —— 等 handler 跑的时候 ContextVar 早已被 reset，
    于是 `logger.error(...)` 打出来的日志**没有 trace_id**。
    后果很致命：用户把 trace_id 发过来，却在日志里搜不到（实测复现过）。

    这里在 handler 开头按 `request.state.trace_id` 重新 set，结尾再 reset，保证
    「返回给用户的 trace_id」与「日志里的 trace_id」**一定是同一个**。
    """
    return trace_id_var.set(trace_id) if trace_id else None


def _unbind_trace(token) -> None:
    if token is not None:
        trace_id_var.reset(token)


def _json(status_code: int, payload: dict[str, Any], trace_id: str) -> JSONResponse:
    """统一出口：**一定**带 `X-Trace-Id` 头（含 500，见模块文档）。"""
    resp = JSONResponse(status_code=status_code, content=payload)
    if trace_id:
        resp.headers["X-Trace-Id"] = trace_id
    return resp


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        self.detail = detail or {}
        super().__init__(message)


# ---- 常用错误构造 ----
def not_found(what: str = "资源") -> AppError:
    # 越权也返回 404，避免探测存在性
    return AppError("NOT_FOUND", f"{what}不存在或无权访问", 404)


def forbidden(msg: str = "无权限", detail: dict[str, Any] | None = None) -> AppError:
    return AppError("FORBIDDEN", msg, 403, detail)


def unauthorized(msg: str = "未登录或登录已过期") -> AppError:
    return AppError("UNAUTHORIZED", msg, 401)


def validation_error(msg: str, detail: dict[str, Any] | None = None) -> AppError:
    return AppError("VALIDATION_ERROR", msg, 422, detail)


def conflict(code: str, msg: str, detail: dict[str, Any] | None = None) -> AppError:
    return AppError(code, msg, 409, detail)


def not_implemented(msg: str = "功能尚未实现") -> AppError:
    return AppError("NOT_IMPLEMENTED", msg, 501)


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return _json(
        exc.status_code,
        {
            "code": exc.code,
            "message": exc.message,
            "detail": exc.detail,
            "trace_id": _trace_id(request),
        },
        _trace_id(request),
    )


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = {401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(
        exc.status_code, "HTTP_ERROR"
    )
    return _json(
        exc.status_code,
        {
            "code": code,
            "message": str(exc.detail),
            "detail": {},
            "trace_id": _trace_id(request),
        },
        _trace_id(request),
    )


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = []
    for e in exc.errors():
        errors.append(
            {
                "loc": [str(x) for x in e.get("loc", ())],
                "msg": e.get("msg", ""),
                "type": e.get("type", ""),
            }
        )
    return _json(
        422,
        {
            "code": "VALIDATION_ERROR",
            "message": "参数校验失败",
            "detail": {"errors": errors},
            "trace_id": _trace_id(request),
        },
        _trace_id(request),
    )


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """**未捕获异常兜底（docs/25 P1）**：500 也必须给前端 trace_id。

    为什么必须有它（实测事故）：此前只注册了 AppError / HTTPException / RequestValidationError
    三个 handler，未捕获异常直接走 Starlette 默认处理 → 返回 `text/plain` 的
    `Internal Server Error`，**既无 trace_id 也无 X-Trace-Id 头**。于是"用户点了没反应 / 报 500"
    时，用户拿不到任何 ID，运维无法定位——排查链路从第一步就断了。

    安全约定：
    - `message` **不回显异常细节**（不泄露表名/SQL/内部路径），只给通用文案；
    - 完整异常与堆栈**只进日志**（含 trace_id），运维凭 trace_id 查；
    - 绝不吞掉日志：用 `logger.exception` 保证堆栈落盘（P2 之后会同时进 sys_log 表）。
    """
    trace_id = _trace_id(request)
    # 重新绑定 trace_id 再打日志：否则日志行没有 trace_id，用户拿 ID 也搜不到（见 _bind_trace）
    token = _bind_trace(trace_id)
    try:
        # exc_info=exc：明确把当前异常打进日志（不能只打 message，否则堆栈丢失）
        logger.error(
            "未处理异常 %s %s: %s",
            request.method,
            request.url.path,
            exc,
            exc_info=exc,
            extra={"method": request.method, "path": request.url.path, "trace_id": trace_id},
        )
    finally:
        _unbind_trace(token)
    return _json(
        500,
        {
            "code": "INTERNAL_ERROR",
            "message": "系统繁忙，请稍后重试（如持续出现请联系管理员并提供错误编号）",
            "detail": {},
            "trace_id": trace_id,
        },
        trace_id,
    )
