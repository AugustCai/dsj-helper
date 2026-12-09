"""分类正文模板渲染（docs/22 §3.4 / §4.3 渲染语义，测试计划 §9）。

核心口径（**方案优先于实现**）：

- **系统变量**（`title` / `today` / `reporter` / `due_date`）：不需要声明、不需要用户填，渲染时**直接替换为值**；
- **业务变量**：渲染为**空占位**（纯文本场景），前端按填空实时替换；未填也不会报错；
- 未声明变量 / `{% %}` 控制语句：**保存时** 422（校验在 CRUD 侧）；
- 空模板（兜底分类「其他工作」）→ 空正文，不是 `None`、也不是 `"None"`；
- `GET /task-categories/{id}/render` 返回 `variables` 变量表单定义 + `system_values` + `content`。
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.core.timeutil import today_local
from app.modules.task import categories as cat
from tests.test_b3_sample import api_ok, b3  # noqa: F401 - fixture, category_id_of

BASE = "/api/v1"


def _render(ctx, code: str, **params) -> dict:
    from tests.test_b3_sample import category_id_of

    cat_id = category_id_of(ctx, code)
    clean = {k: v for k, v in params.items() if v is not None}
    resp = ctx.client().get(
        f"{BASE}/task-categories/{cat_id}/render", params=clean, headers=ctx.headers("alice")
    )
    return api_ok(resp)


# ====================================================================== 系统变量
def test_system_variables_are_substituted(b3):
    """`{{title}} {{today}} {{reporter}} {{due_date}}` 直接带入实际值（§3.4）。"""
    data = _render(
        b3,
        "project_governance",
        title="订单口径治理",
        reporter_name="张伟",
        due_at="2026-12-20T10:00:00+08:00",
    )
    content = data["content"]
    assert "订单口径治理" in content, "{{title}} 应替换为任务标题"
    assert today_local().strftime("%Y-%m-%d") in content, "{{today}} 用北京自然日（today_local）"
    assert "张伟" in content, "{{reporter}} 应替换为提出人"
    assert "{{" not in content.split("#### 治理范围")[0], "标题段不应残留占位符"
    # 系统变量实际值一并回传，便于前端调试/展示
    assert data["system_values"]["title"] == "订单口径治理"
    assert data["system_values"]["reporter"] == "张伟"
    assert data["system_values"]["today"] == today_local().strftime("%Y-%m-%d")


def test_due_date_rendered_as_yyyy_mm_dd(b3):
    """`due_at` 传 ISO8601（带时区）→ `{{due_date}}` 只输出 `YYYY-MM-DD`。"""
    from tests.test_b3_sample import category_id_of

    cat_id = category_id_of(b3, "project_governance")
    client = b3.client()
    resp = client.get(
        f"{BASE}/task-categories/{cat_id}/render",
        params={"title": "T", "due_at": "2026-12-20T23:59:00+08:00"},
        headers=b3.headers("alice"),
    )
    data = api_ok(resp)
    assert data["system_values"]["due_date"] == "2026-12-20"


def test_due_date_empty_when_not_set(b3):
    data = _render(b3, "project_governance", title="无截止")
    assert data["system_values"]["due_date"] == ""


def test_system_values_helper_matches_render(b3):
    """渲染器与 `system_variable_values()` 同一口径（前端不另写一份）。"""
    values = cat.system_variable_values(
        title="A", reporter_name="B", due_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    )
    assert values == {
        "title": "A",
        "today": today_local().strftime("%Y-%m-%d"),
        "reporter": "B",
        "due_date": "2026-01-02",
    }


# ====================================================================== 业务变量
def test_business_variables_rendered_as_blank_placeholder(b3):
    """业务变量留空占位：正文可"填空即用"，不是 `Undefined` 也不是报错。"""
    data = _render(b3, "ops_auth", title="生产库只读授权", reporter_name="张伟")
    content = data["content"]
    assert "Undefined" not in content, "未填变量必须渲染为空串（_EmptyUndefined 语义）"
    assert "{{" not in content, "业务变量占位不应残留双大括号，而是留空"
    assert content.splitlines()[0].startswith("申请人：")
    assert [v["name"] for v in data["variables"]] == ["applicant", "effective_date"]
    assert data["variables"][0]["required"] is True
    assert data["variables"][1]["type"] == "date"
    assert data["plain"] is True, "运维分类正文是摘要式纯文本（问题描述 textarea 用）"


def test_render_returns_variable_definitions(b3):
    data = _render(b3, "ops_ingest")
    variables = data["variables"]
    assert [v["name"] for v in variables] == ["target", "expect_date"]
    target = variables[0]
    assert target["label"] == "接入对象"
    assert target["type"] == "textarea"
    assert target["required"] is True
    assert target["placeholder"], "带 placeholder 的变量要原样回传（前端填空提示）"
    assert data["variable_count"] == 2


def test_render_project_template_is_markdown(b3):
    data = _render(b3, "project_advance", title="专项推进")
    assert data["plain"] is False, "专项任务是 Markdown 正文（编辑器渲染）"
    assert "# 专项推进" in data["content"]
    assert "#### 当前进度" in data["content"]


def test_render_empty_template_returns_empty_content(b3):
    """兜底分类「其他工作」模板为空 → 正文空串（不是 None / 'None'）。"""
    data = _render(b3, "ops_other", title="随便什么")
    assert data["content"] == ""
    assert data["variables"] == []
    assert data["has_template"] is False


def test_render_does_not_leak_other_variables(b3):
    data = _render(b3, "ops_inspection", title="巡检")
    assert "{{" not in data["content"]
    assert set(data["system_values"]) == {"title", "today", "reporter", "due_date"}


# ====================================================================== 模板校验（保存侧）
def test_undeclared_variable_rejected_on_save(b3):
    resp = b3.client().post(
        f"{BASE}/task-categories",
        json={"task_type": "ops", "name": "引用未声明", "content_template": "现象：{{nope}}"},
        headers=b3.headers("admin"),
    )
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "UNDECLARED_VARIABLE"
    assert body["detail"]["names"] == ["nope"]


def test_control_syntax_rejected_on_save(b3):
    for template in ("{% for x in y %}{{x}}{% endfor %}", "{# 注释 #}正文", "a {%- if b %}c{% endif %}"):
        resp = b3.client().post(
            f"{BASE}/task-categories",
            json={"task_type": "ops", "name": "控制语句", "content_template": template},
            headers=b3.headers("admin"),
        )
        assert resp.status_code == 422, f"{template} 应被拒绝：{resp.text}"
        assert resp.json()["code"] == "TEMPLATE_SYNTAX"


def test_render_never_throws_on_broken_template(b3):
    """管理员写坏了模板（绕过校验直接落库）也不能让建单弹窗打不开（§4.3）。"""
    from app.modules.task.models import TaskCategory

    db = b3.db
    from tests.test_b3_sample import category_id_of

    row = db.get(TaskCategory, category_id_of(b3, "ops_platform"))
    row.content_template = "现象：{{ broken"
    db.commit()

    data = _render(b3, "ops_platform", title="坏模板")
    assert isinstance(data["content"], str)
    assert "现象：" in data["content"], "渲染失败时退回原模板文本"


def test_render_404_for_unknown_category(b3):
    resp = b3.client().get(f"{BASE}/task-categories/1234567/render", headers=b3.headers("alice"))
    assert resp.status_code == 404, resp.text


# ====================================================================== 渲染器单元口径
def test_render_template_unit_semantics():
    """`categories.render_template()` 是唯一渲染器：None/空值 → 空串，日期 → YYYY-MM-DD。"""
    assert cat.render_template("a{{x}}b", {"x": None}) == "ab"
    assert cat.render_template("a{{x}}b", {"x": ""}) == "ab"
    assert cat.render_template("{{d}}", {"d": datetime(2026, 5, 6, 7, 8, 9)}) == "2026-05-06"
    assert cat.render_template("", {}) == ""
    assert cat.render_template(None or "", {}) == ""
    out = cat.render_template("值={{x}}", {"x": "**粗**"})
    assert out == "值=**粗**", "输出是 Markdown 源，不做 HTML 转义"


def test_render_for_task_ignores_system_variable_override():
    """`values`（业务变量填空）**不允许覆盖系统变量**（防止前端伪造标题/日期）。"""
    category = {
        "content_template": "T={{title}} R={{reporter}} X={{x}}",
        "variables_json": [{"name": "x", "label": "X", "type": "text"}],
    }
    rendered = cat.render_for_task(
        category, title="真标题", reporter_name="张三", values={"title": "假标题", "x": "值"}
    )
    assert rendered["content"] == "T=真标题 R=张三 X=值"


def test_render_uses_template_values_for_business_vars(b3):
    """建单时把「业务变量填空」拼进正文（§4.3：先填空再实时拼进 textarea）。"""
    from tests.test_b3_sample import category_id_of

    task = api_ok(
        b3.client().post(
            f"{BASE}/tasks",
            json={
                "task_type": "ops",
                "title": "交易库接入",
                "reporter_name": "李四",
                "category_id": category_id_of(b3, "ops_ingest"),
                "template_values": {"target": "交易库 trade.order_main → ODS", "expect_date": "2026-12-31"},
            },
            headers=b3.headers("alice"),
        ),
        201,
    )
    assert "交易库 trade.order_main → ODS" in task["content_md"]
    assert "2026-12-31" in task["content_md"]
    assert "接入对象：" in task["content_md"]
    # 未填的留空位仍在（用户可继续补）
    assert "影响范围：" in task["content_md"]
