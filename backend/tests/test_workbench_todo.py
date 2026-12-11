"""工作台「我的待办任务」必须能看到运维任务（docs/19 v1.3 回归）。

**踩坑**：工作台前端请求 `/tasks?mine=true&status=open,in_progress,pending`，
这三个是**专项任务旧 6 态**；运维任务是 7 态（`pending_receive/received/assigned/processing`），
所以过滤结果恒为空 → 「我的待办任务」永远显示"暂无"。

本文件锁住两件事：
1. `TASK_STATUS_ACTIVE` 必须包含全部运维任务未闭环态（不要漏掉 7 态里的任何一个）；
2. 用「未闭环全集」查 `/tasks?mine=true` 能查到任务，且条数与 `/home/overview` 的 `my_open_tasks` 一致。
"""
from __future__ import annotations

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def test_active_statuses_cover_all_ops_states():
    """未闭环口径必须覆盖 7 态里的前 4 个（待接收/已接收/已派发/处理中）+ 旧 3 态。"""
    from app.modules.task.models import OPS_STATUSES, TASK_STATUS_ACTIVE

    active = set(TASK_STATUS_ACTIVE)
    for s in ("pending_receive", "received", "assigned", "processing"):
        assert s in active, f"{s} 必须属于未闭环（否则工作台/看板看不到它）"
    assert "resolved" not in active, "resolved 算已处理完，不计入未闭环"
    assert "closed" not in active
    assert set(OPS_STATUSES) - {"resolved", "closed"} <= active


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "工作台待办验证", "reporter_name": "张伟", "description": "问题"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def test_workbench_todo_sees_ops_tasks(b3):
    """核心回归：用未闭环全集查 mine=true 必须看到运维任务（旧口径为 0 条）。"""
    task = _create(b3)  # 默认 received
    active = "pending_receive,received,assigned,processing,resolved,open,in_progress,pending"

    # 旧口径（专项旧态）→ 运维任务查不到
    old = api_ok(b3.client().get(f"{BASE}/tasks", params={"mine": "true", "status": "open,in_progress,pending"}, headers=b3.headers("alice")))
    assert old["total"] == 0, "旧口径本就应该查不到运维任务（这正是当初的 bug 成因）"

    # 新口径 → 能查到
    new = api_ok(b3.client().get(f"{BASE}/tasks", params={"mine": "true", "status": active}, headers=b3.headers("alice")))
    assert any(i["id"] == task["id"] for i in new["items"]), "未闭环口径必须能看到该运维任务"


def test_workbench_kpi_matches_list_count(b3):
    """`/home/overview` 的 my_open_tasks 必须与 `/tasks?mine=true&status=<未闭环>` 条数一致。"""
    active = "pending_receive,received,assigned,processing,resolved,open,in_progress,pending"
    for i in range(3):
        _create(b3, title=f"待办任务{i}")

    ov = api_ok(b3.client().get(f"{BASE}/home/overview", headers=b3.headers("alice")))
    listed = api_ok(b3.client().get(f"{BASE}/tasks", params={"mine": "true", "status": active, "page_size": 100}, headers=b3.headers("alice")))
    assert ov["my_open_tasks"] == listed["total"], (
        f"KPI 说 {ov['my_open_tasks']} 个待办，列表却有 {listed['total']} 条——口径不一致"
    )
    assert ov["my_open_tasks"] >= 3


def test_resolved_counted_in_default_todo(b3):
    """「待确认」也算待办：默认列表要能看到 resolved 任务（等接收人确认/打回）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/submit", json={"summary": "已修复"}, headers=b3.headers("alice")))

    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["status"] == "resolved"

    # 前端默认筛选 = 未闭环 + resolved
    active = "pending_receive,received,assigned,processing,resolved,open,in_progress,pending"
    listed = api_ok(b3.client().get(f"{BASE}/tasks", params={"mine": "true", "status": active}, headers=b3.headers("alice")))
    assert any(i["id"] == tid for i in listed["items"]), "待确认任务必须出现在默认列表里"


def test_team_load_has_alignment_columns(b3):
    """团队概览「人员负载」表格的列（负责资源 / 进行中 / 超期 / 本周完成）必须都有值。

    历史问题：`team_load` 只返回 `{id,name,open,overdue}`，「负责资源」「本周完成」整列空白；
    且 `team_user_ids()` 对管理员返回 None 时被 `or [user.id]` 误缩成"只有自己"，一列只出现一个人。

    ⚠️ docs/24 §3（C 口径）后，列含义被拆开：
    - `open` = **承办中**（步骤实施人；无步骤时 assignee_id）——「他实际在干的活」；
    - `deciding` = **决策中**（接收人/创建人）——「要他拍板/确认的单」；
    - `unclosed` = 两者并集 ——「落在他身上的单」。
    本用例建的单是「爱丽丝自己建、没拆步骤」，所以她**没有承办任务**（open=0）但有决策任务；
    因此断言要看 `unclosed`（这正是当初要保证的「这一行有数」），而不是 `open`。
    """
    _create(b3, "alice")

    ov = api_ok(b3.client().get(f"{BASE}/home/overview", headers=b3.headers("admin")))
    load = ov.get("team_load") or []
    assert load, "team_load 不能为空"
    for m in load:
        assert {"id", "name", "resources", "open", "overdue", "deciding", "unclosed", "week_done"} <= set(m), m
        assert m["overdue"] <= m["open"], f"超期不能大于承办中：{m}"
    names = {m["name"] for m in load}
    assert {"管理员", "爱丽丝", "鲍勃"} <= names, f"管理员应看到全部成员，实际 {names}"
    alice = next(m for m in load if m["name"] == "爱丽丝")
    assert alice["unclosed"] >= 1, "爱丽丝是创建人/接收人，这张单要算在她身上"
    assert alice["deciding"] >= 1


def test_home_overview_exposes_workbench_fields(b3):
    """工作台模板读取的字段必须全部存在（缺字段 → 团队概览/提示条整块空白或列错位）。"""
    _create(b3, "alice")
    ov = api_ok(b3.client().get(f"{BASE}/home/overview", headers=b3.headers("admin")))
    for key in (
        "my_open_tasks",
        "my_overdue_tasks",
        "team_open_tasks",
        "team_overdue_tasks",
        "check_count_today",
        "team_load",
        "p1_open",
        "check_failed_today",
        "stale_unknown",
    ):
        assert key in ov, f"home/overview 缺少字段 {key}"
