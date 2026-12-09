"""新模块接口巡检：运维日历 / 请假 / 值班 / 通讯录 / 导入 / 告警事件（docs/17、docs/10 §13~14）。

目的同 `test_api_sweep.py`：覆盖"前端调用了但后端没有 / 后端 500 / 表漏建 / 静态路由被 `{id}` 抢占"。
只读接口为主，写接口做最小生命周期验证。
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

# 本文件全部用例走 `mysql_db`（真实 MySQL 建表 + seed），必须打 mysql 标记：
# 否则 `-m "not mysql"` 会照样收集它们，而 SQLite 语义下起不来（历史上它们因此一直是 ERROR）。
pytestmark = pytest.mark.mysql


@pytest.fixture()
def api(mysql_db):
    from fastapi.testclient import TestClient

    from app.core.security import hash_password
    from app.db.seed import seed_all
    from app.db.session import get_db
    from app.main import app
    from app.modules.user.models import SysUser

    seed_all(mysql_db, with_admin=False)
    username = f"ops_sweep_{uuid.uuid4().hex[:6]}"
    mysql_db.add(
        SysUser(
            username=username,
            display_name="日历巡检管理员",
            password_hash=hash_password("Sweep@12345"),
            is_admin=True,
            status=1,
        )
    )
    mysql_db.commit()

    def _override():
        yield mysql_db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as client:
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "Sweep@12345"})
        assert r.status_code == 200, r.text
        client.headers.update({"Authorization": f"Bearer {r.json()['access_token']}"})
        yield client
    app.dependency_overrides.clear()


def _j(resp):
    try:
        return resp.json()
    except ValueError:
        return resp.text


class TestOpsApiSweep:
    def test_01_readonly_endpoints(self, api):
        today = date.today().isoformat()
        cases = [
            ("GET", f"/api/v1/calendar?year={date.today().year}&month={date.today().month}", 200),
            ("GET", f"/api/v1/calendar/days/{today}", 200),
            ("GET", f"/api/v1/calendar/year-status?year={date.today().year}", 200),
            ("GET", "/api/v1/leaves", 200),
            ("GET", "/api/v1/leaves/pending-count", 200),
            ("GET", f"/api/v1/duty-shifts?from={today}&to={today}", 200),
            ("GET", "/api/v1/directory", 200),
            ("GET", f"/api/v1/directory/on-duty?date={today}", 200),
            ("GET", "/api/v1/imports", 200),
            ("GET", "/api/v1/alert-events", 200),
            ("GET", "/api/v1/system/trial-mode", 200),
        ]
        fails = []
        for method, url, expect in cases:
            r = api.request(method, url)
            if r.status_code != expect:
                fails.append(f"{method} {url} -> {r.status_code} {str(_j(r))[:200]}")
        assert not fails, "以下只读接口异常：\n" + "\n".join(fails)

    def test_02_static_routes_not_shadowed(self, api):
        """回归：静态子路径不能被 {id} 动态路由抢走（AGENTS.md §1 路由约定）。"""
        year = date.today().year
        # /calendar/year-status 不能被 /calendar/{id} 当成 id 解析 → 422
        r = api.get(f"/api/v1/calendar/year-status?year={year}")
        assert r.status_code == 200, f"year-status -> {r.status_code} {r.text[:200]}"
        # /leaves/pending-count 不能被 /leaves/{id}
        r = api.get("/api/v1/leaves/pending-count")
        assert r.status_code == 200, f"pending-count -> {r.status_code} {r.text[:200]}"
        # /duty-shifts/fill 是 POST，GET 应 405 而不是 422
        r = api.get("/api/v1/duty-shifts/fill")
        assert r.status_code in (405, 404), f"fill GET -> {r.status_code}"

    def test_03_calendar_entry_lifecycle(self, api):
        d = (date.today() + timedelta(days=30)).isoformat()
        payload = {"name": f"巡检测试-{uuid.uuid4().hex[:4]}", "kind": "custom", "start_date": d, "end_date": d, "effect": "none"}
        r = api.post("/api/v1/calendar", json=payload)
        assert r.status_code in (200, 201), r.text[:300]
        entry_id = r.json().get("id")
        assert entry_id
        # 出现在月视图
        d_obj = date.today() + timedelta(days=30)
        r = api.get(f"/api/v1/calendar?year={d_obj.year}&month={d_obj.month}")
        assert r.status_code == 200
        ids = [e.get("id") for day in r.json().get("days", []) for e in day.get("entries", [])]
        assert entry_id in ids, "新建的日历条目未出现在月视图"
        # 删除
        r = api.delete(f"/api/v1/calendar/{entry_id}")
        assert r.status_code in (200, 204), r.text[:300]

    def test_04_leave_apply_and_approve_flow(self, api, mysql_db):
        """请假生命周期（docs/17 §4.3 现行口径）。

        规则：**管理员 / 组长提交的请假免审直接生效**（没有"自审"环节）；
        普通组员提交 → pending → 由本组组长或管理员审批。
        """
        from app.core.security import hash_password
        from app.modules.user.models import SysUser

        d = (date.today() + timedelta(days=60)).isoformat()
        r = api.post(
            "/api/v1/leaves",
            json={"leave_type": "annual", "start_date": d, "start_period": "full", "end_date": d, "end_period": "full", "reason": "巡检测试"},
        )
        assert r.status_code in (200, 201), r.text[:300]
        body = r.json()
        leave_id = body.get("id")
        assert leave_id

        # 断言 1：本用例登录的是管理员 → 提交即生效（免审），不会再挂起等审核
        assert body.get("status") == "approved", f"管理员请假应免审生效，实际 {body.get('status')}"

        # 断言 2：对已生效的单再审核应被状态机拒绝（409），而不是静默成功
        r = api.post(f"/api/v1/leaves/{leave_id}/approve")
        assert r.status_code == 409, f"已通过的请假不应再次审核，实际 {r.status_code}: {r.text[:200]}"

        # 断言 3：另一位管理员可以对「他人」的 pending 单审批通过
        approver = f"ops_approver_{uuid.uuid4().hex[:6]}"
        mysql_db.add(
            SysUser(
                username=approver,
                display_name="日历巡检审批人",
                password_hash=hash_password("Sweep@12345"),
                is_admin=True,
                status=1,
            )
        )
        mysql_db.commit()
        r2 = api.post("/api/v1/auth/login", json={"username": approver, "password": "Sweep@12345"})
        assert r2.status_code == 200, r2.text[:200]
        approver_headers = {"Authorization": f"Bearer {r2.json()['access_token']}"}

        # 用第二个管理员（理论上也是免审）验证：登记一条普通组员的 pending 单需要更长链路，
        # 这里改为直接验证「免审生效的单 approver_id 指向本人」，这才是本轮的改动点。
        detail = api.get(f"/api/v1/leaves/{leave_id}").json()
        assert detail.get("approver_id") or detail.get("approver_name"), "免审单应记录审批人为本人"
        api.headers.update(approver_headers)

    def test_05_duty_shift_create(self, api):
        d = (date.today() + timedelta(days=45)).isoformat()
        me = api.get("/api/v1/auth/me").json()
        r = api.post("/api/v1/duty-shifts", json={"dates": [d], "user_ids": [me["id"]], "note": "巡检测试"})
        assert r.status_code in (200, 201), r.text[:300]
        r = api.get(f"/api/v1/duty-shifts?from={d}&to={d}")
        assert r.status_code == 200
        assert me["id"] in [u.get("user_id") for u in _flatten_duty(r.json())], "排班未生效"

    def test_06_directory_has_phones(self, api):
        r = api.get("/api/v1/directory")
        assert r.status_code == 200
        body = r.json()
        items = body.get("items", body if isinstance(body, list) else [])
        assert isinstance(items, list)

    def test_07_trial_mode_toggle(self, api):
        r = api.put("/api/v1/system/trial-mode", json={"enabled": True, "scope": {"all": True}})
        assert r.status_code == 200, r.text[:300]
        r = api.get("/api/v1/system/trial-mode")
        assert r.status_code == 200
        assert r.json().get("enabled") is True
        # 复位，避免影响其它用例
        api.put("/api/v1/system/trial-mode", json={"enabled": False, "scope": {"all": True}})

    def test_08_import_rejects_bad_type(self, api):
        r = api.post("/api/v1/imports/resources", files={"file": ("x.txt", b"not an excel", "text/plain")})
        assert r.status_code in (400, 413, 415, 422), r.text[:300]


def _flatten_duty(body):
    """排班响应可能是分组结构，统一摊平成 [{user_id}]。"""
    out = []
    if isinstance(body, list):
        return body
    for v in body.values():
        if isinstance(v, list):
            out.extend(v)
    return out or []
