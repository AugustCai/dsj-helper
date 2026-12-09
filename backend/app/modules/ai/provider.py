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

# ---------------------------------------------------------------------------
# Provider 选项（前端「AI 配置 → Provider」下拉用的就是这些 value）。
#
# ⚠️ 历史坑：前端下拉曾提交 `openai / deepseek / azure / ollama`，而后端把 `provider` 当作
# **实现类型**（只认 `openai_compat`）消费；更糟的是 `load_config()` 用
# `data.get("provider") or cfg.provider` 读——空字典/脏数据会直接抛异常，变成
# 「温度改了不生效、Provider 加载不出来」。现在：
#   1. `provider` 就是上面的选项值（渲染层配置，不影响「都走 OpenAI 兼容协议」这一事实）；
#   2. 旧值 `openai_compat` / `openai-compat` / `custom_http` 统一归一化为 `openai`；
#   3. `load_config()` 对任何脏字段都容错，绝不因一条配置读失败而整页空掉。
# ---------------------------------------------------------------------------
PROVIDER_OPENAI = "openai"
PROVIDER_DEEPSEEK = "deepseek"
PROVIDER_AZURE = "azure"
PROVIDER_OLLAMA = "ollama"

PROVIDER_OPTIONS: tuple[tuple[str, str], ...] = (
    (PROVIDER_OPENAI, "OpenAI 兼容"),
    (PROVIDER_DEEPSEEK, "DeepSeek"),
    (PROVIDER_AZURE, "Azure OpenAI"),
    (PROVIDER_OLLAMA, "本地 Ollama"),
)
VALID_PROVIDERS = frozenset(code for code, _ in PROVIDER_OPTIONS)
_PROVIDER_ALIASES = {
    "openai_compat": PROVIDER_OPENAI,
    "openai-compat": PROVIDER_OPENAI,
    "openai_compatible": PROVIDER_OPENAI,
    "custom_http": PROVIDER_OPENAI,
    "": PROVIDER_OPENAI,
}

# Azure 需要 `api-version` 查询参数；默认值可在 base_url 里自带 `?api-version=` 覆盖
AZURE_API_VERSION = "2024-06-01"

DEFAULT_PROVIDER_BASE_URL = {
    PROVIDER_OPENAI: "https://api.openai.com/v1",
    PROVIDER_DEEPSEEK: "https://api.deepseek.com/v1",
    PROVIDER_AZURE: "https://<resource>.openai.azure.com/openai/deployments/<deployment>",
    PROVIDER_OLLAMA: "http://127.0.0.1:11434/v1",
}

# 温度 / 最大输出长度边界（与前端一致）：最大输出支持到 256M tokens
MIN_TEMPERATURE = 0.0
MAX_TEMPERATURE = 2.0
MIN_MAX_TOKENS = 1
MAX_MAX_TOKENS = 256 * 1024 * 1024

Message = dict[str, str]


# ====================================================================== 数据结构
@dataclass
class AiConfig:
    enabled: bool = False
    provider: str = PROVIDER_OPENAI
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

    def resolve_temperature(self, override: float | None = None) -> float:
        """单次调用显式传入的温度优先；否则用「AI 配置页」保存的温度。"""
        value = self.temperature if override is None else override
        return clamp_temperature(value)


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


def clamp_temperature(value: Any, default: float = 0.3) -> float:
    """温度归一化：非法值回落默认，越界夹到 [0, 2]（保留 1 位小数语义不做截断）。"""
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(default)
    if num != num:  # NaN
        return float(default)
    return round(min(max(num, MIN_TEMPERATURE), MAX_TEMPERATURE), 2)


def clamp_max_tokens(value: Any, default: int = 4000) -> int:
    """最大输出 tokens 归一化：非法值回落默认，越界夹到 [1, 256M]。"""
    try:
        num = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return int(default)
    return min(max(num, MIN_MAX_TOKENS), MAX_MAX_TOKENS)


def normalize_provider(value: Any) -> str:
    """Provider 归一化：未知/旧值（openai_compat、custom_http）一律回到 `openai`。"""
    code = str(value or "").strip().lower()
    code = _PROVIDER_ALIASES.get(code, code)
    return code if code in VALID_PROVIDERS else PROVIDER_OPENAI


def provider_label(code: str) -> str:
    return dict(PROVIDER_OPTIONS).get(normalize_provider(code), code)


