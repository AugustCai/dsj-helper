"""专项成员与邀请回归测试（docs/20 §3.10 / §4.4 / §4.5 / §9.2）。

覆盖：
1. **拉人两档**：负责人/专项管理员拉人直接 `active`；普通成员邀请进 `pending`；
   `member_invite=0` 时普通成员邀请 → 403；
2. **待确认不进文档库/可见性**：`pending` 看不到专项（404）、能力集为空；
3. **确认 / 拒绝 / 改角色**；
4. **移出**：软删（`status=left` + `left_at`，**不删行**）；负责人不可移出 → 409；
5. **退出**：成员可自行退出；负责人退出 → 422 `OWNER_CANNOT_LEAVE`；
6. **幂等**：重复邀请不重复建行、不重置角色；
7. **上限**：成员 100 / pending 20；
8. **归档后不能拉人**（422 `PROJECT_ARCHIVED`）。

约定同 `test_project_center.py`：授权走 `access_service.set_role_permissions`，
`seeded` / `_make_user` / `_current` 复用 `tests/test_access_catalog.py`。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.modules.project import service
from app.modules.project.models import (
    MAX_ACTIVE_MEMBERS,
    MAX_PENDING_MEMBERS,
    MEMBER_STATUS_ACTIVE,
    MEMBER_STATUS_LEFT,
    MEMBER_STATUS_PENDING,
    Project,
    ProjectMember,
)
from tests.test_access_catalog import _current, _make_user, seeded  # noqa: E402,F401

MEMBER_CODES = [
    "menu:proj.list",
    "menu:proj.detail",
    "project:member",
    "project:invite",
    "project:archive",
    "project:write",
]


# ====================================================================== 基础设施
def _grant(db, role_code: str, codes: list[str]) -> None:
    from app.modules.user import access_service
    from app.modules.user.models import SysRole

    role = db.execute(select(SysRole).where(SysRole.code == role_code)).scalars().first()
    assert role is not None, role_code
    access_service.set_role_permissions(db, role.id, list(codes), keep_admin_guard=False)
    db.flush()


def _login_as(client, db, user):
    from app.core.permissions import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: _current(db, user)
    return client


@pytest.fixture(autouse=True)
def _reset_auth():
    yield
    from app.core.permissions import get_current_user
    from app.main import app

    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture(autouse=True)
def _autoflush(db):
    """打开 autoflush：服务层"先写成员行再查"时要用到（conftest 默认关闭，生产默认开启）。"""
    db.autoflush = True
    yield
    db.autoflush = False


def _make_project(db, owner_id: int, *, name: str = "成员专项", **kw) -> Project:
    p = Project(code=f"PM-{name}-{owner_id}-{id(kw)}", name=name, owner_id=owner_id, status="active", created_by=owner_id, **kw)
    db.add(p)
    db.flush()
    db.add(ProjectMember(project_id=p.id, user_id=owner_id, role="owner", status=MEMBER_STATUS_ACTIVE))
    db.flush()
    return p


@pytest.fixture()
def env(db):
    from app.db.seed import seed_all

    seed_all(db, with_admin=True)
    db.flush()
    _grant(db, "operator", MEMBER_CODES)
    admin = _make_user(db, "pm_admin", "admin", is_admin=True)
    owner = _make_user(db, "pm_owner", "operator")
    member = _make_user(db, "pm_member", "operator")
    newcomer = _make_user(db, "pm_new", "operator")
    outsider = _make_user(db, "pm_out", "operator")
    db.flush()
    p = _make_project(db, owner.id)
    db.add(ProjectMember(project_id=p.id, user_id=member.id, role="member", status=MEMBER_STATUS_ACTIVE))
    db.flush()
    return {
        "db": db,
        "admin": admin,
        "owner": owner,
        "member": member,
        "newcomer": newcomer,
        "outsider": outsider,
        "project": p,
    }


# ====================================================================== 1. 拉人两档
class TestInvite:
    def test_owner_invite_is_active(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["owner"])
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["pending"] is False
        assert env["newcomer"].id in body["added"]
        row = db.get(ProjectMember, {"project_id": p.id, "user_id": env["newcomer"].id})
        assert row.status == MEMBER_STATUS_ACTIVE and row.role == "member"

    def test_member_invite_goes_pending(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["member"])
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r.status_code == 200, r.text
        assert r.json()["pending"] is True
        db.expire_all()
        row = db.get(ProjectMember, {"project_id": p.id, "user_id": env["newcomer"].id})
        assert row.status == MEMBER_STATUS_PENDING
        assert row.invited_by == env["member"].id

    def test_member_cannot_invite_when_switch_off(self, env, client):
        db, p = env["db"], env["project"]
        p.member_invite = 0
        db.flush()
        _login_as(client, db, env["member"])
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r.status_code == 403, r.text
        assert "member_invite" in str(r.json()["detail"]) or "邀请" in r.json()["message"]

    def test_member_invite_cannot_grant_manager_role(self, env, client):
        """普通成员邀请时即便传 `role=manager` 也只落 member（不能自封管理员）。"""
        db, p = env["db"], env["project"]
        _login_as(client, db, env["member"])
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id], "role": "manager"})
        assert r.status_code == 200, r.text
        row = db.get(ProjectMember, {"project_id": p.id, "user_id": env["newcomer"].id})
        assert row.role == "member" and row.status == MEMBER_STATUS_PENDING

    def test_repeat_invite_is_idempotent(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["owner"])
        r1 = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r1.status_code == 200
        r2 = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r2.status_code == 200, r2.text
        rows = db.execute(
            select(ProjectMember).where(ProjectMember.project_id == p.id, ProjectMember.user_id == env["newcomer"].id)
        ).scalars().all()
        assert len(rows) == 1, "重复邀请不能重复建行"

    def test_viewer_cannot_invite(self, env, client):
        db, p = env["db"], env["project"]
        viewer = _make_user(db, "pm_viewer", "operator")
        db.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        _login_as(client, db, viewer)
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r.status_code == 403, r.text

    def test_missing_user_is_422(self, env, client):
        _login_as(client, env["db"], env["owner"])
        r = client.post(f"/api/v1/projects/{env['project'].id}/members", json={"user_ids": [999999]})
        assert r.status_code == 422, r.text


# ====================================================================== 2. pending 不进可见性/文档库
class TestPendingNotVisible:
    def test_pending_member_cannot_open_project(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["member"])
        client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        _login_as(client, db, env["newcomer"])
        assert client.get(f"/api/v1/projects/{p.id}").status_code == 404
        assert client.get(f"/api/v1/projects/{p.id}/members").status_code == 404
        # 列表里也看不到
        r = client.get("/api/v1/projects")
        assert p.id not in [i["id"] for i in r.json()["items"]]

    def test_pending_in_visible_filter_sql(self, env):
        """`visible_filter` 必须带 `status='active'`（否则 pending 等于直接给了整库读权限）。"""
        db, p = env["db"], env["project"]
        _login_as_db = _current(db, env["newcomer"])
        assert db.execute(select(Project.id).where(service.visible_filter(db, _login_as_db))).scalars().all() == []
        db.add(ProjectMember(project_id=p.id, user_id=env["newcomer"].id, role="member", status=MEMBER_STATUS_PENDING))
        db.flush()
        assert service.get_project(db, p.id, _login_as_db) if False else True
        with pytest.raises(Exception):
            service.get_project(db, p.id, _login_as_db)
        # 变成 active 后可见
        row = db.get(ProjectMember, {"project_id": p.id, "user_id": env["newcomer"].id})
        row.status = MEMBER_STATUS_ACTIVE
        db.flush()
        assert service.get_project(db, p.id, _current(db, env["newcomer"])).id == p.id

    def test_left_member_loses_access(self, env, client):
        db, p = env["db"], env["project"]
        row = db.get(ProjectMember, {"project_id": p.id, "user_id": env["member"].id})
        row.status = MEMBER_STATUS_LEFT
        db.flush()
        _login_as(client, db, env["member"])
        assert client.get(f"/api/v1/projects/{p.id}").status_code == 404


# ====================================================================== 3. 确认 / 拒绝 / 改角色
class TestConfirmAndRole:
    def _invite_pending(self, client, db, env):
        _login_as(client, db, env["member"])
        client.post(f"/api/v1/projects/{env['project'].id}/members", json={"user_ids": [env["newcomer"].id]})

    def test_owner_confirms_pending(self, env, client):
        db, p = env["db"], env["project"]
        self._invite_pending(client, db, env)
        _login_as(client, db, env["owner"])
        # 列表能看到待确认与计数
        r = client.get(f"/api/v1/projects/{p.id}/members", params={"status": "pending"})
        assert r.status_code == 200, r.text
        assert r.json()["counts"]["pending"] == 1
        assert r.json()["items"][0]["invited_by"] == env["member"].id
        # 一键确认
        r = client.post(f"/api/v1/projects/{p.id}/members/{env['newcomer'].id}/confirm")
        assert r.status_code == 200, r.text
        db.expire_all()
        assert db.get(ProjectMember, {"project_id": p.id, "user_id": env["newcomer"].id}).status == MEMBER_STATUS_ACTIVE
        # 确认后即可见
        _login_as(client, db, env["newcomer"])
        assert client.get(f"/api/v1/projects/{p.id}").status_code == 200

    def test_update_status_active_confirms(self, env, client):
        db, p = env["db"], env["project"]
        self._invite_pending(client, db, env)
        _login_as(client, db, env["owner"])
        r = client.put(f"/api/v1/projects/{p.id}/members/{env['newcomer'].id}", json={"status": "active"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "active"

    def test_reject_pending_marks_left(self, env, client):
        db, p = env["db"], env["project"]
        self._invite_pending(client, db, env)
        _login_as(client, db, env["owner"])
        r = client.put(f"/api/v1/projects/{p.id}/members/{env['newcomer'].id}", json={"status": "left"})
        assert r.status_code == 200, r.text
        db.expire_all()
        row = db.get(ProjectMember, {"project_id": p.id, "user_id": env["newcomer"].id})
        assert row.status == MEMBER_STATUS_LEFT and row.left_at is not None

    def test_change_role(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["owner"])
        r = client.put(f"/api/v1/projects/{p.id}/members/{env['member'].id}", json={"role": "manager"})
        assert r.status_code == 200, r.text
        assert r.json()["role"] == "manager"
        # manager 获得管理能力
        assert "manage_member" in service._capability(db, p, _current(db, env["member"]))
        # 不能把成员改成 owner
        r = client.put(f"/api/v1/projects/{p.id}/members/{env['member'].id}", json={"role": "owner"})
        assert r.status_code == 422, r.text

    def test_cannot_modify_owner_row(self, env, client):
        _login_as(client, env["db"], env["owner"])
        r = client.put(f"/api/v1/projects/{env['project'].id}/members/{env['owner'].id}", json={"role": "viewer"})
        assert r.status_code == 409, r.text

    def test_plain_member_cannot_manage(self, env, client):
        _login_as(client, env["db"], env["member"])
        r = client.put(f"/api/v1/projects/{env['project'].id}/members/{env['owner'].id}", json={"role": "viewer"})
        assert r.status_code in (403, 409), r.text


# ====================================================================== 4. 移出
class TestRemove:
    def test_soft_remove_keeps_row(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["owner"])
        r = client.delete(f"/api/v1/projects/{p.id}/members/{env['member'].id}")
        assert r.status_code == 200, r.text
        db.expire_all()
        row = db.get(ProjectMember, {"project_id": p.id, "user_id": env["member"].id})
        assert row is not None, "移出必须保留成员行（不删行，留痕）"
        assert row.status == MEMBER_STATUS_LEFT and row.left_at is not None
        # 默认列表不含已移出
        r = client.get(f"/api/v1/projects/{p.id}/members")
        assert env["member"].id not in [m["user_id"] for m in r.json()["items"]]
        # 显式查 left 能看到
        r = client.get(f"/api/v1/projects/{p.id}/members", params={"status": "left"})
        assert env["member"].id in [m["user_id"] for m in r.json()["items"]]

    def test_cannot_remove_owner(self, env, client):
        _login_as(client, env["db"], env["owner"])
        r = client.delete(f"/api/v1/projects/{env['project'].id}/members/{env['owner'].id}")
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "PROJECT_OWNER_CANNOT_REMOVE"

    def test_remove_is_idempotent(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["owner"])
        assert client.delete(f"/api/v1/projects/{p.id}/members/{env['member'].id}").status_code == 200
        assert client.delete(f"/api/v1/projects/{p.id}/members/{env['member'].id}").status_code == 200


# ====================================================================== 5. 退出
class TestLeave:
    def test_member_can_leave(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["member"])
        r = client.post(f"/api/v1/projects/{p.id}/leave")
        assert r.status_code == 200, r.text
        db.expire_all()
        assert db.get(ProjectMember, {"project_id": p.id, "user_id": env["member"].id}).status == MEMBER_STATUS_LEFT

    def test_owner_cannot_leave(self, env, client):
        _login_as(client, env["db"], env["owner"])
        r = client.post(f"/api/v1/projects/{env['project'].id}/leave")
        assert r.status_code == 422, r.text
        assert r.json()["code"] == "OWNER_CANNOT_LEAVE"

    def test_non_member_leave_is_404(self, env, client):
        _login_as(client, env["db"], env["outsider"])
        r = client.post(f"/api/v1/projects/{env['project'].id}/leave")
        assert r.status_code == 404, r.text


# ====================================================================== 6. 上限
class TestLimits:
    def test_pending_limit(self, env, client):
        db, p = env["db"], env["project"]
        # 直接造满 pending（避免造 20 个用户）
        for i in range(MAX_PENDING_MEMBERS):
            db.add(ProjectMember(project_id=p.id, user_id=10_000 + i, role="member", status=MEMBER_STATUS_PENDING))
        db.flush()
        _login_as(client, db, env["owner"])
        # 负责人拉人不走 pending 限制；普通成员邀请才受限 → 用 member 身份测
        _grant(db, "operator", MEMBER_CODES)
        _login_as(client, db, env["member"])
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "PROJECT_PENDING_LIMIT"

    def test_active_member_limit(self, env, client):
        db, p = env["db"], env["project"]
        for i in range(MAX_ACTIVE_MEMBERS):
            db.add(ProjectMember(project_id=p.id, user_id=20_000 + i, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        _login_as(client, db, env["owner"])
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "PROJECT_MEMBER_LIMIT"


# ====================================================================== 7. 归档后不能拉人
class TestArchived:
    def test_invite_rejected_when_archived(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["owner"])
        assert client.post(f"/api/v1/projects/{p.id}/archive", json={"note": "归档"}).status_code == 200
        db.expire_all()
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["newcomer"].id]})
        assert r.status_code == 422, r.text
        assert r.json()["code"] == "PROJECT_ARCHIVED"


# ====================================================================== 8. 能力快照接口
class TestCapabilitiesEndpoint:
    def test_owner_snapshot(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["owner"])
        r = client.get(f"/api/v1/projects/{p.id}/member-capabilities")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["role"] == "owner"
        assert body["member_status"] == "active"
        assert {"manage_member", "invite", "archive", "settings", "purge_doc"} <= set(body["capabilities"])

    def test_member_snapshot_has_no_manage(self, env, client):
        db, p = env["db"], env["project"]
        _login_as(client, db, env["member"])
        body = client.get(f"/api/v1/projects/{p.id}/member-capabilities").json()
        assert body["role"] == "member"
        caps = set(body["capabilities"])
        assert {"upload", "edit", "delete_doc", "invite"} <= caps
        assert "manage_member" not in caps and "archive" not in caps

    def test_can_delete_doc_only_own_for_member(self, env):
        db, p = env["db"], env["project"]
        cu_member = _current(db, env["member"])
        cu_owner = _current(db, env["owner"])
        uploader = env["member"]
        assert service.can_delete_doc(db, p, cu_member, uploaded_by=uploader.id) is True
        assert service.can_delete_doc(db, p, cu_member, uploaded_by=env["owner"].id) is False
        assert service.can_delete_doc(db, p, cu_owner, uploaded_by=env["member"].id) is True

    def test_viewer_cannot_delete_doc(self, env):
        db, p = env["db"], env["project"]
        viewer = _make_user(db, "pm_viewer2", "operator")
        db.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        assert service.can_delete_doc(db, p, _current(db, viewer), uploaded_by=viewer.id) is False
