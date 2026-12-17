"""任务分类 CRUD（docs/22 §4.2 / §4.6.3 / §5.3 / §5.5，测试计划 §9）。

替代已删除的 `test_task_template_crud.py`（旧「任务模板」已随迁移 0013 下线）。

覆盖：
- 列表：12 条内置分类全在且 `is_system=True`、按 `task_type` 过滤、`include_disabled` 过滤、
  `task_count` 口径、按一级分组（级联下拉）；
- 新建：不传 code 自动生成 `c_<uuid8>`、变量 ≤5、正文行数/字数上限、`{% %}` 语法、变量未声明，
  **错误码在顶层 `code`**（不是 `VALIDATION_ERROR`，靠 `category_service._as_category_error()`）；
- 重名冲突 409、内置不可删 409 `SYSTEM_CATEGORY`、恢复默认、停用；
- 有任务引用时删除 → 409 `CATEGORY_IN_USE`；
- 分类一级变更：无引用可改、有引用 → 409 `CATEGORY_TYPE_LOCKED`；
- 权限（§5.5）：只授页面码可 GET / 读接口人人可用；缺 `task.category.write` → 403；
  删除单独要 `task.category.delete`；AI 草稿单独要 `task.category.ai_draft`；
- 旧列清理回归：`task` 表没有 `category` 列、`GET /tasks` 返回体不含 `category` 键、
  旧筛选参数 `?category=` 不再生效；`task_template` 表已删、旧接口 404。
"""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from app.modules.task import categories as cat
from tests.test_b3_sample import (
    _assign_role,
    _make_role_with_perms,
    _make_user,
    _token_for,
    api_ok,
    b3,  # noqa: F401 - fixture
    category_id_of,
)

BASE = "/api/v1"

#: 内置分类 code → 一级（§3.2 的 8 + 4 条），用来断言顺序与分组
_BUILTIN_PROJECT = [
    "project_governance",
    "project_advance",
    "project_data_access",
    "project_other",
]
_BUILTIN_OPS = [
    "ops_ingest",
    "ops_governance",
    "ops_service",
    "ops_inspection",
    "ops_platform",
    "ops_delivery",
    "ops_auth",
    "ops_errata",
    "ops_other",
]


# ====================================================================== 辅助
def _post_cat(ctx, who="admin", **payload):
    body: dict = {"task_type": "ops", "name": "自定义分类", "description": "说明"}
    body.update(payload)
    return ctx.client().post(f"{BASE}/task-categories", json=body, headers=ctx.headers(who))


def _create_cat(ctx, who="admin", **payload) -> dict:
    return api_ok(_post_cat(ctx, who, **payload), 201)


def _err(resp) -> tuple[str, dict]:
    """取统一错误体里的顶层 code 与 detail。"""
    data = resp.json()
    assert "code" in data, f"错误响应缺少 code：{resp.text}"
    return data["code"], data.get("detail") or {}


