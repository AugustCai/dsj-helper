"""docs/25 P1 回归：**任何错误都必须带 trace_id，且日志能用同一个 ID 查到**。

这一组用例守的是排查链路的地基（2026-12-12 实测出的断点）：

1. 未捕获异常（500）此前返回 `text/plain` 的 `Internal Server Error`，
   **既无 body trace_id 也无 X-Trace-Id 头** → 用户报错时拿不到任何可查 ID；
2. 即使补了 body，`trace_id_var` 在中间件 `finally` 里已 reset，
   异常 handler 打出的日志**不带 trace_id** → 用户把 ID 发来，日志里搜不到。

两条都必须有断言，否则"看起来修好了"，实际仍然查不到。
"""
from __future__ import annotations

import logging
import re

import pytest
from fastapi.testclient import TestClient

from tests.test_b3_sample import api_ok, b3  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("b3")

TRACE_RE = re.compile(r"^[0-9a-f]{16}$")


@pytest.fixture()
def probe_client(b3):
    """带一个必然抛异常的探针路由的 TestClient（不影响业务路由）。"""
    app = b3.app

    @app.get("/api/v1/__probe_boom")
    def _boom():
        raise RuntimeError("探针：故意抛出的异常")

    return TestClient(app, raise_server_exceptions=False)


class TestTraceIdOnErrors:
    def test_unhandled_exception_returns_json_with_trace_id(self, probe_client):
        """**核心回归**：500 必须是 JSON 且带 trace_id（此前是纯文本）。"""
        r = probe_client.get("/api/v1/__probe_boom")
        assert r.status_code == 500
        assert r.headers["content-type"].startswith("application/json"), (
            "500 必须是 JSON —— 纯文本时前端拿不到任何结构化信息"
        )
        body = r.json()
        assert body["code"] == "INTERNAL_ERROR"
        assert body["trace_id"], "500 必须带 trace_id，否则用户报错时无法定位"
        assert TRACE_RE.match(body["trace_id"])

    def test_unhandled_exception_header_matches_body(self, probe_client):
        """响应头与 body 的 trace_id 必须一致（两处给不同值等于没给）。"""
        r = probe_client.get("/api/v1/__probe_boom")
        assert r.headers.get("x-trace-id") == r.json()["trace_id"]

    def test_business_errors_unchanged(self, b3):
        """401/404/422 行为零回归：body 与头都有 trace_id。"""
        c = b3.client()
        for method, path, kwargs, expect in (
            ("GET", "/api/v1/tasks", {}, 401),
            ("GET", "/api/v1/not-a-route", {}, 404),
            ("POST", "/api/v1/auth/login", {"json": {}}, 422),
        ):
            r = c.request(method, path, **kwargs)
            assert r.status_code == expect, f"{path} 期望 {expect}，实际 {r.status_code}"
            body = r.json()
            assert body.get("trace_id"), f"{path} 丢了 body trace_id"
            assert r.headers.get("x-trace-id") == body["trace_id"], f"{path} 头与 body 不一致"

    def test_success_response_has_trace_header(self, b3):
        """正常响应也带 X-Trace-Id（排查"请求进没进来"要用）。"""
        resp = b3.client().get("/api/v1/healthz")
        api_ok(resp, 200)
        assert TRACE_RE.match(resp.headers.get("x-trace-id") or "")


class TestTraceIdInLogs:
    def test_log_line_carries_same_trace_id(self, probe_client, caplog):
        """**关键**：日志里的 trace_id 必须与返回给用户的一致。

        回归的是「中间件 finally 先 reset、handler 后执行」导致的日志丢 ID 问题。
        """
        with caplog.at_level(logging.ERROR):
            r = probe_client.get("/api/v1/__probe_boom")
        trace_id = r.json()["trace_id"]

        hits = [rec for rec in caplog.records if "未处理异常" in rec.getMessage()]
        assert hits, "未处理异常必须写日志（否则运维无从查起）"
        # 日志 record 上挂的 trace_id（JsonFormatter / 测试 formatter 都读这个）
        rec_ids = {getattr(rec, "trace_id", None) for rec in hits}
        assert trace_id in rec_ids, (
            f"日志里的 trace_id({rec_ids}) 与返回给用户的({trace_id})不一致 —— "
            "用户拿 ID 来搜不到日志"
        )

    def test_exception_stack_logged(self, probe_client, caplog):
        """堆栈必须落日志（只打 message 的话，排查时看不到哪一行炸的）。"""
        with caplog.at_level(logging.ERROR):
            probe_client.get("/api/v1/__probe_boom")
        hits = [rec for rec in caplog.records if "未处理异常" in rec.getMessage()]
        assert hits and hits[0].exc_info, "ERROR 记录必须带 exc_info（堆栈）"

    def test_context_var_not_leaked(self, probe_client):
        """异常请求后 ContextVar 必须复位，不能污染后续请求。"""
        from app.core.logging import trace_id_var

        probe_client.get("/api/v1/__probe_boom")
        assert trace_id_var.get() == "-", "trace_id 泄漏到上下文，后续请求会串号"
