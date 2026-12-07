"""AI 配置 / 调用日志回归（对应 3 个线上问题）：
1. 温度改了不生效、Provider 加载不出来 → 配置保存/读取/归一化 + 真实请求体里的 temperature；
2. 调用详情提示词/响应/耗时/场景为空 → call_ai 落库快照 + 详情接口；
3. 最大输出长度支持 K/M、上限 256M → 字段校验上限与 Provider 归一化。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.modules.ai import provider as ai_provider
from app.modules.ai import service as ai_service


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeAsyncClient:
    """替换 httpx.AsyncClient：记录请求体，返回固定响应。"""

    calls: list[dict] = []
    payload: dict = {}

    def __init__(self, *a, **kw) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        _FakeAsyncClient.calls.append({"url": url, "headers": headers, "json": json})
        return _FakeResponse(_FakeAsyncClient.payload)


@pytest.fixture()
def fake_http(monkeypatch):
    import httpx

    _FakeAsyncClient.calls = []
    _FakeAsyncClient.payload = {
        "choices": [{"message": {"content": "好的"}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
    }
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


# --------------------------------------------------------------------- 温度 / Provider
def test_temperature_roundtrip_and_zero_is_kept(db):
    """保存 0 温度必须落库（旧实现用真值判断，0 会被静默丢弃）。"""
    ai_provider.save_config(db, {"temperature": 0.0, "provider": "deepseek"}, user_id=None)
    cfg = ai_provider.load_config(db)
    assert cfg.temperature == 0.0
    assert cfg.provider == "deepseek"


def test_legacy_provider_value_normalized(db):
    ai_provider.save_config(db, {"provider": "openai_compat"}, user_id=None)
    assert ai_provider.load_config(db).provider == "openai"
    assert ai_provider.load_config(db).resolve_temperature(None) == 0.3


def test_public_config_exposes_fields_frontend_needs(db):
    ai_provider.save_config(db, {"temperature": 1.2, "max_tokens": 32768, "api_key": "sk-test"}, user_id=None)
    out = ai_provider.public_config(ai_provider.load_config(db))
    assert out["temperature"] == 1.2
    assert out["max_tokens"] == 32768
    assert out["api_key_set"] is True and out["has_api_key"] is True
    assert "sk-test" not in json.dumps(out)
    assert {o["value"] for o in out["provider_options"]} == {"openai", "deepseek", "azure", "ollama"}
    assert out["max_tokens_limit"] == 256 * 1024 * 1024


def test_request_body_uses_saved_temperature(db, fake_http):
    """配置页保存的温度必须真的出现在发往模型的请求体里。"""
    ai_provider.save_config(
        db,
        {
            "enabled": True,
            "provider": "openai",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "sk-test",
            "temperature": 1.35,
            "max_tokens": 2048,
        },
        user_id=None,
    )
    db.commit()
    result = asyncio.run(
        ai_provider.call_ai(db, biz_type="task_generate", messages=[{"role": "user", "content": "hi"}])
    )
    assert result.degraded is False
    body = fake_http.calls[-1]["json"]
    assert body["temperature"] == 1.35
    assert body["max_tokens"] == 2048


def test_per_call_temperature_override_wins(db, fake_http):
    ai_provider.save_config(
        db,
        {"enabled": True, "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-test", "temperature": 0.2},
        user_id=None,
    )
    db.commit()
    asyncio.run(
        ai_provider.call_ai(db, biz_type="task_summary", messages=[{"role": "user", "content": "hi"}], temperature=1.8)
    )
    assert fake_http.calls[-1]["json"]["temperature"] == 1.8


def test_azure_provider_url_and_header():
    cfg = ai_provider.AiConfig(provider="azure", base_url="https://res.openai.azure.com/openai/deployments/d1", api_key="k")
    p = ai_provider.get_provider(cfg)
    assert p._url().endswith("/chat/completions?api-version=" + ai_provider.AZURE_API_VERSION)
    assert p._headers().get("api-key") == "k"
    assert "Authorization" not in p._headers()


def test_ollama_provider_no_key_needed_and_payload_options():
    cfg = ai_provider.AiConfig(provider="ollama", base_url="http://127.0.0.1:11434/v1", temperature=0.9)
    p = ai_provider.get_provider(cfg)
    body = p._payload([{"role": "user", "content": "x"}], temperature=0.9, max_tokens=1234)
    assert body["options"]["num_predict"] == 1234
    assert p._headers().get("Authorization") is None


# --------------------------------------------------------------------- 最大输出长度
def test_max_tokens_clamped_to_256m():
    assert ai_provider.clamp_max_tokens(256 * 1024 * 1024) == 256 * 1024 * 1024
    assert ai_provider.clamp_max_tokens(999 * 1024 * 1024) == 256 * 1024 * 1024
    assert ai_provider.clamp_max_tokens("abc", 4000) == 4000
    assert ai_provider.clamp_max_tokens(0) == 1


def test_max_tokens_api_accepts_256m_and_rejects_beyond():
    from app.modules.ai.router import AiConfigIn

    assert AiConfigIn(max_tokens=268435456).max_tokens == 268435456
    with pytest.raises(Exception):
        AiConfigIn(max_tokens=268435457)


# --------------------------------------------------------------------- 调用日志详情
def test_call_ai_writes_prompt_response_duration_and_user(db, fake_http):
    from app.modules.ai.models import AiCallLog
    from app.modules.user.models import SysUser

    user = SysUser(username="ai_user", display_name="爱丽丝", password_hash="x", status=1)
    db.add(user)
    db.flush()

    ai_provider.save_config(
        db,
        {"enabled": True, "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-test", "temperature": 0.5, "max_tokens": 512},
        user_id=user.id,
    )
    db.commit()
    result = asyncio.run(
        ai_provider.call_ai(
            db,
            biz_type="task_generate",
            biz_id=42,
            user_id=user.id,
            messages=[
                {"role": "system", "content": "你是运维工程师"},
                {"role": "user", "content": "请生成工单"},
            ],
        )
    )
    assert result.degraded is False
    db.commit()

    row = db.query(AiCallLog).filter(AiCallLog.biz_type == "task_generate").one()
    assert "你是运维工程师" in (row.prompt or "")
    assert "请生成工单" in (row.prompt or "")
    assert row.response == "好的"
    assert row.prompt_tokens == 11 and row.completion_tokens == 7
    assert row.tokens_estimated is False
    assert row.temperature == 0.5
    assert row.max_tokens == 512
    assert row.user_name == "爱丽丝"
    assert row.duration_ms >= 0

    detail = ai_service.get_ai_log(db, row.id)
    assert detail["scene"] == "task_generate"
    assert detail["scene_label"] == "任务生成"
    assert detail["prompt"] and detail["response"] == "好的"
    assert detail["total_tokens"] == 18
    assert detail["user_name"] == "爱丽丝"


def test_call_ai_degraded_log_still_records_prompt_and_error(db):
    ai_provider.save_config(db, {"enabled": False}, user_id=None)
    db.commit()
    asyncio.run(ai_provider.call_ai(db, biz_type="task_polish", messages=[{"role": "user", "content": "润色这段"}]))
    db.commit()
    from app.modules.ai.models import AiCallLog

    row = db.query(AiCallLog).filter(AiCallLog.biz_type == "task_polish").one()
    assert row.status == "skipped"
    assert "润色这段" in (row.prompt or "")
    assert row.error


def test_failed_call_records_transport_error_in_prompt(db, fake_http):
    """调用失败时，详情仍能看到提示词 + 链路错误（排查最需要的东西）。"""
    ai_provider.save_config(
        db,
        {"enabled": True, "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-test"},
        user_id=None,
    )
    db.commit()

    async def _boom(*a, **kw):
        raise RuntimeError("connection refused")

    import httpx

    class _Boom(_FakeAsyncClient):
        async def post(self, *a, **kw):
            raise RuntimeError("connection refused")

    httpx.AsyncClient = _Boom  # type: ignore[misc]
    try:
        asyncio.run(ai_provider.call_ai(db, biz_type="report", messages=[{"role": "user", "content": "写总结"}]))
    finally:
        httpx.AsyncClient = _FakeAsyncClient  # type: ignore[misc]
    db.commit()
    from app.modules.ai.models import AiCallLog

    row = db.query(AiCallLog).filter(AiCallLog.biz_type == "report").one()
    assert row.status == "failed"
    assert "写总结" in (row.prompt or "")
    assert "【链路错误】" in (row.prompt or "")


def test_list_ai_logs_list_payload_has_list_fields(db, fake_http):
    """列表不再返回全文，但必须有前端渲染用的字段（场景中文名/状态中文名/总 token）。"""
    ai_provider.save_config(db, {"enabled": True, "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-test"}, user_id=None)
    db.commit()
    asyncio.run(ai_provider.call_ai(db, biz_type="image_recognize", messages=[{"role": "user", "content": "看图"}]))
    db.commit()

    from app.core.pagination import parse_page

    page = ai_service.list_ai_logs(db, params=parse_page(1, 10, "-created_at"))
    item = page["items"][0]
    assert item["scene"] == "image_recognize"
    assert item["scene_label"] == "图片识别"
    assert item["status_label"] == "成功"
    assert item["total_tokens"] == 18
    assert "prompt" not in item
    assert item["prompt_preview"]
    scenes = {s["value"]: s for s in ai_service.scene_options(db)}
    assert scenes["image_recognize"]["count"] >= 1


def test_estimate_tokens_nonzero():
    assert ai_service.estimate_tokens("") == 0
    assert ai_service.estimate_tokens("hello world") >= 1
    assert ai_service.estimate_tokens("中文提示词") >= 2
