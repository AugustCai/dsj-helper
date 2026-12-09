"""AI 业务层（docs/07 §1~§2）：任务初稿生成 / 润色 / 摘要，配置与调用日志。

所有函数都会在 AI 不可用时**降级**（`degraded=True`），保证：
- `generate_task_draft` 始终返回非空 Markdown（Jinja2 模板 + 事实字段）；
- `polish_content` 失败时返回原文；
- `summarize_task` 失败时返回规则摘要（统计数字文案）。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, now_utc
from app.modules.ai import provider as ai_provider
from app.modules.ai.models import (
    BIZ_CHAT,
    BIZ_REPORT,
    BIZ_TASK_GENERATE,
    BIZ_TASK_POLISH,
    BIZ_TASK_SUMMARY,
    STATUS_DEGRADED,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    AiCallLog,
)

logger = get_logger(__name__)

SYSTEM_PROMPT_GENERATE = """你是资深大数据运维工程师，负责编写运维处置单。
写作原则：
1. 只陈述已知事实，不臆造原因；不确定的地方写"待确认"；
2. 步骤必须可执行（命令/检查点/负责人）；
3. 输出 Markdown，中文，章节结构必须与给定模板一致（一、概述 / 二、起因 / 三、经过 / 四、结果 / 五、后续改进）；
4. 可疑的 SQL 必须提示需人工确认后执行。
只输出 Markdown 正文，不要输出解释或代码围栏。"""

SYSTEM_PROMPT_IMAGE_TASK = """你是资深大数据运维工程师，负责把"图片识别出的问题反馈"改写成一份规范的运维任务正文（Markdown）。

图片识别得到的事实（可能不完整，以事实为准，不要编造）：
{facts}

原始识别信息与用户修正：
{info}

