"""周报模板：解析 / 校验 / 渲染 / 版本（docs/27 §4.5 / §5.7 / §6.5）。"""
from __future__ import annotations

from datetime import date

import pytest

from app.modules.report import placeholders, template_service
from app.modules.report.template_service import (
    ALLOWED_VARIABLES,
    compose_from_sections,
    extract_sections,
    extract_variables,
    find_missing_sections,
    render_body,
    validate_body,
)

BASE_CTX = {
    "user_name": "张三",
    "period_label": "十二月第二周（12-07 ~ 12-13）",
    "period_range": "12-07 ~ 12-13",
    "period_start": "2026-12-07",
    "period_end": "2026-12-13",
    "report_id": 1,
    "generated_at": "2026-12-13T07:00:00Z",
    "done_summary": "本周完成了「巡检」等 1 项运维工作，其中紧急任务 0 个、非紧急任务 1 个。",
    "next_plan": "继续推进「修复」等 1 项运维任务，其中处理中 1 项。",
    "weekly_summary": "本周正在开展「修复」（进度 40%）工作。",
    "pain_points": placeholders.PAIN_POINTS_DEFAULT,
    "task_total": 2,
    "task_done": 1,
    "task_carry": 1,
    "category_table": "| 分类 | 数量 |\n|--|--|",
    "alert_summary": "本周无新增预警",
    "facts_json": "{}",
}


# ====================================================================== 解析
def test_default_template_has_five_sections():
    body = template_service.default_payload()["body_md"]
    sections = extract_sections(body)
    titles = [s["title"] for s in sections]
    assert titles == ["本周完成工作", "下周工作计划", "本周工作总结", "本周工作中遇到的难题与痛点"]
    required = [s["title"] for s in sections if s["required"]]
    assert required == ["本周工作中遇到的难题与痛点"], "`*` 前缀必须被识别为必填章节"


def test_section_sources():
    """v1.9：四段正文（完成工作 / 下周计划 / 本周总结 / 难题与痛点）**都由系统生成**。

    背景：用户要求"讲人话、突出成果"，三段规则生成后再由 AI **润色**（AI 不产出事实）；
    难题与痛点自 v1.9 起取"做了很久的任务"的最后一条处理记录（本人仍可改写）。
    """
    body = template_service.default_payload()["body_md"]
    by_title = {s["title"]: s for s in extract_sections(body)}
    assert by_title["本周完成工作"]["source"] == "system"
    assert by_title["下周工作计划"]["source"] == "system", "下周计划已改为系统自动生成"
    assert by_title["本周工作总结"]["source"] == "system", "总结已改为系统按状态/角色/专项生成"
    assert by_title["本周工作中遇到的难题与痛点"]["source"] == "system", "痛点已改为系统自动生成"


def test_extract_variables_with_line_column():
    body = "第一行\n## 标题 {{period_label}}\n{{bad_var}}\n"
    vars_ = extract_variables(body)
    names = {v["name"]: v for v in vars_}
    assert names["period_label"]["line"] == 2 and names["period_label"]["known"] is True
    assert names["bad_var"]["line"] == 3 and names["bad_var"]["known"] is False
    assert names["bad_var"]["column"] == 1


def test_default_template_has_no_unknown_variables():
    body = template_service.default_payload()["body_md"]
    unknown = [v for v in extract_variables(body) if not v["known"]]
    assert unknown == []


# ====================================================================== 校验
def test_validate_default_template_ok():
    d = template_service.default_payload()
    r = validate_body(d["body_md"], prompt_system=d["prompt_system"], prompt_user=d["prompt_user"])
    assert r["ok"], r["errors"]
    assert r["errors"] == []
    assert r["warnings"] == []


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("", "EMPTY"),
        ("   ", "EMPTY"),
        ("# 周报\n{{not_a_var}}\n", "UNKNOWN_VARIABLE"),
        ("# 周报\n<script>alert(1)</script>\n", "DANGEROUS_CONTENT"),
        ("# 周报\n[a](javascript:alert(1))\n", "DANGEROUS_CONTENT"),
        ("# 周报\n" + "x" * 20001, "TOO_LONG"),
    ],
)
def test_validate_body_errors(body: str, code: str):
    r = validate_body(body, prompt_system="s", prompt_user="u")
    assert not r["ok"]
    assert any(e["code"] == code for e in r["errors"]), r["errors"]


def test_validate_requires_prompts_when_ai_enabled():
    body = template_service.default_payload()["body_md"]
    r = validate_body(body, prompt_system="", prompt_user="  ", ai_enabled=True)
    assert not r["ok"]
    assert {e["field"] for e in r["errors"] if e["code"] == "EMPTY_PROMPT"} == {"prompt_system", "prompt_user"}
    # 关掉 AI 就不要求提示词
    r2 = validate_body(body, prompt_system="", prompt_user="", ai_enabled=False)
    assert r2["ok"]


def test_validate_prompt_unknown_variable():
    body = template_service.default_payload()["body_md"]
    r = validate_body(body, prompt_system="用 {{not_a_var}} 写", prompt_user="ok")
    assert not r["ok"]
    assert any(e["code"] == "UNKNOWN_VARIABLE" and e["field"] == "prompt" for e in r["errors"])


def test_missing_system_vars_are_warnings_not_errors():
    r = validate_body("# 周报\n## 只有标题\n", prompt_system="s", prompt_user="u")
    assert r["ok"], "缺 {{done_summary}}/{{weekly_summary}} 只应是 warning"
    codes = {w["code"] for w in r["warnings"]}
    assert codes == {"MISSING_DONE_SUMMARY", "MISSING_WEEKLY_SUMMARY"}


