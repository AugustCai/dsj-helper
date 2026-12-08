"""统一错误与响应约定。

所有业务错误抛 AppError；全局 handler 转为
    {"code": "...", "message": "...", "detail": {...}, "trace_id": "..."}
"""
from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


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
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": exc.code,
            "message": exc.message,
            "detail": exc.detail,
            "trace_id": getattr(request.state, "trace_id", ""),
        },
    )


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = {401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(
        exc.status_code, "HTTP_ERROR"
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": code,
            "message": str(exc.detail),
            "detail": {},
            "trace_id": getattr(request.state, "trace_id", ""),
        },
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
    return JSONResponse(
        status_code=422,
        content={
            "code": "VALIDATION_ERROR",
            "message": "参数校验失败",
            "detail": {"errors": errors},
            "trace_id": getattr(request.state, "trace_id", ""),
        },
    )