写作要求：
1. 必须使用模板章节结构：一、概述 / 二、起因 / 三、经过 / 四、结果 / 五、后续改进；
2. "一、概述" 必须明确写出：反馈人、反馈时间、问题摘要、涉及资源、期望结果；
3. "二、起因" 根据反馈内容归纳可能原因，每条标注"（待确认）"，不要断言；
4. "三、经过" 按时间顺序还原聊天/事件经过（谁在什么时候说了什么）；
5. "四、结果" 留空待填写（处理中），不要编造处理结果；
6. 输出 JSON：{{"title": "...", "priority": "P1|P2|P3", "summary": "一句话", "content_md": "Markdown 正文", "suggested_steps": ["..."]}}。
只输出 JSON，不要代码围栏。"""

SYSTEM_PROMPT_POLISH = """你是资深大数据运维工程师。请润色下面的运维工单正文：
- 保持原有的 Markdown 章节结构（一到五）与表格、清单不变；
- 补全空泛表述，把"待填写"改成可执行的具体内容，但不得编造数据事实；
- 输出仍然只包含 Markdown 正文。"""

SYSTEM_PROMPT_SUMMARY = """你是数据平台运维组长。阅读运维工单正文，用不超过 120 字总结：
1) 问题是什么（一句话）；2) 当前处理进展；3) 下一步最关键的动作。
不要编造正文中不存在的事实。只输出这段总结，不要 Markdown 标题。"""


# ====================================================================== 上下文
def build_facts(db: Session, task: Any) -> dict[str, Any]:
    """组装给 AI 的结构化事实（docs/07 §2.2）：alert/resource/evidence/recent_tasks。"""
    facts: dict[str, Any] = {"task": {"no": getattr(task, "task_no", ""), "title": getattr(task, "title", "")}}
    resource_id = getattr(task, "resource_id", None)
    if resource_id:
        resource = _load_resource(db, resource_id)
        if resource:
            facts["resource"] = resource
    alert = _load_linked_alert(db, getattr(task, "id", None))
    if alert:
        facts["alert"] = alert
        if alert.get("metric"):
            facts["evidence"] = alert["metric"]
        if alert.get("resource") and "resource" not in facts:
            facts["resource"] = alert["resource"]
    facts["recent_tasks"] = _recent_similar_tasks(db, getattr(task, "id", None), facts.get("resource", {}).get("table"))
    return facts


def _load_resource(db: Session, resource_id: int) -> dict[str, Any] | None:
    try:
        from app.modules.resource.models import Resource
    except ImportError:  # pragma: no cover
        return None
    try:
        res = db.get(Resource, resource_id)
    except Exception:  # noqa: BLE001 - 表不存在
        return None
    if res is None:
        return None
    out = {
        "id": res.id,
        "ds_id": getattr(res, "ds_id", None),
        "schema": getattr(res, "schema_name", None),
        "table": getattr(res, "object_name", None),
        "display_name": getattr(res, "display_name", None),
        "mode": getattr(res, "update_mode", None),
        "level": getattr(res, "resource_level", None),
        "state": getattr(res, "state", None),
    }
    name = res.display_name or f"{out.get('schema') or ''}.{out.get('table') or ''}"
    out["name"] = name
    ds_name = _ds_name(db, getattr(res, "ds_id", None))
    if ds_name:
        out["ds"] = ds_name
    owner = _resource_owner_name(db, resource_id)
    if owner:
        out["owner"] = owner
    return out


def _ds_name(db: Session, ds_id: int | None) -> str | None:
    if not ds_id:
        return None
    try:
        from app.modules.datasource.models import Datasource
    except ImportError:  # pragma: no cover
        return None
    try:
        ds = db.get(Datasource, ds_id)
    except Exception:  # noqa: BLE001
        return None
    return getattr(ds, "name", None) if ds else None


def _resource_owner_name(db: Session, resource_id: int) -> str | None:
    try:
        from app.modules.resource.models import ResourceOwner
        from app.modules.user.models import SysUser
    except ImportError:  # pragma: no cover
        return None
    try:
        row = db.execute(
            select(SysUser.display_name)
            .join(ResourceOwner, ResourceOwner.user_id == SysUser.id)
            .where(ResourceOwner.resource_id == resource_id)
            .order_by(ResourceOwner.role.asc())
            .limit(1)
        ).scalar()
    except Exception:  # noqa: BLE001
        return None
    return row


def _load_linked_alert(db: Session, task_id: int | None) -> dict[str, Any] | None:
    if not task_id:
        return None
    try:
        from app.modules.alert.models import Alert
        from app.modules.task.models import TaskAlert
    except ImportError:  # pragma: no cover
        return None
    try:
        alert = db.execute(
            select(Alert).join(TaskAlert, TaskAlert.alert_id == Alert.id).where(TaskAlert.task_id == task_id).limit(1)
        ).scalars().first()
        if alert is None:
            return None
        out = {
            "no": getattr(alert, "alert_no", ""),
            "category": getattr(alert, "category", ""),
            "sub_type": getattr(alert, "sub_type", None),
            "severity": getattr(alert, "severity", None),
            "title": getattr(alert, "title", None),
            "message": getattr(alert, "message", None),
            "fired_at": as_iso(getattr(alert, "first_fired_at", None)) if getattr(alert, "first_fired_at", None) else None,
        }
        metric = getattr(alert, "metric_json", None)
        if isinstance(metric, dict):
            out["metric"] = metric
        res_id = getattr(alert, "resource_id", None)
        if res_id:
            res = _load_resource(db, res_id)
            if res:
                out["resource"] = res
        return out
    except Exception:  # noqa: BLE001 - alert 表不存在
        return None


def _recent_similar_tasks(db: Session, task_id: int | None, table: str | None) -> list[dict[str, Any]]:
    try:
        from app.modules.task.models import Task
    except ImportError:  # pragma: no cover
        return []
    try:
        stmt = select(Task).where(Task.status.in_(["resolved", "closed"]))
        if task_id:
            stmt = stmt.where(Task.id != task_id)
        if table:
            stmt = stmt.where(Task.title.like(f"%{table}%"))
        rows = db.execute(stmt.order_by(Task.updated_at.desc()).limit(3)).scalars().all()
        return [{"title": r.title, "resolution": (r.content_md or "")[:200]} for r in rows]
    except Exception:  # noqa: BLE001
        return []


def build_variables(task: Any, facts: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """事实 → 模板变量。"""
    alert = facts.get("alert") or {}
    resource = facts.get("resource") or {}
    metric = alert.get("metric") or facts.get("evidence") or {}
    variables = {
        "task_no": getattr(task, "task_no", ""),
        "title": getattr(task, "title", ""),
        "alert_no": alert.get("no") or "",
        "alert_category": alert.get("category") or "",
        "alert_sub_type": alert.get("sub_type") or "",
        "severity": alert.get("severity") or getattr(task, "priority", "") or "",
        "ds_name": resource.get("ds") or "",
        "schema": resource.get("schema") or "",
        "table": resource.get("table") or "",
        "resource": resource.get("name") or "",
        "owner": resource.get("owner") or "",
        "fired_at": _fmt_local(alert.get("fired_at")),
        "observed": _fmt_metric(metric.get("observed") or metric.get("today_delta")),
        "baseline": _fmt_metric(metric.get("baseline") or metric.get("baseline_median")),
        "threshold": _fmt_metric(metric.get("threshold") or metric.get("ratio")),
        "message": alert.get("message") or "",
        "now": _fmt_local(as_iso(now_utc())),
        "project_name": "",
        "description": "",
    }
    if extra:
        variables.update({k: v for k, v in extra.items() if v is not None})
    return variables


def _fmt_metric(value: Any) -> str:
    if value is None or value == "":
        return "无"
    if isinstance(value, (int, float)):
        return f"{value:,}" if float(value).is_integer() else f"{value:,.3f}".rstrip("0").rstrip(".")
    return str(value)


def _fmt_local(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        from app.core.timeutil import to_local

        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(tz=None)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (ValueError, AttributeError):  # pragma: no cover
        return str(iso)


# ====================================================================== 生成 / 润色 / 摘要
async def generate_task_draft(
    db: Session,
    task: Any,
    *,
    category: Any | None = None,
    template_content: str | None = None,
    user_id: int | None = None,
    extra_variables: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成任务初稿。返回 `{content_md, title, priority, summary, suggested_steps, degraded, model}`。

    docs/22 §4.8：不再依赖 `task/templates.py`（已删除），模板正文来自**任务分类**：

    - `category`：`TaskCategory` 行（或任何带 `content_template` / `variables_json` 的对象）；
      不传则按 `task.category_id` 现查一次；
    - `template_content`：显式覆盖正文模板（"按指定模板重排"用）。
    """
    from app.modules.task.categories import render_for_task

    if category is None:
        try:
            from app.modules.task.categories import get_category

            category = get_category(db, getattr(task, "category_id", None))
        except Exception:  # noqa: BLE001 - 分类表缺失/未迁移时按"无模板"处理
            category = None
    facts = build_facts(db, task)
    variables = build_variables(task, facts, extra_variables)
    if template_content is not None:
        content_tpl = template_content
    else:
        content_tpl = getattr(category, "content_template", "") or ""

    # 兜底正文：分类模板渲染（系统变量 + 事实变量）；分类没有模板时用通用骨架，保证非空
    if content_tpl.strip():
        fallback_md = render_for_task(
            category,
            title=getattr(task, "title", "") or "",
            reporter_name=getattr(task, "reporter_name", "") or "",
            due_at=getattr(task, "due_at", None),
            values=variables,
        )["content"]
    else:
        fallback_md = ai_provider.render_template_fallback(
            "", variables, task_type=getattr(task, "task_type", None), content_md=None
        )
    if template_content:
        fallback_md = ai_provider.render_template_fallback(template_content, variables)

    prompt = {
        "facts": facts,
        "category": {
            "code": getattr(category, "code", None),
            "name": getattr(category, "name", None),
            "task_type": getattr(category, "task_type", None),
        },
        "variables": variables,
        "template_markdown": content_tpl,
        "output_schema": {
            "title": "string",
            "priority": "P1|P2|P3",
            "summary": "一句话结论",
            "content_md": "Markdown 正文（遵循模板章节）",
            "suggested_steps": ["string"],
        },
    }
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT_GENERATE},
        {"role": "user", "content": "以下是结构化事实与定式模板，请生成运维工单初稿（JSON 输出）：\n" + json.dumps(prompt, ensure_ascii=False, default=str)},
    ]

    result = await ai_provider.call_ai(
        db,
        biz_type=BIZ_TASK_GENERATE,
        biz_id=getattr(task, "id", None),
        user_id=user_id,
        messages=messages,
        # 温度不写死：跟随「AI 配置」页保存的值（配置页改了立即生效）
        temperature=None,
        profile="task_generate",
        fallback=lambda: json.dumps(
            {"title": getattr(task, "title", ""), "priority": getattr(task, "priority", "P2"), "summary": "", "content_md": fallback_md, "suggested_steps": []},
            ensure_ascii=False,
        ),
    )

    data = ai_provider.parse_json_content(result.content) or {}
    content_md = str(data.get("content_md") or "").strip()
    degraded = result.degraded
    if not content_md:
        content_md = fallback_md
        degraded = True

    suggested = data.get("suggested_steps") or []
    if not isinstance(suggested, list):
        suggested = []
    priority = data.get("priority")
    if priority not in ("P1", "P2", "P3"):
        priority = getattr(task, "priority", None) or "P2"

    return {
        "content_md": content_md,
        "title": str(data.get("title") or getattr(task, "title", "") or ""),
        "priority": priority,
        "summary": str(data.get("summary") or ""),
        "suggested_steps": [str(s) for s in suggested][:10],
        "degraded": degraded,
        "model": result.model,
        "ai_status": result.status,
        "error": result.error,
    }


