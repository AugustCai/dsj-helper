"""端到端冒烟：真实 MySQL（dsj_t_it）+ FastAPI TestClient，覆盖主要业务链路。

运行：TEST_DB_NAME=dsj_t_it python3 -m pytest tests/test_integration_smoke.py -q -m mysql
"""
from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.mysql

os.environ.setdefault("STORAGE_BACKEND", "local")


@pytest.fixture()
def api(mysql_db):
    """TestClient + 真实 MySQL 会话 + 已种子数据。"""
    from fastapi.testclient import TestClient

    from app.db.seed import seed_all
    from app.db.session import get_db
    from app.main import app

    seed_all(mysql_db, with_admin=False)
    from app.core.security import hash_password
    from app.modules.user.models import SysUser

    if not mysql_db.query(SysUser).filter(SysUser.username == "it_admin").first():
        mysql_db.add(SysUser(username="it_admin", display_name="集成管理员", password_hash=hash_password("Dev@12345"), is_admin=True, status=1))
        mysql_db.commit()

    def _override():
        yield mysql_db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as client:
        resp = client.post("/api/v1/auth/login", json={"username": "it_admin", "password": "Dev@12345"})
        assert resp.status_code == 200, resp.text
        token = resp.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})
        yield client
    app.dependency_overrides.clear()


def test_health(api):
    r = api.get("/api/v1/healthz")
    assert r.status_code == 200
    assert r.json()["status"] in ("ok", "degraded")


def test_auth_me_and_permissions(api):
    r = api.get("/api/v1/auth/me")
    assert r.status_code == 200
    me = r.json()
    assert me["username"] == "it_admin"
    assert me["data_scope"] == "ALL"


def test_datasource_resource_task_flow(api):
    # 1. 数据源：密码不回显（宿主与容器内都能指向同一个 MySQL）
    import os as _os

    r = api.post(
        "/api/v1/datasources",
        json={"name": f"IT-MySQL-{__import__('uuid').uuid4().hex[:6]}", "type": "mysql",
              "host": _os.environ.get("DB_HOST", "127.0.0.1"), "port": int(_os.environ.get("DB_PORT", "3306")),
              "database_name": _os.environ.get("DB_NAME", "dsj_t_it"), "username": "root", "password": "dsj_root_pwd"},
    )
    assert r.status_code == 201, r.text
    ds = r.json()
    assert "password" not in ds and ds["has_password"] is True

    # 2. 资源台账
    r = api.post("/api/v1/resources", json={"ds_id": ds["id"], "schema_name": "dsj_t_it", "object_name": f"it_dim_{__import__('uuid').uuid4().hex[:6]}",
                                            "update_mode": "A", "resource_level": "important", "time_column": ""})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    r = api.get("/api/v1/resources", params={"ds_id": ds["id"]})
    assert any(x["id"] == rid for x in r.json()["items"])

    # 3. 任务 + 编辑锁 + 编辑记录
    # docs/18 D13：冒烟覆盖的是 Markdown 正文 + 编辑锁链路（专项任务）
    # docs/22：建单必填任务分类（seed_all 已写入 12 条内置分类），取一个「专项任务」分类
    cat = api.get("/api/v1/task-categories", params={"task_type": "project"}).json()["items"][0]
    r = api.post(
        "/api/v1/tasks",
        json={"title": "IT 冒烟任务", "priority": "P2", "task_type": "project", "category_id": cat["id"]},
    )
    assert r.status_code in (200, 201), r.text
    task = r.json()
    tid = task["id"]
    lock = api.post(f"/api/v1/tasks/{tid}/lock").json()
    r = api.put(f"/api/v1/tasks/{tid}/autosave", json={"content_md": "# 冒烟\n## 一、概述\n变更内容\n", "lock_token": lock["lock_token"]})
    assert r.status_code == 200, r.text
    logs = api.get(f"/api/v1/tasks/{tid}/edit-logs").json()
    assert logs["total"] >= 1
    first = logs["items"][0]
    assert first["save_type"] == "autosave" and first["user_name"]

    # 4. 分享（免登录）
    share = api.post(f"/api/v1/tasks/{tid}/shares", json={"expire_hours": 24}).json()
    token = share["token"]
    public = api.get(f"/api/v1/public/shares/{token}", headers={"Authorization": ""})
    assert public.status_code == 200, public.text
    assert "content_html" in public.json()

    # 5. 看板
    boards = api.get("/api/v1/boards").json()
    assert isinstance(boards, list)
    overview = api.get("/api/v1/home/overview")
    assert overview.status_code == 200
    types = api.get("/api/v1/boards/widget-types").json()
    assert len(types) > 5
    q = api.post("/api/v1/boards/widgets/query", json={"widget_type": "dist.state", "config": {}})
    assert q.status_code == 200, q.text
    assert q.json()["type"] == "pie"


def test_app_link_only_http(api):
    r = api.post("/api/v1/app-links", json={"name": "非法", "url": "javascript:alert(1)"})
    assert r.status_code == 422
    r = api.post("/api/v1/app-links", json={"name": f"调度平台-{__import__('uuid').uuid4().hex[:6]}", "url": "http://scheduler.intra/#/jobs", "open_mode": "new_tab"})
    assert r.status_code == 201, r.text
    items = api.get("/api/v1/app-links").json()
    assert any(x["url"].startswith("http://scheduler.intra") for x in items)


def test_alert_rules_and_templates(api):

    r = api.get("/api/v1/alert-rules/templates")
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data) >= 3
    assert "no_update" in data[0]["rules_spec"]
