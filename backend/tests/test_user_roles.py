"""用户角色修改必须真正生效（v1.12 回归）。

**踩坑**：前端「用户编辑」提交的是 `role_ids`（角色 id 数组），后端 `UserUpdateIn` 只认
`role_codes`（角色代码数组）。Pydantic 默认忽略未知字段 → 后端拿到的 `role_codes` 是 None
→ **静默跳过角色更新**，接口照样回 200，前端提示"保存成功"，但角色没变。
（真实场景：把 cairz 改成组长，提示保存成功，实际还是运维人员。）

修法有两层，二者都要保留：
1. 前端提交 `role_codes`（按角色 id 从 roles 列表换 code）；
2. 后端**兼容** `role_ids`，并在 id 不存在时 422 —— 否则老客户端/集成方同样静默失败。
"""
from __future__ import annotations

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _roles_of(ctx, user_id: int) -> list[str]:
    from sqlalchemy import select

    from app.modules.user.models import SysRole, SysUserRole

    db = ctx.fresh()
    try:
        return list(
            db.execute(
                select(SysRole.code).join(SysUserRole, SysUserRole.role_id == SysRole.id).where(SysUserRole.user_id == user_id)
            ).scalars().all()
        )
    finally:
        db.close()


def _mk_role(ctx, code: str) -> int:
    """建一个测试角色并返回 id。

    b3 fixture 只建了自定义角色（没有内置的 leader/operator），
    所以这里自己造，不依赖 seed。
    """
    from app.modules.user.models import SysRole

    db = ctx.fresh()
    try:
        row = SysRole(code=code, name=code, data_scope="SELF", is_builtin=False)
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def test_update_user_with_role_codes_takes_effect(b3):
    """正规口径：role_codes 必须真正改掉角色。"""
    uid = b3.users["bob"]["id"]
    _mk_role(b3, "t_leader")
    api_ok(b3.client().put(f"{BASE}/users/{uid}", json={"role_codes": ["t_leader"]}, headers=b3.headers("admin")))
    assert _roles_of(b3, uid) == ["t_leader"]


def test_update_user_with_role_ids_also_works(b3):
    """兼容口径：前端历史字段 role_ids（id 数组）也必须生效，不能静默忽略。"""
    uid = b3.users["bob"]["id"]
    leader_id = _mk_role(b3, "t_leader2")
    api_ok(b3.client().put(f"{BASE}/users/{uid}", json={"role_ids": [leader_id]}, headers=b3.headers("admin")))
    assert _roles_of(b3, uid) == ["t_leader2"], "role_ids 被静默忽略了（这正是本次 bug）"


def test_update_user_unknown_role_id_is_rejected(b3):
    """不存在的角色 id 要 422，不能"保存成功但没生效"。"""
    uid = b3.users["bob"]["id"]
    resp = b3.client().put(f"{BASE}/users/{uid}", json={"role_ids": [999999]}, headers=b3.headers("admin"))
    assert resp.status_code == 422, resp.text


def test_update_user_multiple_roles(b3):
    uid = b3.users["bob"]["id"]
    _mk_role(b3, "t_a")
    _mk_role(b3, "t_b")
    api_ok(b3.client().put(f"{BASE}/users/{uid}", json={"role_codes": ["t_a", "t_b"]}, headers=b3.headers("admin")))
    assert sorted(_roles_of(b3, uid)) == ["t_a", "t_b"]


def test_update_user_without_role_field_keeps_roles(b3):
    """只改显示名时不该把角色清空。"""
    uid = b3.users["bob"]["id"]
    before = _roles_of(b3, uid)
    api_ok(b3.client().put(f"{BASE}/users/{uid}", json={"display_name": "鲍勃改名"}, headers=b3.headers("admin")))
    assert _roles_of(b3, uid) == before


def test_update_user_clears_roles_with_empty_list(b3):
    """显式传空数组 = 清空角色（不能与"没传"混为一谈）。"""
    uid = b3.users["bob"]["id"]
    api_ok(b3.client().put(f"{BASE}/users/{uid}", json={"role_codes": []}, headers=b3.headers("admin")))
    assert _roles_of(b3, uid) == []
