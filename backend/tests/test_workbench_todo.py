"""工作台「我的待办任务」口径回归（用户反馈：工作台不显示任务列表）。

历史缺陷（本轮修复）：
1. `datasets._ds_kpi` 计算 `todo_tasks` 时，非管理员只用 `owner_id = 我` 统计；而运维任务的责任人记在
   `received_by`，`owner_id` 大多为空 → 工作台卡片恒为 0，而「我的任务」列表却有数据；
2. `home_overview` 只返回 `my_open_tasks` 等少数字段，前端读的 `team_*` / `check_count_today` /
   `team_load` / `p1_open` 全部缺失 → 团队概览与提示条整块空白；
3. 「我的任务」列表默认只勾 4 个状态，口径与卡片不一致。

本文件守住三件事：**卡片数字 = 列表条数**、**团队 KPI 字段齐全**、**我的任务条件覆盖接收人/处理人/创建人/协作者**。
"""
from __future__ import annotations

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"
# 与前端 `TaskListView.vue` 默认 statusList 一致
FRONTEND_DEFAULT_STATUSES = "pending_receive,received,assigned,processing"


def _create(ctx, who="alice", **payload):
    body = {"task_type": "ops", "title": "待办口径任务", "reporter_name": "张伟", "description": "问题"}
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _overview(ctx, who="alice"):
    return api_ok(ctx.client().get(f"{BASE}/home/overview", headers=ctx.headers(who)))


def _list_mine_active(ctx, who="alice"):
    return api_ok(
        ctx.client().get(
            f"{BASE}/tasks",
            params={"page": 1, "page_size": 100, "mine": "true", "status": FRONTEND_DEFAULT_STATUSES},
            headers=ctx.headers(who),
        )
    )


# ====================================================================== 卡片 = 列表
def test_my_open_tasks_matches_mine_list(b3):
    """alice 建 3 条「由我负责」的运维任务 → 卡片数字与列表条数必须相等且为 3。"""
    for i in range(3):
        _create(b3, "alice", title=f"alice 的待办 {i}")

    ov = _overview(b3, "alice")
    rows = _list_mine_active(b3, "alice")
    assert ov["my_open_tasks"] == 3, ov
    assert rows["total"] == 3, rows
    assert ov["my_open_tasks"] == rows["total"]


def test_my_open_tasks_counts_received_by_not_owner(b3):
    """责任人记在 `received_by`：即使 `owner_id` 为空（运维任务常态），也必须计入。"""
    row = _create(b3, "alice", title="owner 为空")
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{row['id']}", headers=b3.headers("alice")))
    assert detail.get("owner_id") in (None, b3.users["alice"]["id"])
    assert _overview(b3, "alice")["my_open_tasks"] == 1


def test_my_open_tasks_ignores_other_peoples_tasks(b3):
    """bob 的任务不能算进 alice 的待办。"""
    _create(b3, "bob", title="bob 的任务")
    assert _overview(b3, "alice")["my_open_tasks"] == 0
    assert _overview(b3, "bob")["my_open_tasks"] == 1


def test_my_open_tasks_excludes_closed(b3):
    """闭环后待办数归零（避免卡片显示"永不减少的待办"）。"""
    row = _create(b3, "alice", title="要闭环的")
    # 接收 → 派发给自己 → 开始 → 提交 → 确认
    api_ok(b3.client().post(f"{BASE}/tasks/{row['id']}/assign", json={"assignee_id": b3.users["alice"]["id"]}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{row['id']}/start", json={}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{row['id']}/submit", json={"summary": "处理完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{row['id']}/confirm", json={}, headers=b3.headers("alice")))
    assert _overview(b3, "alice")["my_open_tasks"] == 0


def test_mine_condition_includes_collaborator(b3):
    """协作者也算「我的任务」：卡片与列表都要出现。"""
    _create(b3, "alice", title="带上 bob 协作", collaborator_ids=[b3.users["bob"]["id"]])
    ov = _overview(b3, "bob")
    rows = _list_mine_active(b3, "bob")
    assert ov["my_open_tasks"] == 1, ov
    assert rows["total"] == 1, rows


# ====================================================================== 字段齐全
def test_overview_exposes_workbench_fields(b3):
    """工作台模板读取的字段必须全部存在（缺字段 → 团队概览/提示条整块空白）。"""
    _create(b3, "alice", title="字段检查")
    ov = _overview(b3, "admin")
    required = [
        "resource_total",
        "my_resource_total",
        "today_alert",
        "open_alert",
        "check_success_rate",
        "check_count_today",
        "my_open_tasks",
        "my_overdue_tasks",
        "team_open_tasks",
        "team_overdue_tasks",
        "team_resource_total",
        "team_today_alert",
        "team_open_alert",
        "team_load",
        "p1_open",
        "check_failed_today",
        "stale_unknown",
        "state_dist",
        "updated_at",
    ]
    missing = [k for k in required if k not in ov]
    assert not missing, f"home/overview 缺少字段：{missing}"


def test_overview_my_todo_le_template_metrics(b3):
    """首页 KPI 不能被模板勾选项限制：模板没勾「我的待办」也要算出来。"""
    _create(b3, "alice", title="模板没勾这项")
    ov = _overview(b3, "alice")
    assert ov["my_open_tasks"] == 1


def test_team_load_lists_members_with_open_tasks(b3):
    """团队概览的人员负载：管理员能看到成员及其未闭环任务数。"""
    _create(b3, "alice", title="负载统计")
    ov = _overview(b3, "admin")
    assert ov["team_load"], "team_load 不应为空"
    by_name = {m["name"]: m for m in ov["team_load"]}
    assert by_name["爱丽丝"]["open"] >= 1
    assert ov["owner_count"] == len(ov["team_load"])
    assert ov["team_open_tasks"] >= 1
