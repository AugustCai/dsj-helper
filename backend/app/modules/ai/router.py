"""AI 系统配置（`/system/ai-config`、`/system/ai-logs`）。

注意：`/system/preferences` 由 backend-1 的 audit 模块提供，本模块**不**实现，避免路由重复。

⚠️ 路由顺序：**静态路径必须先于带 `{id}` 的路径声明**（`/system/ai-logs/stats` 早于其它规则）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, require_action, require_admin, require_page
from app.db.session import get_db
from app.modules.ai import provider as ai_provider
from app.modules.ai import service as ai_service

router = APIRouter()


class AiProfileIn(BaseModel):
    task_generate: str | None = None
    summary: str | None = None
    report: str | None = None
    image_recognize: str | None = Field(default=None, description="图片识别的视觉模型（需支持 vision，如 gpt-4o / qwen-vl）")


class AiConfigIn(BaseModel):
    enabled: bool | None = None
    provider: str | None = Field(default=None, description="openai / deepseek / azure / ollama（旧值 openai_compat 自动归一）")
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = Field(default=None, description="留空表示不修改")
    clear_api_key: bool = False
    timeout_sec: int | None = Field(default=None, ge=5, le=600)
    # 最大输出长度：支持到 256M（262144000）tokens；前端可用 K/M 输入
    max_tokens: int | None = Field(default=None, ge=1, le=ai_provider.MAX_MAX_TOKENS)
    temperature: float | None = Field(default=None, ge=0, le=2, description="0~2，0=最稳定")
    profiles: dict[str, str] | None = None


class AiTestIn(BaseModel):
    enabled: bool | None = None
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    timeout_sec: int | None = Field(default=None, ge=5, le=600)
    max_tokens: int | None = Field(default=None, ge=1, le=ai_provider.MAX_MAX_TOKENS)
    temperature: float | None = Field(default=None, ge=0, le=2)
    prompt: str | None = Field(default=None, description="测试提示词（可空，默认「请只回复 ok」）")


@router.get("/system/ai-config")
def get_ai_config(db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.ai.read"))) -> dict[str, Any]:
    cfg = ai_provider.load_config(db)
    out = ai_provider.public_config(cfg)
    out["stats"] = ai_service.ai_stats(db)
    return out


@router.put("/system/ai-config")
def update_ai_config(
    payload: AiConfigIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_admin),
) -> dict[str, Any]:
    """保存配置。

    温度、最大输出长度、超时都**只在字段出现时**覆盖（`exclude_unset`），
    因此只改一项不会把其它项重置回默认值；保存后立刻清熔断状态，下一次调用即生效。
    """
    data = payload.model_dump(exclude_unset=True)
    ai_provider.save_config(db, data, user_id=current.id)
    if data.get("enabled") is False or data.get("base_url") is not None or data.get("api_key"):
        ai_provider.clear_caches()
    _record_audit(db, current, data)
    db.commit()
    cfg = ai_provider.load_config(db)
    return ai_provider.public_config(cfg)


@router.post("/system/ai-config/test")
async def test_ai_config(
    payload: AiTestIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_admin),
):
    """连通性测试：未保存的表单值优先（按用户当前填的参数试，不用先保存）。"""
    cfg = ai_provider.load_config(db)
    payload = payload or AiTestIn()
    if payload.provider:
        cfg.provider = ai_provider.normalize_provider(payload.provider)
    if payload.base_url:
        cfg.base_url = payload.base_url
    if payload.model:
        cfg.model = payload.model
    if payload.api_key:
        cfg.api_key = payload.api_key
    if payload.timeout_sec:
        cfg.timeout_sec = payload.timeout_sec
    if payload.temperature is not None:
        cfg.temperature = ai_provider.clamp_temperature(payload.temperature)
    result = await ai_service.test_config(db, cfg, prompt=payload.prompt, user_id=current.id)
    db.commit()
    return result


@router.get("/system/ai-logs/stats")
def ai_log_stats(
    days: int = 7,
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.ai.read")),
):
    """AI 调用统计（AI 配置页「近 N 天」卡片）——静态路径，必须先于其它 /system/ai-logs 规则声明。"""
    return ai_service.ai_log_stats(db, days=days)


@router.get("/system/ai-logs")
def list_ai_logs(
    biz_type: str | None = None,
    scene: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-created_at",
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.ai.read")),
):
    params = parse_page(page, page_size, sort)
    return ai_service.list_ai_logs(
        db, params=params, biz_type=biz_type or scene, status=status, keyword=keyword
    )


@router.get("/system/ai-logs/scenes")
def ai_log_scenes(db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.ai.read"))):
    """场景字典（筛选下拉 + 中文名），静态路径同样先于其它规则。"""
    return ai_service.scene_options(db)


@router.get("/system/ai-logs/{log_id}")
def get_ai_log(log_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.ai.read"))):
    """单条调用详情（含提示词全文与响应全文）。"""
    return ai_service.get_ai_log(db, log_id)


def _record_audit(db: Session, current: CurrentUser, payload: dict[str, Any]) -> None:
    safe = {k: v for k, v in payload.items() if k != "api_key"}
    if payload.get("api_key"):
        safe["api_key"] = "***"
    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=current, action="system.ai_config", target_type="system_config", target_id="ai.config", after=safe)
    except Exception:  # noqa: BLE001 - 审计模块未就绪
        return
