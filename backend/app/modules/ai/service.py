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

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, now_utc
from app.modules.ai import provider as ai_provider
from app.modules.ai.models import (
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
    template_code: str | None = None,
    template_content: str | None = None,
    user_id: int | None = None,
    extra_variables: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成任务初稿。返回 `{content_md, title, priority, summary, suggested_steps, degraded, model}`。"""
    from app.modules.task.templates import fill_missing_sections, get_template, render_builtin

    code = template_code or getattr(task, "template_code", None) or "inspect_handling"
    facts = build_facts(db, task)
    variables = build_variables(task, facts, extra_variables)
    tpl = get_template(code)
    content_tpl = template_content or tpl["content_md"]

    fallback_md = render_builtin(code, variables)
    if template_content:
        fallback_md = ai_provider.render_template_fallback(code, variables, content_md=template_content)

    prompt = {
        "facts": facts,
        "template_code": code,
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
        temperature=0.3,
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
    else:
        content_md = fill_missing_sections(content_md, code, variables)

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
        temperature=0.4,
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
        temperature=0.2,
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
        temperature=0.4,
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
async def test_config(db: Session, cfg: Any | None = None) -> dict[str, Any]:
    """连通性测试（`POST /system/ai-config/test`）。"""
    cfg = cfg or ai_provider.load_config(db)
    if not cfg.base_url:
        return {"ok": False, "degraded": True, "message": "未配置 base_url", "model": cfg.model}
    provider = ai_provider.get_provider(cfg)
    started = now_utc()
    try:
        content = await provider.chat(  # type: ignore[attr-defined]
            [{"role": "user", "content": "请只回复 ok"}],
            temperature=0.0,
            max_tokens=16,
        )
        duration = int((now_utc() - started).total_seconds() * 1000)
        ai_provider._write_log(
            db, biz_type="ai_test", biz_id=None, user_id=None, model=cfg.model, status="success", duration_ms=duration
        )
        return {"ok": True, "degraded": False, "message": (content or "ok").strip()[:200], "model": cfg.model, "duration_ms": duration}
    except Exception as exc:  # noqa: BLE001
        ai_provider._write_log(db, biz_type="ai_test", biz_id=None, user_id=None, model=cfg.model, status="failed", error=str(exc)[:500])
        return {"ok": False, "degraded": True, "message": f"连接失败：{exc}"[:300], "model": cfg.model}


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
) -> dict[str, Any]:
    stmt = select(AiCallLog)
    if biz_type:
        stmt = stmt.where(AiCallLog.biz_type == biz_type)
    if status:
        stmt = stmt.where(AiCallLog.status == status)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, AiCallLog, params.sort, allowed={"id", "created_at", "duration_ms"})
    rows = db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all()
    return make_page([serialize_log(r) for r in rows], total, params)


def serialize_log(row: AiCallLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "biz_type": row.biz_type,
        "biz_id": row.biz_id,
        "provider": row.provider,
        "model": row.model,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "status": row.status,
        "error": row.error,
        "duration_ms": row.duration_ms,
        "user_id": row.user_id,
        "created_at": as_iso(row.created_at),
    }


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
    "build_facts",
    "build_variables",
    "generate_task_draft",
    "polish_content",
    "summarize_task",
    "write_report_narrative",
    "test_config",
    "list_ai_logs",
    "serialize_log",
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
        temperature=0.2,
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
