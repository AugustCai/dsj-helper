"""图片识别生成运维任务（聊天记录 / 报错截图 / 监控截图 → 结构化任务）。

流程：
1. 读取上传图片（`file_object`）→ base64；
2. 调 AI（OpenAI 兼容 **Vision**：`content` 为 `[{type:text},{type:image_url}]`）识别内容，输出 JSON；
3. 校验/裁剪 AI 结果（容错：字段缺失、类型错误、非 JSON 文本）；
4. **降级**：AI 不可用/未配置视觉模型/返回不可用 → 返回 `needs_manual=true` + 空表单，
   同时提供"已识别的文字占位"——绝不伪造聊天内容；用户可手工补充后建任务；
5. 由 `app.modules.task.service.create_task_from_recognized` 落库任务 + 关联原图。

安全：图片只在服务端内网读取并以 data URL 发给 AI；AI 返回的 Markdown 只做结构校验，不执行任何内容。
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.storage import get_store
from app.modules.ai import provider as ai_provider
from app.modules.ai.prompt_registry import get_prompt
from app.modules.ai import service as ai_service  # noqa: F401  （保持与其它 ai 子模块一致的默认提示词目录）

logger = get_logger(__name__)

BIZ_IMAGE_RECOGNIZE = "image_recognize"

SUPPORTED_IMAGE_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_COUNT = 5

# 提示词已迁到 prompt_registry.PROMPT_IMAGE_RECOGNIZE（docs/26）


def _item_key(text: str, fallback: int) -> str:
    m = re.search(r"\[\[ITEM_(\d+)\]\]", text or "")
    return f"IMG_{int(m.group(1))}" if m else f"IMG_{fallback}"


def _load_image(db: Session, file_id: int) -> tuple[bytes, str]:
    from app.core.errors import not_found
    from app.modules.file import service as file_service

    row = file_service.get_or_404(db, file_id)
    if not row.is_image:
        from app.core.errors import validation_error

        raise validation_error(f"文件 {file_id} 不是图片")
    if (row.size or 0) > MAX_IMAGE_BYTES:
        from app.core.errors import validation_error

        raise validation_error("图片超过 10MB，请压缩后再上传")
    data, mime = get_store().get(row.object_key)
    mime = (mime or row.mime or "image/png").split(";")[0].strip()
    if mime not in SUPPORTED_IMAGE_MIME:
        mime = "image/png"
    if not data:
        raise not_found("图片")
    return data, mime


def _build_vision_messages(db: Any, images: list[tuple[bytes, str, str]]) -> list[dict[str, Any]]:
    """images: [(bytes, mime, label)]。

    `db` 只用于取提示词（docs/26：管理员可在「AI 配置 → 提示词」改识别提示词）。
    """
    parts: list[dict[str, Any]] = [
        {"type": "text", "text": "下面是问题反馈图片，请按要求输出 JSON。每张图片前有编号说明，输出 JSON 时可在对应字段用 [[ITEM_n]] 标注来源。"}
    ]
    for idx, (data, mime, label) in enumerate(images, start=1):
        parts.append({"type": "text", "text": f"第 {idx} 张图片 [[ITEM_{idx}]]（{label}）："})
        b64 = base64.b64encode(data).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "high"}})
    return [
        {"role": "system", "content": get_prompt(db, BIZ_IMAGE_RECOGNIZE)},
        {"role": "user", "content": parts},
    ]


def _normalize(data: dict[str, Any]) -> dict[str, Any]:
    """裁剪与容错：把 AI 的 JSON 变成稳定的结构。"""
    def _s(key: str, limit: int = 2000) -> str:
        v = data.get(key)
        if v is None:
            return ""
        return str(v).strip()[:limit]

    kind = _s("kind", 32) or "other"
    if kind not in {"chat", "error_screenshot", "monitor", "table", "other"}:
        kind = "other"
    category = _s("category", 32) or "other"
    if category not in {"data_missing", "data_wrong", "data_delay", "job_failed", "perf", "permission", "other"}:
        category = "other"
    from app.modules.task.models import parse_priority

    # AI 按提示词输出「高/中/低」，同时兼容旧提示词/历史输出 P1/P2/P3；统一落内部码
    priority = parse_priority(_s("priority", 8), default="P2") or "P2"
    tables_raw = data.get("related_tables") or []
    if isinstance(tables_raw, str):
        tables_raw = [t for t in re.split(r"[,，\s]+", tables_raw) if t]
    tables = [str(t).strip() for t in tables_raw if str(t).strip()][:10]
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    return {
        "kind": kind,
        "reporter": _s("reporter", 64),
        "reported_at": _s("reported_at", 32),
        "problem": _s("problem", 255),
        "detail": _s("detail", 4000),
        "category": category,
        "priority": priority,
        "related_tables": tables,
        "expected": _s("expected", 255),
        "confidence": confidence,
    }


def _fallback_title(info: dict[str, Any], labels: list[str]) -> str:
    problem = info.get("problem") or ""
    if problem:
        return f"【图片反馈】{problem}"[:255]
    who = info.get("reporter") or "未知反馈人"
    when = info.get("reported_at") or "时间不详"
    return f"【图片反馈】{who} 反馈的问题（{when}）"[:255]


async def recognize(
    db: Session,
    *,
    file_ids: list[int],
    user_id: int | None = None,
    hint: str | None = None,
) -> dict[str, Any]:
    """识别图片 → 结构化任务信息（不落库）。返回 `info / degraded / needs_manual / images / model`。"""
    if not file_ids:
        from app.core.errors import validation_error

        raise validation_error("请至少上传 1 张图片")
    if len(file_ids) > MAX_IMAGE_COUNT:
        from app.core.errors import validation_error

        raise validation_error(f"最多一次识别 {MAX_IMAGE_COUNT} 张图片")

    images = []
    for fid in file_ids:
        data, mime = _load_image(db, fid)
        images.append((data, mime, f"file_id={fid}"))

    messages = _build_vision_messages(db, images)
    if hint:
        # 用户补充的上下文（如"这是我们交易群的聊天记录"）
        messages.append({"role": "user", "content": f"补充说明：{hint}"})

    empty_info = _normalize({})
    result = await ai_provider.call_ai(
        db,
        biz_type=BIZ_IMAGE_RECOGNIZE,
        biz_id=file_ids[0],
        user_id=user_id,
        messages=messages,
        json_schema={"type": "object"},
        # 温度跟随「AI 配置」页（识别类场景由管理员自己调低），不再写死 0.1
        temperature=None,
        max_tokens=2000,
        profile="image_recognize",
        fallback=lambda: json.dumps({"info": empty_info}, ensure_ascii=False),
    )

    parsed = ai_provider.parse_json_content(result.content) or {}
    info = _normalize(parsed.get("info") if isinstance(parsed.get("info"), dict) else parsed)

    needs_manual = bool(result.degraded) and not (
        info.get("problem") or info.get("reporter") or info.get("reported_at")
    )
    labels = [f"file_id={fid}" for fid in file_ids]
    return {
        "info": info,
        "degraded": bool(result.degraded),
        "needs_manual": needs_manual,
        "title": _fallback_title(info, labels),
        "images": [{"file_id": fid} for fid in file_ids],
        "model": result.model,
        "ai_status": result.status,
        "error": result.error,
        "notice": (
            "AI 识别不可用，已返回空表单，请手工补充反馈人/问题/时间后再创建任务"
            if needs_manual
            else ("AI 识别完成，请核对后创建任务" if not result.degraded else "AI 部分不可用，请核对识别结果")
        ),
    }


async def generate_content(db: Session, *, info: dict[str, Any], title: str, user_id: int | None = None) -> dict[str, Any]:
    """把识别结果润色成定式正文（AI 不可用自动降级为 build_task_content）。"""
    from app.modules.ai import service as ai_service

    return await ai_service.generate_task_from_image(db, info=info, title=title, user_id=user_id)


def build_task_content(info: dict[str, Any], *, title: str) -> str:
    """把识别结果渲染成符合"起因/经过/结果"定式的 Markdown（降级/兜底路径）。"""
    reporter = info.get("reporter") or "待确认"
    reported_at = info.get("reported_at") or "待确认"
    problem = info.get("problem") or "待确认"
    detail = info.get("detail") or "（图片中未识别到详细内容）"
    tables = "、".join(f"`{t}`" for t in info.get("related_tables") or []) or "待确认"
    expected = info.get("expected") or "待确认"
    return f"""---
source: image
reporter: {reporter}
reported_at: {reported_at}
---

# {title}

## 一、概述
- **反馈人**：{reporter}
- **反馈时间**：{reported_at}
- **问题摘要**：{problem}
- **涉及资源**：{tables}
- **期望结果**：{expected}
- **来源**：图片反馈（聊天记录/截图识别）

## 二、起因
- 反馈描述：{detail}

## 三、经过
- {reported_at} {reporter} 反馈上述问题（来源：图片）。

## 四、结果
- 处理结论：（待填写）
- 数据恢复/校验情况：（待填写）

## 五、后续改进
- [ ] 补充相关资源巡检与预警规则
- [ ] 该类问题沉淀到知识库
"""


__all__ = ["recognize", "generate_content", "build_task_content", "BIZ_IMAGE_RECOGNIZE", "MAX_IMAGE_COUNT"]