# ====================================================================== 配置读写
def config_from_settings() -> AiConfig:
    return AiConfig(
        enabled=bool(settings.AI_ENABLED),
        provider=normalize_provider(getattr(settings, "AI_PROVIDER", "openai")),
        base_url=settings.AI_BASE_URL,
        api_key=settings.AI_API_KEY,
        model=settings.AI_MODEL,
        timeout_sec=int(settings.AI_TIMEOUT_SEC),
        max_tokens=clamp_max_tokens(settings.AI_MAX_TOKENS),
        temperature=clamp_temperature(getattr(settings, "AI_TEMPERATURE", 0.3)),
    )


def load_config(db: Any | None = None) -> AiConfig:
    """读取 AI 配置：库（system_config）优先，字段缺失/脏值时回落到 settings。

    任何一个字段解析失败都只影响该字段——绝不整页抛异常（前端会因此显示"配置加载不出来"）。
    """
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
    if not isinstance(data, dict):  # pragma: no cover - 脏数据
        return cfg
    enc = data.get("api_key_enc")
    if enc:
        try:
            cfg.api_key = decrypt_secret(bytes.fromhex(enc)) if isinstance(enc, str) else ""
        except Exception:  # noqa: BLE001  - MASTER_KEY 变更时降级
            cfg.api_key = ""
    elif data.get("api_key"):
        # 兼容明文写入（管理员直接写 system_config）——读取后仍按加密值优先
        cfg.api_key = str(data["api_key"])
    if "enabled" in data:
        cfg.enabled = bool(data["enabled"])
    if data.get("provider"):
        cfg.provider = normalize_provider(data["provider"])
    if data.get("base_url"):
        cfg.base_url = str(data["base_url"]).strip()
    if data.get("model"):
        cfg.model = str(data["model"]).strip()
    if data.get("timeout_sec"):
        try:
            cfg.timeout_sec = max(5, min(int(data["timeout_sec"]), 600))
        except (TypeError, ValueError):
            pass
    if data.get("max_tokens"):
        cfg.max_tokens = clamp_max_tokens(data["max_tokens"], cfg.max_tokens)
    if "temperature" in data and data.get("temperature") is not None:
        cfg.temperature = clamp_temperature(data["temperature"], cfg.temperature)
    profiles = data.get("profiles")
    if isinstance(profiles, dict):
        cfg.profiles = {str(k): str(v) for k, v in profiles.items() if v}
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
    """保存 AI 配置：api_key 用 `encrypt_secret` 加密后落库；空字符串表示"不修改"。

    `temperature` / `max_tokens` / `timeout_sec` 用 `is not None` 判断（旧实现用真值判断，
    温度填 0 会被静默丢弃——"温度改不了"的根因之一）。
    """
    from app.core.timeutil import now_utc
    from app.modules.audit.models import SystemConfig

    existing = _get_system_config(db, CONFIG_KEY)
    data: dict[str, Any] = {}
    if existing is not None:
        try:
            loaded = json.loads(existing.config_value or "{}")
            data = loaded if isinstance(loaded, dict) else {}
        except (ValueError, TypeError):
            data = {}
    if "api_key" in payload and payload["api_key"]:
        data["api_key_enc"] = encrypt_secret(str(payload["api_key"])).hex()
        data.pop("api_key", None)
    elif payload.get("clear_api_key"):
        data.pop("api_key_enc", None)
        data.pop("api_key", None)
    for key in ("enabled", "base_url", "model"):
        if key in payload and payload[key] is not None:
            value = payload[key]
            data[key] = value.strip() if isinstance(value, str) else value
    if payload.get("provider") is not None:
        data["provider"] = normalize_provider(payload["provider"])
    if payload.get("timeout_sec") is not None:
        data["timeout_sec"] = max(5, min(int(payload["timeout_sec"]), 600))
    if payload.get("max_tokens") is not None:
        data["max_tokens"] = clamp_max_tokens(payload["max_tokens"])
    if payload.get("temperature") is not None:
        data["temperature"] = clamp_temperature(payload["temperature"])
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
    """脱敏后的配置视图（api_key 只返回掩码）。

    同时返回 `api_key_set / api_key_mask / test_ok` 与 `provider_options`——前端「AI 配置」页
    直接按这些字段回填，避免"保存后再打开看起来没生效"。
    """
    from app.core.config import settings as _s

    return {
        "enabled": cfg.enabled,
        "provider": normalize_provider(cfg.provider),
        "provider_options": [{"value": code, "label": label} for code, label in PROVIDER_OPTIONS],
        "base_url": cfg.base_url,
        "model": cfg.model,
        "timeout_sec": cfg.timeout_sec,
        "max_tokens": cfg.max_tokens,
        "max_tokens_limit": MAX_MAX_TOKENS,
        "temperature": cfg.temperature,
        "profiles": cfg.profiles,
        "api_key_masked": mask_secret(cfg.api_key) if cfg.api_key else "",
        "api_key_mask": mask_secret(cfg.api_key) if cfg.api_key else "",
        "api_key_set": bool(cfg.api_key),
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
    """任何 OpenAI 兼容接口（`{base_url}/chat/completions`）。

    Provider 选项（openai / deepseek / azure / ollama）只影响 **URL、鉴权头与个别请求参数**：
    - openai / deepseek / ollama：`{base}/chat/completions` + `Authorization: Bearer`；
      base_url 留空时使用对应默认地址（Ollama 不会帮你起服务，仍需管理员填真实地址）；
    - azure：base_url 形如 `https://<resource>.openai.azure.com/openai/deployments/<部署名>`，
      `{base}/chat/completions?api-version=...` + `api-key` 头（base_url 自带 api-version 时沿用）；
    - ollama：额外附带 `options.num_predict`，老版本 Ollama 不认 `max_tokens`。
    """

    name = PROVIDER_OPENAI_COMPAT

    def __init__(self, cfg: AiConfig) -> None:
        self.cfg = cfg

    @property
    def provider_code(self) -> str:
        return normalize_provider(self.cfg.provider)

    def _base(self) -> str:
        base = (self.cfg.base_url or "").strip().rstrip("/")
        if not base:
            # 默认地址只给 openai / deepseek；azure / ollama 必须显式配置
            default = DEFAULT_PROVIDER_BASE_URL.get(self.provider_code, "")
            base = default.rstrip("/") if "<" not in default else ""
        return base

    def _url(self) -> str:
        base = self._base()
        if base.endswith("/chat/completions"):
            url = base
        else:
            url = f"{base}/chat/completions"
        if self.provider_code == PROVIDER_AZURE and "api-version=" not in url:
            url = f"{url}{'&' if '?' in url else '?'}api-version={AZURE_API_VERSION}"
        return url

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if not self.cfg.api_key:
            return headers
        if self.provider_code == PROVIDER_AZURE:
            headers["api-key"] = self.cfg.api_key
        else:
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
        if self.provider_code == PROVIDER_OLLAMA:
            options = self._ollama_options()
            options["num_predict"] = int(max_tokens)
            body["options"] = options
        return body

    def _ollama_options(self) -> dict[str, Any]:
        return {"temperature": float(self.cfg.temperature)}

    async def chat(
        self,
        messages: list[Message],
        *,
        json_schema: dict | None = None,
        temperature: float | None = None,
        max_tokens: int = 4000,
        model: str | None = None,
    ) -> str:
        return (await self.complete(
            messages,
            json_schema=json_schema,
            temperature=temperature,
            max_tokens=max_tokens,
            model=model,
        ))[0]

    async def complete(
        self,
        messages: list[Message],
        *,
        json_schema: dict | None = None,
        temperature: float | None = None,
        max_tokens: int = 4000,
        model: str | None = None,
    ) -> tuple[str, tuple[int, int]]:
        """调用并返回 `(正文, (prompt_tokens, completion_tokens))`——token 用量进调用日志。"""
        import httpx

        if not self._base():
            raise AIUnavailable("AI base_url 未配置")
        temp = self.cfg.resolve_temperature(temperature)
        body = self._payload(messages, json_schema=json_schema, temperature=temp, max_tokens=max_tokens)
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
                return _extract_content(data), usage_of(data)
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

        body = self._payload(
            messages,
            stream=True,
            temperature=self.cfg.resolve_temperature(kw.get("temperature")),
            max_tokens=kw.get("max_tokens") or self.cfg.max_tokens,
        )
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
    """Provider 工厂。

    真实实现只有一种「OpenAI 兼容」；`cfg.provider`（openai/deepseek/azure/ollama）只决定
    URL 与鉴权头的差异，因此这里不再按 provider 分叉——历史值 `custom_http` 也已归一为 openai。
    """
    cfg = cfg or config_from_settings()
    return OpenAICompatProvider(cfg)  # type: ignore[return-value]


# ====================================================================== 对外调用（带熔断 + 降级）
def _log_messages(
    messages: list[Message],
    *,
    transport_error: str | None = None,
    response_error: str | None = None,
) -> list[dict[str, Any]]:
    """剥掉内联图片 base64，其余原样保留（调用详情里要能看全提示词）。"""
    out: list[dict[str, Any]] = []
    for msg in messages or []:
        content = msg.get("content")
        if isinstance(content, list):
            parts: list[Any] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    parts.append({"type": "image_url", "image_url": {"url": "（图片已省略）"}})
                else:
                    parts.append(part)
            content = parts
        out.append({"role": msg.get("role"), "content": content})
    if transport_error:
        out.append({"role": "system", "content": f"【链路错误】{transport_error}"})
    if response_error:
        out.append({"role": "system", "content": f"【响应类型】{response_error}"})
    return out


def render_log_prompt(messages: list[dict[str, Any]]) -> str:
    """把消息数组渲染成可读文本（调用详情「提示词」块）。"""
    import json as _json

    chunks: list[str] = []
    for msg in messages:
        role = msg.get("role") or "unknown"
        content = msg.get("content")
        text = content if isinstance(content, str) else _json.dumps(content, ensure_ascii=False, default=str)
        chunks.append(f"### {role}\n{text}")
    return "\n\n".join(chunks)


def _clip(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    return text if len(text) <= limit else text[:limit] + f"\n…（已截断，原文 {len(text)} 字符）"


def _user_name(db: Any, user_id: int | None) -> str | None:
    if db is None or not user_id:
        return None
    try:
        from app.modules.user.models import SysUser

        user = db.get(SysUser, user_id)
        if user is None:
            return None
        return getattr(user, "display_name", None) or getattr(user, "username", None)
    except Exception:  # noqa: BLE001
        return None


async def call_ai(
    db: Any | None,
    *,
    biz_type: str,
    biz_id: int | None = None,
    user_id: int | None = None,
    messages: list[Message],
    json_schema: dict | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    profile: str | None = None,
    fallback: Any | None = None,
    force_enabled: bool | None = None,
) -> AiResult:
    """调用 AI；失败/未启用/熔断时返回 `degraded=True` 并调用 `fallback()`（同步或异步均可）。

    - `temperature` 不传 → 使用「AI 配置」里保存的温度（配置页改了就生效）；
    - 每次调用都写一条 `ai_call_log`（含提示词、响应、耗时、token、用户），供「AI 调用详情」排查；
    - 不会抛异常（除非 fallback 自身抛错），调用方可直接用 `result.content`。
    """
    cfg = load_config(db)
    enabled = cfg.enabled if force_enabled is None else force_enabled
    started = time.perf_counter()
    model = cfg.model_for(profile)
    temp = cfg.resolve_temperature(temperature)
    limit = max_tokens or cfg.max_tokens
    log_messages = _log_messages(messages)

    def _write(status: str, *, prompt: list[dict[str, Any]] | None = None, **extra: Any) -> None:
        _write_log(
            db,
            biz_type=biz_type,
            biz_id=biz_id,
            user_id=user_id,
            model=model,
            provider=cfg.provider,
            status=status,
            temperature=temp,
            max_tokens=limit,
            prompt=render_log_prompt(log_messages if prompt is None else prompt),
            **extra,
        )

    def _degraded(
        status: str,
        error: str | None,
        *,
        transport: str | None = None,
        response: str | None = None,
    ) -> AiResult:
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
        logged = log_messages + _log_messages([], transport_error=transport) if transport else log_messages
        _write(
            status,
            error=(error or "")[:500] or None,
            duration_ms=duration,
            prompt=logged,
            response=response,
            user_name=_user_name(db, user_id),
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
        content, usage = await provider.complete(  # type: ignore[attr-defined]
            messages,
            json_schema=json_schema,
            temperature=temp,
            max_tokens=limit,
            model=model,
        )
        duration = int((time.perf_counter() - started) * 1000)
        prompt_tokens, completion_tokens = usage
        estimated = not (prompt_tokens or completion_tokens)
        if not content.strip():
            return _degraded("degraded", "AI 返回空内容", response=content)
        _write(
            "success",
            duration_ms=duration,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            tokens_estimated=estimated,
            response=content,
            user_name=_user_name(db, user_id),
        )
        return AiResult(
            content=content,
            model=model,
            degraded=False,
            duration_ms=duration,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
    except (AIUnavailable, Exception) as exc:  # noqa: BLE001 - 一律降级
        logger.warning("AI call degraded (%s): %s", biz_type, exc)
        return _degraded("failed", str(exc), transport=str(exc))


def _write_log(
    db: Any | None,
    *,
    biz_type: str,
    biz_id: int | None,
    user_id: int | None,
    model: str | None,
    status: str,
    provider: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    prompt: str | None = None,
    response: str | None = None,
    error: str | None = None,
    duration_ms: int = 0,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    tokens_estimated: bool = False,
    user_name: str | None = None,
) -> None:
    """写 `ai_call_log`。**只 flush 不提交**——提交由调用方（请求/降级事务边界）负责。

    任何异常都吞掉：审计日志写失败绝不能影响 AI 主流程（表可能未迁移）。
    """
    if db is None:
        return
    try:
        from app.modules.ai.models import PROMPT_MAX_CHARS, RESPONSE_MAX_CHARS, AiCallLog

        db.add(
            AiCallLog(
                biz_type=str(biz_type)[:32],
                biz_id=biz_id,
                provider=str(provider or PROVIDER_OPENAI),
                model=(str(model)[:128] if model else None),
                temperature=temperature,
                max_tokens=max_tokens,
                prompt=_clip(prompt, PROMPT_MAX_CHARS),
                response=_clip(response, RESPONSE_MAX_CHARS),
                prompt_tokens=int(prompt_tokens or 0),
                completion_tokens=int(completion_tokens or 0),
                tokens_estimated=bool(tokens_estimated),
                status=status,
                error=error,
                duration_ms=int(duration_ms or 0),
                user_id=user_id,
                user_name=user_name,
            )
        )
        db.flush()
    except Exception as exc:  # noqa: BLE001 - 记录失败不影响主流程（表可能不存在）
        logger.debug("write ai_call_log failed: %s", exc)



# ====================================================================== 模板兜底
def render_template_fallback(
    template: str | None,
    variables: dict[str, Any],
    *,
    task_type: str | None = None,
    content_md: str | None = None,
) -> str:
    """AI 不可用时的初稿：Jinja2 模板 + 事实字段，必定返回非空 Markdown。

    docs/22 §4.8：原签名是 `(template_code, ...)` 内部 `get_template(code)` 取旧模板；
    `task/templates.py` 已删除，改成**直接传模板正文**（调用方从任务分类 `content_template` 取）：

    - `template`：正文模板（Jinja2，可用 `{{变量}}`）；空则返回空串；
    - `content_md`：兼容旧关键字（与 `template` 同义，传了优先）；
    - `task_type`：模板为空时的**最后兜底骨架选择**（ops 摘要式 / project Markdown），
      保证"分类没配模板"时 AI 失败仍有一份可用的初稿。
    """
    from app.modules.task.categories import render_template

    body = content_md if content_md is not None else template
    if body and str(body).strip():
        return render_template(str(body), variables)
    return _builtin_skeleton(task_type)


def _builtin_skeleton(task_type: str | None = None) -> str:
    """兜底骨架（分类没配正文模板时用）。

    - 运维任务：摘要式纯文本（详情页按纯文本 textarea 展示，不渲染 Markdown）；
    - 专项任务：Markdown 四段式。

    刻意短：模板兜底只是"别让正文空白"，用户真正要填的内容靠分类模板 + AI 生成。
    """
    if (task_type or "").strip() == "project":
        return (
            "# 任务\n\n"
            "#### 背景\n- 提出人：　提出日期：\n\n"
            "#### 现状\n- \n\n"
            "#### 计划\n- [ ] \n\n"
            "#### 结论\n（完成后填写）\n"
        )
    return "问题现象：\n影响范围：\n处理方式：\n验证结果：\n"


def inline_template_fallback(title: str, variables: dict[str, Any], lines: list[str]) -> str:
    """更轻量的兜底：标题 + 若干"字段：值" + 可选建议步骤（用于自由模板/润色失败）。"""
    from app.modules.task.categories import render_template

    if not title:
        title = "运维任务"
    body = [f"# {title}", ""]
    for line in lines:
        body.append(line)
    body.append("")
    body.append("> 本段为模板兜底生成（AI 不可用），内容已包含事实字段，请人工补充结论。")
    if not lines:
        return render_template(_builtin_skeleton("project"), variables)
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