async def polish_content(
    db: Session,
    task: Any,
    content_md: str,
    *,
    instruction: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """润色正文；AI 不可用时原样返回并标记 degraded。"""
    original = content_md or ""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT_POLISH},
        {
            "role": "user",
            "content": (instruction or "请润色以下正文，保持单元格与清单可执行性。")
            + "\n\n---\n\n"
            + original,
        },
    ]
    result = await ai_provider.call_ai(
        db,
        biz_type=BIZ_TASK_POLISH,
        biz_id=getattr(task, "id", None),
        user_id=user_id,
        messages=messages,
        temperature=None,
        profile="task_generate",
        fallback=lambda: original,
    )
    text = _strip_code_fence(result.content)
    if not text.strip():
        text = original
    return {"content_md": text, "degraded": result.degraded or text == original, "model": result.model, "ai_status": result.status}


async def summarize_task(
    db: Session,
    task: Any,
    content_md: str,
    *,
    user_id: int | None = None,
) -> dict[str, Any]:
    """生成处理摘要；AI 不可用时用规则摘要（统计数字文案）。"""
    from app.modules.task.markdown_render import strip_markdown

    plain = strip_markdown(content_md or "")
    rule_summary = f"当前进展：{plain[:120]}" if plain else "暂无正文内容"

    # 无正文时不必调用 AI
    if not plain:
        return {"summary": rule_summary, "degraded": True, "model": None, "ai_status": "skipped"}

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT_SUMMARY},
        {"role": "user", "content": (content_md or "")[:8000]},
    ]
    result = await ai_provider.call_ai(
        db,
        biz_type=BIZ_TASK_SUMMARY,
        biz_id=getattr(task, "id", None),
        user_id=user_id,
        messages=messages,
        temperature=None,
        max_tokens=400,
        profile="summary",
        fallback=lambda: rule_summary,
    )
    summary = _strip_code_fence(result.content).strip() or rule_summary
    return {
        "summary": summary[:500],
        "degraded": result.degraded,
        "model": result.model,
        "ai_status": result.status,
    }


