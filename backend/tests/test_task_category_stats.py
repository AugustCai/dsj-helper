"""按任务分类统计（docs/22 §4.5，测试计划 §9）。

口径（§4.5.1，**统一由后端算**）：

| 指标 | 口径 |
|---|---|
| `total` | 分类下任务数（受 `scope_clause` 数据范围过滤） |
| `active` | `status ∉ (closed)`，`resolved`（待确认）**也算未闭环** |
| `closed` | `status = closed` |
| `overdue` | `closed_at IS NULL AND due_at < now` |
| `avg_hours` | 已关闭任务 `AVG(closed_at - created_at)`，1 位小数；无已关闭时 null |

实现约束（§4.5.3，有测试守）：12 个分类**全部返回（含 0 任务）**；停用分类照常统计并标
`enabled=false`；**必须走 `scope_clause`**（运维人员看不到别人的任务分布）；
报告 `tasks.by_category` 与 `_stats_tasks()` **同口径**（跨期关闭计入）。
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.core.timeutil import now_utc
from app.modules.task import categories as cat
from tests.test_b3_sample import (
    _assign_role,
    _make_role_with_perms,
    _make_user,
    _token_for,
    api_ok,
    b3,
    category_id_of,
)

BASE = "/api/v1"


def _create(ctx, who="alice", **payload) -> dict:
    body = {
        "task_type": "ops",
        "title": "统计任务",
        "reporter_name": "张伟",
        "description": "问题",
        "category_id": category_id_of(ctx, "ops_other"),
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _stats(ctx, who="admin", **params) -> dict:
    resp = ctx.client().get(f"{BASE}/task-categories/stats", params=params, headers=ctx.headers(who))
    return api_ok(resp)


def _row(stats: dict, category_id: int) -> dict:
    for item in stats["items"]:
        if item["category_id"] == category_id:
            return item
    raise AssertionError(f"统计里缺少分类 {category_id}：{[i['category_name'] for i in stats['items']]}")


def _set_task(ctx, task_id: int, **fields) -> None:
    """直接改库（模拟历史数据：关闭时间 / 已关闭状态等，避免依赖完整流程）。"""
    from app.modules.task.models import Task

    db = ctx.db
    row = db.get(Task, task_id)
    for key, value in fields.items():
        setattr(row, key, value)
    db.commit()


def _close(ctx, task: dict) -> None:
    """走真实闭环：创建人接收（需要时）→ 派给自己 → 提交完成 → 确认。

    `received` 状态不能直接 submit（G5：待接收/已接收不允许直达 resolved），必须先派发/开始处理。
    """
    client = ctx.client()
    detail = api_ok(client.get(f"{BASE}/tasks/{task['id']}", headers=ctx.headers("alice")))
    status = detail["status"]
    if status == "pending_receive":
        api_ok(
            client.post(
                f"{BASE}/tasks/{task['id']}/receive",
                json={"receive_and_start": True},
                headers=ctx.headers("alice"),
            )
        )
        status = "processing"
    if status == "received":
        api_ok(
            client.post(
                f"{BASE}/tasks/{task['id']}/assign",
                json={"assignee_id": ctx.users["alice"]["id"]},
                headers=ctx.headers("alice"),
            )
        )
        status = "assigned"
    if status == "assigned":
        api_ok(client.post(f"{BASE}/tasks/{task['id']}/start", json={}, headers=ctx.headers("alice")))
    api_ok(client.post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "处理完成"}, headers=ctx.headers("alice")))
    api_ok(client.post(f"{BASE}/tasks/{task['id']}/confirm", json={}, headers=ctx.headers("alice")))


# ====================================================================== 12 条全部返回
def test_all_12_categories_returned_including_zero(b3):
    stats = _stats(b3)
    assert len(stats["items"]) == 12, "LEFT JOIN 保证 0 任务的分类也要返回（§4.5.3）"
    codes = {i["category_code"] for i in stats["items"]}
    assert codes == {c["code"] for c in cat.BUILTIN_TASK_CATEGORIES}
    assert all(i["total"] == 0 for i in stats["items"])
    assert stats["total"] == 0
    assert stats["totals"] == {"total": 0, "active": 0, "closed": 0, "overdue": 0}
    row = stats["items"][0]
    for key in ("category_id", "category_name", "category_path", "task_type", "task_type_label", "enabled", "active", "closed", "overdue", "avg_hours"):
        assert key in row, f"统计项缺少字段 {key}"


def test_stats_ordering_project_first(b3):
    stats = _stats(b3)
    types = [i["task_type"] for i in stats["items"]]
    assert types[:4] == ["project"] * 4
    assert types[4:] == ["ops"] * 8


# ====================================================================== 口径
def test_total_active_closed_buckets(b3):
    gov = category_id_of(b3, "ops_governance")
    auth = category_id_of(b3, "ops_auth")
    _create(b3, category_id=gov)                       # 1 张未闭环
    closed_task = _create(b3, category_id=gov)
    _close(b3, closed_task)                            # 变成 closed
    _create(b3, category_id=auth)                      # 另一分类 1 张

    stats = _stats(b3)
    gov_row = _row(stats, gov)
    assert gov_row["total"] == 2
    assert gov_row["active"] == 1, "未闭环数 = total - closed"
    assert gov_row["closed"] == 1
    assert gov_row["avg_hours"] is not None and gov_row["avg_hours"] >= 0, "已关闭任务要有平均处理时长"
    auth_row = _row(stats, auth)
    assert (auth_row["total"], auth_row["active"], auth_row["closed"]) == (1, 1, 0)
    assert auth_row["avg_hours"] is None, "无已关闭任务 → 平均时长为 null"
    assert stats["totals"]["total"] == 3
    assert stats["total"] == 3


def test_resolved_counts_as_active(b3):
    """`resolved`（待确认）算未闭环——与工作台「我的待办」一致（§4.5.1）。"""
    cid = category_id_of(b3, "ops_service")
    task = _create(b3, category_id=cid, assignee_id=b3.users["alice"]["id"])
    assert task["status"] == "processing", "指派给自己 → 直接处理中"
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("admin")))
    assert detail["status"] == "resolved", "前置：任务应处于待确认"

    row = _row(_stats(b3), cid)
    assert row["total"] == 1
    assert row["active"] == 1, "resolved 必须计入未闭环"
    assert row["closed"] == 0


def test_overdue_bucket(b3):
    """超期：`closed_at IS NULL AND due_at < now`（与列表 overdue() 同口径）。"""
    cid = category_id_of(b3, "ops_delivery")
    overdue_task = _create(b3, category_id=cid)
    _set_task(b3, overdue_task["id"], due_at=now_utc() - timedelta(days=2))
    future_task = _create(b3, category_id=cid)
    _set_task(b3, future_task["id"], due_at=now_utc() + timedelta(days=2))
    closed_and_overdue = _create(b3, category_id=cid)
    _set_task(b3, closed_and_overdue["id"], due_at=now_utc() - timedelta(days=5))
    _close(b3, closed_and_overdue)

    row = _row(_stats(b3), cid)
    assert row["total"] == 3
    assert row["overdue"] == 1, "只有「未闭环且已过期」算超期；已关闭的过期任务不算"


def test_stats_status_filter(b3):
    cid = category_id_of(b3, "ops_platform")
    task = _create(b3, category_id=cid)
    _close(b3, task)
    _create(b3, category_id=cid)

    closed_only = _stats(b3, status="closed")
    row = _row(closed_only, cid)
    assert (row["total"], row["active"], row["closed"]) == (1, 0, 1)

    active_only = _stats(b3, status="received,processing")
    row = _row(active_only, cid)
    assert (row["total"], row["active"]) == (1, 1)


def test_stats_task_type_filter(b3):
    stats = _stats(b3, task_type="project")
    assert len(stats["items"]) == 4
    assert {i["task_type"] for i in stats["items"]} == {"project"}
    ops_stats = _stats(b3, task_type="ops")
    assert len(ops_stats["items"]) == 8


def test_stats_keyword_filter(b3):
    stats = _stats(b3, keyword="数据")
    names = {i["category_name"] for i in stats["items"]}
    assert names, "至少应命中「数据接入/数据治理/数据服务/数据下发/数据授权」"
    assert all("数据" in n for n in names)


def test_disabled_category_still_counted(b3):
    """停用分类照常统计（历史数据要能看见），额外返回 `enabled=false` 供前端灰显（§4.5.3）。"""
    cid = category_id_of(b3, "ops_inspection")
    task = _create(b3, category_id=cid)
    db = b3.db
    from app.modules.task.models import TaskCategory

    db.get(TaskCategory, cid).enabled = False
    db.commit()

    row = _row(_stats(b3), cid)
    assert row["total"] == 1
    assert row["enabled"] is False
    # 停用不影响存量任务显示（列表 join 实时取名）
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("admin")))
    assert detail["category_name"] == "运维巡检"
    assert detail["category_enabled"] is False


def test_stats_time_window(b3):
    """`from/to` 按任务 `created_at` 过滤（列表 KPI 用当前筛选条件）。"""
    cid = category_id_of(b3, "ops_ingest")
    task = _create(b3, category_id=cid)
    _set_task(b3, task["id"], created_at=now_utc() - timedelta(days=30))

    recent = _stats(b3, **{"from": (now_utc() - timedelta(days=1)).isoformat()})
    assert _row(recent, cid)["total"] == 0, "30 天前的任务不在最近 1 天窗口内"
    all_time = _stats(b3)
    assert _row(all_time, cid)["total"] == 1


# ====================================================================== 数据范围隔离
def test_scope_isolation_operator_cannot_see_others(b3):
    """§4.5.3：**必须** scope_clause，否则运维人员能看到全量分类分布（越权）。"""
    cid = category_id_of(b3, "ops_governance")
    # alice 建一张（alice 可见）
    mine = _create(b3, who="alice", category_id=cid)
    # bob 建两张（alice 不可见）
    _create(b3, who="bob", category_id=cid)
    _create(b3, who="bob", category_id=cid)

    alice_row = _row(_stats(b3, who="alice"), cid)
    assert alice_row["total"] == 1, f"alice 只应看到自己参与的任务，实际 {alice_row}"

    admin_row = _row(_stats(b3, who="admin"), cid)
    assert admin_row["total"] == 3, "管理员（ALL 数据范围）看全量"

    # bob 的视图
    bob_row = _row(_stats(b3, who="bob"), cid)
    assert bob_row["total"] == 2

    # 列表与统计必须对得上（同一 scope 口径）
    listed = api_ok(b3.client().get(f"{BASE}/tasks?category_id={cid}", headers=b3.headers("alice")))
    assert listed["total"] == alice_row["total"], "KPI 与列表条数必须一致"


def test_scope_isolation_with_team_role(b3):
    """TEAM 数据范围：能看本组成员的任务（team_user_ids），与列表同口径。"""
    db = b3.db
    lead_id = _make_user(db, username="team_lead", display_name="组长")
    member_id = _make_user(db, username="team_member", display_name="组员")
    role = _make_role_with_perms(
        db,
        code="team_role",
        data_scope="TEAM",
        perm_codes=["menu:task.list", "task:create", "task:meta_edit"],
    )
    _assign_role(db, lead_id, role)
    _assign_role(db, member_id, role)
    from app.modules.user.models import SysOrganization, SysUser

    org = SysOrganization(name="数据组", leader_id=lead_id)
    db.add(org)
    db.flush()
    db.get(SysUser, lead_id).org_id = org.id
    db.get(SysUser, member_id).org_id = org.id
    db.commit()

    member_headers = {"Authorization": f"Bearer {_token_for(member_id)}"}
    lead_headers = {"Authorization": f"Bearer {_token_for(lead_id)}"}
    cid = category_id_of(b3, "ops_service")
    api_ok(
        b3.client().post(
            f"{BASE}/tasks",
            json={
                "task_type": "ops",
                "title": "组内任务",
                "reporter_name": "张伟",
                "category_id": cid,
            },
            headers=member_headers,
        ),
        201,
    )
    lead_stats = api_ok(
        b3.client().get(f"{BASE}/task-categories/stats", headers=lead_headers)
    )
    lead_row = _row(lead_stats, cid)
    assert lead_row["total"] == 1, "组长（TEAM 范围）应看到本组成员的任务"
    listed = api_ok(b3.client().get(f"{BASE}/tasks?category_id={cid}", headers=lead_headers))
    assert listed["total"] == lead_row["total"]


# ====================================================================== 报告口径一致
def _report_stats(b3, who="admin"):
    from app.modules.report import service as report_service
    from app.core.permissions import CurrentUser

    db = b3.fresh()
    try:
        user = CurrentUser(
            id=b3.users[who]["id"],
            username=who,
            display_name=who,
            org_id=None,
            is_admin=who == "admin",
            roles=[],
            permissions={"*"} if who == "admin" else set(),
            data_scope="ALL" if who == "admin" else "SELF",
        )
        start = now_utc() - timedelta(days=7)
        end = now_utc() + timedelta(days=1)
        return report_service._stats_tasks(db, user, "global", None, start, end)  # noqa: SLF001
    finally:
        db.close()


def test_report_by_category_includes_cross_period_close(b3):
    """报告 `tasks.by_category` 与 `_stats_tasks()` 同口径：**跨期关闭**的任务要计入本期。"""
    cid = category_id_of(b3, "ops_governance")
    task = _create(b3, category_id=cid)
    # 造一张「本期新建、本期关闭」的任务
    _close(b3, task)
    # 再造一张「很早创建、本期关闭」的跨期任务：先正常建单+闭环，再把 created_at 推到 90 天前
    # （closed_at 保持在本期 → 覆盖「本期关闭（跨期也算）」这一维）
    old = _create(b3, category_id=cid)
    _close(b3, old)
    _set_task(b3, old["id"], created_at=now_utc() - timedelta(days=90))

    stats = _report_stats(b3)
    assert stats["task_done"] >= 2
    rows = [r for r in stats["by_category"] if r["category_name"] == "数据治理"]
    assert len(rows) == 1, f"报告按分类分布应合并为一行：{stats['by_category']}"
    row = rows[0]
    assert row["total"] == 2, "跨期关闭的任务必须计入本期分类分布（§4.5.1 与 _stats_tasks 同口径）"
    assert row["closed"] == 2

    # 与分类统计接口用**同一批任务**：按分类筛 closed 后条数一致
    api_stats = _stats(b3, status="closed")
    assert _row(api_stats, cid)["closed"] == row["closed"]


def test_report_by_category_has_required_fields(b3):
    cid = category_id_of(b3, "project_governance")
    _create(b3, task_type="project", title="专项任务", category_id=cid, status="open")
    stats = _report_stats(b3)
    rows = stats["by_category"]
    assert rows, "报告必须输出按分类分布"
    row = next(r for r in rows if r["category_name"] == "专项治理")
    for key in ("category_path", "category_name", "task_type", "total", "active", "closed", "overdue", "ratio"):
        assert key in row, f"报告分类行缺少字段 {key}"
    assert row["category_path"] == "专项任务 / 专项治理"


def test_report_by_category_ignores_unrelated_tasks(b3):
    """报告只统计「本期新建 ∪ 本期关闭 ∪ 本期有处理动作」的任务（不能只按 created_at）。"""
    cid = category_id_of(b3, "ops_auth")
    stale = _create(b3, category_id=cid)
    # 90 天前创建、既没关闭也没处理动作、状态未变 → 不应进本期
    _set_task(b3, stale["id"], created_at=now_utc() - timedelta(days=90))
    from app.modules.task.models import TaskProgress

    db = b3.db
    db.query(TaskProgress).filter(TaskProgress.task_id == stale["id"]).delete()
    db.commit()

    stats = _report_stats(b3)
    names = {r["category_name"] for r in stats["by_category"]}
    assert "数据授权" not in names, "与本期无关的旧任务不得进报告分类分布"


# ====================================================================== 权限
def test_stats_only_need_login(b3):
    """统计接口是列表 KPI 的一部分：**登录即可**，不要求 task_category:read（§4.5.2）。"""
    db = b3.db
    uid = _make_user(db, username="stats_viewer", display_name="看统计")
    db.commit()
    headers = {"Authorization": f"Bearer {_token_for(uid)}"}
    assert b3.client().get(f"{BASE}/task-categories/stats", headers=headers).status_code == 200


def test_stats_rejects_bad_task_type(b3):
    resp = b3.client().get(f"{BASE}/task-categories/stats?task_type=bogus", headers=b3.headers("admin"))
    assert resp.status_code == 422, resp.text