def _create_task(ctx, who="alice", **payload) -> dict:
    body = {
        "task_type": "ops",
        "title": "工单",
        "reporter_name": "张伟",
        "description": "问题",
        "category_id": category_id_of(ctx, "ops_other"),
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _add_user_with_perms(ctx, *, username: str, perm_codes: list[str]) -> dict[str, str]:
    """在夹具库上追加一个用户 + 独立角色（只在个别权限用例里用）。"""
    db = ctx.db
    uid = _make_user(db, username=username, display_name=username)
    role_id = _make_role_with_perms(db, code=f"role_{username}", data_scope="SELF", perm_codes=perm_codes)
    _assign_role(db, uid, role_id)
    db.commit()
    return {"Authorization": f"Bearer {_token_for(uid)}"}


# ====================================================================== 列表
def test_list_returns_all_12_builtin_categories(b3):
    data = api_ok(b3.client().get(f"{BASE}/task-categories", headers=b3.headers("alice")))
    items = data["items"]
    assert data["total"] == 13
    codes = [i["code"] for i in items]
    assert codes == _BUILTIN_PROJECT + _BUILTIN_OPS, "顺序：project 4 条在前、ops 9 条在后，各自按 sort"
    assert all(i["is_system"] is True for i in items), "13 条内置分类 is_system 必须为 True"
    assert all(i["enabled"] is True for i in items)
    assert all(i["variable_count"] <= 5 for i in items)
    # 兜底分类「其他工作」**故意不预填正文**（§3.2 末注）：硬套模板反而要用户删字
    other = next(i for i in items if i["code"] == "ops_other")
    assert other["content_template"] == ""
    assert other["has_template"] is False
    governance = next(i for i in items if i["code"] == "ops_governance")
    assert governance["has_template"] is True
    assert governance["template_lines"] > 0
    assert governance["path_label"] == "运维任务 / 数据治理"


def test_list_filter_by_task_type(b3):
    client, headers = b3.client(), b3.headers("admin")
    project = api_ok(client.get(f"{BASE}/task-categories?task_type=project", headers=headers))
    assert [i["code"] for i in project["items"]] == _BUILTIN_PROJECT
    assert all(i["task_type"] == "project" for i in project["items"])
    ops = api_ok(client.get(f"{BASE}/task-categories?task_type=ops", headers=headers))
    assert [i["code"] for i in ops["items"]] == _BUILTIN_OPS
    # all / 空 = 不过滤
    assert api_ok(client.get(f"{BASE}/task-categories?task_type=all", headers=headers))["total"] == 13


def test_list_filter_include_disabled(b3):
    cat_id = category_id_of(b3, "ops_delivery")
    api_ok(
        b3.client().patch(
            f"{BASE}/task-categories/{cat_id}", json={"enabled": False}, headers=b3.headers("admin")
        )
    )
    default = api_ok(b3.client().get(f"{BASE}/task-categories", headers=b3.headers("alice")))
    assert "ops_delivery" not in [i["code"] for i in default["items"]], "默认只返回启用项（新建任务下拉不能选停用）"
    with_disabled = api_ok(
        b3.client().get(f"{BASE}/task-categories?include_disabled=true", headers=b3.headers("admin"))
    )
    row = next(i for i in with_disabled["items"] if i["code"] == "ops_delivery")
    assert row["enabled"] is False, "维护页要看到停用项才能启用回来"


def test_list_grouped_for_cascader(b3):
    data = api_ok(b3.client().get(f"{BASE}/task-categories?grouped=true", headers=b3.headers("alice")))
    groups = data["groups"]
    assert [g["task_type"] for g in groups] == ["project", "ops"]
    assert groups[0]["label"] == "专项任务"
    assert groups[1]["label"] == "运维任务"
    assert len(groups[0]["items"]) == 4 and len(groups[1]["items"]) == 9


def test_list_task_count_counts_referencing_tasks(b3):
    _create_task(b3, category_id=category_id_of(b3, "ops_governance"))
    _create_task(b3, category_id=category_id_of(b3, "ops_governance"))
    items = api_ok(b3.client().get(f"{BASE}/task-categories", headers=b3.headers("admin")))["items"]
    by_code = {i["code"]: i for i in items}
    assert by_code["ops_governance"]["task_count"] == 2
    assert by_code["ops_governance"]["type_locked"] is True, "有任务引用 → 一级锁定（前端禁用一级单选框）"
    assert by_code["ops_service"]["task_count"] == 0
    assert by_code["ops_service"]["type_locked"] is False


def test_detail_and_404(b3):
    cat_id = category_id_of(b3, "ops_auth")
    data = api_ok(b3.client().get(f"{BASE}/task-categories/{cat_id}", headers=b3.headers("alice")))
    assert data["code"] == "ops_auth"
    assert data["name"] == "数据授权"
    assert [v["name"] for v in data["variables"]] == ["applicant", "effective_date"]
    assert data["system_variables"]["title"] == "任务标题"
    resp = b3.client().get(f"{BASE}/task-categories/999999", headers=b3.headers("alice"))
    assert resp.status_code == 404, resp.text


# ====================================================================== 新建
def test_create_auto_generates_code(b3):
    row = _create_cat(b3, name="数据备份", description="备份/恢复")
    assert re.fullmatch(r"c_[0-9a-f]{8}", row["code"]), f"自定义分类 code 必须由后端生成 c_<uuid8>，实际 {row['code']}"
    assert row["is_system"] is False
    assert row["enabled"] is True
    assert row["task_type"] == "ops"
    assert row["path_label"] == "运维任务 / 数据备份"
    assert row["sort"] > 8, "新建排在同级最后（max(sort)+1）"
    # 落库可见
    items = api_ok(b3.client().get(f"{BASE}/task-categories", headers=b3.headers("admin")))["items"]
    assert "数据备份" in [i["name"] for i in items]


def test_create_with_template_and_variables(b3):
    row = _create_cat(
        b3,
        name="数据申请",
        description="外部数据申请",
        content_template="申请人：{{applicant}}\n用途：{{purpose}}",
        variables=[
            {"name": "applicant", "label": "申请人", "type": "text", "required": True},
            {"name": "purpose", "label": "用途", "type": "textarea", "required": False},
        ],
    )
    assert [v["name"] for v in row["variables"]] == ["applicant", "purpose"]
    assert row["variables"][0]["required"] is True
    assert row["variable_count"] == 2
    assert row["has_template"] is True


def test_create_too_many_variables_422_with_top_level_code(b3):
    variables = [{"name": f"v{i}", "label": f"变量{i}", "type": "text"} for i in range(6)]
    content = "\n".join("{{ v%d }}" % i for i in range(6))
    resp = _post_cat(b3, name="变量太多", content_template=content, variables=variables)
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    # §4.2 错误码约定：具体子码提升到**顶层 code**，前端不用钻 detail
    assert code == "TOO_MANY_VARIABLES", f"期望顶层 code=TOO_MANY_VARIABLES，实际 {code}"
    assert detail.get("max") == cat.MAX_VARIABLES
    assert detail.get("count") == 6


def test_create_too_many_lines_422(b3):
    content = "\n".join(f"第 {i} 行" for i in range(cat.MAX_TEMPLATE_LINES + 1))
    resp = _post_cat(b3, name="行数超限", content_template=content)
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "TOO_MANY_TEMPLATE_LINES"
    assert detail["max"] == cat.MAX_TEMPLATE_LINES
    assert detail["lines"] == cat.MAX_TEMPLATE_LINES + 1


def test_create_template_too_long_422(b3):
    content = "字" * (cat.MAX_TEMPLATE_CHARS + 1)
    resp = _post_cat(b3, name="字数超限", content_template=content)
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "TEMPLATE_TOO_LONG"
    assert detail["max"] == cat.MAX_TEMPLATE_CHARS
    assert detail["chars"] == cat.MAX_TEMPLATE_CHARS + 1


def test_create_control_syntax_rejected(b3):
    resp = _post_cat(b3, name="控制语句", content_template="{% if x %}a{% endif %}")
    assert resp.status_code == 422, resp.text
    code, _ = _err(resp)
    assert code == "TEMPLATE_SYNTAX", "模板只允许 {{变量}}，禁止 {% %} 控制语句"


def test_create_undeclared_variable_rejected(b3):
    resp = _post_cat(b3, name="未声明变量", content_template="现象：{{issue}}")
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "UNDECLARED_VARIABLE"
    assert detail["names"] == ["issue"]


def test_create_system_variable_does_not_need_declaration(b3):
    row = _create_cat(
        b3,
        name="系统变量直用",
        content_template="# {{title}}\n提出人：{{reporter}}　日期：{{today}}　截止：{{due_date}}",
    )
    assert row["variables"] == []
    assert row["has_template"] is True


def test_create_invalid_variable_name_and_type(b3):
    bad_name = _post_cat(
        b3, name="变量名非法", content_template="{{Bad-Name}}", variables=[{"name": "Bad-Name", "label": "x"}]
    )
    assert bad_name.status_code == 422, bad_name.text
    assert _err(bad_name)[0] == "INVALID_VARIABLE_NAME"

    system_name = _post_cat(
        b3, name="系统变量重名", content_template="{{title}}", variables=[{"name": "title", "label": "标题"}]
    )
    assert system_name.status_code == 422, system_name.text
    assert _err(system_name)[0] == "INVALID_VARIABLE_NAME"
    assert _err(system_name)[1].get("reason") == "system_variable"

    bad_type = _post_cat(
        b3, name="变量类型非法", content_template="{{n}}", variables=[{"name": "n", "label": "数", "type": "number"}]
    )
    assert bad_type.status_code == 422, bad_type.text
    assert _err(bad_type)[0] == "INVALID_VARIABLE_TYPE"


def test_create_duplicate_code_conflict(b3):
    """显式指定的 code 撞号 → 409（前端不填编码，这里守住后端契约）。"""
    resp = _post_cat(b3, name="撞号", code="ops_other")
    assert resp.status_code == 409, resp.text
    assert _err(resp)[0] == "CATEGORY_CODE_EXISTS"


def test_create_empty_name_rejected_by_schema(b3):
    resp = _post_cat(b3, name="")
    assert resp.status_code == 422, resp.text


def test_create_rejects_unknown_field(b3):
    """编辑/新建 schema 必须 `extra="forbid"`（AGENTS.md：宁可 422 也不要静默丢字段）。"""
    resp = _post_cat(b3, name="多余字段", tasktype="ops")
    assert resp.status_code == 422, resp.text


def test_create_invalid_task_type(b3):
    resp = _post_cat(b3, name="非法一级", task_type="ops2")
    assert resp.status_code == 422, resp.text


# ====================================================================== 更新 / 恢复默认 / 停用
def test_update_builtin_template_and_name(b3):
    cat_id = category_id_of(b3, "ops_inspection")
    row = api_ok(
        b3.client().put(
            f"{BASE}/task-categories/{cat_id}",
            json={
                "name": "巡检处置",
                "description": "改过的说明",
                "content_template": "巡检项：{{item}}\n结论：",
                "variables": [{"name": "item", "label": "巡检项", "type": "text", "required": True}],
            },
            headers=b3.headers("admin"),
        )
    )
    assert row["name"] == "巡检处置"
    assert row["description"] == "改过的说明"
    assert row["content_template"] == "巡检项：{{item}}\n结论："
    assert row["variable_count"] == 1


def test_update_builtin_code_immutable(b3):
    cat_id = category_id_of(b3, "ops_platform")
    resp = b3.client().put(
        f"{BASE}/task-categories/{cat_id}", json={"code": "hacked"}, headers=b3.headers("admin")
    )
    assert resp.status_code == 409, resp.text
    assert _err(resp)[0] == "SYSTEM_CATEGORY_CODE_IMMUTABLE"


def test_reset_restores_builtin_defaults(b3):
    cat_id = category_id_of(b3, "ops_governance")
    api_ok(
        b3.client().put(
            f"{BASE}/task-categories/{cat_id}",
            json={"name": "乱改", "description": "x", "content_template": "改过的正文", "variables": []},
            headers=b3.headers("admin"),
        )
    )
    row = api_ok(
        b3.client().post(f"{BASE}/task-categories/{cat_id}/reset", headers=b3.headers("admin"))
    )
    builtin = cat.get_builtin_category("ops_governance")
    assert row["name"] == builtin["name"]
    assert row["content_template"] == builtin["content_template"]
    assert [v["name"] for v in row["variables"]] == [v["name"] for v in builtin["variables"]]
    assert row["is_system"] is True


def test_reset_custom_category_rejected(b3):
    created = _create_cat(b3, name="自定义不带默认")
    resp = b3.client().post(f"{BASE}/task-categories/{created['id']}/reset", headers=b3.headers("admin"))
    assert resp.status_code == 422, resp.text


def test_reset_does_not_touch_enabled_or_sort(b3):
    cat_id = category_id_of(b3, "ops_service")
    api_ok(
        b3.client().patch(f"{BASE}/task-categories/{cat_id}", json={"enabled": False}, headers=b3.headers("admin"))
    )
    row = api_ok(b3.client().post(f"{BASE}/task-categories/{cat_id}/reset", headers=b3.headers("admin")))
    assert row["enabled"] is False, "「恢复默认模板」不该顺手把管理员的停用决策清掉"


def test_patch_enable_disable_roundtrip(b3):
    created = _create_cat(b3, name="可停用分类")
    cid = created["id"]
    off = api_ok(
        b3.client().patch(f"{BASE}/task-categories/{cid}", json={"enabled": False}, headers=b3.headers("admin"))
    )
    assert off["enabled"] is False
    on = api_ok(
        b3.client().patch(f"{BASE}/task-categories/{cid}", json={"enabled": True}, headers=b3.headers("admin"))
    )
    assert on["enabled"] is True


def test_patch_sort_applied(b3):
    created = _create_cat(b3, name="排到最后")
    row = api_ok(
        b3.client().patch(f"{BASE}/task-categories/{created['id']}", json={"sort": -1}, headers=b3.headers("admin"))
    )
    assert row["sort"] == -1
    items = api_ok(b3.client().get(f"{BASE}/task-categories?task_type=ops", headers=b3.headers("admin")))["items"]
    assert items[0]["id"] == created["id"], "sort 最小者排最前"


def test_update_404(b3):
    resp = b3.client().put(f"{BASE}/task-categories/888888", json={"name": "x"}, headers=b3.headers("admin"))
    assert resp.status_code == 404, resp.text


# ====================================================================== 删除
def test_delete_builtin_rejected(b3):
    cat_id = category_id_of(b3, "project_governance")
    resp = b3.client().delete(f"{BASE}/task-categories/{cat_id}", headers=b3.headers("admin"))
    assert resp.status_code == 409, resp.text
    assert _err(resp)[0] == "SYSTEM_CATEGORY"


def test_delete_unused_custom_category(b3):
    created = _create_cat(b3, name="待删除分类")
    out = api_ok(
        b3.client().delete(f"{BASE}/task-categories/{created['id']}", headers=b3.headers("admin")), 200
    )
    assert out["ok"] is True
    assert out["code"] == created["code"]
    resp = b3.client().get(f"{BASE}/task-categories/{created['id']}", headers=b3.headers("admin"))
    assert resp.status_code == 404, "物理删除后详情应 404"


def test_delete_in_use_category_rejected(b3):
    created = _create_cat(b3, name="被引用的分类")
    _create_task(b3, category_id=created["id"])
    resp = b3.client().delete(f"{BASE}/task-categories/{created['id']}", headers=b3.headers("admin"))
    assert resp.status_code == 409, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_IN_USE"
    assert detail["task_count"] == 1, "提示里要带引用条数，用户才知道去改哪些单"


def test_delete_disabled_but_in_use_still_rejected(b3):
    """停用只是不上下拉，**不解除引用**——删不掉（§3.3：不允许孤儿数据）。"""
    created = _create_cat(b3, name="停用但有引用")
    _create_task(b3, category_id=created["id"])
    api_ok(
        b3.client().patch(f"{BASE}/task-categories/{created['id']}", json={"enabled": False}, headers=b3.headers("admin"))
    )
    resp = b3.client().delete(f"{BASE}/task-categories/{created['id']}", headers=b3.headers("admin"))
    assert resp.status_code == 409, resp.text
    assert _err(resp)[0] == "CATEGORY_IN_USE"


# ====================================================================== 一级变更（§4.6.3）
def test_change_task_type_allowed_when_unreferenced(b3):
    created = _create_cat(b3, name="还没被用过", task_type="ops")
    row = api_ok(
        b3.client().put(
            f"{BASE}/task-categories/{created['id']}", json={"task_type": "project"}, headers=b3.headers("admin")
        )
    )
    assert row["task_type"] == "project"
    assert row["path_label"].startswith("专项任务 /")


def test_change_task_type_locked_when_referenced(b3):
    created = _create_cat(b3, name="已被引用")
    _create_task(b3, category_id=created["id"])
    resp = b3.client().put(
        f"{BASE}/task-categories/{created['id']}", json={"task_type": "project"}, headers=b3.headers("admin")
    )
    assert resp.status_code == 409, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_TYPE_LOCKED"
    assert detail["task_count"] == 1
    assert detail["task_type"] == "ops"


def test_change_task_type_of_builtin_rejected(b3):
    cat_id = category_id_of(b3, "ops_auth")
    resp = b3.client().put(
        f"{BASE}/task-categories/{cat_id}", json={"task_type": "project"}, headers=b3.headers("admin")
    )
    assert resp.status_code == 409, resp.text
    assert _err(resp)[0] == "SYSTEM_CATEGORY", "内置分类的一级不允许改（§4.6.3：请新建分类）"


def test_update_same_task_type_is_noop(b3):
    cat_id = category_id_of(b3, "ops_auth")
    row = api_ok(
        b3.client().put(
            f"{BASE}/task-categories/{cat_id}", json={"task_type": "ops", "name": "数据授权"}, headers=b3.headers("admin")
        )
    )
    assert row["task_type"] == "ops"


# ====================================================================== 权限（§5.5）
def test_read_endpoints_only_need_login(b3):
    """分类下拉/render/stats 是建单与列表的刚需：**登录即可**，不要求 task_category:read。"""
    headers = _add_user_with_perms(b3, username="plain_user", perm_codes=["menu:task.list"])
    client = b3.client()
    cat_id = category_id_of(b3, "ops_other")
    for url in (
        f"{BASE}/task-categories",
        f"{BASE}/task-categories?grouped=true",
        f"{BASE}/task-categories/{cat_id}",
        f"{BASE}/task-categories/{cat_id}/render?title=x",
        f"{BASE}/task-categories/stats",
    ):
        assert client.get(url, headers=headers).status_code == 200, url
    assert client.get(f"{BASE}/task-categories").status_code == 401, "未登录仍要 401"


def test_write_requires_action_code(b3):
    """只授**页面码**可以看，不能写（§5.5：leader 默认只有页面码 + read）。"""
    headers = _add_user_with_perms(
        b3, username="page_only", perm_codes=["menu:task.category", "task_category:read", "menu:task.list"]
    )
    client = b3.client()
    assert client.get(f"{BASE}/task-categories", headers=headers).status_code == 200
    resp = client.post(
        f"{BASE}/task-categories", json={"task_type": "ops", "name": "偷偷建"}, headers=headers
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "FORBIDDEN"
    put = client.put(f"{BASE}/task-categories/{category_id_of(b3, 'ops_other')}", json={"name": "改名"}, headers=headers)
    assert put.status_code == 403, "页面码不等于写权限"


def test_delete_requires_separate_action_code(b3):
    """能建 ≠ 能删：`task_category:write` 不给 `task_category:delete`（§5.5）。"""
    headers = _add_user_with_perms(
        b3, username="writer_only", perm_codes=["task_category:write", "task_category:read", "menu:task.list"]
    )
    client = b3.client()
    created = api_ok(
        client.post(f"{BASE}/task-categories", json={"task_type": "ops", "name": "能建不能删"}, headers=headers), 201
    )
    resp = client.delete(f"{BASE}/task-categories/{created['id']}", headers=headers)
    assert resp.status_code == 403, resp.text


def test_ai_draft_requires_separate_action_code(b3):
    headers = _add_user_with_perms(b3, username="no_ai", perm_codes=["task_category:write", "menu:task.list"])
    resp = b3.client().post(
        f"{BASE}/task-categories/ai-draft", json={"brief": "数据授权类任务模板"}, headers=headers
    )
    assert resp.status_code == 403, resp.text


def test_admin_can_write_and_delete(b3):
    client = b3.client()
    created = api_ok(
        client.post(
            f"{BASE}/task-categories", json={"task_type": "ops", "name": "管理员建的"}, headers=b3.headers("admin")
        ),
        201,
    )
    assert client.delete(f"{BASE}/task-categories/{created['id']}", headers=b3.headers("admin")).status_code == 200


def test_operator_cannot_delete(b3):
    """夹具里的 operator 角色（B3_PERMS）没有 `task_category:delete`。"""
    created = _create_cat(b3, name="operator 删不掉")
    resp = b3.client().delete(f"{BASE}/task-categories/{created['id']}", headers=b3.headers("alice"))
    assert resp.status_code == 403, resp.text


# ====================================================================== 旧列 / 旧表清理回归（§7.2 / §7.3）
def test_task_table_has_no_legacy_category_column(b3):
    from sqlalchemy import inspect as sa_inspect

    columns = {c["name"] for c in sa_inspect(b3.engine).get_columns("task")}
    assert "category_id" in columns
    assert "category" not in columns, "旧 4 值 task.category 已随迁移 0013 删除（docs/22 §7.2）"


def test_task_template_table_removed(b3):
    from sqlalchemy import inspect as sa_inspect

    names = set(sa_inspect(b3.engine).get_table_names())
    assert "task_template" not in names, "旧「任务模板」表已删除（§7.3）"
    assert "task_category" in names


def test_task_list_payload_has_no_legacy_category_key(b3):
    _create_task(b3)
    data = api_ok(b3.client().get(f"{BASE}/tasks", headers=b3.headers("admin")))
    assert data["items"], "应有至少一条任务"
    item = data["items"][0]
    assert "category" not in item, "docs/22 §4.4：serialize_brief 只返回 category_* 五个字段"
    for key in ("category_id", "category_code", "category_name", "category_type", "category_path"):
        assert key in item, f"缺少 {key}"


def test_task_detail_has_category_path(b3):
    task = _create_task(b3, category_id=category_id_of(b3, "ops_governance"))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("admin")))
    assert detail["category_path"] == "运维任务 / 数据治理"
    assert detail["category_code"] == "ops_governance"
    assert detail["category_type"] == "ops"
    assert detail["category_enabled"] is True
    assert "category" not in detail, "旧 category 字段不得再出现在详情里"


