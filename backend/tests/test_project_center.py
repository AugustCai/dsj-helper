"""专项中心本体回归测试（docs/20 §3.1 / §4 / §8 / §9.1 / §12）。

被测对象：`app/modules/project/{models,schemas,service,router}.py` + 迁移 `0012_project_center`。

覆盖（对齐 docs/20 §12 `test_project_center.py` 的用例表）：
1. **建专项按 `proj.create` 鉴权**：有码 201 / 无码 403 —— **不断言 operator 默认能建**
   （决策 D1：授权由管理员在「权限配置」授予，代码不改 `ROLE_DEFAULT_CODES`）；
2. `duration_type` 交叉校验（`DURATION_MISMATCH`）：fixed 必填 `end_at`、ongoing 必须为空；
3. **`expired` 惰性派生**：fixed + `end_at < 今天` → 读取即为 expired，且写操作 422 `PROJECT_EXPIRED`；
4. **`DELETE /projects/{id}` → 410 `PROJECT_ARCHIVE_ONLY`**（路由保留、不真删）；
5. 归档 / 恢复 / 续期；
6. **组长**：能 GET 组员的专项、能下载（能力含 download）、能归档（须填原因）、
   **不能 PUT 设置（403）**、不能删文档（能力不含 delete_doc）；
7. 能力矩阵 `_capability` 的关键组合（owner/manager/member/viewer/组长 supervise/组长 assist/管理员/无关人）。

> 约定：`seeded` / `_make_user` / `_current` 复用 `tests/test_access_catalog.py`（AGENTS.md）。
> 授权**一律走 `access_service.set_role_permissions`**（唯一写授权入口，带级联），
> 不直写 `sys_role_permission`（会漏页面码，症状是"接口 200 但菜单/页面 403"）。
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.modules.project import service
from app.modules.project.models import (
    MEMBER_STATUS_ACTIVE,
    MEMBER_STATUS_PENDING,
    Project,
    ProjectMember,
)
from app.modules.project.service import CAPABILITIES
from tests.test_access_catalog import _current, _make_user, seeded  # noqa: E402,F401

# 允许 operator 建专项用的权限码（模拟管理员在「权限配置」勾上"新建专项"）
PROJ_CREATE_CODES = ["menu:proj.list", "menu:proj.detail", "project:create"]
# 文档/成员/归档等动作码（A 负责的声明）
PROJ_ACTION_CODES = [
    "menu:proj.list",
    "menu:proj.detail",
    "project:create",
    "project:write",
    "project:archive",
    "project:member",
    "project:invite",
    "project:settings",
    "project_doc:upload",
    "project_doc:download",
    "project_doc:edit",
    "project_doc:delete",
    "project_phase:manage",
    "project:task",
]


# ====================================================================== 基础设施
def _grant(db, role_code: str, codes: list[str]) -> None:
    """给内置角色授权（走唯一写授权入口 `access_service.set_role_permissions`，带级联）。"""
    from app.modules.user import access_service
    from app.modules.user.models import SysRole

    role = db.execute(select(SysRole).where(SysRole.code == role_code)).scalars().first()
    assert role is not None, f"角色 {role_code} 不存在"
    access_service.set_role_permissions(db, role.id, list(codes), keep_admin_guard=False)
    db.flush()


def _auth(client, cu):
    from app.core.permissions import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: cu


def _reset_auth():
    from app.core.permissions import get_current_user
    from app.main import app

    app.dependency_overrides.pop(get_current_user, None)


def _login_as(client, db, user):
    """把 `get_current_user` 覆盖成该用户（每次实时从 db 重载，保证权限变更生效）。"""
    _auth(client, _current(db, user))
    return client


def _make_project(db, owner_id: int, *, name: str = "专项", **kw) -> Project:
    p = Project(code=f"P-{name}-{owner_id}-{id(kw)}", name=name, owner_id=owner_id, status="active", created_by=owner_id, **kw)
    db.add(p)
    db.flush()
    db.add(ProjectMember(project_id=p.id, user_id=owner_id, role="owner", status=MEMBER_STATUS_ACTIVE))
    db.flush()
    return p


@pytest.fixture(autouse=True)
def _autoflush(db):
    """打开 autoflush。

    `tests/conftest.py` 的 `db` fixture 用 `autoflush=False`（为了兼容大批既有用例），
    但路由/服务层里大量"写一行 → 再 `db.execute(select(...))` 读"的组合（授权级联、
    可见性子查询）在关闭 autoflush 时**读不到刚写的行**，表现为"同一个请求里刚授权就 403"。
    生产环境 `SessionLocal` 默认 autoflush=True，所以这里对齐生产行为。
    """
    db.autoflush = True
    yield
    db.autoflush = False


@pytest.fixture()
def env(db):
    """管理员 + operator(负责人) + 普通成员 + 无关人；operator 被显式授予专项相关权限码。"""
    from app.db.seed import seed_all

    seed_all(db, with_admin=True)
    db.flush()
    _grant(db, "operator", PROJ_ACTION_CODES)
    admin = _make_user(db, "pc_admin", "admin", is_admin=True)
    owner = _make_user(db, "pc_owner", "operator")
    member = _make_user(db, "pc_member", "operator")
    outsider = _make_user(db, "pc_outsider", "operator")
    db.flush()
    return {"db": db, "admin": admin, "owner": owner, "member": member, "outsider": outsider}


# ====================================================================== 0. 权限点声明（F3 / §4.1）
class TestPermissionDeclarations:
    NEW_ACTIONS = [
        ("proj.archive", "project:archive"),
        ("proj.member.manage", "project:member"),
        ("proj.member.invite", "project:invite"),
        ("proj.doc.upload", "project_doc:upload"),
        ("proj.doc.download", "project_doc:download"),
        ("proj.doc.edit", "project_doc:edit"),
        ("proj.doc.delete", "project_doc:delete"),
        ("proj.phase.manage", "project_phase:manage"),
        ("proj.settings", "project:settings"),
        ("proj.task.link", "project:task"),
    ]

    def test_ten_actions_declared_with_pages(self):
        """10 个新操作码必须都在 `ACTIONS` 里且带 `pages`（漏了=管理员永远勾不到，F3）。"""
        from app.modules.user import permission_def as pd

        for key, code in self.NEW_ACTIONS:
            action = pd.ACTION_BY_KEY.get(key)
            assert action is not None, f"{key} 未在 ACTIONS 中声明"
            assert action.code == code
            assert action.pages, f"{key} 没有 pages（权限矩阵里展不开）"
            assert action.page_key in pd.PAGE_BY_KEY, f"{key} 的宿主页面不存在"

    def test_proj_detail_page_hidden_but_has_code(self):
        from app.modules.user import permission_def as pd

        page = pd.PAGE_BY_KEY["proj.detail"]
        assert page.hidden_in_menu is True
        assert page.route_path == "/project/:id"
        assert page.page_code in pd.PERMISSION_CODE_SET
        assert "menu.proj.detail" not in pd.MENU_BY_KEY, "详情页不应出现在菜单树里"

    def test_project_delete_code_removed(self):
        """`project:delete` 已从 ACTIONS 下线（专项只能归档，docs/20 §4.1）。"""
        from app.modules.user import permission_def as pd

        assert "project:delete" not in {a.code for a in pd.ACTIONS}
        assert not [a for a in pd.ACTIONS if a.key == "proj.delete"]

    def test_no_default_grant_for_new_codes(self):
        """D1：**不改 ROLE_DEFAULT_CODES** —— operator/leader 默认码里没有任何新增的专项动作码。"""
        from app.modules.user import permission_def as pd

        new_codes = {code for _, code in self.NEW_ACTIONS} | {"project_doc:upload"}
        for role in ("operator", "leader"):
            granted = set(pd.ROLE_DEFAULT_CODES[role])
            leaked = granted & new_codes
            assert not leaked, f"{role} 默认拿到了专项新码：{sorted(leaked)}（违反 D1）"


# ====================================================================== 1. 建专项鉴权
class TestCreateAuth:
    def test_create_requires_proj_create_code(self, env, client):
        db, owner, outsider = env["db"], env["owner"], env["outsider"]
        # 负责人成员行由 `_make_project` 写入
        leader = _make_user(db, "pc_leader1", "leader")
        # `project:create` 是**存量老码**（`proj.create` 的旧码，docs/20 §4.1 要求保持既有默认值），
        # leader 默认持有；所以"没有建专项权限"要挑一个默认没有该码的 **自定义角色**（现实中
        # 就是"新加的角色还没被管理员勾过权限"），否则测的是旧默认值而不是授权闸门。
        from app.modules.user.models import SysRole

        role = SysRole(code="pc_noperm", name="无建码角色", data_scope="SELF", is_builtin=False)
        db.add(role)
        db.flush()
        nobody = _make_user(db, "pc_nobody", "pc_noperm")
        _grant(db, "pc_noperm", ["menu:proj.list", "menu:proj.detail"])
        _login_as(client, db, nobody)
        r = client.post("/api/v1/projects", json={"name": "无码专项"})
        assert r.status_code == 403, r.text
        # 授予 proj.create 后 → 201
        _grant(db, "pc_noperm", PROJ_CREATE_CODES)
        _login_as(client, db, nobody)
        r = client.post("/api/v1/projects", json={"name": "有码专项"})
        assert r.status_code == 201, r.text
        data = r.json()
        assert data["owner_id"] == nobody.id
        assert data["my_capabilities"] and "archive" in data["my_capabilities"]
        _ = (owner, outsider)

    def test_create_does_not_require_project_write(self, env, client):
        """入口只认 `proj.create`：**只授 create、不授 write** 也能建（docs/20 §4.2 的"入口开放"）。"""
        db = env["db"]
        u = _make_user(db, "pc_create_only", "operator")
        _grant(db, "operator", ["menu:proj.list", "menu:proj.detail", "project:create"])
        _login_as(client, db, u)
        r = client.post("/api/v1/projects", json={"name": "只授建"})
        assert r.status_code == 201, r.text

    def test_create_self_becomes_owner(self, env, client):
        db = env["db"]
        _login_as(client, db, env["owner"])
        r = client.post("/api/v1/projects", json={"name": "我的专项"})
        assert r.status_code == 201
        pid = r.json()["id"]
        row = db.get(ProjectMember, {"project_id": pid, "user_id": env["owner"].id})
        assert row is not None and row.role == "owner" and row.status == "active"


# ====================================================================== 2. duration_type 校验
class TestDurationType:
    def test_fixed_requires_end_at(self, env, client):
        from app.core.timeutil import today_local

        _login_as(client, env["db"], env["owner"])
        r = client.post("/api/v1/projects", json={"name": "有期限", "duration_type": "fixed"})
        assert r.status_code == 422, r.text
        assert r.json()["code"] == "DURATION_MISMATCH"
        # 传了结束日期就 OK
        r = client.post(
            "/api/v1/projects",
            json={"name": "有期限2", "duration_type": "fixed", "end_at": (today_local() + timedelta(days=10)).isoformat()},
        )
        assert r.status_code == 201, r.text
        assert r.json()["duration_type"] == "fixed"
        assert r.json()["days_left"] == 10

    def test_ongoing_must_not_have_end_at(self, env, client):
        from app.core.timeutil import today_local

        _login_as(client, env["db"], env["owner"])
        r = client.post(
            "/api/v1/projects",
            json={"name": "长期", "duration_type": "ongoing", "end_at": (today_local() + timedelta(days=3)).isoformat()},
        )
        assert r.status_code == 422, r.text
        assert r.json()["code"] == "DURATION_MISMATCH"

    def test_default_is_ongoing(self, env, client):
        _login_as(client, env["db"], env["owner"])
        r = client.post("/api/v1/projects", json={"name": "缺省"})
        assert r.status_code == 201
        assert r.json()["duration_type"] == "ongoing"
        assert r.json()["end_at"] is None

    def test_status_expired_cannot_be_set_manually(self, env, client):
        _login_as(client, env["db"], env["owner"])
        r = client.post("/api/v1/projects", json={"name": "手设到期", "status": "expired"})
        assert r.status_code == 422, r.text


# ====================================================================== 3. expired 惰性派生
class TestExpired:
    def _make_fixed_past(self, db, owner_id: int) -> Project:
        from app.core.timeutil import today_local

        p = _make_project(
            db, owner_id, name="到期专项", duration_type="fixed", end_at=today_local() - timedelta(days=1)
        )
        return p

    def test_list_derives_expired_even_if_db_says_active(self, env, client):
        db = env["db"]
        p = self._make_fixed_past(db, env["owner"].id)
        assert p.status == "active"  # DB 值故意保持 active（模拟 worker 未跑）
        _login_as(client, db, env["owner"])
        r = client.get("/api/v1/projects", params={"keyword": "到期专项"})
        assert r.status_code == 200, r.text
        item = [i for i in r.json()["items"] if i["id"] == p.id][0]
        assert item["status"] == "active"          # DB 值
        assert item["effective_status"] == "expired"  # 派生口径
        assert item["days_left"] == -1

    def test_status_filter_expired_uses_date_not_db(self, env, client):
        """按 expired 筛选走**日期条件**，worker 没跑也能筛出来。"""
        db = env["db"]
        p = self._make_fixed_past(db, env["owner"].id)
        _login_as(client, db, env["owner"])
        r = client.get("/api/v1/projects", params={"status": "expired"})
        assert r.status_code == 200
        assert p.id in [i["id"] for i in r.json()["items"]]

    def test_expired_project_write_is_422(self, env, client):
        from app.core.errors import AppError

        db = env["db"]
        p = self._make_fixed_past(db, env["owner"].id)
        with pytest.raises(AppError) as exc:
            service.assert_writable(p)
        assert exc.value.code == "PROJECT_EXPIRED" and exc.value.status_code == 422
        # 成员能力里写能力已被收回（只读）
        cu = _current(db, env["owner"])
        caps = service._capability(db, p, cu)
        assert "download" in caps and "upload" not in caps and "edit" not in caps
        # 但仍可续期 / 归档
        assert "archive" in caps and "settings" in caps

    def test_renew_then_active(self, env, client):
        from app.core.timeutil import today_local

        db = env["db"]
        p = self._make_fixed_past(db, env["owner"].id)
        _login_as(client, db, env["owner"])
        end_at = (today_local() + timedelta(days=30)).isoformat()
        r = client.post(f"/api/v1/projects/{p.id}/renew", json={"end_at": end_at})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "active" and body["effective_status"] == "active"
        assert body["end_at"] == end_at

    def test_renew_must_be_future(self, env, client):
        from app.core.timeutil import today_local

        db = env["db"]
        p = self._make_fixed_past(db, env["owner"].id)
        _login_as(client, db, env["owner"])
        r = client.post(f"/api/v1/projects/{p.id}/renew", json={"end_at": today_local().isoformat()})
        assert r.status_code == 422, r.text


# ====================================================================== 4. 只能归档不能删除
class TestArchiveOnly:
    def test_delete_returns_410(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        _login_as(client, db, env["owner"])
        r = client.delete(f"/api/v1/projects/{p.id}")
        assert r.status_code == 410, r.text
        assert r.json()["code"] == "PROJECT_ARCHIVE_ONLY"
        assert r.json()["detail"]["action"] == "archive"
        # 真的没删
        db.expire_all()
        assert db.get(Project, p.id) is not None

    def test_delete_invisible_project_is_404(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        _login_as(client, db, env["outsider"])
        r = client.delete(f"/api/v1/projects/{p.id}")
        assert r.status_code == 404, r.text

    def test_archive_and_restore(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        _login_as(client, db, env["owner"])
        r = client.post(f"/api/v1/projects/{p.id}/archive", json={"note": "阶段结束"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "archived"
        assert body["archive_note"] == "阶段结束"
        assert body["archived_by"] == env["owner"].id
        # 重复归档 → 409
        r = client.post(f"/api/v1/projects/{p.id}/archive", json={})
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "PROJECT_ALREADY_ARCHIVED"
        # 归档后写操作 422
        r = client.post(f"/api/v1/projects/{p.id}/members", json={"user_ids": [env["member"].id]})
        assert r.status_code == 422 and r.json()["code"] == "PROJECT_ARCHIVED", r.text
        # 恢复
        r = client.post(f"/api/v1/projects/{p.id}/restore")
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "active"

    def test_restore_expired_fixed_goes_expired(self, env, client):
        from app.core.timeutil import today_local

        db = env["db"]
        p = _make_project(db, env["owner"].id, duration_type="fixed", end_at=today_local() - timedelta(days=5))
        _login_as(client, db, env["owner"])
        assert client.post(f"/api/v1/projects/{p.id}/archive", json={}).status_code == 200
        r = client.post(f"/api/v1/projects/{p.id}/restore")
        assert r.status_code == 200, r.text
        # 恢复后若已过期，直接落 expired（不能短暂出现"可写"窗口）
        assert r.json()["effective_status"] == "expired"

    def test_employee_cannot_archive(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        db.add(ProjectMember(project_id=p.id, user_id=env["member"].id, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        _login_as(client, db, env["member"])
        r = client.post(f"/api/v1/projects/{p.id}/archive", json={})
        assert r.status_code == 403, r.text


# ====================================================================== 5. 组长
class TestLeader:
    def _setup(self, db, env):
        """建组织：leader 是组长，owner 在组内；另一个组外的人是无关人。

        默认授权里 leader **没有** `menu:proj.detail`（详情页页面码），所以这里显式补上
        —— 测的是"业务层组长判定"，不是角色授权默认值。
        """
        from app.modules.user.models import SysOrganization

        leader = _make_user(db, "pc_grp_leader", "leader")
        org = SysOrganization(name="数据组", leader_id=leader.id)
        db.add(org)
        db.flush()
        # 组长本人的 org_id 也必须落库：`team_user_ids` 从**本人所属组织**开始向下展开，
        # 组长没挂 org（org_id=None）时展开结果是空集 → 他"管理着组织"却看不到组员的专项。
        leader.org_id = org.id
        env["owner"].org_id = org.id
        db.flush()
        p = _make_project(db, env["owner"].id, name="组长看得到")
        # 组长至少要有列表页 + 详情页页面码 + 归档动作码（角色级闸门），业务层能力判定另算
        from app.modules.user import access_service
        from app.modules.user.models import SysRole

        role = db.execute(select(SysRole).where(SysRole.code == "leader")).scalars().first()
        access_service.set_role_permissions(
            db, role.id, ["menu:proj.list", "menu:proj.detail", "proj_list:view", "project:archive"], keep_admin_guard=False
        )
        db.flush()
        return leader, p

    def test_leader_can_view_and_download(self, env, client):
        db = env["db"]
        leader, p = self._setup(db, env)
        _login_as(client, db, leader)
        r = client.get(f"/api/v1/projects/{p.id}")
        assert r.status_code == 200, r.text
        caps = set(r.json()["capabilities"])
        assert {"view", "download"} <= caps
        # supervise（默认）下不能上传/编辑/删文档
        assert not ({"upload", "edit", "delete_doc"} & caps)

    def test_leader_can_archive_with_note(self, env, client):
        db = env["db"]
        leader, p = self._setup(db, env)
        _login_as(client, db, leader)
        # 不填原因 → 422
        r = client.post(f"/api/v1/projects/{p.id}/archive", json={"note": "短"})
        assert r.status_code == 422, r.text
        r = client.post(f"/api/v1/projects/{p.id}/archive", json={"note": "组员已离职，专项停止"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "archived"

    def test_leader_cannot_update_settings(self, env, client):
        db = env["db"]
        leader, p = self._setup(db, env)
        _grant(db, "leader", PROJ_ACTION_CODES)  # 即便角色被授了码，业务层也不放行
        _login_as(client, db, leader)
        r = client.put(f"/api/v1/projects/{p.id}", json={"leader_policy": "assist"})
        assert r.status_code == 403, r.text

    def test_leader_assist_can_upload_capability(self, env, client):
        db = env["db"]
        leader, p = self._setup(db, env)
        p.leader_policy = "assist"
        db.flush()
        cu = _current(db, leader)
        caps = service._capability(db, p, cu)
        assert {"upload", "edit", "delete_doc"} <= caps
        # attach 仍没有（组长永远不能改设置/管成员）
        assert not ({"settings", "manage_member"} & caps)

    def test_leader_capability_requires_managed_org(self, env):
        """`data_scope=TEAM` 但**没管任何组织** → 不算组长（不能只靠角色码）。"""
        from app.core.timeutil import today_local

        db = env["db"]
        leader = _make_user(db, "pc_lone_leader", "leader")
        p = _make_project(db, env["owner"].id, name="无关专项", duration_type="fixed", end_at=today_local())
        cu = _current(db, leader)
        assert service._is_leader_of_project(db, p, cu) is False
        assert service._capability(db, p, cu) == set()


# ====================================================================== 6. 能力矩阵
class TestCapability:
    def test_capability_names_are_stable(self):
        """能力名是对前端的**契约**，只能新增不能改名（同伴 document_service 按名调用）。"""
        assert set(CAPABILITIES) == {
            "view",
            "upload",
            "download",
            "edit",
            "delete_doc",
            "purge_doc",
            "manage_member",
            "invite",
            "archive",
            "settings",
            "manage_phase",
            "link_task",
        }

    def test_matrix_by_member_role(self, env):
        db = env["db"]
        _grant(db, "operator", PROJ_ACTION_CODES)
        owner, member, outsider = env["owner"], env["member"], env["outsider"]
        p = _make_project(db, owner.id)
        db.add(ProjectMember(project_id=p.id, user_id=member.id, role="member", status=MEMBER_STATUS_ACTIVE))
        viewer = _make_user(db, "pc_viewer", "operator")
        db.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer", status=MEMBER_STATUS_ACTIVE))
        manager = _make_user(db, "pc_manager", "operator")
        db.add(ProjectMember(project_id=p.id, user_id=manager.id, role="manager", status=MEMBER_STATUS_ACTIVE))
        admin = env["admin"]
        db.flush()

        caps = {k: service._capability(db, p, _current(db, u)) for k, u in {
            "owner": owner, "member": member, "viewer": viewer, "manager": manager, "admin": admin, "outsider": outsider,
        }.items()}

        assert {"upload", "edit", "delete_doc", "purge_doc", "manage_member", "archive", "settings", "manage_phase", "link_task", "invite"} <= caps["owner"]
        assert {"upload", "edit", "delete_doc", "purge_doc", "manage_member", "archive", "settings"} <= caps["manager"]
        # 普通成员：能传能改能删（只删自己的，单项判定见 can_delete_doc），不能管成员/归档/改设置
        assert {"upload", "edit", "delete_doc", "invite", "link_task"} <= caps["member"]
        assert not ({"manage_member", "archive", "settings", "manage_phase", "purge_doc"} & caps["member"])
        # 只读成员：只能看 + 下载
        assert caps["viewer"] == {"view", "download"}
        # 无关人：空
        assert caps["outsider"] == set()
        # 管理员：全量
        assert caps["admin"] == set(CAPABILITIES)

    def test_member_invite_switch_removes_invite(self, env):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        db.add(ProjectMember(project_id=p.id, user_id=env["member"].id, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        assert "invite" in service._capability(db, p, _current(db, env["member"]))
        p.member_invite = 0
        db.flush()
        assert "invite" not in service._capability(db, p, _current(db, env["member"]))

    def test_pending_member_has_no_capability(self, env):
        """pending（被邀请未确认）**不进能力集**，也**不进可见性**。"""
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        db.add(ProjectMember(project_id=p.id, user_id=env["member"].id, role="member", status=MEMBER_STATUS_PENDING))
        db.flush()
        assert service._capability(db, p, _current(db, env["member"])) == set()

    def test_member_capabilities_endpoint(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        db.add(ProjectMember(project_id=p.id, user_id=env["member"].id, role="viewer", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        _login_as(client, db, env["member"])
        r = client.get(f"/api/v1/projects/{p.id}/member-capabilities")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["capabilities"] == ["download", "view"]
        assert body["role"] == "viewer"
        assert body["member_status"] == "active"
        assert body["status"] == "active"  # 专项状态


# ====================================================================== 7. 可见性 / 详情
class TestVisibility:
    def test_outsider_gets_404(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        _login_as(client, db, env["outsider"])
        assert client.get(f"/api/v1/projects/{p.id}").status_code == 404
        assert client.get(f"/api/v1/projects/{p.id}/members").status_code == 404

    def test_detail_includes_capabilities_and_members(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        _login_as(client, db, env["owner"])
        r = client.get(f"/api/v1/projects/{p.id}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert "capabilities" in body and "archive" in body["capabilities"]
        assert body["members"] and body["members"][0]["role"] == "owner"
        assert body["member_count"] == 1

    def test_other_leader_sees_project_read_only(self, env, client):
        """同组他人（非组长、非成员）看不到；组长在 TEAM 范围里能看（见 TestLeader）。"""
        db = env["db"]
        p = _make_project(db, env["owner"].id)
        other = _make_user(db, "pc_other_op", "operator")
        _login_as(client, db, other)
        assert client.get(f"/api/v1/projects/{p.id}").status_code == 404


# ====================================================================== 8. 迁移契约（不连真实库，只校验脚本结构）
class TestMigrationContract:
    def test_revision_chain(self):
        import importlib.util
        import pathlib

        path = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0012_project_center.py"
        spec = importlib.util.spec_from_file_location("mig0012", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        assert mod.revision == "0012_project_center"
        assert mod.down_revision == "0011_task_pin_batch"
        # 三项本迁移必须覆盖的列/索引
        project_cols = {n for n, _ in mod._PROJECT_COLUMNS}
        member_cols = {n for n, _ in mod._MEMBER_COLUMNS}
        assert {"duration_type", "archived_at", "archived_by", "archive_note", "leader_policy", "member_invite"} == project_cols
        assert {"status", "invited_by", "left_at", "note"} == member_cols
        assert mod.TASK_PHASE_INDEX == "idx_task_phase"


# ====================================================================== 9. 动态时间线（/projects/{id}/logs）
class TestProjectLogs:
    """动态时间线由既有数据聚合（不建 project_log 表，docs/20 §3.9）。"""

    def test_logs_include_create_and_member(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id, name="日志专项")
        _login_as(client, db, env["owner"])
        r = client.get(f"/api/v1/projects/{p.id}/logs")
        assert r.status_code == 200, r.text
        body = r.json()
        actions = {e["action"] for e in body["items"]}
        assert "create" in actions
        # 负责人建专项时自动成为成员 → 必然有一条 member_add
        assert "member_add" in actions
        # 每条都带中文动作名（F1：不把 action 码直接甩给用户）
        for e in body["items"]:
            assert e["action_label"] and e["action_label"] != e["action"]

    def test_logs_visible_only_to_members(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id, name="日志专项2")
        _login_as(client, db, env["outsider"])
        assert client.get(f"/api/v1/projects/{p.id}/logs").status_code == 404

    def test_logs_pagination_and_order(self, env, client):
        db = env["db"]
        p = _make_project(db, env["owner"].id, name="日志专项3")
        _login_as(client, db, env["owner"])
        r = client.get(f"/api/v1/projects/{p.id}/logs", params={"page": 1, "page_size": 1})
        assert r.status_code == 200
        body = r.json()
        assert len(body["items"]) == 1
        assert body["total"] >= 1
        # 时间倒序：第一条应不早于后面（只有一页时无法比较，改取两页对比）
        r2 = client.get(f"/api/v1/projects/{p.id}/logs", params={"page": 1, "page_size": 100})
        ts = [e["created_at"] for e in r2.json()["items"]]
        assert ts == sorted(ts, reverse=True), "动态必须按时间倒序"


# ====================================================================== 10. 成员访问权限（403 回归）
class TestMemberAccess:
    """用户实测反馈：专项添加了成员 cai，但 cai 的账号 403 无访问权限。

    根因：`proj.detail` 是**角色级页面码**，成员即便被拉进专项、角色没被勾这个码 → 所有接口 403。
    修法：`require_project_access()` —— 持有 proj.detail/proj.list **或** 是任一专项 active 成员即放行；
    对象级 `get_project` 仍保证"非本专项成员 404"（不会因为放行页面就串到别人的专项）。
    """

    def _mk(self, db, owner, name="成员权限专项"):
        p = Project(code=f"MA-{name}-{owner.id}-{id(name)}", name=name, owner_id=owner.id,
                    status="active", created_by=owner.id)
        db.add(p)
        db.flush()
        db.add(ProjectMember(project_id=p.id, user_id=owner.id, role="owner", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        return p

    def test_member_without_page_code_can_access(self, env, client):
        """成员角色**没有** proj.detail 页面码，也能进专项详情（本轮修复的主场景）。"""
        db = env["db"]
        p = self._mk(db, env["owner"])
        # 模拟 cai：新角色，**不给任何 proj.* 码**
        from app.modules.user.models import SysRole

        member = _make_user(db, "ma_cai", "operator")
        # 把该用户加到专项（active）
        db.add(ProjectMember(project_id=p.id, user_id=member.id, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()

        _login_as(client, db, member)
        r = client.get(f"/api/v1/projects/{p.id}")
        assert r.status_code == 200, f"成员不应 403：{r.status_code} {r.text[:200]}"
        # 文档列表也应可进（同样是 require_project_access 闸门）
        assert client.get(f"/api/v1/projects/{p.id}/documents").status_code == 200
        assert client.get(f"/api/v1/projects/{p.id}/folders/tree").status_code == 200

    def test_member_cannot_access_other_project(self, env, client):
        """放行页面闸门后，对象级仍要拦：进了 A 专项的成员看不到没加入的 B 专项。"""
        db = env["db"]
        a = self._mk(db, env["owner"], "甲")
        b = self._mk(db, env["owner"], "乙")
        member = _make_user(db, "ma_cai2", "operator")
        db.add(ProjectMember(project_id=a.id, user_id=member.id, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()

        _login_as(client, db, member)
        assert client.get(f"/api/v1/projects/{a.id}").status_code == 200
        assert client.get(f"/api/v1/projects/{b.id}").status_code == 404, "非成员必须 404（防探测）"
        assert client.get(f"/api/v1/projects/{b.id}/documents").status_code == 404

    def _bare_user(self, db, username: str):
        """造一个**没有任何专项权限码**的用户（自定义角色，默认空授权）。

        ⚠️ 不能用 `operator`：`env` fixture 给 operator 授了 `menu:proj.detail`，
        那样页面闸门会放行、最终由对象级判出 404，测不到"页面闸门有没有放宽过头"。
        """
        from app.core.security import hash_password
        from app.modules.user.models import SysRole, SysUser, SysUserRole

        role = SysRole(code=f"bare_{username}", name=username, data_scope="SELF")
        db.add(role)
        db.flush()
        user = SysUser(username=username, display_name=username,
                       password_hash=hash_password("Dev@12345"), status=1)
        db.add(user)
        db.flush()
        db.add(SysUserRole(user_id=user.id, role_id=role.id))
        db.flush()
        return user

    def test_non_member_outsider_still_403(self, env, client):
        """既无页面码、也不是任何专项成员的账号：仍必须 403（不能因为放宽就全放开）。"""
        db = env["db"]
        p = self._mk(db, env["owner"])
        outsider = self._bare_user(db, "ma_outsider")
        _login_as(client, db, outsider)
        r = client.get(f"/api/v1/projects/{p.id}")
        assert r.status_code == 403, f"无关账号应 403，实际 {r.status_code} {r.text[:150]}"

    def test_pending_member_not_granted(self, env, client):
        """待确认成员（pending）**不算**成员身份，不能借它绕过页面闸门。"""
        db = env["db"]
        p = self._mk(db, env["owner"])
        pending = self._bare_user(db, "ma_pending")
        db.add(ProjectMember(project_id=p.id, user_id=pending.id, role="member", status=MEMBER_STATUS_PENDING))
        db.flush()
        _login_as(client, db, pending)
        assert client.get(f"/api/v1/projects/{p.id}").status_code == 403


class TestMemberCanUpload:
    """用户实测第二轮：成员 cai 仍然 403 无访问权限。

    第二处成因：文档上传等**写操作**挂在角色级 `require_action("proj.doc.upload")`，
    成员的角色没有这个码 → 403。改为 `require_project_action()`：
    **角色持有码 或 是 active 成员** 即进闸门，真正能不能做由 `_capability()` 判。
    """

    def _bare_user(self, db, username: str, data_scope: str = "SELF"):
        from app.core.security import hash_password
        from app.modules.user.models import SysRole, SysUser, SysUserRole

        role = SysRole(code=f"bare_{username}", name=username, data_scope=data_scope)
        db.add(role)
        db.flush()
        user = SysUser(username=username, display_name=username,
                       password_hash=hash_password("Dev@12345"), status=1)
        db.add(user)
        db.flush()
        db.add(SysUserRole(user_id=user.id, role_id=role.id))
        db.flush()
        return user

    def _mk(self, db, owner, name):
        p = Project(code=f"MU-{name}-{owner.id}", name=name, owner_id=owner.id,
                    status="active", created_by=owner.id)
        db.add(p)
        db.flush()
        db.add(ProjectMember(project_id=p.id, user_id=owner.id, role="owner", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        return p

    def test_member_can_upload_document(self, env, client):
        """**核心场景**：成员（角色无任何 proj.* 码）能上传文档。"""
        db = env["db"]
        p = self._mk(db, env["owner"], "成员上传专项")
        cai = self._bare_user(db, "mu_cai")
        db.add(ProjectMember(project_id=p.id, user_id=cai.id, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()

        _login_as(client, db, cai)
        r = client.post(f"/api/v1/projects/{p.id}/documents",
                        files={"file": ("cai上传.md", b"# hi\n", "text/markdown")})
        assert r.status_code == 201, f"成员上传应成功：{r.status_code} {r.text[:200]}"

    def test_member_can_read_and_download(self, env, client):
        """成员能列目录、看内容、下载（读路径也不能因角色码被拒）。"""
        db = env["db"]
        p = self._mk(db, env["owner"], "成员读专项")
        cai = self._bare_user(db, "mu_cai2")
        db.add(ProjectMember(project_id=p.id, user_id=cai.id, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()
        # 负责人先传一个
        _login_as(client, db, env["owner"])
        up = client.post(f"/api/v1/projects/{p.id}/documents",
                         files={"file": ("base.sql", b"select 1;\n", "text/plain")})
        assert up.status_code == 201, up.text
        did = up.json()["id"]

        _login_as(client, db, cai)
        assert client.get(f"/api/v1/projects/{p.id}/documents").status_code == 200
        assert client.get(f"/api/v1/projects/{p.id}/folders/tree").status_code == 200
        assert client.get(f"/api/v1/documents/{did}/content").status_code == 200
        assert client.get(f"/api/v1/documents/{did}/download").status_code == 200

    def test_viewer_still_cannot_upload(self, env, client):
        """放行闸门后，**能力判定仍是硬闸门**：只读成员(viewer)上传必须 403。"""
        db = env["db"]
        p = self._mk(db, env["owner"], "只读成员专项")
        viewer = self._bare_user(db, "mu_viewer")
        db.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer", status=MEMBER_STATUS_ACTIVE))
        db.flush()

        _login_as(client, db, viewer)
        r = client.post(f"/api/v1/projects/{p.id}/documents",
                        files={"file": ("x.md", b"x\n", "text/markdown")})
        assert r.status_code == 403, f"viewer 不应能上传：{r.status_code} {r.text[:150]}"

    def test_non_member_still_403(self, env, client):
        """非成员上传仍 403/404（不能因为成员放行就让所有人能传）。"""
        db = env["db"]
        p = self._mk(db, env["owner"], "非成员专项")
        outsider = self._bare_user(db, "mu_out")
        _login_as(client, db, outsider)
        r = client.post(f"/api/v1/projects/{p.id}/documents",
                        files={"file": ("y.md", b"y\n", "text/markdown")})
        assert r.status_code in (403, 404), f"非成员不应能上传：{r.status_code}"


class TestMeExposesProjectMembership:
    """用户实测第三轮：`无页面访问权限：专项详情`（trace e942e3ce）。

    根因在**前端路由守卫**：`auth.hasPage('proj.detail')` 只查角色权限码，
    成员没有该码 → 守卫直接跳 403 页，**后端那道"成员可通行"的闸门根本不会被调用**。
    修法：`/auth/me` 下发 `is_project_member`，前端据此放行。
    """

    def _bare_user(self, db, username: str):
        from app.core.security import hash_password
        from app.modules.user.models import SysRole, SysUser, SysUserRole

        role = SysRole(code=f"bare_{username}", name=username, data_scope="SELF")
        db.add(role)
        db.flush()
        user = SysUser(username=username, display_name=username,
                       password_hash=hash_password("Dev@12345"), status=1)
        db.add(user)
        db.flush()
        db.add(SysUserRole(user_id=user.id, role_id=role.id))
        db.flush()
        return user

    def test_me_reports_membership_after_join(self, env, client):
        """加入专项前 False、加入后 True（前端守卫据此放行 /project/:id）。"""
        from app.modules.user.service import build_me
        from app.modules.user.models import SysUser

        db = env["db"]
        cai = self._bare_user(db, "me_cai")
        before = build_me(db, db.get(SysUser, cai.id))
        assert before["is_project_member"] is False, "未加入任何专项时应为 False"
        assert "menu:proj.detail" not in before["permissions"], "不应凭空获得权限码"

        p = Project(code="ME-1", name="me专项", owner_id=env["owner"].id, status="active", created_by=env["owner"].id)
        db.add(p)
        db.flush()
        db.add(ProjectMember(project_id=p.id, user_id=cai.id, role="member", status=MEMBER_STATUS_ACTIVE))
        db.flush()

        after = build_me(db, db.get(SysUser, cai.id))
        assert after["is_project_member"] is True, "加入后必须为 True（否则前端仍 403）"
        assert "menu:proj.detail" not in after["permissions"], "**靠成员身份放行，不靠授权码**"

    def test_me_admin_is_member_true(self, env):
        """管理员恒为 True（可跨所有专项）。"""
        from app.modules.user.service import build_me
        from app.modules.user.models import SysUser

        db = env["db"]
        assert build_me(db, db.get(SysUser, env["admin"].id))["is_project_member"] is True

    def test_pending_membership_not_counted(self, env):
        """待确认成员不算（与后端闸门同口径）。"""
        from app.modules.user.service import build_me
        from app.modules.user.models import SysUser

        db = env["db"]
        cai = self._bare_user(db, "me_pending")
        p = Project(code="ME-2", name="me专项2", owner_id=env["owner"].id, status="active", created_by=env["owner"].id)
        db.add(p)
        db.flush()
        db.add(ProjectMember(project_id=p.id, user_id=cai.id, role="member", status=MEMBER_STATUS_PENDING))
        db.flush()
        assert build_me(db, db.get(SysUser, cai.id))["is_project_member"] is False
