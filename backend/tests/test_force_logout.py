"""强制下线 / 版本更新强制重登 回归用例。

覆盖：
1. 管理员在用户列表对某用户「强制下线」→ 该用户旧 access/refresh 令牌立即失效，重新登录后可用；
2. 不能强制当前登录账号下线（422）；无 `sys.user.manage` 权限的普通用户不可调用（403）；
3. 管理员重置密码后该用户旧令牌失效；
4. 应用版本号 `APP_VERSION` 变化（版本更新部署）→ 所有旧版本令牌失效，提示「系统已更新，请重新登录」，
   重新登录后新版本令牌可用。
"""
from __future__ import annotations

import pytest

BASE = "/api/v1"


def _mk_user(db, username: str, *, is_admin: bool = False):
    from app.core.security import hash_password
    from app.modules.user.models import SysUser

    user = SysUser(
        username=username,
        display_name=username,
        password_hash=hash_password("Dev@12345"),
        is_admin=is_admin,
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture()
def env(db):
    from app.db.seed import seed_all

    seed_all(db, with_admin=True)
    from app.modules.user.models import SysUser
    from sqlalchemy import select

    # seed_all 会建一个 admin 账号；再补两个测试账号（一个管理员、一个普通用户）
    admin = db.execute(select(SysUser).where(SysUser.username == "fl_admin")).scalars().first()
    if admin is None:
        admin = _mk_user(db, "fl_admin", is_admin=True)
    alice = db.execute(select(SysUser).where(SysUser.username == "fl_alice")).scalars().first()
    if alice is None:
        alice = _mk_user(db, "fl_alice", is_admin=False)
    return {"admin": admin, "alice": alice}


def _login(client, username: str, password: str = "Dev@12345") -> dict:
    r = client.post(f"{BASE}/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_force_logout_endpoint_is_registered():
    """路由存在性守卫：避免静态扫描/接口清单漏掉新端点。"""
    from app.main import app

    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/v1/users/{user_id}/force-logout" in paths


def test_force_logout_invalidates_access_and_refresh(client, env):
    alice = env["alice"]
    admin = env["admin"]

    alice_login = _login(client, "fl_alice")
    old_access = alice_login["access_token"]
    old_refresh = alice_login["refresh_token"]
    assert client.get(f"{BASE}/auth/me", headers=_h(old_access)).status_code == 200

    admin_token = _login(client, "fl_admin")["access_token"]
    r = client.post(f"{BASE}/users/{alice.id}/force-logout", headers=_h(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True

    r = client.get(f"{BASE}/auth/me", headers=_h(old_access))
    assert r.status_code == 401, r.text
    assert "强制下线" in r.json()["message"]

    r = client.post(f"{BASE}/auth/refresh", json={"refresh_token": old_refresh})
    assert r.status_code == 401, r.text

    # 重新登录后恢复正常
    fresh = _login(client, "fl_alice")
    assert client.get(f"{BASE}/auth/me", headers=_h(fresh["access_token"])).status_code == 200


def test_force_logout_self_rejected(client, env):
    admin = env["admin"]
    token = _login(client, "fl_admin")["access_token"]
    r = client.post(f"{BASE}/users/{admin.id}/force-logout", headers=_h(token))
    assert r.status_code == 422, r.text
    assert "当前登录账号" in r.json()["message"]


def test_force_logout_requires_user_manage(client, env):
    alice = env["alice"]
    admin = env["admin"]
    alice_token = _login(client, "fl_alice")["access_token"]
    r = client.post(f"{BASE}/users/{admin.id}/force-logout", headers=_h(alice_token))
    assert r.status_code == 403, r.text


def test_reset_password_invalidates_existing_token(client, env):
    alice = env["alice"]
    admin_token = _login(client, "fl_admin")["access_token"]
    alice_login = _login(client, "fl_alice")
    old_access = alice_login["access_token"]

    r = client.post(f"{BASE}/users/{alice.id}/reset-password", json={"password": "NewPass@12345"}, headers=_h(admin_token))
    assert r.status_code == 200, r.text
    assert client.get(f"{BASE}/auth/me", headers=_h(old_access)).status_code == 401

    fresh = _login(client, "fl_alice", "NewPass@12345")
    assert client.get(f"{BASE}/auth/me", headers=_h(fresh["access_token"])).status_code == 200


def test_version_update_forces_relogin(client, env, monkeypatch):
    from app.core.config import settings

    alice_login = _login(client, "fl_alice")
    old_access = alice_login["access_token"]
    old_refresh = alice_login["refresh_token"]
    assert client.get(f"{BASE}/auth/me", headers=_h(old_access)).status_code == 200

    monkeypatch.setattr(settings, "APP_VERSION", "9.9.9")

    r = client.get(f"{BASE}/auth/me", headers=_h(old_access))
    assert r.status_code == 401, r.text
    assert "系统已更新" in r.json()["message"]

    r = client.post(f"{BASE}/auth/refresh", json={"refresh_token": old_refresh})
    assert r.status_code == 401, r.text
    assert "系统已更新" in r.json()["message"]

    fresh = _login(client, "fl_alice")
    assert client.get(f"{BASE}/auth/me", headers=_h(fresh["access_token"])).status_code == 200