def test_task_list_filter_by_category_id(b3):
    gov = category_id_of(b3, "ops_governance")
    auth = category_id_of(b3, "ops_auth")
    t1 = _create_task(b3, category_id=gov)
    _create_task(b3, category_id=auth)

    client, headers = b3.client(), b3.headers("admin")
    filtered = api_ok(client.get(f"{BASE}/tasks?category_id={gov}", headers=headers))
    assert [i["id"] for i in filtered["items"]] == [t1["id"]]
    # category_type 按**分类的一级**过滤（不是 task.task_type）
    ops_only = api_ok(client.get(f"{BASE}/tasks?category_type=ops", headers=headers))
    assert {i["category_type"] for i in ops_only["items"]} == {"ops"}
    project_only = api_ok(client.get(f"{BASE}/tasks?category_type=project", headers=headers))
    assert project_only["total"] == 0
    bad = client.get(f"{BASE}/tasks?category_type=bogus", headers=headers)
    assert bad.status_code == 422, "非法 category_type 要明确报错，不静默忽略"


def test_legacy_category_query_param_ignored(b3):
    """旧 `?category=` 已删除（§4.4）：未知查询参数不参与筛选，也不应是 500。"""
    _create_task(b3)
    resp = b3.client().get(f"{BASE}/tasks?category=incident", headers=b3.headers("admin"))
    assert resp.status_code in (200, 422), resp.text
    if resp.status_code == 200:
        # 该参数不存在 → 忽略，条数与不带参数一致
        without = api_ok(b3.client().get(f"{BASE}/tasks", headers=b3.headers("admin")))
        assert resp.json()["total"] == without["total"]