async def write_report_narrative(
    db: Session,
    *,
    report_id: int | None,
    stats: dict[str, Any],
    task_list: list[dict[str, Any]],
    title: str,
    user_id: int | None = None,
) -> dict[str, Any]:
    """报告叙述段（docs/07 §8.3）；AI 不可用返回空串（只保留数据统计部分）。"""
    messages = [
        {
            "role": "system",
            "content": "你是数据平台运维组长。根据统计与任务清单写 300 字以内的总结："
            "1) 总体结论；2) 最需关注的 2 个问题；3) 下周一可执行的改进建议。不要编造数据中不存在的事实。",
        },
        {"role": "user", "content": json.dumps({"title": title, "stats": stats, "tasks": task_list}, ensure_ascii=False, default=str)[:12000]},
    ]
    result = await ai_provider.call_ai(
        db,
        biz_type=BIZ_REPORT,
        biz_id=report_id,
        user_id=user_id,
        messages=messages,
        temperature=None,
        profile="report",
        fallback=lambda: "",
    )
    return {"narrative": _strip_code_fence(result.content).strip(), "degraded": result.degraded, "model": result.model}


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


# ====================================================================== 配置 / 日志
# 场景字典：调用日志「场景」列的码值 → 中文（后端唯一口径，前端不再硬编码）
SCENE_LABELS: dict[str, str] = {
    BIZ_TASK_GENERATE: "任务生成",
    BIZ_TASK_POLISH: "任务润色",
    BIZ_TASK_SUMMARY: "任务摘要",
    "task_subtask_split": "步骤拆解",
    "task_problem_review": "问题描述评审",
    "task_category_draft": "任务分类模板生成",
    "task_brief_draft": "问题描述起稿",
    "image_recognize": "图片识别",
    "image_task_generate": "图片建任务",
    BIZ_REPORT: "报告叙述",
    BIZ_CHAT: "对话",
    "ai_test": "连通测试",
}
STATUS_LABELS: dict[str, str] = {
    STATUS_SUCCESS: "成功",
    STATUS_FAILED: "失败",
    STATUS_DEGRADED: "已降级",
    STATUS_SKIPPED: "未调用",
}


def scene_label(code: str | None) -> str:
    if not code:
        return "-"
    return SCENE_LABELS.get(code, code)


