"""工作台重设计（`GET /home/board`）回归测试。

对应产品要求：「**任务订单权重放高，预警权重放低，根据新增功能增加看板**」。
本文件锁住四件事：

1. **任务 KPI 与列表同口径**：`/home/board` 的 `task_kpi.todo` 必须等于
   `/tasks?mine=true&status=<未闭环>` 的 `total`（历史上工作台与列表口径分裂过，
   出现"卡片说 0、列表有 5 条"）；
2. **漏斗分阶段计数自洽**：六个阶段之和 = 可见任务总数，未闭环进度的分桶之和 = 未闭环总数；
3. **专项进展只算挂到专项上的任务**，且 `derive_status` 的派生状态（expired）优先于 DB 值；
4. **预警降权但口径不变**：`alert_brief.open` 与 `/home/overview` 的 `open_alert` 一致，
   且**不再返回长列表**（只有摘要 + 7 天趋势）；
5. **单块失败不拖垮整页**：某个分块抛异常时，接口仍 200，其它块正常返回。
"""
from __future__ import annotations

from datetime import date, timedelta

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"

ACTIVE = "pending_receive,received,assigned,processing,open,in_progress,pending"


def _create(ctx, who="alice", **payload):
    body = {"task_type": "ops", "title": "工作台重设计验证", "reporter_name": "张伟", "description": "问题"}
    tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _board(ctx, who="alice", scope="mine"):
    return api_ok(ctx.client().get(f"{BASE}/home/board", params={"scope": scope}, headers=ctx.headers(who)))


# ====================================================================== 1. 结构契约
def test_board_payload_shape(b3):
    """前端渲染依赖的结构必须齐全（缺块会整块空白，而不是报错）。"""
    d = _board(b3)
    for key in ("scope", "updated_at", "task_kpi", "funnel", "project_board", "alert_brief", "ops_aux"):
        assert key in d, f"缺少顶层字段 {key}"
    for key in ("todo", "overdue", "due_today", "p1_open", "pending_confirm", "week_closed", "rejected_waiting"):
        assert key in d["task_kpi"], f"task_kpi 缺少 {key}"
    # 漏斗阶段顺序必须与 7 态流程一致；第 13 轮在「处理中」之后、「待确认」之前插入「已挂起」
    # （挂起仍是未闭环，必须能在漏斗里看到，否则挂起的单会"从漏斗消失但 KPI 还算它"）
    assert [s["key"] for s in d["funnel"]["stages"]] == [
        "pending_receive",
        "received",
        "assigned",
        "processing",
        "suspended",
        "resolved",
        "closed",
    ], "漏斗阶段顺序必须与 7 态流程（含挂起）一致"
    assert {"dates", "counts"} <= set(d["alert_brief"]["trend"])
    assert {"active_projects", "active_tasks", "overdue", "expiring"} <= set(d["project_board"]["summary"])


def test_invalid_scope_rejected(b3):
    """scope 只接受 mine/team（防止拼错时静默返回错口径）。"""
    resp = b3.client().get(f"{BASE}/home/board", params={"scope": "everyone"}, headers=b3.headers("alice"))
    assert resp.status_code == 422


# ====================================================================== 2. KPI 与列表同口径
def test_task_kpi_matches_task_list(b3):
    """`task_kpi.todo` 必须与 `/tasks?mine=true&status=<未闭环>` 完全相同。"""
    for i in range(3):
        _create(b3, title=f"待办{i}")
    d = _board(b3)
    listed = api_ok(
        b3.client().get(
            f"{BASE}/tasks", params={"mine": "true", "status": ACTIVE, "page_size": 100}, headers=b3.headers("alice")
        )
    )
    assert d["task_kpi"]["todo"] == listed["total"], (
        f"工作台说 {d['task_kpi']['todo']} 个待办，任务列表有 {listed['total']} 条——与历史 bug 同型"
    )
    assert d["task_kpi"]["todo"] >= 3


def test_task_kpi_ignores_closed(b3):
    """已闭环任务不计入 todo（否则「待办」会越用越多）。"""
    task = _create(b3)
    before = _board(b3)["task_kpi"]["todo"]
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/submit", json={"summary": "已修复"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/confirm", json={"comment": "ok"}, headers=b3.headers("alice")))
    after = _board(b3)
    assert after["task_kpi"]["todo"] == before - 1, "确认关闭后待办数应减 1"
    assert after["task_kpi"]["week_closed"] >= 1, "刚关闭的任务要计入近 7 天关闭"


def test_p1_and_overdue_kpi(b3):
    """P1 与超期分别计数（两者可重叠，但各自都要能看到）。"""
    past = (date.today() - timedelta(days=2)).isoformat()
    _create(b3, title="P1急单", priority="P1", due_at=f"{past}T23:59:59")
    _create(b3, title="普通单", priority="P3")

    d = _board(b3)["task_kpi"]
    assert d["p1_open"] >= 1
    assert d["overdue"] >= 1, "截止日已过的未闭环任务必须计入超期"


# ====================================================================== 3. 漏斗自洽
def test_funnel_counts_are_consistent(b3):
    """阶段计数之和 = 可见任务总数；未闭环进度分桶之和 = 未闭环数。"""
    _create(b3, title="漏斗A")
    _create(b3, title="漏斗B", priority="P2")

    d = _board(b3)
    total_all = api_ok(
        b3.client().get(f"{BASE}/tasks", params={"mine": "true", "page_size": 100}, headers=b3.headers("alice"))
    )["total"]
    assert sum(s["count"] for s in d["funnel"]["stages"]) == total_all, "漏斗各阶段之和必须等于任务总数"
    assert sum(b["count"] for b in d["funnel"]["active_percent"]) == d["task_kpi"]["todo"], (
        "进度分桶之和必须等于未闭环任务数（否则分桶边界漏了某个区间）"
    )