def test_legacy_template_endpoints_removed(b3):
    """`/task-templates*` 全部移除（§4.2：不做兼容层）。"""
    client, headers = b3.client(), b3.headers("admin")
    assert client.get(f"{BASE}/task-templates", headers=headers).status_code == 404
    assert client.post(f"{BASE}/task-templates", json={"code": "x", "name": "x"}, headers=headers).status_code == 404


def test_task_nonexistent_category_not_written(b3):
    """建单落库的分类 id 必须真实存在（NOT NULL + 真实引用）。"""
    from app.modules.task.models import Task

    task = _create_task(b3, category_id=category_id_of(b3, "ops_service"))
    db = b3.fresh()
    try:
        row = db.get(Task, task["id"])
        assert row is not None
        assert int(row.category_id) == category_id_of(b3, "ops_service")
        assert row.template_code == "ops_service", "template_code 是分类 code 的审计快照（§3.3）"
    finally:
        db.close()


def test_category_list_has_no_task_category_for_seeded_custom(b3):
    """自定义分类一律 `is_system=False`、`enabled=True`，且不出现在内置排序里。"""
    created = _create_cat(b3, name="自定义排序检查")
    db = b3.fresh()
    try:
        from app.modules.task.models import TaskCategory

        row = db.execute(select(TaskCategory).where(TaskCategory.id == created["id"])).scalars().first()
        assert row is not None and row.is_system is False and row.enabled is True
    finally:
        db.close()


@pytest.mark.parametrize("code", ["ops_other", "project_other"])
def test_fallback_categories_have_empty_template(b3, code):
    row = api_ok(b3.client().get(f"{BASE}/task-categories/{category_id_of(b3, code)}", headers=b3.headers("alice")))
    assert row["content_template"] == ""
    assert row["variables"] == []
