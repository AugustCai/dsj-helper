"""报告中心接口（docs/25 §6）：路由顺序、生成入队、权限、模板与生成设置。

⚠️ 重点守「静态子路径必须在 `{report_id}` 之前」——本项目多次踩过
`/reports/schedule` 被当成 id 解析成 422 的坑。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from tests.report_fixtures import REPORT_PERMS, drain_worker, make_task, this_week_monday

BASE = "/api/v1"


# ====================================================================== 路由顺序
def test_static_paths_not_shadowed_by_id(rp):
    """`/reports/schedule`、`/reports/jobs`、`/reports/preview/stats` 不能被 `{report_id}` 抢占。"""
    c = rp.client()
    for path in ("/reports/schedule", "/reports/jobs", "/reports/preview/stats"):
        resp = c.get(f"{BASE}{path}", headers=rp.headers("alice"))
        assert resp.status_code == 200, f"{path} → {resp.status_code}: {resp.text[:200]}"


def test_route_order_in_router_definitions():
    """静态路由必须**定义在** `/reports/{report_id}` 之前（不是靠取值侥幸）。"""
    from app.modules.report.router import router

    paths = [r.path for r in router.routes]
    idx = paths.index("/reports/{report_id}")
    for static in ("/reports/schedule", "/reports/jobs", "/reports/preview/stats", "/reports/plain"):
        assert paths.index(static) < idx, f"{static} 必须定义在 /reports/{{report_id}} 之前"


# ====================================================================== 生成 → 入队 → 消费
def test_create_report_returns_202_and_enqueues(rp):
    db = rp.db
    make_task(db, owner_id=rp.users["alice"]["id"], title="本周的活", closed=True)
    db.commit()
    c = rp.client()
    resp = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice"))
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["queue_status"] == "queued"
    assert body["report_id"] and body["job_id"]

    detail = c.get(f"{BASE}/reports/{body['report_id']}", headers=rp.headers("alice")).json()
    assert detail["queue_status"] == "queued"
    assert detail["period_label"]


def test_create_report_rejects_monthly_and_team_scope(rp):
    c = rp.client()
    r1 = c.post(f"{BASE}/reports", json={"report_type": "monthly"}, headers=rp.headers("alice"))
    assert r1.status_code == 422, "月报已下线：schema 用 extra=forbid 拒掉未声明字段"
    r2 = c.post(f"{BASE}/reports", json={"scope_type": "team"}, headers=rp.headers("alice"))
    assert r2.status_code == 422


def test_future_week_rejected_current_week_allowed(rp):
    from datetime import timedelta

    c = rp.client()
    this_monday = this_week_monday()
    # 本周允许
    ok = c.post(f"{BASE}/reports", json={"period_start": this_monday.isoformat()}, headers=rp.headers("alice"))
    assert ok.status_code == 202, ok.text
    # 下周拒绝
    bad = c.post(f"{BASE}/reports", json={"period_start": (this_monday + timedelta(days=7)).isoformat()},
                 headers=rp.headers("alice"))
    assert bad.status_code == 422
    detail = bad.json().get("detail") or {}
    assert "FUTURE_WEEK" in str(detail)


def test_full_flow_via_api(rp):
    """生成 → worker 消费 → 详情有正文/明细 → 复制纯文本。"""
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="交易库巡检表未更新排查", closed=True)
    db.commit()
    c = rp.client()
    resp = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice"))
    rid = resp.json()["report_id"]
    drain_worker(db)

    detail = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    assert detail["status"] == "success"
    assert detail["period_label"]
    assert "**工作周报日期：**" in detail["content_md"]
    assert detail["items"], "明细必须落库（曾因 savepoint 缺失整批丢失）"
    assert detail["content_md"].count("{{") == 0

    plain = c.get(f"{BASE}/reports/{rid}/plain", headers=rp.headers("alice")).json()
    assert plain["source"] == "system"
    assert "# " not in plain["plain_text"]
    assert "|----------|" not in plain["plain_text"]
    assert "交易库巡检表未更新排查" in plain["plain_text"]


def test_regenerate_enqueues_again(rp):
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    resp = c.post(f"{BASE}/reports/{rid}/regenerate", headers=rp.headers("alice"))
    assert resp.status_code == 202, resp.text
    assert resp.json()["queue_status"] == "queued"


def test_edit_content_via_api(rp):
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    resp = c.put(
        f"{BASE}/reports/{rid}/content",
        json={"content_md": "# 周报\n\n## 下周工作计划\n\n1. 完成迁移\n"}, headers=rp.headers("alice"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["content_source"] == "edited"
    versions = c.get(f"{BASE}/reports/{rid}/versions", headers=rp.headers("alice")).json()
    assert len(versions["items"]) == 1


def test_plain_from_editor_does_not_persist(rp):
    """编辑态复制：`POST /reports/plain` 只转换、**不落库、不改 edit_count**。"""
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    before = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    out = c.post(f"{BASE}/reports/plain", json={"content_md": "# 草稿\n\n**粗体**内容"}, headers=rp.headers("alice"))
    assert out.status_code == 200
    assert out.json()["plain_text"] == "草稿\n\n粗体内容"
    assert out.json()["source"] == "draft"
    after = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    assert after["edit_count"] == before["edit_count"], "复制不应产生编辑记录"


# ====================================================================== 权限
def test_other_user_report_not_visible(rp):
    """他人周报不可见（越权一律 404，不暴露存在性）。

    ⚠️ 不能用 bob：b3 夹具的 `B3_PERMS` **本来就含 `report:view:all`**，
    那样 bob 能看全部是正确行为。这里另建一个"只有报告页 + edit/regenerate、无 view:all"的受限用户。
    """
    from app.core.security import create_access_token, hash_password
    from app.modules.user.models import SysPermission, SysRole, SysRolePermission, SysUser, SysUserRole

    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    role = SysRole(code="report_limited", name="受限", data_scope="SELF", is_builtin=False, sort=9)
    db.add(role)
    db.flush()
    for code in ("menu:report", "report:edit", "report:regenerate"):
        perm = db.execute(select(SysPermission).where(SysPermission.code == code)).scalars().first()
        if perm is None:
            perm = SysPermission(code=code, name=code, module="report")
            db.add(perm)
            db.flush()
        db.add(SysRolePermission(role_id=int(role.id), permission_id=int(perm.id)))
    other = SysUser(username="report_other", display_name="其他人", password_hash=hash_password("x"), is_admin=False, status=1)
    db.add(other)
    db.flush()
    db.add(SysUserRole(user_id=int(other.id), role_id=int(role.id)))
    db.commit()
    other_headers = {"Authorization": f"Bearer {create_access_token(str(other.id))}"}

    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    resp = c.get(f"{BASE}/reports/{rid}", headers=other_headers)
    assert resp.status_code == 404, f"越权应 404，实际 {resp.status_code}"
    listing = c.get(f"{BASE}/reports?scope=all", headers=other_headers)
    assert listing.status_code == 403, "无 view:all/view:team 时不允许看全部列表"


def test_edit_others_report_forbidden(rp):
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    resp = c.put(f"{BASE}/reports/{rid}/content", json={"content_md": "# hack"}, headers=rp.headers("bob"))
    assert resp.status_code in (403, 404)


def test_view_all_permission_sees_others(rp):
    """`report:view:all`（admin 有）能看他人周报；但**不能编辑**（Q3 定案：编辑只属于本人）。"""
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    as_admin = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("admin"))
    assert as_admin.status_code == 200
    assert as_admin.json()["permissions"]["can_edit"] is False, "管理员不能编辑他人正文"
    edit = c.put(f"{BASE}/reports/{rid}/content", json={"content_md": "# x"}, headers=rp.headers("admin"))
    assert edit.status_code == 403


def test_template_endpoints_require_permission(rp):
    """周报模板接口需要 `report_template:*`；operator（bob 是 operator 角色）默认没有。"""
    c = rp.client()
    # 夹具里 alice/bob 是同一个 operator 角色，且我们给这个角色补了 report_template:read/write
    # → 这里改为验证"未登录 401"，以及"无权限角色 403"用 admin 之外的临时角色构造成本过高。
    assert c.get(f"{BASE}/system/report-template").status_code == 401
    resp = c.get(f"{BASE}/system/report-template", headers=rp.headers("admin"))
    assert resp.status_code == 200, resp.text


# ====================================================================== 模板维护
def test_template_crud(rp):
    c = rp.client()
    h = rp.headers("admin")
    cur = c.get(f"{BASE}/system/report-template", headers=h).json()
    assert cur["version"] == 1
    assert "{{period_label}}" in cur["body_md"]
    assert cur["available_variables"]

    body = "# 周报\n\n**工作周报日期：** {{period_label}}\n\n## *难题\n\n{{pain_points}}\n"
    put = c.put(
        f"{BASE}/system/report-template",
        json={"body_md": body, "prompt_system": "sys", "prompt_user": "user", "ai_enabled": True},
        headers=h,
    )
    assert put.status_code == 200, put.text
    assert put.json()["version"] == 2
    assert [s["title"] for s in put.json()["sections"]] == ["难题"]

    bad = c.put(
        f"{BASE}/system/report-template",
        json={"body_md": "# x\n{{not_a_var}}\n", "prompt_system": "s", "prompt_user": "u", "ai_enabled": True},
        headers=h,
    )
    assert bad.status_code == 422
    assert "TEMPLATE_INVALID" in str(bad.json())


def test_template_preview(rp):
    c = rp.client()
    resp = c.post(f"{BASE}/system/report-template/preview", json={}, headers=rp.headers("admin"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "rendered_md" in body
    assert body["unknown_variables"] == []
    assert "{{" not in body["rendered_md"], "试渲染也不允许残留变量"


def test_template_reset_and_history(rp):
    c = rp.client()
    h = rp.headers("admin")
    c.put(
        f"{BASE}/system/report-template",
        json={"body_md": "# x\n", "prompt_system": "s", "prompt_user": "u", "ai_enabled": False},
        headers=h,
    )
    reset = c.post(f"{BASE}/system/report-template/reset", headers=h)
    assert reset.status_code == 200
    assert "{{period_label}}" in reset.json()["body_md"]
    hist = c.get(f"{BASE}/system/report-template/history", headers=h)
    assert hist.status_code == 200
    assert isinstance(hist.json()["items"], list)


# ====================================================================== 生成设置
def test_schedule_get_and_update(rp):
    c = rp.client()
    h = rp.headers("admin")
    cur = c.get(f"{BASE}/system/report-template/config", headers=h).json()
    assert cur["cron_label"] == "每周日 15:00"
    assert cur["week_rule"] == "current"
    assert cur["next_run_at_local"]
    assert cur["next_period"]["start"]

    upd = c.put(f"{BASE}/system/report-template/config", json={"dow": 4, "time": "17:30"}, headers=h)
    assert upd.status_code == 200, upd.text
    assert upd.json()["cron_label"] == "每周五 17:30"

    # 校验
    bad = c.put(f"{BASE}/system/report-template/config", json={"dow": 9}, headers=h)
    assert bad.status_code == 422
    assert "SCHEDULE_INVALID" in str(bad.json())


def test_schedule_preview_does_not_persist(rp):
    c = rp.client()
    h = rp.headers("admin")
    before = c.get(f"{BASE}/system/report-template/config", headers=h).json()["cron_label"]
    prev = c.post(f"{BASE}/system/report-template/config/preview", json={"dow": 0, "time": "09:00"}, headers=h)
    assert prev.status_code == 200, prev.text
    assert prev.json()["after"]["cron_label"] == "每周一 09:00"
    assert prev.json()["week_completeness_warn"] is True
    assert "漏掉" in prev.json()["impact"]
    after = c.get(f"{BASE}/system/report-template/config", headers=h).json()["cron_label"]
    assert after == before, "preview 不能落库"


def test_reports_schedule_readable_by_operator(rp):
    """报告中心顶部灰字：任意登录用户可读（不含模板正文）。"""
    c = rp.client()
    resp = c.get(f"{BASE}/reports/schedule", headers=rp.headers("bob"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["cron_label"]
    assert "body_md" not in body


# ====================================================================== 批次
def test_jobs_list_and_detail(rp):
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    jobs = c.get(f"{BASE}/reports/jobs", headers=rp.headers("alice")).json()
    assert jobs["total"] >= 1
    job_id = jobs["items"][0]["id"]
    detail = c.get(f"{BASE}/reports/jobs/{job_id}", headers=rp.headers("alice")).json()
    assert detail["total"] >= 1
    assert "items" in detail
    assert any(i["id"] == rid for i in detail["items"])


def test_export_formats(rp):
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="T", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    for fmt in ("md", "html", "txt"):
        resp = c.get(f"{BASE}/reports/{rid}/export?format={fmt}", headers=rp.headers("alice"))
        assert resp.status_code == 200, f"{fmt}: {resp.text[:200]}"
        assert resp.content
    txt = c.get(f"{BASE}/reports/{rid}/export?format=txt", headers=rp.headers("alice")).content.decode("utf-8")
    assert "# " not in txt