# ====================================================================== 渲染
def test_render_default_template_no_leftover_vars():
    body = template_service.default_payload()["body_md"]
    out = render_body(body, BASE_CTX)
    assert "{{" not in out, "渲染后不允许残留 {{ }}"
    assert "十二月第二周（12-07 ~ 12-13）" in out
    assert placeholders.PAIN_POINTS_DEFAULT in out
    # v1.6：三段都是规则生成的中文叙述，直接出现在正文里
    assert "本周完成了「巡检」等 1 项运维工作" in out
    assert "继续推进" in out
    assert "进度 40%" in out


def test_render_structure_matches_user_template():
    """渲染结果必须与用户给的模板结构一致（标题顺序 + 必填星号）。"""
    from app.modules.report import template_service as ts

    body = ts.default_payload()["body_md"]
    out = render_body(body, BASE_CTX)
    lines = [ln.strip() for ln in out.splitlines()]
    assert lines[0] == "# 周报"
    idx = {ln: i for i, ln in enumerate(lines) if ln.startswith("## ")}
    order = sorted(idx.items(), key=lambda kv: kv[1])
    assert [t for t, _ in order] == [
        "## 本周完成工作",
        "## 下周工作计划",
        "## 本周工作总结",
        "## *本周工作中遇到的难题与痛点",
    ]
    assert "**工作周报日期：**" in out


def test_render_strict_keeps_unknown():
    assert render_body("{{period_label}} {{not_a_var}}", {"period_label": "A"}) == "A {{not_a_var}}"


def test_render_prompt_drops_unknown():
    assert template_service.render_prompt("{{period_label}}/{{not_a_var}}", {"period_label": "A"}) == "A/"


# ====================================================================== 必填章节
def test_missing_sections_detected():
    body = template_service.default_payload()["body_md"]
    ctx = dict(BASE_CTX, pain_points="本周无重大难题")
    out = render_body(body, ctx)
    assert find_missing_sections(body, out) == []


def test_missing_sections_when_blank():
    body = template_service.default_payload()["body_md"]
    out = render_body(body, dict(BASE_CTX, pain_points=""))
    assert find_missing_sections(body, out) == ["本周工作中遇到的难题与痛点"]


def test_pain_points_default_not_missing():
    """用户定案：「难题与痛点」默认「无」→ **不算缺失**（不做强校验）。"""
    body = template_service.default_payload()["body_md"]
    out = render_body(body, dict(BASE_CTX, pain_points=placeholders.PAIN_POINTS_DEFAULT))
    assert find_missing_sections(body, out) == []


def test_next_plan_is_auto_generated_not_placeholder():
    """v1.6：「下周工作计划」由系统**自动生成**（从进行中任务的状态写），不再是「（待填写）」占位。

    它没带 `*` → 即使内容为空也不计入必填缺失。
    """
    body = template_service.default_payload()["body_md"]
    out = render_body(body, BASE_CTX)
    assert placeholders.NEXT_PLAN not in out, "v1.6 起下周计划是系统生成的正文"
    assert "继续推进" in out
    assert find_missing_sections(body, out) == []


# ====================================================================== 章节回填（编辑器用）
def test_section_values_and_compose_roundtrip():
    body = template_service.default_payload()["body_md"]
    rendered = render_body(body, BASE_CTX)
    values = template_service.section_values(rendered, body)
    assert "继续推进" in values["下周工作计划"]
    assert "进度 40%" in values["本周工作总结"]

    new_md = compose_from_sections(rendered, {"下周工作计划": "1. 完成 X\n2. 跟进 Y"})
    assert "1. 完成 X" in new_md
    assert "继续推进「修复」" not in new_md, "回填后旧的计划文本应被替换"
    # 其余章节原样
    assert "进度 40%" in new_md


# ====================================================================== 模板持久化
def test_ensure_template_creates_default_when_missing(db):
    row = template_service.ensure_template(db)
    db.commit()
    assert row.code == "weekly_personal"
    assert row.version == 1
    assert "{{period_label}}" in row.body_md


def test_update_template_bumps_version_and_audits_sections(db):
    row = template_service.ensure_template(db)
    db.commit()
    v1 = row.version
    new_body = "# 周报\n\n**工作周报日期：** {{period_label}}\n\n## *难题\n\n{{pain_points}}\n"
    row2 = template_service.update_template(
        db,
        body_md=new_body,
        prompt_system="sys",
        prompt_user="user",
        ai_enabled=False,
        ai_temperature=0.3,
        ai_max_tokens=800,
        user_id=1,
    )
    db.commit()
    assert row2.version == v1 + 1
    sections = row2.sections_json
    assert [s["title"] for s in sections] == ["难题"]
    assert row2.variables_json["required_sections"] == ["难题"]


def test_reset_to_default(db):
    template_service.ensure_template(db)
    db.commit()
    template_service.update_template(
        db, body_md="# x\n", prompt_system="a", prompt_user="b", ai_enabled=False,
        ai_temperature=None, ai_max_tokens=None, user_id=1,
    )
    db.commit()
    row = template_service.reset_to_default(db, user_id=1)
    db.commit()
    d = template_service.default_payload()
    assert row.body_md == d["body_md"]
    assert row.prompt_system == d["prompt_system"]


def test_serialize_template_has_variables_and_defaults(db):
    row = template_service.ensure_template(db)
    db.commit()
    data = template_service.serialize_template(row)
    assert data["available_variables"]
    assert set(v["name"] for v in data["available_variables"]) == set(ALLOWED_VARIABLES)
    assert data["defaults"]["body_md"] == template_service.default_payload()["body_md"]
    assert data["sections"]
