"""AI Provider 抽象 + OpenAI 兼容实现 + 熔断/降级（docs/07 §1）。

设计要点：
- `AIProvider` 抽象：`chat` / `chat_stream` / `health`；
- `OpenAICompatProvider`：httpx 调 `{base_url}/chat/completions`，连接 5s / 读 `timeout`（默认 60s），
  429/5xx/网络错误指数退避**重试 2 次**，连续 3 次失败**熔断 5 分钟**；
- `render_template_fallback()`：Jinja2 模板 + 事实字段兜底，**AI 不可用也一定能生成初稿**；
- `AI_ENABLED=false`（默认）时一律走模板降级，不会发起任何网络请求——测试不依赖网络。

Provider 配置读取顺序：`system_config['ai.config']`（管理员在线修改，api_key 加密存储）→ `settings.AI_*`。
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol

from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import decrypt_secret, encrypt_secret, mask_secret

logger = get_logger(__name__)

CONFIG_KEY = "ai.config"
BREAKER_KEY = "ai:breaker:until"
BREAKER_FAIL_KEY = "ai:breaker:fails"

FAIL_THRESHOLD = 3
BREAK_OPEN_SECONDS = 300  # 熔断 5 分钟
MAX_RETRIES = 2
CONNECT_TIMEOUT = 5.0
RETRY_BASE_DELAY = 0.2  # 指数退避基值（秒），生产可用 0.5~1

PROVIDER_OPENAI_COMPAT = "openai_compat"
PROVIDER_CUSTOM_HTTP = "custom_http"  # 扩展点（docs/07 §1.2），V1 不实现


Message = dict[str, str]


# ====================================================================== 数据结构
@dataclass
class AiConfig:
    enabled: bool = False
    provider: str = PROVIDER_OPENAI_COMPAT
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout_sec: int = 60
    max_tokens: int = 4000
    temperature: float = 0.3
    # 多模型 Profile（任务生成用强模型、摘要用快模型），缺省回落到 model
    profiles: dict[str, str] = field(default_factory=dict)

    def model_for(self, profile: str | None) -> str:
        if profile and self.profiles.get(profile):
            return self.profiles[profile]
        return self.model


@dataclass
class AiResult:
    content: str
    model: str | None
    degraded: bool
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration_ms: int = 0
    error: str | None = None
    status: str = "success"


# ====================================================================== 抽象
class AIProvider(Protocol):
    name: str

    async def chat(
        self,
        messages: list[Message],
        *,
        json_schema: dict | None = None,
        temperature: float = 0.3,
        max_tokens: int = 4000,
    ) -> str: ...

    def chat_stream(self, messages: list[Message], **kw: Any) -> AsyncIterator[str]: ...

    async def health(self) -> bool: ...


class AIUnavailable(Exception):
    """AI 不可用（未启用 / 熔断 / 调用失败）→ 调用方应走模板降级。"""


# ====================================================================== 配置读写
def config_from_settings() -> AiConfig:
    return AiConfig(
        enabled=bool(settings.AI_ENABLED),
        provider=PROVIDER_OPENAI_COMPAT,
        base_url=settings.AI_BASE_URL,
        api_key=settings.AI_API_KEY,
        model=settings.AI_MODEL,
        timeout_sec=int(settings.AI_TIMEOUT_SEC),
        max_tokens=int(settings.AI_MAX_TOKENS),
    )


def load_config(db: Any | None = None) -> AiConfig:
    """读取 AI 配置：库（system_config）优先，字段缺失时回落到 settings。"""
    cfg = config_from_settings()
    if db is None:
        return cfg
    row = _get_system_config(db, CONFIG_KEY)
    if not row:
        return cfg
    try:
        data = json.loads(row.config_value or "{}")
    except (ValueError, TypeError):  # pragma: no cover - 脏数据
        return cfg
    if data.get("api_key_enc"):
        try:
            cfg.api_key = decrypt_secret(bytes.fromhex(data["api_key_enc"])) if data["api_key_enc"] else ""
        except (ValueError, TypeError, Exception):  # noqa: BLE001  - MASTER_KEY 变更时降级
            cfg.api_key = ""
    elif "api_key" in data and data["api_key"]:
        # 兼容明文写入（管理员直接写 system_config）——读取后仍按加密值优先
        cfg.api_key = str(data["api_key"])
    if "enabled" in data:
        cfg.enabled = bool(data["enabled"])
    cfg.provider = data.get("provider") or cfg.provider
    cfg.base_url = data.get("base_url") or cfg.base_url
    cfg.model = data.get("model") or cfg.model
    if data.get("timeout_sec"):
        cfg.timeout_sec = int(data["timeout_sec"])
    if data.get("max_tokens"):
        cfg.max_tokens = int(data["max_tokens"])
    if isinstance(data.get("profiles"), dict):
        cfg.profiles = {str(k): str(v) for k, v in data["profiles"].items()}
    return cfg


def _get_system_config(db: Any, key: str):
    try:
        from app.modules.audit.models import SystemConfig
    except ImportError:  # pragma: no cover - audit 模块未就绪
        return None
    try:
        return db.get(SystemConfig, key)
    except Exception:  # noqa: BLE001 - 表不存在（未建表）/引擎差异
        return None


def save_config(db: Any, payload: dict[str, Any], user_id: int | None = None) -> AiConfig:
    """保存 AI 配置：api_key 用 `encrypt_secret` 加密后落库；空字符串表示"不修改"。"""
    from app.core.timeutil import now_utc
    from app.modules.audit.models import SystemConfig

    existing = _get_system_config(db, CONFIG_KEY)
    data: dict[str, Any] = {}
    if existing is not None:
        try:
            data = json.loads(existing.config_value or "{}")
        except (ValueError, TypeError):
            data = {}
    if "api_key" in payload and payload["api_key"]:
        data["api_key_enc"] = encrypt_secret(str(payload["api_key"])).hex()
        data.pop("api_key", None)
    elif payload.get("clear_api_key"):
        data.pop("api_key_enc", None)
        data.pop("api_key", None)
    for key in ("enabled", "provider", "base_url", "model"):
        if key in payload and payload[key] is not None:
            data[key] = payload[key]
    for key in ("timeout_sec", "max_tokens"):
        if payload.get(key):
            data[key] = int(payload[key])
    if "profiles" in payload and payload["profiles"] is not None:
        data["profiles"] = payload["profiles"]

    now = now_utc()
    if existing is None:
        db.add(
            SystemConfig(
                config_key=CONFIG_KEY,
                config_value=json.dumps(data, ensure_ascii=False),
                encrypted=True,
                description="AI Provider 配置（OpenAI 兼容）",
                updated_by=user_id,
                updated_at=now,
            )
        )
    else:
        existing.config_value = json.dumps(data, ensure_ascii=False)
        existing.encrypted = True
        existing.updated_by = user_id
        existing.updated_at = now
    db.flush()
    return load_config(db)


def public_config(cfg: AiConfig) -> dict[str, Any]:
    """脱敏后的配置视图（api_key 只返回掩码）。"""
    from app.core.config import settings as _s

    return {
        "enabled": cfg.enabled,
        "provider": cfg.provider,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "timeout_sec": cfg.timeout_sec,
        "max_tokens": cfg.max_tokens,
        "profiles": cfg.profiles,
        "api_key_masked": mask_secret(cfg.api_key) if cfg.api_key else "",
        "has_api_key": bool(cfg.api_key),
        "env_ai_enabled": bool(_s.AI_ENABLED),
        "breaker_open": breaker_open(),
    }


def clear_caches() -> None:
    """测试/配置变更后清空熔断状态。"""
    from app.core.cache import delete

    delete(BREAKER_KEY)
    delete(BREAKER_FAIL_KEY)


# ====================================================================== 熔断
def breaker_open() -> bool:
    from app.core.cache import get_json

    until = get_json(BREAKER_KEY)
    if not until:
        return False
    return float(until) > time.time()


def _record_failure() -> None:
    from app.core.cache import get_json, set_json

    fails = int(get_json(BREAKER_FAIL_KEY) or 0) + 1
    if fails >= FAIL_THRESHOLD:
        set_json(BREAKER_KEY, time.time() + BREAK_OPEN_SECONDS, BREAK_OPEN_SECONDS)
        set_json(BREAKER_FAIL_KEY, 0, BREAK_OPEN_SECONDS)
        logger.warning("AI provider circuit breaker OPEN for %ss after %s failures", BREAK_OPEN_SECONDS, fails)
    else:
        set_json(BREAKER_FAIL_KEY, fails, BREAK_OPEN_SECONDS)


def _record_success() -> None:
    from app.core.cache import delete

    delete(BREAKER_FAIL_KEY)


# ====================================================================== OpenAI 兼容
_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class OpenAICompatProvider:
    """任何 OpenAI 兼容接口（`{base_url}/chat/completions`）。"""

    name = PROVIDER_OPENAI_COMPAT

    def __init__(self, cfg: AiConfig) -> None:
        self.cfg = cfg

    def _url(self) -> str:
        base = (self.cfg.base_url or "").rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        return headers

    def _timeout(self) -> Any:
        import httpx

        return httpx.Timeout(self.cfg.timeout_sec, connect=CONNECT_TIMEOUT)

    def _payload(
        self,
        messages: list[Message],
        *,
        json_schema: dict | None = None,
        temperature: float = 0.3,
        max_tokens: int = 4000,
        stream: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if json_schema:
            # OpenAI 兼容的 JSON 模式；prompt 中已要求 JSON 结构，schema 作为补充说明
            body["response_format"] = {"type": "json_object"}
            body["_json_schema"] = json_schema  # 不发给服务端（过滤掉）
        return body

    async def chat(
        self,
        messages: list[Message],
        *,
        json_schema: dict | None = None,
        temperature: float = 0.3,
        max_tokens: int = 4000,
        model: str | None = None,
    ) -> str:
        import httpx

        if not self.cfg.base_url:
            raise AIUnavailable("AI base_url 未配置")
        body = self._payload(messages, json_schema=json_schema, temperature=temperature, max_tokens=max_tokens)
        body.pop("_json_schema", None)
        body["model"] = model or self.cfg.model
        last_error: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                async with httpx.AsyncClient(timeout=self._timeout()) as client:
                    resp = await client.post(self._url(), headers=self._headers(), json=body)
                if resp.status_code in _RETRYABLE_STATUS:
                    last_error = AIUnavailable(f"HTTP {resp.status_code}: {resp.text[:200]}")
                    raise last_error
                resp.raise_for_status()
                data = resp.json()
                _record_success()
                return _extract_content(data)
            except (httpx.HTTPError, AIUnavailable, ValueError) as exc:
                last_error = exc
                logger.warning("AI chat attempt %s failed: %s", attempt + 1, exc)
                if attempt < MAX_RETRIES:
                    await asyncio.sleep(RETRY_BASE_DELAY * (2**attempt))
                continue
        _record_failure()
        raise AIUnavailable(f"AI 调用失败：{last_error}")

    async def chat_stream(self, messages: list[Message], **kw: Any) -> AsyncIterator[str]:
        import httpx

        body = self._payload(messages, stream=True, temperature=kw.get("temperature", 0.3), max_tokens=kw.get("max_tokens", 4000))
        body.pop("_json_schema", None)
        body["model"] = kw.get("model") or self.cfg.model
        try:
            async with httpx.AsyncClient(timeout=self._timeout()) as client:
                async with client.stream("POST", self._url(), headers=self._headers(), json=body) as resp:
                    if resp.status_code >= 400:
                        text = (await resp.aread()).decode("utf-8", "ignore")[:200]
                        raise AIUnavailable(f"HTTP {resp.status_code}: {text}")
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            obj = json.loads(chunk)
                        except ValueError:
                            continue
                        delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                        piece = delta.get("content")
                        if piece:
                            yield piece
            _record_success()
        except Exception as exc:  # noqa: BLE001
            _record_failure()
            raise AIUnavailable(f"AI 流式调用失败：{exc}") from exc

    async def health(self) -> bool:
        if not self.cfg.base_url:
            return False
        try:
            await self.chat(
                [{"role": "user", "content": "ping"}],
                temperature=0.0,
                max_tokens=8,
            )
            return True
        except AIUnavailable:
            return False


class CustomHttpProvider:
    """扩展点（docs/07 §1.2）：自研网关/非标准协议。V1 未实现，调用即降级。"""

    name = PROVIDER_CUSTOM_HTTP

    def __init__(self, cfg: AiConfig | None = None) -> None:
        self.cfg = cfg

    async def chat(self, messages: list[Message], **_kw: Any) -> str:
        raise AIUnavailable("CustomHttpProvider 尚未实现（V1 仅支持 OpenAI 兼容接口）")

    async def chat_stream(self, messages: list[Message], **kw: Any) -> AsyncIterator[str]:
        raise AIUnavailable("CustomHttpProvider 尚未实现")
        yield ""  # pragma: no cover

    async def health(self) -> bool:
        return False


def _extract_content(data: dict[str, Any]) -> str:
    try:
        choice = (data.get("choices") or [])[0]
        msg = choice.get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):  # 兼容部分网关的多段返回
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return str(content or "")
    except (IndexError, AttributeError, TypeError) as exc:  # pragma: no cover
        raise AIUnavailable(f"无法解析 AI 响应：{exc}") from exc


def usage_of(data: dict[str, Any]) -> tuple[int, int]:
    usage = data.get("usage") or {}
    return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


# ====================================================================== 工厂
def get_provider(cfg: AiConfig | None = None) -> AIProvider:
    cfg = cfg or config_from_settings()
    if (cfg.provider or PROVIDER_OPENAI_COMPAT) == PROVIDER_CUSTOM_HTTP:
        return CustomHttpProvider(cfg)  # type: ignore[return-value]
    return OpenAICompatProvider(cfg)  # type: ignore[return-value]


# ====================================================================== 对外调用（带熔断 + 降级）
async def call_ai(
    db: Any | None,
    *,
    biz_type: str,
    biz_id: int | None = None,
    user_id: int | None = None,
    messages: list[Message],
    json_schema: dict | None = None,
    temperature: float = 0.3,
    max_tokens: int | None = None,
    profile: str | None = None,
    fallback: Any | None = None,
    force_enabled: bool | None = None,
) -> AiResult:
    """调用 AI；失败/未启用/熔断时返回 `degraded=True` 并调用 `fallback()`（同步或异步均可）。

    不会抛异常（除非 fallback 自身抛错），调用方可直接用 `result.content`。
    """
    cfg = load_config(db)
    enabled = cfg.enabled if force_enabled is None else force_enabled
    started = time.perf_counter()
    model = cfg.model_for(profile)

    def _degraded(status: str, error: str | None) -> AiResult:
        content = ""
        if fallback is not None:
            try:
                content = fallback()
                if asyncio.iscoroutine(content):  # pragma: no cover - fallback 一般是同步
                    content = ""  # 不在事件循环里 await 同步 fallback 的协程
            except Exception as exc:  # noqa: BLE001
                logger.warning("AI fallback failed: %s", exc)
                content = ""
        duration = int((time.perf_counter() - started) * 1000)
        _write_log(
            db,
            biz_type=biz_type,
            biz_id=biz_id,
            user_id=user_id,
            model=model,
            status=status,
            error=(error or "")[:500] or None,
            duration_ms=duration,
        )
        return AiResult(content=str(content or ""), model=model, degraded=True, duration_ms=duration, status=status, error=error)

    if not enabled:
        return _degraded("skipped", "AI 未启用")
    if not cfg.base_url or not cfg.api_key:
        return _degraded("skipped", "AI 未配置 base_url/api_key")
    if breaker_open():
        return _degraded("skipped", "AI 服务熔断中，已降级")

    provider = get_provider(cfg)
    try:
        if isinstance(provider, CustomHttpProvider):
            raise AIUnavailable("CustomHttpProvider 未实现")
        content = await provider.chat(  # type: ignore[attr-defined]
            messages,
            json_schema=json_schema,
            temperature=temperature,
            max_tokens=max_tokens or cfg.max_tokens,
            model=model,
        )
        duration = int((time.perf_counter() - started) * 1000)
        if not content.strip():
            return _degraded("degraded", "AI 返回空内容")
        _write_log(
            db,
            biz_type=biz_type,
            biz_id=biz_id,
            user_id=user_id,
            model=model,
            status="success",
            duration_ms=duration,
        )
        return AiResult(content=content, model=model, degraded=False, duration_ms=duration)
    except (AIUnavailable, Exception) as exc:  # noqa: BLE001 - 一律降级
        logger.warning("AI call degraded (%s): %s", biz_type, exc)
        return _degraded("failed", str(exc))


def _write_log(
    db: Any | None,
    *,
    biz_type: str,
    biz_id: int | None,
    user_id: int | None,
    model: str | None,
    status: str,
    error: str | None = None,
    duration_ms: int = 0,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
) -> None:
    if db is None:
        return
    try:
        from app.modules.ai.models import AiCallLog

        db.add(
            AiCallLog(
                biz_type=biz_type,
                biz_id=biz_id,
                provider=PROVIDER_OPENAI_COMPAT,
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                status=status,
                error=error,
                duration_ms=duration_ms,
                user_id=user_id,
            )
        )
        db.flush()
    except Exception as exc:  # noqa: BLE001 - 记录失败不影响主流程（表可能不存在）
        logger.debug("write ai_call_log failed: %s", exc)


# ====================================================================== 模板兜底
def render_template_fallback(
    template_code: str,
    variables: dict[str, Any],
    *,
    content_md: str | None = None,
) -> str:
    """AI 不可用时的初稿：Jinja2 模板 + 事实字段，必定返回非空 Markdown。"""
    from app.modules.task.templates import get_template, render_template

    if content_md:
        return render_template(content_md, variables)
    tpl = get_template(template_code)
    return render_template(tpl["content_md"], variables)


def inline_template_fallback(title: str, variables: dict[str, Any], lines: list[str]) -> str:
    """更轻量的兜底：标题 + 若干"字段：值" + 可选建议步骤（用于自由模板/润色失败）。"""
    from app.modules.task.templates import INSPECT_HANDLING

    if not title:
        title = "运维任务"
    body = [f"# {title}", ""]
    for line in lines:
        body.append(line)
    body.append("")
    body.append("> 本段为模板兜底生成（AI 不可用），内容已包含事实字段，请人工补充结论。")
    if not lines:
        return render_template(INSPECT_HANDLING, variables)
    return "\n".join(body)


def parse_json_content(content: str) -> dict[str, Any] | None:
    """从 AI 返回中解析 JSON（容忍 ```json 围栏与前后空白/解释性文字）。"""
    if not content:
        return None
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except ValueError:
        pass
    start = content.find("{")
    end = content.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(content[start : end + 1])
            return data if isinstance(data, dict) else None
        except ValueError:
            return None
    return None
