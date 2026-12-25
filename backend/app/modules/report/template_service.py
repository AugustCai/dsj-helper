"""周报模板：解析 / 校验 / 渲染（docs/27 §4.5 / §5.7）。

## 模板长什么样

管理员维护的 `body_md` 是**带变量与章节标记**的 Markdown：

```markdown
# 周报

**工作周报日期：** {{period_label}}

## 本周完成工作

{{done_tasks}}

## 下周工作计划

{{next_plan}}

## 本周工作总结

{{ai_summary}}

## *本周工作中遇到的难题与痛点

{{pain_points}}
```

- `{{变量}}`：只允许白名单里的键（`VARIABLES`），未知名保存时 422 并指到行列；
- `## ` 开头 = 章节；`## *标题` 里的 `*` = **必填章节**（约定解析，不写死在代码里）。

## 谁填哪一段（v1.3 定案）

| 章节 | 来源 | 说明 |
|------|------|------|
| 工作周报日期 | system | `period_label()`（中文周次，§4.5.3） |
| 本周完成工作 | system | `render_done_table()` 从 `report_item` 渲染 |
| 下周工作计划 | **user** | 默认 `（待填写）`，本人写 |
| 本周工作总结 | **ai** | AI 写 150~300 字，可改；失败填占位句 |
| 本周工作中遇到的难题与痛点 | system | 系统自动取耗时较长任务的最后处理记录，无则 `无`，**不强校验**（可改） |

**AI 只写「本周工作总结」一段**：其余章节都是结构化事实，AI 说得再花哨也改不了事实。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from app.core.errors import not_found
from app.core.logging import get_logger
from app.core.timeutil import now_utc
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.report import placeholders
from app.modules.report.models import TEMPLATE_WEEKLY_PERSONAL, ReportTemplate

logger = get_logger(__name__)

# ---- 变量白名单（服务端渲染时只允许这些键）----
VARIABLES: dict[str, str] = {
    "user_name": "报告人姓名",
    "period_label": "工作周报日期（如「十二月第二周（12-07 ~ 12-13）」）",
    "period_range": "日期区间（如「12-07 ~ 12-13」）",
    "period_start": "周期开始日期（YYYY-MM-DD）",
    "period_end": "周期结束日期（YYYY-MM-DD）",
    "report_id": "周报编号",
    "generated_at": "生成时间",
    # ---- 三段叙述（规则生成，讲人话；详见 report/narrative.py）----
    "done_summary": "本周完成工作（已完成/已关闭的成果与紧急度统计）",
    "next_plan": "下周工作计划（未闭环任务状态 + 专项）",
    "weekly_summary": "本周工作总结（进度 + 角色 + 专项三维度）",
    "pain_points": "本周工作中的难题与痛点（系统自动：耗时较长任务的最后处理记录，无则「无」）",
    # ---- 兼容/辅助 ----
    "done_tasks": "（旧）本周完成工作表格 —— 已不推荐，保留仅为自定义模板兼容",
    "ai_summary": "（旧）AI 单独撰写的总结段 —— 已不推荐，改用 weekly_summary",
    "task_total": "本周参与任务数",
    "task_done": "本周完成任务数",
    "task_carry": "结转任务数",
    "category_table": "按任务分类分布表格",
    "alert_summary": "本周预警摘要（写在「难题与痛点」等处可用）",
    "facts_json": "事实数据（JSON，供自定义提示词使用）",
}
ALLOWED_VARIABLES: tuple[str, ...] = tuple(VARIABLES)

_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][\w]*)\s*\}\}")
_SECTION_RE = re.compile(r"^##\s+(\*?)\s*(.+?)\s*$", re.MULTILINE)
# 章节标题 → (模板变量, 来源)，用于编辑器按章节回填
_SECTION_SOURCE: dict[str, tuple[str, str]] = {
    "工作周报日期": ("period_label", "system"),
    "本周完成工作": ("done_summary", "system"),
    "下周工作计划": ("next_plan", "system"),
    "本周工作总结": ("weekly_summary", "system"),
    "本周工作中遇到的难题与痛点": ("pain_points", "system"),
}

MAX_BODY_LEN = 20000
MAX_PROMPT_LEN = 8000
_DANGEROUS: tuple[str, ...] = ("<script", "javascript:", "onerror=", "onload=")


# ====================================================================== 解析
def extract_variables(body_md: str) -> list[dict[str, Any]]:
    """扫描 `{{var}}`，返回 `[{name, line, column, known}]`（行列 1 起，供前端标红）。"""
    out: list[dict[str, Any]] = []
    for m in _VAR_RE.finditer(body_md or ""):
        line = body_md.count("\n", 0, m.start()) + 1
        line_start = body_md.rfind("\n", 0, m.start()) + 1
        out.append(
            {
                "name": m.group(1),
                "line": line,
                "column": m.start() - line_start + 1,
                "known": m.group(1) in VARIABLES,
            }
        )
    return out


def extract_sections(body_md: str) -> list[dict[str, Any]]:
    """解析 `## [*]标题` 章节清单，并带上该章节体内的变量与来源。

    返回 `[{key, title, required, variable, source, has_variable, start, end}]`：
    `key` 用变量名（找不到已知变量时用 `sec_<序号>`），供前端渲染"谁填"的卡片。
    """
    body = body_md or ""
    matches = list(_SECTION_RE.finditer(body))
    sections: list[dict[str, Any]] = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        chunk = body[m.end() : end]
        var_names = [v["name"] for v in extract_variables(chunk)]
        title = m.group(2).strip()
        known = _SECTION_SOURCE.get(title)
        variable = known[0] if known else (var_names[0] if var_names else f"sec_{i + 1}")
        source = known[1] if known else ("user" if var_names else "static")
        sections.append(
            {
                "key": variable,
                "title": title,
                "required": m.group(1) == "*",
                "variable": var_names[0] if var_names else None,
                "source": source,
                "has_variable": bool(var_names),
                "start": start,
                "end": end,
            }
        )
    return sections


def required_sections(body_md: str) -> list[dict[str, Any]]:
    return [s for s in extract_sections(body_md) if s["required"]]


# ====================================================================== 校验
def validate_body(body_md: str, *, prompt_system: str | None = None, prompt_user: str | None = None, ai_enabled: bool = True) -> dict[str, Any]:
    """校验模板正文与提示词。**不抛异常**，返回 `{ok, errors[], warnings[], sections[], variables[]}`。

    规则（§5.7）：
    1. 正文非空且 ≤ 20000 字符；
    2. 变量必须在白名单 → 未知变量为 error（带行列）；
    3. 危险内容（`<script` / `javascript:` / `onerror=` …）→ error；
    4. `ai_enabled` 时 `prompt_system` / `prompt_user` 非空、合计 ≤ 8000；
    5. 缺 `{{done_tasks}}` / `{{ai_summary}}` → **warning**（允许自定义，只提醒）。
    """
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    body = body_md or ""

    if not body.strip():
        errors.append({"field": "body_md", "code": "EMPTY", "message": "正文模板不能为空"})
    elif len(body) > MAX_BODY_LEN:
        errors.append({"field": "body_md", "code": "TOO_LONG", "message": f"正文模板不能超过 {MAX_BODY_LEN} 字符（当前 {len(body)}）"})

    vars_ = extract_variables(body)
    unknown = [v for v in vars_ if not v["known"]]
    if unknown:
        errors.append(
            {
                "field": "body_md",
                "code": "UNKNOWN_VARIABLE",
                "message": "存在未知变量：" + "、".join(f"{v['name']}（第 {v['line']} 行第 {v['column']} 列）" for v in unknown),
                "unknown": unknown,
            }
        )

    for needle in _DANGEROUS:
        if needle in body.lower():
            errors.append({"field": "body_md", "code": "DANGEROUS_CONTENT", "message": f"正文模板不允许包含脚本/事件属性（命中 {needle}）"})
            break

    if ai_enabled:
        ps = (prompt_system or "").strip()
        pu = (prompt_user or "").strip()
        if not ps:
            errors.append({"field": "prompt_system", "code": "EMPTY_PROMPT", "message": "启用 AI 时，系统提示词不能为空"})
        if not pu:
            errors.append({"field": "prompt_user", "code": "EMPTY_PROMPT", "message": "启用 AI 时，用户提示词不能为空"})
        if len(ps) + len(pu) > MAX_PROMPT_LEN:
            errors.append({"field": "prompt", "code": "PROMPT_TOO_LONG", "message": f"两个提示词合计不能超过 {MAX_PROMPT_LEN} 字符"})
        unknown_prompt = [v["name"] for v in extract_variables(ps + "\n" + pu) if v["name"] not in VARIABLES]
        if unknown_prompt:
            errors.append(
                {
                    "field": "prompt",
                    "code": "UNKNOWN_VARIABLE",
                    "message": "提示词里存在未知变量：" + "、".join(sorted(set(unknown_prompt))),
                }
            )

    found = {v["name"] for v in vars_ if v["known"]}
    if "done_summary" not in found:
        warnings.append(
            {"field": "body_md", "code": "MISSING_DONE_SUMMARY", "message": "模板里没有 {{done_summary}}：「本周完成工作」将不会自动生成"}
        )
    if "weekly_summary" not in found:
        warnings.append(
            {"field": "body_md", "code": "MISSING_WEEKLY_SUMMARY", "message": "模板里没有 {{weekly_summary}}：「本周工作总结」将不会自动生成"}
        )

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "sections": extract_sections(body),
        "variables": vars_,
    }


# ====================================================================== 读写
def get_active(db: Session) -> ReportTemplate | None:
    return (
        db.execute(
            select(ReportTemplate)
            .where(ReportTemplate.is_active.is_(True))
            .order_by(ReportTemplate.id.asc())
        )
        .scalars()
        .first()
    )


def ensure_template(db: Session) -> ReportTemplate:
    """取出生效模板；库里没有（老库未跑迁移种子 / 被删）时**按出厂默认即时补一条**，不让生成失败。"""
    row = get_active(db)
    if row is not None:
        return row
    defaults = default_payload()
    row = ReportTemplate(
        code=TEMPLATE_WEEKLY_PERSONAL,
        name=defaults["name"],
        body_md=defaults["body_md"],
        prompt_system=defaults["prompt_system"],
        prompt_user=defaults["prompt_user"],
        ai_enabled=True,
        version=1,
        is_active=True,
        sections_json=extract_sections(defaults["body_md"]),
        variables_json={"allowed": list(ALLOWED_VARIABLES), "required_sections": [s["title"] for s in required_sections(defaults["body_md"])]},
        updated_at=now_utc(),
        created_at=now_utc(),
    )
    db.add(row)
    db.flush()
    logger.warning("未找到生效的周报模板，已按出厂默认自动创建（id=%s）", row.id)
    return row


def default_payload() -> dict[str, Any]:
    """与迁移 `0017` 里的种子**同源**（export 给「恢复出厂默认」与测试用）。

    v1.6（2026-12-12 用户定案）：三段正文都改为**规则生成的中文叙述**，不再输出任务明细表格。
    - 本周完成工作：已完成/已关闭任务的成果、紧急度统计；
    - 下周工作计划：未闭环任务的状态 + 专项；
    - 本周工作总结：进度 + 角色 + 专项三维度。
    """
    return {
        "name": "个人周报模板",
        "body_md": (
            "# 周报\n"
            "\n"
            "**工作周报日期：** {{period_label}}\n"
            "\n"
            "## 本周完成工作\n"
            "\n"
            "{{done_summary}}\n"
            "\n"
            "## 下周工作计划\n"
            "\n"
            "{{next_plan}}\n"
            "\n"
            "## 本周工作总结\n"
            "\n"
            "{{weekly_summary}}\n"
            "\n"
            "## *本周工作中遇到的难题与痛点\n"
            "\n"
            "{{pain_points}}\n"
        ),
        "prompt_system": (
            "你是大数据平台运维团队的成员，正在润色自己周报中的「本周工作总结」。\n"
            "用户会给出**已经按事实生成好的三段文本**（完成工作 / 下周计划 / 本周总结）。\n"
            "你的任务只有一个：在不改动任何数字、任务名称和进度百分比的前提下，让文字更通顺、更像人写的。\n"
            "严禁：编造未发生的工作、删改数字、增加任务清单式罗列、输出 Markdown 标题。\n"
            "只在原文确实不通顺时改写，能不改就不改；直接输出最终要放进正文的纯文本。"
        ),
        "prompt_user": (
            "以下是 {{user_name}} 在 {{period_label}}（{{period_range}}）的周报草稿：\n"
            "\n"
            "【本周完成工作】\n{{done_summary}}\n"
            "\n"
            "【下周工作计划】\n{{next_plan}}\n"
            "\n"
            "【本周工作总结】\n{{weekly_summary}}\n"
            "\n"
            "请润色以上三段，保持结构与数字不变，输出纯文本（不要加标题）。"
        ),
    }


def update_template(db: Session, *, body_md: str, prompt_system: str, prompt_user: str, ai_enabled: bool, ai_temperature: float | None, ai_max_tokens: int | None, user_id: int | None) -> ReportTemplate:
    """保存模板（调用方负责 commit）。version +1，写章节/变量快照。"""
    row = ensure_template(db)
    row.body_md = body_md
    row.prompt_system = prompt_system
    row.prompt_user = prompt_user
    row.ai_enabled = bool(ai_enabled)
    row.ai_temperature = ai_temperature
    row.ai_max_tokens = ai_max_tokens
    sections = extract_sections(body_md)
    row.sections_json = sections
    row.variables_json = {
        "allowed": list(ALLOWED_VARIABLES),
        "required_sections": [s["title"] for s in sections if s["required"]],
    }
    row.version = int(row.version or 0) + 1
    row.updated_by = user_id
    row.updated_at = now_utc()
    db.flush()
    return row


def reset_to_default(db: Session, *, user_id: int | None = None) -> ReportTemplate:
    d = default_payload()
    return update_template(
        db,
        body_md=d["body_md"],
        prompt_system=d["prompt_system"],
        prompt_user=d["prompt_user"],
        ai_enabled=True,
        ai_temperature=None,
        ai_max_tokens=None,
        user_id=user_id,
    )


def serialize_template(row: ReportTemplate) -> dict[str, Any]:
    from app.core.timeutil import as_iso

    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "body_md": row.body_md,
        "prompt_system": row.prompt_system,
        "prompt_user": row.prompt_user,
        "ai_enabled": bool(row.ai_enabled),
        "ai_temperature": float(row.ai_temperature) if row.ai_temperature is not None else None,
        "ai_max_tokens": row.ai_max_tokens,
        "sections": row.sections_json or extract_sections(row.body_md or ""),
        "variables": row.variables_json or {"allowed": list(ALLOWED_VARIABLES)},
        "available_variables": [{"name": k, "label": v} for k, v in VARIABLES.items()],
        "version": row.version,
        "is_active": bool(row.is_active),
        "updated_by": row.updated_by,
        "updated_at": as_iso(row.updated_at),
        "defaults": default_payload(),
    }


# ====================================================================== 渲染
def render_body(body_md: str, ctx: dict[str, Any], *, strict: bool = True) -> str:
    """把变量替换成值。`strict=False` 时未知变量原样保留（试渲染用，便于发现漏填）。"""

    def _sub(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in ctx:
            return str(ctx[name])
        if strict:
            return m.group(0)
        return m.group(0)

    return _VAR_RE.sub(_sub, body_md or "")


def render_prompt(template: str, ctx: dict[str, Any]) -> str:
    """渲染提示词：未知变量替换为空串（提示词里漏一个变量不该让整份周报失败）。"""

    def _sub(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in ctx:
            return str(ctx[name])
        return ""

    return _VAR_RE.sub(_sub, template or "")


def find_missing_sections(body_md: str, rendered: str) -> list[str]:
    """校验 `*` 必填章节是否仍为占位（供 `report.missing_sections`）。

    实现：把 `## *标题` 及其正文取出来，正文去 Markdown 后若为空或仍是占位 → 计入缺失。
    """
    missing: list[str] = []
    for sec in required_sections(body_md):
        title = sec["title"]
        # 在**渲染后**的正文里找同名章节
        m = re.search(rf"^##\s+\*?\s*{re.escape(title)}\s*$", rendered, re.MULTILINE)
        if m is None:
            missing.append(title)
            continue
        tail = rendered[m.end() :]
        nxt = re.search(r"^##\s+", tail, re.MULTILINE)
        body = tail[: nxt.start()] if nxt else tail
        text = _strip_md(body).strip()
        if not text or text in placeholders.PLACEHOLDERS:
            missing.append(title)
    return missing


def _strip_md(text: str) -> str:
    """极简去 Markdown（只用于判空，不做格式化）。"""
    t = re.sub(r"[*_`#>~\-]+", " ", text or "")
    t = re.sub(r"\|", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def section_values(rendered: str, body_md: str) -> dict[str, str]:
    """按章节标题抽取每节正文（编辑器"按章节回填"用，不靠正则猜位置）。"""
    out: dict[str, str] = {}
    matches = list(_SECTION_RE.finditer(rendered))
    for i, m in enumerate(matches):
        title = m.group(2).strip()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(rendered)
        out[title] = rendered[m.end() : end].strip("\n")
    return out


def compose_from_sections(original_md: str, updates: dict[str, str]) -> str:
    """把 `{章节标题: 新正文}` 回填进原 Markdown（保留其余部分原样）。"""
    md = original_md or ""
    matches = list(_SECTION_RE.finditer(md))
    if not matches:
        return md
    pieces: list[str] = []
    cursor = 0
    for i, m in enumerate(matches):
        title = m.group(2).strip()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md)
        pieces.append(md[cursor : m.end()])
        if title in updates:
            pieces.append("\n\n" + updates[title].strip("\n") + "\n\n")
        else:
            pieces.append(md[m.end() : end])
        cursor = end
    pieces.append(md[cursor:])
    return "".join(pieces)


__all__ = [
    "VARIABLES",
    "ALLOWED_VARIABLES",
    "extract_variables",
    "extract_sections",
    "required_sections",
    "validate_body",
    "get_active",
    "ensure_template",
    "default_payload",
    "update_template",
    "reset_to_default",
    "serialize_template",
    "render_body",
    "render_prompt",
    "find_missing_sections",
    "section_values",
    "compose_from_sections",
]
