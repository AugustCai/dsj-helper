"""周报 AI 段（docs/25 §4.5 / §5.3）——**只写「本周工作总结」一段**。

与 v1 的 `ai_service.write_report_narrative()` 的区别：

| v1 | v2 |
|----|----|
| 系统提示词**写死在代码里** | 取 `report_template.prompt_system / prompt_user`（管理员可改） |
| 写"总结 + 建议"塞到正文末尾 | 只产出一段文字，由模板变量 `{{ai_summary}}` 定位到「本周工作总结」章节 |
| 失败返回空串，整份报告只剩统计 | 失败填**占位句**，其余四个章节照常完整 |

## 降级口径（AGENTS.md §5.7）

- `AI_ENABLED=false` / 模板 `ai_enabled=false` → 直接返回 `status="skipped"`，不调用、不记录失败；
- 调用失败 / 熔断 → `status="failed"`，`content` 为占位句；
- 所有分支都**不抛异常**：AI 挂掉不能让整份周报失败。
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.modules.report import placeholders

logger = get_logger(__name__)

_SQL_CAP = 12000  # 送进 AI 的事实数据上限（token 友好）


def _facts_payload(
    *,
    user_name: str,
    period_label: str,
    period_range: str,
    items: list[dict[str, Any]],
    counts: dict[str, int],
    alerts: dict[str, Any] | None,
) -> dict[str, Any]:
    tasks: list[dict[str, Any]] = []
    for it in items:
        tasks.append(
            {
                "task_no": it.get("task_no"),
                "title": it.get("title"),
                "category": it.get("category_path"),
                "outcome": it.get("outcome"),
                "status": it.get("status"),
                "priority": it.get("priority"),
                "hours": it.get("hours"),
                "summary": it.get("progress_summary"),
            }
        )
    return {
        "user_name": user_name,
        "period": {"label": period_label, "range": period_range},
        "counts": counts,
        "tasks": tasks,
        "alerts": alerts or {},
    }


async def write_summary(
    db: Session,
    *,
    report_id: int | None,
    user_id: int | None,
    prompt_system: str,
    prompt_user: str,
    ctx: dict[str, Any],
    items: list[dict[str, Any]],
    counts: dict[str, int],
    alerts: dict[str, Any] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """生成「本周工作总结」。返回 `{content, status, model, degraded, error}`。"""
    from app.modules.ai import provider as ai_provider
    from app.modules.report import template_service

    facts = _facts_payload(
        user_name=str(ctx.get("user_name") or ""),
        period_label=str(ctx.get("period_label") or ""),
        period_range=str(ctx.get("period_range") or ""),
        items=items,
        counts=counts,
        alerts=alerts,
    )
    ctx_with_facts = {**ctx, "facts_json": json.dumps(facts, ensure_ascii=False, default=str)[:_SQL_CAP]}

    system_text = template_service.render_prompt(prompt_system, ctx_with_facts).strip()
    user_text = template_service.render_prompt(prompt_user, ctx_with_facts).strip()
    if not system_text or not user_text:
        return {
            "content": placeholders.AI_SUMMARY_DISABLED,
            "status": "skipped",
            "model": None,
            "degraded": True,
            "error": "模板提示词为空",
        }

    messages = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": user_text},
    ]
    try:
        from app.modules.ai.models import BIZ_REPORT

        result = await ai_provider.call_ai(
            db,
            biz_type=BIZ_REPORT,
            biz_id=report_id,
            user_id=user_id,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            profile="report",
            fallback=lambda: "",
        )
    except Exception as exc:  # noqa: BLE001 - call_ai 正常不抛，双保险
        logger.warning("周报 AI 调用异常：%s", exc)
        return {
            "content": placeholders.AI_SUMMARY_FAILED,
            "status": "failed",
            "model": None,
            "degraded": True,
            "error": str(exc)[:300],
        }

    text = _strip_code_fence(result.content or "").strip()
    if result.degraded or not text:
        return {
            "content": placeholders.AI_SUMMARY_FAILED if result.status != "skipped" else placeholders.AI_SUMMARY_DISABLED,
            "status": "failed" if result.status != "skipped" else "skipped",
            "model": result.model,
            "degraded": True,
            "error": (result.error or "")[:300] or None,
        }
    return {"content": text, "status": "success", "model": result.model, "degraded": False, "error": None}


def _strip_code_fence(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines:
            lines = lines[1:]
        while lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        t = "\n".join(lines)
    return t.strip()


__all__ = ["write_summary"]
