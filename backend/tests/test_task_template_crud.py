"""任务模板维护（docs/18 §15 / §15.3 / D11 / §20.4）。

覆盖：
- 新建 / 编辑 / 删除自定义模板；
- 内置模板删除 → 409（不能删，只能停用或恢复默认）；
- `PUT` 支持 `task_type` / `variables_json`；
- 变量校验：正文用了未声明变量 → 422；
- 恢复默认（一键还原种子内容）；
- 权限：仅管理员可写。
"""
from __future__ import annotations

import uuid

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _code(prefix="tpl") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


# ====================================================================== 读
def test_list_includes_builtin_templates(b3):
    rows = api_ok(b3.client().get(f"{BASE}/task-templates", headers=b3.headers("alice")))
    codes = {r["code"] for r in rows}
    assert {"inspect_handling", "data_repair", "special_check"} <= codes
    assert all(r["is_system"] for r in rows if r["code"] in {"inspect_handling", "data_repair", "special_check"})


def test_list_with_disabled(b3):
    code = _code()
    api_ok(b3.client().post(f"{BASE}/task-templates", json={"code": code, "name": "停用模板", "enabled": False}, headers=b3.headers("admin")), 201)
    visible = {r["code"] for r in api_ok(b3.client().get(f"{BASE}/task-templates", headers=b3.headers("alice")))}
    assert code not in visible, "停用模板默认不出现"
    allrows = {r["code"] for r in api_ok(b3.client().get(f"{BASE}/task-templates", params={"include_disabled": True}, headers=b3.headers("alice")))}
    assert code in allrows


def test_list_filter_by_task_type(b3):
    ops = api_ok(b3.client().get(f"{BASE}/task-templates", params={"task_type": "ops"}, headers=b3.headers("alice")))
    assert all(r["task_type"] == "ops" for r in ops)


# ====================================================================== 写
def test_create_custom_template(b3):
    code = _code()
    body = api_ok(
        b3.client().post(
            f"{BASE}/task-templates",
            json={
                "code": code,
                "name": "我的专项模板",
                "task_type": "project",
                "content_md": "## 一、概述\n{{ title }}\n",
                "variables_json": [{"name": "title", "label": "标题", "type": "string", "required": True}],
            },
            headers=b3.headers("admin"),
        ),
        201,
    )
    assert body["code"] == code
    assert body["is_system"] is False
    assert body["task_type"] == "project"
    assert body["variables_json"][0]["name"] == "title"


def test_create_duplicate_code_conflict(b3):
    code = _code()
    payload = {"code": code, "name": "A"}
    api_ok(b3.client().post(f"{BASE}/task-templates", json=payload, headers=b3.headers("admin")), 201)
    resp = b3.client().post(f"{BASE}/task-templates", json={"code": code, "name": "B"}, headers=b3.headers("admin"))
    assert resp.status_code == 409, resp.text


def test_create_builtin_code_conflict(b3):
    resp = b3.client().post(
        f"{BASE}/task-templates", json={"code": "inspect_handling", "name": "撞车"}, headers=b3.headers("admin")
    )
    assert resp.status_code == 409, resp.text


def test_create_rejects_bad_code_format(b3):
    resp = b3.client().post(f"{BASE}/task-templates", json={"code": "Bad Code!", "name": "x"}, headers=b3.headers("admin"))
    assert resp.status_code == 422, resp.text


def test_update_template_fields(b3):
    code = _code()
    api_ok(b3.client().post(f"{BASE}/task-templates", json={"code": code, "name": "原名"}, headers=b3.headers("admin")), 201)
    body = api_ok(
        b3.client().put(
            f"{BASE}/task-templates/{code}",
            json={
                "name": "改名",
                "task_type": "ops",
                "content_md": "{{ owner }} 处理",
                "variables_json": [{"name": "owner", "label": "负责人", "type": "string", "required": True}],
                "enabled": False,
            },
            headers=b3.headers("admin"),
        )
    )
    assert body["name"] == "改名"
    assert body["task_type"] == "ops"
    assert body["enabled"] is False
    assert body["variables_json"][0]["name"] == "owner"


