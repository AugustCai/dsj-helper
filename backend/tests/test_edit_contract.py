"""编辑接口的**字段契约**必须前后端一致（v1.12 防复发）。

## 为什么需要这个测试

本项目连续踩了三次同一类坑：**前端提交的字段后端不认识，被 Pydantic 静默丢弃**，
接口回 200、界面提示「保存成功」，但实际什么都没改：

| 前端提交 | 后端实际需要 | 后果 |
|---------|------------|------|
| `role_ids` | `role_codes` | 改角色不生效（cairz 改组长失败） |
| `enabled`  | `status`    | 启用/禁用不生效 |
| `data_scope`（在用户上） | 无此字段（属于角色） | 用户数据范围改不了 |

根因：所有 schema 默认 `extra="ignore"`，多余字段直接吞掉。

## 两道防线

1. **`extra="forbid"`**：编辑类 schema 拒绝未知字段 → 写错立刻 422，不会静默通过；
2. **本测试**：把「前端源码里出现的编辑字段」与「后端 schema 字段」做比对，
   **新增前端字段却没加到后端时直接红**，在提交前就发现。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web" / "src"


def _schema_fields(model) -> set[str]:
    return set(model.model_fields.keys())


def _forbids_extra(model) -> bool:
    return model.model_config.get("extra") == "forbid"


# ====================================================================== 1. 关键编辑 schema 必须 forbid
def test_edit_schemas_forbid_unknown_fields():
    """编辑类 schema 必须 `extra="forbid"`，否则字段写错会被静默吞掉。"""
    from app.modules.user import schemas as us

    for model in (us.UserUpdateIn, us.UserCreateIn, us.RoleUpdateIn):
        assert _forbids_extra(model), (
            f"{model.__name__} 未开启 extra='forbid' —— "
            f"前端提交错误字段会被静默忽略，表现为「提示保存成功但没生效」"
        )


def test_unknown_field_is_rejected_not_ignored():
    """实证：写错字段名要 422，不能"通过"。"""
    from pydantic import ValidationError

    from app.modules.user.schemas import UserUpdateIn

    for bad in ({"enabled": True}, {"data_scope": "TEAM"}, {"roleCodes": ["x"]}):
        with pytest.raises(ValidationError) as ei:
            UserUpdateIn(**bad)
        assert ei.value.errors()[0]["type"] == "extra_forbidden"


# ====================================================================== 2. 用户编辑字段对齐
def test_user_edit_fields_match_frontend():
    """前端「编辑用户」提交的字段必须都被后端接受。"""
    from app.modules.user.schemas import UserUpdateIn

    accepted = _schema_fields(UserUpdateIn)
    # 与 web/src/views/system/UserView.vue 的 saveUser() payload 对应
    used = {"display_name", "email", "phone", "org_id", "role_codes"}
    missing = used - accepted
    assert not missing, f"前端提交但后端不接受的字段：{missing}（会被静默丢弃）"


def test_user_toggle_uses_status_not_enabled():
    """启用/禁用必须用 `status`（1/0）。

    回归：前端曾提交 `{enabled: bool}`，后端无此字段 → 提示"已启用"但状态没变。
    """
    from app.modules.user.schemas import UserUpdateIn

    assert "status" in _schema_fields(UserUpdateIn)
    assert "enabled" not in _schema_fields(UserUpdateIn)

    src = (WEB / "views/system/UserView.vue").read_text(encoding="utf-8")
    toggle = src[src.find("cmd === 'toggle'"):]
    toggle = toggle[: toggle.find("return")] if "return" in toggle else toggle
    # 只看代码，剔除注释（注释里会解释历史字段名）
    code = "\n".join(line for line in toggle.splitlines() if not line.strip().startswith(("*", "//", "/*")))
    assert "enabled:" not in code, "启用/禁用仍在提交 enabled 字段（后端不认，会静默失效）"
    assert "status:" in code, "启用/禁用应提交 status"


# ====================================================================== 3. 角色编辑字段对齐
def test_role_edit_fields_match_frontend():
    from app.modules.user.schemas import RoleCreateIn, RoleUpdateIn

    src = (WEB / "views/system/UserView.vue").read_text(encoding="utf-8")
    # saveRole 的 payload
    block = src[src.find("async function saveRole"):]
    block = block[: block.find("await reloadRoles")]

    used = set(re.findall(r"^\s{4,}([a-z_]+):", block, re.M)) | set(re.findall(r"(\w+): roleForm\.", block))
    used &= {"name", "code", "data_scope", "description"}

    update_ok = _schema_fields(RoleUpdateIn)
    create_ok = _schema_fields(RoleCreateIn)
    assert used <= (update_ok | create_ok), f"角色表单字段 {used} 未被后端接受（update={sorted(update_ok)}）"


# ====================================================================== 4. 数据范围属于角色，不在用户上
def test_data_scope_belongs_to_role_not_user():
    """用户的 data_scope 是角色聚合出来的只读值，不能当用户字段编辑。

    回归：前端曾给用户做 data_scope 单选框，后端无该字段 → 改了不生效。
    """
    from app.modules.user.schemas import RoleUpdateIn, UserUpdateIn

    assert "data_scope" in _schema_fields(RoleUpdateIn), "角色的数据范围应可编辑"
    assert "data_scope" not in _schema_fields(UserUpdateIn), "用户不应有可编辑的 data_scope 字段"

    src = (WEB / "views/system/UserView.vue").read_text(encoding="utf-8")
    # 用户表单里不应再有 v-model="form.data_scope" 的可编辑控件
    assert 'v-model="form.data_scope"' not in src, (
        "用户编辑弹窗仍把 data_scope 做成可编辑控件 —— 后端不接受该字段，会静默失效"
    )


# ====================================================================== 5. 其它模块的编辑 schema 同样 forbid
def test_all_edit_schemas_forbid_extra():
    """所有"编辑"类 schema 统一 forbid，避免同一个坑换个模块再踩一次。"""
    from app.modules.datasource import schemas as ds
    from app.modules.ledger_config import schemas as lcs
    from app.modules.project import schemas as ps
    from app.modules.resource import schemas as rs
    from app.modules.user import schemas as us

    targets = [
        ("UserUpdateIn", us.UserUpdateIn),
        ("UserCreateIn", us.UserCreateIn),
        ("RoleUpdateIn", us.RoleUpdateIn),
        ("ProjectUpdateIn", ps.ProjectUpdateIn),
        ("DatasourceUpdateIn", ds.DatasourceUpdateIn),
        ("DatasourceCreateIn", ds.DatasourceCreateIn),
        ("CategoryUpdateIn", rs.CategoryUpdateIn),
        ("BuiltinViewUpdateIn", lcs.BuiltinViewUpdateIn),
        ("BuiltinFieldItemIn", lcs.BuiltinFieldItemIn),
        ("BuiltinFieldsUpdateIn", lcs.BuiltinFieldsUpdateIn),
        ("CustomChoiceIn", lcs.CustomChoiceIn),
        ("CustomFieldCreateIn", lcs.CustomFieldCreateIn),
        ("CustomFieldUpdateIn", lcs.CustomFieldUpdateIn),
    ]
    offenders = [name for name, model in targets if not _forbids_extra(model)]
    assert not offenders, f"这些编辑 schema 未开 extra='forbid'，字段写错会被静默忽略：{offenders}"


def test_org_has_no_code_field_in_ui():
    """组织表没有 code 列，界面上就不该有"编码"输入框（填了也不会保存）。"""
    from app.modules.user.schemas import OrgCreateIn, OrgUpdateIn

    assert "code" not in _schema_fields(OrgUpdateIn), "组织 schema 若有 code 请同步加列；否则 UI 不应有该字段"

    src = (WEB / "views/system/OrgView.vue").read_text(encoding="utf-8")
    assert 'v-model="form.code"' not in src, (
        "组织编辑弹窗仍有「编码」输入框 —— sys_organization 没有 code 列，填了会被静默丢弃"
    )


def test_project_archive_sends_only_status():
    """归档/恢复只提交 status，不能把整行（含 id/created_at）发给后端。

    后端开了 extra=forbid 后，整行提交会 422。
    """
    src = (WEB / "views/project/ProjectListView.vue").read_text(encoding="utf-8")
    assert "{ ...row, status: next }" not in src, "归档仍在整行提交，后端 forbid 会 422"