def test_handle_hours_only_from_closed(b3):
    """平均处理时长只能来自己关闭的单；样本为 0 时必须返回 None 而不是 0.0。"""
    d = _board(b3, "bob")
    if d["funnel"]["handle_sample"] == 0:
        assert d["funnel"]["avg_handle_hours"] is None, "没有样本时必须是 None，不能给 0（前端会显示成「0 小时」）"


# ====================================================================== 4. 专项进展
def _make_project(ctx, name="进度专项", owner="admin", members=("alice",), **payload) -> dict:
    """建专项。

    **必须用 admin 建**：决策 D1（docs/20）规定专项操作码**不预设**给运维人员，
    `b3` 夹具里的 alice/bob 只有 operator 角色 → 没有 `proj.create`（403）。
    这与"专项进展看板要展示我参与的专项"并不矛盾：成员身份走 `project_member`，不靠权限码。
    """
    body = {"name": name, "description": "工作台专项进展用例", "owner_id": ctx.users[owner]["id"]}
    body.update(payload)
    p = api_ok(ctx.client().post(f"{BASE}/projects", json=body, headers=ctx.headers(owner)), 201)
    ids = [ctx.users[m]["id"] for m in members]
    if ids:
        api_ok(
            ctx.client().post(
                f"{BASE}/projects/{p['id']}/members",
                json={"user_ids": ids, "role": "member"},
                headers=ctx.headers(owner),
            )
        )
    return p


def test_project_board_only_counts_linked_tasks(b3):
    """专项进展只统计 `task.project_id` 指向该专项的任务，不把无关任务算进去。"""
    p = _make_project(b3, members=("alice",))
    pid = p["id"]
    # 一条挂在专项上的任务 + 一条无关任务
    linked = _create(b3, title="专项内任务", project_id=pid)
    _create(b3, title="专项外任务")
    assert linked["project_id"] == pid

    board = _board(b3, "alice")["project_board"]
    row = next((x for x in board["projects"] if x["id"] == pid), None)
    assert row is not None, "我参与的专项必须出现在进展看板里"
    assert row["task_total"] == 1, f"只应统计挂在该专项上的 1 条任务，实际 {row['task_total']}"
    assert row["progress"] == 0


def test_project_expired_is_derived(b3):
    """有期限且已过期的专项，状态必须是派生的 `expired`（DB 里的 active 不可信）。"""
    end = (date.today() - timedelta(days=1)).isoformat()
    # 不拉成员：过期专项是只读的，`POST members` 会被 422 PROJECT_EXPIRED 拦住（这是正确行为）
    p = _make_project(b3, name="过期专项", duration_type="fixed", end_at=end, members=())
    board = _board(b3, "admin", scope="team")["project_board"]
    row = next((x for x in board["projects"] if x["id"] == p["id"]), None)
    assert row is not None
    assert row["status"] == "expired"
    assert row["days_left"] is not None and row["days_left"] < 0


def test_project_archived_excluded(b3):
    """已归档专项不进进展看板（归档 = 只读留档，不占工作台位置）。"""
    p = _make_project(b3, name="归档专项")
    api_ok(b3.client().post(f"{BASE}/projects/{p['id']}/archive", json={"note": "验收完成"}, headers=b3.headers("admin")))
    board = _board(b3, "admin", scope="team")["project_board"]
    assert all(x["id"] != p["id"] for x in board["projects"])


def test_project_board_hides_others_projects(b3):
    """别人的专项不出现在我的进展里（数据范围）。"""
    p = _make_project(b3, name="鲍勃的专项", members=("bob",))
    board = _board(b3, "alice")["project_board"]
    assert all(x["id"] != p["id"] for x in board["projects"])


# ====================================================================== 5. 预警降权
def test_alert_brief_is_summary_only(b3):
    """预警只给摘要：不得返回明细列表（权重下放 ≠ 口径变化）。"""
    brief = _board(b3)["alert_brief"]
    assert set(brief) == {"open", "p1", "today_new", "ack_rate", "trend"}, f"alert_brief 字段应为摘要，实际 {set(brief)}"
    assert len(brief["trend"]["dates"]) == 7
    assert len(brief["trend"]["counts"]) == 7
    assert not any(isinstance(v, list) and v and isinstance(v[0], dict) for v in brief.values()), "摘要里不应有列表"


def test_alert_open_matches_overview(b3):
    """`alert_brief.open` 与 `/home/overview` 的 `open_alert` 同口径（两个入口不能各说各话）。"""
    ov = api_ok(b3.client().get(f"{BASE}/home/overview", headers=b3.headers("admin")))
    board = _board(b3, "admin", scope="team")
    assert board["alert_brief"]["open"] == ov["open_alert"]


# ====================================================================== 6. 降级
def test_block_failure_degrades_not_500(b3, monkeypatch):
    """某一块计算抛异常时，接口仍 200，其它块正常（工作台不能白屏）。"""
    from app.modules.dashboard import home_view

    def boom(*_a, **_kw):
        raise RuntimeError("模拟专项计算失败")

    monkeypatch.setattr(home_view, "_project_board", boom)
    d = _board(b3)
    assert d["project_board"]["projects"] == [], "失败块要退化成空结构"
    assert "task_kpi" in d and "funnel" in d, "其它块必须照常返回"


def test_team_scope_admin_sees_all(b3):
    """管理员 team 口径应覆盖别人的任务（与 mine 口径不同）。"""
    _create(b3, "bob", title="鲍勃的单")
    mine = _board(b3, "admin", scope="mine")["task_kpi"]["todo"]
    team = _board(b3, "admin", scope="team")["task_kpi"]["todo"]
    assert team >= mine