def test_update_builtin_template_via_put(b3):
    """内置模板可以 PUT（覆盖库内记录），但不能删除。"""
    original = api_ok(b3.client().get(f"{BASE}/task-templates/inspect_handling", headers=b3.headers("admin")))
    body = api_ok(
        b3.client().put(
            f"{BASE}/task-templates/inspect_handling",
            json={"name": "巡检处置单（改）"},
            headers=b3.headers("admin"),
        )
    )
    assert body["name"] == "巡检处置单（改）"
    # 还原
    api_ok(b3.client().post(f"{BASE}/task-templates/inspect_handling/reset", headers=b3.headers("admin")))
    restored = api_ok(b3.client().get(f"{BASE}/task-templates/inspect_handling", headers=b3.headers("admin")))
    assert restored["name"] == original["name"]


def test_delete_custom_template(b3):
    code = _code()
    api_ok(b3.client().post(f"{BASE}/task-templates", json={"code": code, "name": "待删"}, headers=b3.headers("admin")), 201)
    api_ok(b3.client().delete(f"{BASE}/task-templates/{code}", headers=b3.headers("admin")))
    assert b3.client().get(f"{BASE}/task-templates/{code}", headers=b3.headers("admin")).status_code == 404


def test_delete_builtin_template_conflict(b3):
    resp = b3.client().delete(f"{BASE}/task-templates/inspect_handling", headers=b3.headers("admin"))
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "SYSTEM_TEMPLATE"


def test_reset_restores_builtin_content(b3):
    api_ok(
        b3.client().put(
            f"{BASE}/task-templates/data_repair",
            json={"content_md": "被改坏了 {{ title }}"},
            headers=b3.headers("admin"),
        )
    )
    body = api_ok(b3.client().post(f"{BASE}/task-templates/data_repair/reset", headers=b3.headers("admin")))
    assert "## 一、问题描述" in body["content_md"]


# ====================================================================== 变量校验
def test_variable_validation_rejects_undeclared(b3):
    resp = b3.client().post(
        f"{BASE}/task-templates",
        json={"code": _code(), "name": "变量未声明", "content_md": "{{ title }} {{ unknown_var }}", "variables_json": [{"name": "title"}]},
        headers=b3.headers("admin"),
    )
    assert resp.status_code == 422, resp.text
    assert "unknown_var" in resp.text


def test_variable_validation_accepts_declared(b3):
    code = _code()
    api_ok(
        b3.client().post(
            f"{BASE}/task-templates",
            json={
                "code": code,
                "name": "合法变量",
                "content_md": "{{ a }} 与 {{ b }}",
                "variables_json": [{"name": "a"}, {"name": "b"}],
            },
            headers=b3.headers("admin"),
        ),
        201,
    )


def test_variable_validation_on_update(b3):
    code = _code()
    api_ok(b3.client().post(f"{BASE}/task-templates", json={"code": code, "name": "x"}, headers=b3.headers("admin")), 201)
    resp = b3.client().put(
        f"{BASE}/task-templates/{code}",
        json={"content_md": "{{ not_declared }}", "variables_json": []},
        headers=b3.headers("admin"),
    )
    assert resp.status_code == 422, resp.text


# ====================================================================== 权限
def test_non_admin_cannot_write_templates(b3):
    code = _code()
    resp = b3.client().post(f"{BASE}/task-templates", json={"code": code, "name": "x"}, headers=b3.headers("alice"))
    assert resp.status_code == 403, resp.text
    resp2 = b3.client().delete(f"{BASE}/task-templates/inspect_handling", headers=b3.headers("alice"))
    assert resp2.status_code == 403, resp2.text