async def test_config(
    db: Session,
    cfg: Any | None = None,
    *,
    prompt: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """连通性测试（`POST /system/ai-config/test`）。

    - 用表单里当前填的温度/最大输出长度试，并**记录 token 用量与耗时**（前端展示 延迟/tokens）；
    - 结果字段同时给 `ok`、`latency_ms`、`reply`、`tokens`，前端不必再猜字段名。
    """
    import time

    cfg = cfg or ai_provider.load_config(db)
    if not (cfg.base_url or "").strip() and not ai_provider.DEFAULT_PROVIDER_BASE_URL.get(ai_provider.normalize_provider(cfg.provider)):
        return {"ok": False, "degraded": True, "message": "未配置 base_url", "model": cfg.model}
    if not cfg.api_key and ai_provider.normalize_provider(cfg.provider) != ai_provider.PROVIDER_OLLAMA:
        return {"ok": False, "degraded": True, "message": "未配置 API Key", "model": cfg.model}
    provider = ai_provider.get_provider(cfg)
    started = time.perf_counter()
    messages = [{"role": "user", "content": (prompt or "").strip() or "请只回复 ok"}]
    try:
        content, usage = await provider.complete(  # type: ignore[attr-defined]
            messages,
            temperature=cfg.temperature,
            max_tokens=min(cfg.max_tokens, 4096),
        )
        duration = int((time.perf_counter() - started) * 1000)
        prompt_tokens, completion_tokens = usage
        ai_provider._write_log(  # noqa: SLF001
            db,
            biz_type="ai_test",
            biz_id=None,
            user_id=user_id,
            user_name=ai_provider._user_name(db, user_id),  # noqa: SLF001
            model=cfg.model,
            provider=cfg.provider,
            temperature=cfg.temperature,
            max_tokens=min(cfg.max_tokens, 4096),
            prompt=ai_provider.render_log_prompt(messages),
            response=content,
            status="success",
            duration_ms=duration,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            tokens_estimated=not (prompt_tokens or completion_tokens),
        )
        return {
            "ok": True,
            "success": True,
            "degraded": False,
            "message": (content or "ok").strip()[:200],
            "reply": (content or "").strip()[:2000],
            "model": cfg.model,
            "provider": ai_provider.normalize_provider(cfg.provider),
            "temperature": cfg.temperature,
            "max_tokens": min(cfg.max_tokens, 4096),
            "latency_ms": duration,
            "duration_ms": duration,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }
    except Exception as exc:  # noqa: BLE001
        duration = int((time.perf_counter() - started) * 1000)
        ai_provider._write_log(  # noqa: SLF001
            db,
            biz_type="ai_test",
            biz_id=None,
            user_id=user_id,
            user_name=ai_provider._user_name(db, user_id),  # noqa: SLF001
            model=cfg.model,
            provider=cfg.provider,
            temperature=cfg.temperature,
            max_tokens=min(cfg.max_tokens, 4096),
            prompt=ai_provider.render_log_prompt(messages),
            status="failed",
            error=str(exc)[:500],
            duration_ms=duration,
        )
        return {
            "ok": False,
            "success": False,
            "degraded": True,
            "message": f"连接失败：{exc}"[:300],
            "model": cfg.model,
            "provider": ai_provider.normalize_provider(cfg.provider),
            "latency_ms": duration,
        }


def ai_log_stats(db: Session, *, days: int = 7) -> dict[str, Any]:
    """AI 调用统计（AI 配置页「近 N 天」卡片）。

    口径：
    - `calls`：窗口内全部调用次数（含 degraded/skipped）
    - `success_rate`：success / (success + failed)，**分母排除 degraded 与 skipped**——
      降级和未启用不是"失败"，混进去会把成功率算低，误导排查
    - `avg_latency_ms`：窗口内平均耗时（仅统计有耗时的记录）
    - 附带按状态计数与 token 汇总，便于判断成本与降级比例
    """
    days = max(int(days or 7), 1)
    since = now_utc() - timedelta(days=days)
    base = select(AiCallLog).where(AiCallLog.created_at >= since)

    total = int(db.execute(select(func.count()).select_from(base.subquery())).scalar() or 0)

    status_rows = db.execute(
        select(AiCallLog.status, func.count()).where(AiCallLog.created_at >= since).group_by(AiCallLog.status)
    ).all()
    by_status = {str(s): int(c) for s, c in status_rows}

    success = by_status.get(STATUS_SUCCESS, 0)
    failed = by_status.get(STATUS_FAILED, 0)
    judged = success + failed
    success_rate = round(success / judged, 4) if judged else None

    avg_latency = db.execute(
        select(func.avg(AiCallLog.duration_ms)).where(
            AiCallLog.created_at >= since, AiCallLog.duration_ms > 0
        )
    ).scalar()
    prompt_tokens = int(
        db.execute(select(func.coalesce(func.sum(AiCallLog.prompt_tokens), 0)).where(AiCallLog.created_at >= since)).scalar() or 0
    )
    completion_tokens = int(
        db.execute(select(func.coalesce(func.sum(AiCallLog.completion_tokens), 0)).where(AiCallLog.created_at >= since)).scalar() or 0
    )

    return {
        "days": days,
        "calls": total,
        "success": success,
        "failed": failed,
        "degraded": by_status.get(STATUS_DEGRADED, 0),
        "skipped": by_status.get(STATUS_SKIPPED, 0),
        "success_rate": success_rate,
        "avg_latency_ms": float(avg_latency) if avg_latency is not None else None,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def list_ai_logs(
    db: Session,
    *,
    params: PageParams,
    biz_type: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
) -> dict[str, Any]:
    stmt = select(AiCallLog)
    if biz_type:
        stmt = stmt.where(AiCallLog.biz_type == biz_type)
    if status:
        stmt = stmt.where(AiCallLog.status == status)
    if keyword and keyword.strip():
        like = f"%{keyword.strip()}%"
        # 关键字只搜短字段：模型名 / 用户 / 错误摘要（prompt/response 是 Text，模糊匹配很慢）
        stmt = stmt.where(
            or_(AiCallLog.model.like(like), AiCallLog.user_name.like(like), AiCallLog.error.like(like))
        )
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, AiCallLog, params.sort, allowed={"id", "created_at", "duration_ms"})
    rows = db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all()
    return make_page([serialize_log(r, detail=False) for r in rows], total, params)


def _clip_text(text: str | None, limit: int) -> tuple[str | None, bool]:
    if text is None:
        return None, False
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def serialize_log(row: AiCallLog, *, detail: bool = True) -> dict[str, Any]:
    """调用日志序列化。

    - `scene` 同时给出码值与中文 `scene_label`（前端不再硬编码映射）；
    - 列表（`detail=False`）只给提示词/响应摘要，详情接口给全文；
    - `total_tokens` 一次性算好，前端不用自己加。
    """
    prompt_tokens = int(row.prompt_tokens or 0)
    completion_tokens = int(row.completion_tokens or 0)
    out: dict[str, Any] = {
        "id": row.id,
        "scene": row.biz_type,
        "scene_label": scene_label(row.biz_type),
        "biz_type": row.biz_type,
        "biz_id": row.biz_id,
        "provider": row.provider,
        "model": row.model,
        "temperature": getattr(row, "temperature", None),
        "max_tokens": getattr(row, "max_tokens", None),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "tokens_estimated": bool(getattr(row, "tokens_estimated", False)),
        "status": row.status,
        "status_label": STATUS_LABELS.get(row.status, row.status),
        "error": row.error,
        "duration_ms": row.duration_ms,
        "latency_ms": row.duration_ms,
        "user_id": row.user_id,
        "user_name": getattr(row, "user_name", None),
        "created_at": as_iso(row.created_at),
    }
    prompt = getattr(row, "prompt", None)
    response = getattr(row, "response", None)
    if detail:
        out["prompt"] = prompt
        out["response"] = response
        out["prompt_truncated"] = False
        out["response_truncated"] = False
    else:
        head, cut = _clip_text(prompt, 120)
        out["prompt_preview"] = head
        out["prompt_truncated"] = cut
        resp_head, resp_cut = _clip_text(response, 120)
        out["response_preview"] = resp_head
        out["response_truncated"] = resp_cut
    return out


def get_ai_log(db: Session, log_id: int) -> dict[str, Any]:
    from app.core.errors import not_found

    row = db.get(AiCallLog, log_id)
    if row is None:
        raise not_found("调用记录不存在")
    return serialize_log(row, detail=True)


def scene_options(db: Session) -> list[dict[str, Any]]:
    """场景筛选字典：内置场景 + 库里实际出现过的场景（带次数）。"""
    rows = db.execute(select(AiCallLog.biz_type, func.count()).group_by(AiCallLog.biz_type)).all()
    counts = {str(code): int(n) for code, n in rows}
    codes = list(SCENE_LABELS.keys()) + sorted(set(counts) - set(SCENE_LABELS))
    return [
        {"value": code, "label": scene_label(code), "count": counts.get(code, 0)}
        for code in codes
        if code in counts or code in SCENE_LABELS
    ]


def backfill_tokens_estimate(db: Session, *, limit: int = 5000) -> int:
    """把历史「token 为 0」的失败/降级记录补一个估算值（网关未返回 usage 时）。

    仅在明确无 usage 时估算（约 1 token ≈ 2 个中文字符 / 3.5 个英文字符），并置 `tokens_estimated=1`，
    前端据此显示「估算」。返回处理条数。
    """
    stmt = (
        select(AiCallLog)
        .where(AiCallLog.prompt_tokens == 0, AiCallLog.prompt.is_not(None))
        .order_by(AiCallLog.id.desc())
        .limit(limit)
    )
    rows = db.execute(stmt).scalars().all()
    for row in rows:
        prompt = getattr(row, "prompt", None) or ""
        response = getattr(row, "response", None) or ""
        if not row.prompt_tokens:
            row.prompt_tokens = estimate_tokens(prompt)
        if not row.completion_tokens and response:
            row.completion_tokens = estimate_tokens(response)
        row.tokens_estimated = True
    db.flush()
    return len(rows)


def estimate_tokens(text: str) -> int:
    """粗略 token 估算（无 usage 时的兜底显示）：中文按 1 字 ≈ 0.6 token，英文按 4 字符 ≈ 1 token。"""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    other_chars = len(text) - ascii_chars
    return max(1, int(ascii_chars / 4 + other_chars * 0.6))


def ai_stats(db: Session) -> dict[str, Any]:
    """近 24h 调用统计（管理端展示用）。"""
    from datetime import timedelta

    since = now_utc() - timedelta(hours=24)
    rows = db.execute(
        select(AiCallLog.status, func.count()).where(AiCallLog.created_at >= since).group_by(AiCallLog.status)
    ).all()
    by_status = {r[0]: int(r[1]) for r in rows}
    avg_ms = db.execute(
        select(func.avg(AiCallLog.duration_ms)).where(AiCallLog.created_at >= since, AiCallLog.status == "success")
    ).scalar()
    return {
        "last_24h": by_status,
        "total": sum(by_status.values()),
        "avg_duration_ms": int(avg_ms or 0),
        "breaker_open": ai_provider.breaker_open(),
    }


__all__ = [
    "AiCallLog",
    "BIZ_TASK_GENERATE",
    "BIZ_TASK_POLISH",
    "BIZ_TASK_SUMMARY",
    "BIZ_REPORT",
    "SCENE_LABELS",
    "scene_label",
    "build_facts",
    "build_variables",
    "generate_task_draft",
    "polish_content",
    "summarize_task",
    "write_report_narrative",
    "generate_category_draft",
    "generate_task_from_brief",
    "test_config",
    "list_ai_logs",
    "serialize_log",
    "get_ai_log",
    "scene_options",
    "estimate_tokens",
    "ai_stats",
]


# ====================================================================== 图片识别 → 任务初稿
async def generate_task_from_image(
    db: Session,
    *,
    info: dict[str, Any],
    title: str,
    user_id: int | None = None,
    extra_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把图片识别结果润色成定式任务正文。

    AI 不可用时 → 用 `image_recognize.build_task_content` 兜底（degraded=True），保证一定有初稿。
    """
    from app.modules.ai.image_recognize import build_task_content

    fallback_md = info.get("content_md") or build_task_content(info, title=title)
    facts = {
        **(extra_context or {}),
        "source": "image",
        "reporter": info.get("reporter"),
        "reported_at": info.get("reported_at"),
        "problem": info.get("problem"),
        "related_tables": info.get("related_tables"),
        "expected": info.get("expected"),
        "confidence": info.get("confidence"),
    }
    messages = [
        {"role": "system", "content": "你是资深大数据运维工程师，只输出 JSON。"},
        {
            "role": "user",
            "content": SYSTEM_PROMPT_IMAGE_TASK.format(
                facts=json.dumps(facts, ensure_ascii=False, default=str),
                info=json.dumps(info, ensure_ascii=False, default=str)[:4000],
            ),
        },
    ]
    result = await ai_provider.call_ai(
        db,
        biz_type="image_task_generate",
        biz_id=None,
        user_id=user_id,
        messages=messages,
        json_schema={"type": "object"},
        temperature=None,
        profile="task_generate",
        fallback=lambda: json.dumps({"title": title, "content_md": fallback_md}, ensure_ascii=False),
    )
    data = ai_provider.parse_json_content(result.content) or {}
    content_md = str(data.get("content_md") or "").strip()
    degraded = result.degraded
    if not content_md:
        content_md = fallback_md
        degraded = True
    priority = data.get("priority")
    if priority not in ("P1", "P2", "P3"):
        priority = info.get("priority") or "P2"
    return {
        "title": str(data.get("title") or title)[:255],
        "content_md": content_md,
        "priority": priority,
        "summary": str(data.get("summary") or ""),
        "suggested_steps": [str(x) for x in (data.get("suggested_steps") or [])][:10],
        "degraded": degraded,
        "model": result.model,
        "ai_status": result.status,
        "error": result.error,
    }


# ====================================================================== 任务分类 AI 草稿（docs/22 §4.7）
SYSTEM_PROMPT_CATEGORY_DRAFT = """你是资深的运维流程设计者，负责为「任务分类」生成一份**尽量简短的正文模板**。

约束（硬性，违反会被后端规整或拒绝）：
1. 模板用 Jinja2 的 `{{ 变量名 }}` 占位；**禁止** `{% ... %}` 控制语句、禁止过滤器/循环/条件；
2. 系统变量已由系统自动带入，**不要声明也不要让用户填**：`{{title}}`（任务标题）、`{{today}}`（今天）、
   `{{reporter}}`（提出人）、`{{due_date}}`（截止日期）；
3. 业务变量**最多 5 个**、建议 0~3 个，变量名只能是小写字母开头的英文/数字/下划线（如 issue、expect_date）；
   变量类型只有 text / date / textarea 三种；
4. 正文**最多 60 行 / 3000 字**，建议 4~15 行；语种中文；
5. 兜底分类（"其他工作"）不要硬套模板——如果用户描述里没有可结构化的信息，就只输出 2~4 行待填空位。

输出**只输出 JSON**（不要代码围栏），格式：
{"name_suggestion": "分类名称", "description": "一句话说明 ≤60 字",
 "content_template": "正文模板", "variables": [{"name":"issue","label":"问题现象","type":"textarea","required":true}]}"""

SYSTEM_PROMPT_TASK_BRIEF = """你是资深大数据运维工程师。用户会用一句话描述一件要做的事，请据此起一份任务草稿。

要求：
1. 只陈述用户给出的信息与合理补充的「待填写项」，**不要编造**具体数据、时间、人名；
2. 标题 ≤ 40 字，动词开头，能一眼看出做什么；
3. 正文遵循给定分类模板的结构（系统变量已代入）；分类没有模板时用「问题现象/影响范围/处理方式/验证结果」四段；
4. 输出**只输出 JSON**（不要代码围栏）：{"title": "...", "content": "正文"}"""


def _category_brief_prompt(
    *,
    brief: str,
    task_type: str,
    category_name: str | None,
    current_template: str | None,
    type_label: str,
) -> list[dict[str, Any]]:
    """组装分类模板生成的提示词（AI 与降级共用同一份事实）。"""
    payload = {
        "brief": (brief or "").strip(),
        "task_type": task_type,
        "task_type_label": type_label,
        "category_name": (category_name or "").strip() or None,
        "current_template": (current_template or "").strip() or None,
    }
    intro = "请为下面这个「任务分类」生成正文模板与变量定义（JSON）：\n" + json.dumps(payload, ensure_ascii=False)
    if payload["current_template"]:
        intro += "\n\n用户给了现有模板：请在其基础上**润色/精简**（保留原有章节与想要的字段），不要推倒重来。"
    return [
        {"role": "system", "content": SYSTEM_PROMPT_CATEGORY_DRAFT},
        {"role": "user", "content": intro},
    ]


def _rule_category_draft(*, brief: str, task_type: str, category_name: str | None) -> dict[str, Any]:
    """AI 不可用时的规则骨架（degraded=True）：按一级取内置骨架，变量从描述里抽 0~3 个。

    **绝不报错阻塞**：分类维护页点一次"AI 生成"就要有东西落进编辑器，用户再手工改。
    """
    from app.modules.task.categories import TYPE_LABELS, TYPE_PROJECT

    text = (brief or "").strip()
    if task_type == TYPE_PROJECT:
        template = (
            "# {{title}}\n\n"
            "#### 背景\n- 提出人：{{reporter}}　提出日期：{{today}}\n\n"
            "#### 现状\n- \n\n"
            "#### 计划\n- [ ] \n\n"
            "#### 结论\n（完成后填写）\n"
        )
    else:
        template = "问题现象：\n影响范围：\n处理方式：\n验证结果：\n"
    if text:
        template += f"\n备注：{text[:200]}\n"
    return {
        "name_suggestion": (category_name or "").strip() or (text[:16] or TYPE_LABELS.get(task_type, "任务分类")),
        "description": text[:120] if text else f"AI 不可用，已按「{TYPE_LABELS.get(task_type, task_type)}」内置骨架生成",
        "content_template": template,
        "variables": [],
        "degraded": True,
        "warnings": ["AI 不可用，已用内置骨架生成，请手工调整"],
        "model": None,
    }


async def generate_category_draft(
    db: Session,
    *,
    brief: str,
    task_type: str = "ops",
    category_name: str | None = None,
    current_template: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """分类正文模板 AI 草稿（`POST /task-categories/ai-draft`，docs/22 §4.7）。

    返回 `{name_suggestion, description, content_template, variables, degraded, warnings, model}`。

    - `biz_type="task_category_draft"`：自动进 AI 调用日志与场景字典（「任务分类模板生成」）；
    - **温度沿用配置值**（`temperature=None`，AGENTS.md §5.7 禁止写死）；
    - 输出要求 JSON，`parse_json_content` 解析；解析失败 → 降级（`degraded=True`）；
    - AI 不可用 / `AI_ENABLED=false` / 熔断 → 规则骨架（按一级的通用正文），**绝不报错阻塞**；
    - 结果**不自动保存**：前端填进编辑器、用户确认后点保存（与 AI 拆解步骤同样的"可改后确认"）。
    """
    from app.modules.task.categories import TYPE_LABELS

    tt = (task_type or "ops").strip() or "ops"
    fallback = _rule_category_draft(brief=brief, task_type=tt, category_name=category_name)
    messages = _category_brief_prompt(
        brief=brief,
        task_type=tt,
        category_name=category_name,
        current_template=current_template,
        type_label=TYPE_LABELS.get(tt, tt),
    )
    result = await ai_provider.call_ai(
        db,
        biz_type="task_category_draft",
        biz_id=None,
        user_id=user_id,
        messages=messages,
        json_schema={"type": "object"},
        # 温度不写死：跟随「AI 配置」页保存的值
        temperature=None,
        profile="task_generate",
        fallback=lambda: json.dumps(
            {
                "name_suggestion": fallback["name_suggestion"],
                "description": fallback["description"],
                "content_template": fallback["content_template"],
                "variables": fallback["variables"],
            },
            ensure_ascii=False,
        ),
    )
    data = ai_provider.parse_json_content(result.content) or {}
    content = str(data.get("content_template") or "").strip()
    degraded = result.degraded
    warnings: list[str] = []
    if not content:
        content = fallback["content_template"]
        degraded = True
        warnings.append("AI 未返回可用的正文模板，已用内置骨架")
    variables = data.get("variables")
    if not isinstance(variables, list):
        variables = fallback["variables"] if degraded else []
    if degraded:
        warnings.append("AI 不可用，已用内置骨架生成，请手工调整")
    return {
        "name_suggestion": str(data.get("name_suggestion") or fallback["name_suggestion"] or "")[:32],
        "description": str(data.get("description") or fallback["description"] or "")[:120],
        "content_template": content,
        "variables": [v for v in variables if isinstance(v, dict)],
        "degraded": degraded,
        "warnings": warnings,
        "model": result.model,
        "ai_status": result.status,
        "error": result.error,
    }


async def generate_task_from_brief(
    db: Session,
    *,
    brief: str,
    category_id: int | None = None,
    task_type: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """建单弹窗「AI 起稿」（`POST /tasks/ai-draft`，docs/22 §4.7）：一句话 → `{title, content}`，**不落库**。

    - 有 `category_id` 时按该分类的正文模板渲染初稿（系统变量已填、业务变量留空）并写进提示词；
    - AI 不可用 / 解析失败 → 规则降级（`degraded=True`）：标题取一句话的前半段，正文 = 分类模板或通用骨架；
    - **绝不报错阻塞**：建单弹窗不能因为 AI 没配就打不开。
    """
    from app.modules.task.categories import (
        TYPE_PROJECT,
        get_category,
        normalize_variables,
        render_for_task,
    )

    text = (brief or "").strip()
    category = get_category(db, category_id) if category_id else None
    tt = (task_type or getattr(category, "task_type", None) or "ops").strip() or "ops"
    title = _title_from_brief(text)
    rendered = render_for_task(category, title=title)["content"] if category is not None else ""
    if not rendered.strip():
        rendered = (
            (f"# {title}\n\n{text}" if tt == TYPE_PROJECT else f"问题描述：{text}")
            if text
            else ""
        )
    fallback = json.dumps({"title": title, "content": rendered}, ensure_ascii=False)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT_TASK_BRIEF},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "brief": text,
                    "task_type": tt,
                    "category": {
                        "name": getattr(category, "name", None),
                        "description": getattr(category, "description", None),
                        "content_template": getattr(category, "content_template", None),
                        "variables": normalize_variables(getattr(category, "variables_json", None) or []),
                    },
                    "rendered_template": rendered,
                    "output_schema": {"title": "string", "content": "正文"},
                },
                ensure_ascii=False,
                default=str,
            ),
        },
    ]
    result = await ai_provider.call_ai(
        db,
        biz_type="task_brief_draft",
        biz_id=None,
        user_id=user_id,
        messages=messages,
        json_schema={"type": "object"},
        temperature=None,
        profile="task_generate",
        fallback=lambda: fallback,
    )
    data = ai_provider.parse_json_content(result.content) or {}
    content = str(data.get("content") or data.get("content_md") or "").strip()
    degraded = result.degraded
    if not content:
        content = rendered
        degraded = True
    return {
        "title": str(data.get("title") or title)[:255],
        "content": content,
        "degraded": degraded,
        "warnings": [] if not degraded else ["AI 不可用，已用模板骨架生成，请手工补充"],
        "model": result.model,
        "ai_status": result.status,
        "error": result.error,
    }


def _title_from_brief(brief: str) -> str:
    """规则降级时的标题：取一句话的前 40 字，去掉"请帮我/麻烦"之类客套。"""
    title = (brief or "").strip()
    for prefix in ("请帮我", "帮我", "麻烦", "需要", "能否"):
        if title.startswith(prefix):
            title = title[len(prefix):].lstrip("，,：: ")
            break
    title = title.splitlines()[0] if title else ""
    return (title[:40] or "新任务").strip()

