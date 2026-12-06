"""AI 系统配置（`/system/ai-config`、`/system/ai-logs`）。

注意：`/system/preferences` 由 backend-1 的 audit 模块提供，本模块**不**实现，避免路由重复。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, require_admin, require_perm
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
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = Field(default=None, description="留空表示不修改")
    clear_api_key: bool = False
    timeout_sec: int | None = Field(default=None, ge=5, le=600)
    max_tokens: int | None = Field(default=None, ge=64, le=32000)
    profiles: dict[str, str] | None = None


class AiTestIn(BaseModel):
    enabled: bool | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    timeout_sec: int | None = None


@router.get("/system/ai-config")
def get_ai_config(db: Session = Depends(get_db), _: CurrentUser = Depends(require_perm("system:config"))) -> dict[str, Any]:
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
    data = payload.model_dump(exclude_unset=True)
    cfg = ai_provider.save_config(db, data, user_id=current.id)
    db.commit()
    ai_provider.clear_caches() if not cfg.enabled else None
    _record_audit(db, current, data)
    db.commit()
    return ai_provider.public_config(ai_provider.load_config(db))


@router.post("/system/ai-config/test")
async def test_ai_config(
    payload: AiTestIn | None = None,
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_admin),
):
    cfg = ai_provider.load_config(db)
    payload = payload or AiTestIn()
    if payload.base_url:
        cfg.base_url = payload.base_url
    if payload.model:
        cfg.model = payload.model
    if payload.api_key:
        cfg.api_key = payload.api_key
    if payload.timeout_sec:
        cfg.timeout_sec = payload.timeout_sec
    if payload.enabled is not None:
        cfg.enabled = payload.enabled
    result = await ai_service.test_config(db, cfg)
    db.commit()
    return result


@router.get("/system/ai-logs/stats")
def ai_log_stats(
    days: int = 7,
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_perm("system:config")),
):
    """AI 调用统计（AI 配置页「近 N 天」卡片）——静态路径，必须先于其它 /system/ai-logs 规则声明。"""
    return ai_service.ai_log_stats(db, days=days)


@router.get("/system/ai-logs")
def list_ai_logs(
    biz_type: str | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-created_at",
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_perm("system:config")),
):
    params = parse_page(page, page_size, sort)
    return ai_service.list_ai_logs(db, params=params, biz_type=biz_type, status=status)


def _record_audit(db: Session, current: CurrentUser, payload: dict[str, Any]) -> None:
    safe = {k: v for k, v in payload.items() if k != "api_key"}
    if payload.get("api_key"):
        safe["api_key"] = "***"
    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=current, action="system.ai_config", target_type="system_config", target_id="ai.config", after=safe)
    except Exception:  # noqa: BLE001 - 审计模块未就绪
        return
