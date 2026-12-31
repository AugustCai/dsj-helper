"""TMS 开放接口 HTTP 客户端（docs/34 §2 / §4.5 / §8.3）。

- 纯 HTTP + 响应解析 + 错误分类；每次尝试（成功 / HTTP 错误 / 信封非 0 / 超时 / 网络 / 解析失败）
  都写一行 `task_tms_api_log`（脱敏、独立保存点、写失败绝不影响业务）。
- 鉴权统一走 `X-Api-Key` 头（不把 secret 拼进 URL），与批次40 的四种通道兼容。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from app.core.logging import get_logger
from app.modules.task.tms_config import dumps_redacted, redact_text

logger = get_logger(__name__)

API_PREFIX = "/openapi"

# 业务码 → error_kind
_BIZ_KIND = {
    40001: "param",
    40002: "biz",
    40301: "auth",
    40401: "not_found",
    40902: "duplicate",
}


@dataclass
class TmsResult:
    endpoint: str
    method: str
    url: str = ""
    ok: bool = False
    http_status: int | None = None
    biz_code: int | None = None
    msg: str = ""
    data: Any = None
    trace_id: str | None = None
    error_kind: str | None = None
    error_msg: str = ""
    duration_ms: int | None = None
    response_text: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def task_id(self) -> int | None:
        """save 返回的 data.task.taskId（或兼容顶层 id）。"""
        if isinstance(self.data, dict):
            task = self.data.get("task")
            if isinstance(task, dict) and task.get("taskId") is not None:
                try:
                    return int(task["taskId"])
                except (TypeError, ValueError):
                    return None
            if self.data.get("id") is not None:
                try:
                    return int(self.data["id"])
                except (TypeError, ValueError):
                    return None
        return None


def write_api_log(
    db: Any,
    *,
    endpoint: str,
    method: str,
    url: str,
    http_status: int | None,
    biz_code: int | None,
    ok: bool,
    trace_id: str | None,
    duration_ms: int | None,
    request_body: str | None,
    response_body: str | None,
    error_msg: str | None,
    error_kind: str | None,
    sync_log_id: int | None = None,
    task_id: int | None = None,
    operator_id: int | None = None,
    trigger: str = "manual",
) -> None:
    """写一条 `task_tms_api_log`；任何异常都吞掉（日志失败不影响业务）。"""
    if db is None:
        return
    try:
        from app.modules.task.tms_models import TaskTmsApiLog

        row = TaskTmsApiLog(
            endpoint=endpoint,
            method=method,
            url=redact_text(url, 500),
            http_status=http_status,
            biz_code=biz_code,
            ok=bool(ok),
            trace_id=(trace_id or None),
            duration_ms=duration_ms,
            request_body=request_body,
            response_body=response_body,
            error_msg=(error_msg or None) and str(error_msg)[:500],
            error_kind=error_kind,
            sync_log_id=sync_log_id,
            task_id=task_id,
            operator_id=operator_id,
            trigger=trigger,
        )
        # 独立保存点：即使外层业务回滚，也不把日志一起回滚（SQLite/MySQL 均支持 savepoint）
        with db.begin_nested():
            db.add(row)
            db.flush()
    except Exception as exc:  # noqa: BLE001 - 写日志失败绝不反噬业务
        logger.debug("写 TMS 接口日志失败（已忽略）：%s", exc)


class TmsClient:
    """TMS 开放接口客户端。

    `db` 用于落接口调用日志（可为 None）；`log_ctx` 可带 `sync_log_id/task_id/operator_id/trigger`。
    """

    def __init__(self, base_url: str, secret: str, *, timeout: float = 10.0, db: Any | None = None, log_ctx: dict[str, Any] | None = None) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.secret = secret or ""
        self.timeout = float(timeout or 10)
        self.db = db
        self.log_ctx: dict[str, Any] = dict(log_ctx or {})

    # ------------------------------------------------------------ 高层接口
    def query(self, filters: dict[str, Any] | None = None) -> TmsResult:
        params = {k: v for k, v in (filters or {}).items() if v not in (None, "")}
        return self._request("query", "GET", params=params)

    def save(self, payload: dict[str, Any]) -> TmsResult:
        body = {k: v for k, v in (payload or {}).items() if v not in (None, "")}
        return self._request("save", "POST", json_body=body)

    def progress(self, payload: dict[str, Any]) -> TmsResult:
        body = {k: v for k, v in (payload or {}).items() if v not in (None, "")}
        return self._request("progress", "POST", json_body=body)

    # ------------------------------------------------------------ 核心请求
    def _request(self, endpoint: str, method: str, *, params: dict[str, Any] | None = None, json_body: dict[str, Any] | None = None) -> TmsResult:
        import httpx

        url = f"{self.base_url}{API_PREFIX}/{endpoint}"
        headers = {"X-Api-Key": self.secret, "Accept": "application/json"}
        req_for_log = {"params": params} if params is not None else json_body
        req_body_text = dumps_redacted(req_for_log, 4000) if req_for_log is not None else None

        result = TmsResult(endpoint=endpoint, method=method, url=url)
        t0 = time.monotonic()
        response_text: str | None = None
        try:
            resp = httpx.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=self.timeout,
                follow_redirects=False,
            )
            result.duration_ms = int((time.monotonic() - t0) * 1000)
            result.http_status = resp.status_code
            response_text = resp.text or ""
            body: Any = None
            try:
                body = resp.json()
            except ValueError:
                body = None
            if isinstance(body, dict):
                raw_code = body.get("code")
                try:
                    result.biz_code = int(raw_code) if raw_code is not None else None
                except (TypeError, ValueError):
                    result.biz_code = None
                result.msg = str(body.get("msg") or "")
                result.data = body.get("data")
                result.trace_id = str(body.get("traceId") or body.get("trace_id") or "") or None
                result.ok = 200 <= resp.status_code < 300 and result.biz_code == 0
                if result.ok:
                    result.error_kind = "ok"
                else:
                    result.error_kind = _BIZ_KIND.get(result.biz_code or 0, "http")
                    result.error_msg = result.msg or f"三方接口返回异常（HTTP {resp.status_code}）"
            else:
                result.ok = False
                result.error_kind = "parse"
                result.error_msg = f"三方接口返回非 JSON 响应（HTTP {resp.status_code}）"
                if 300 <= resp.status_code < 400:
                    result.error_msg = f"三方接口返回重定向（HTTP {resp.status_code}），已拒绝跟随"
        except httpx.TimeoutException:
            result.duration_ms = int((time.monotonic() - t0) * 1000)
            result.ok = False
            result.error_kind = "timeout"
            result.error_msg = f"请求三方系统超时（{self.timeout:g}s）"
        except httpx.HTTPError as exc:
            result.duration_ms = int((time.monotonic() - t0) * 1000)
            result.ok = False
            result.error_kind = "network"
            result.error_msg = f"连接三方系统失败：{type(exc).__name__}: {exc}"[:500]
        except Exception as exc:  # noqa: BLE001 - 任何异常都不能让业务 500
            result.duration_ms = int((time.monotonic() - t0) * 1000)
            result.ok = False
            result.error_kind = "network"
            result.error_msg = f"调用三方系统异常：{type(exc).__name__}: {exc}"[:500]

        result.response_text = redact_text(response_text, 4000) if response_text is not None else None
        # 写接口调用日志（脱敏，失败不反噬）
        write_api_log(
            self.db,
            endpoint=endpoint,
            method=method,
            url=url,
            http_status=result.http_status,
            biz_code=result.biz_code,
            ok=result.ok,
            trace_id=result.trace_id,
            duration_ms=result.duration_ms,
            request_body=req_body_text,
            response_body=result.response_text,
            error_msg=result.error_msg if not result.ok else None,
            error_kind=result.error_kind,
            sync_log_id=self.log_ctx.get("sync_log_id"),
            task_id=self.log_ctx.get("task_id"),
            operator_id=self.log_ctx.get("operator_id"),
            trigger=self.log_ctx.get("trigger", "manual"),
        )
        if not result.ok:
            logger.info("TMS %s %s 失败：%s (trace=%s)", method, endpoint, result.error_msg, result.trace_id)
        return result


def client_from_config(config: dict[str, Any], *, db: Any | None = None, log_ctx: dict[str, Any] | None = None) -> TmsClient:
    return TmsClient(
        config.get("base_url") or "",
        config.get("secret") or "",
        timeout=float(config.get("timeout_seconds") or 10),
        db=db,
        log_ctx=log_ctx,
    )
