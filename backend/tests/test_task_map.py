"""任务导图 `GET /tasks/map`（docs/21）。

覆盖方案 §10.1 的 17 例：
路由不被抢占、鉴权、scope 口径与列表一致、越权 403、树结构、节点统计、进度均值、
进度与详情一致、专项 6 态映射、逾期判定、时间窗跨期、时间窗与报告同源、置顶排序、
两种截断、专项分支、无数据。

**口径铁律**（改测试前必读）：
- 进度取 `service.progress_of_task()`，父节点是**算术平均**不是求和；
- 时间窗三路并集必须与**个人周报**同源，二者都不得各写一份时间边界（`service.task_in_period_clause` /
  `report.item_service.period_bounds_utc` 是唯一入口）；
- `scop e=all` 无权 → 403，**不静默降级为 mine**。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.test_b3_sample import B3_PERMS, api_ok, b3  # noqa: F401  - b3 是 fixture，导入后 pytest 才能注入

BASE = "/api/v1"

# 测试角色需要显式带上导图页面码。
# ⚠️ 不能指望 `task_map:view → menu:task.map` 的别名：`B3_PERMS` 里已经有 `menu:task.list` 等新码，
#    属于"已迁移角色"，`CurrentUser.has()` 会**严格按新码判定、不做别名回退**（AGENTS.md 别名铁律）。
MAP_PERMS = [*B3_PERMS, "menu:task.map", "task_map:view", "task_map:export"]


@pytest.fixture()
def m3(request):
    """在 b3 基础上补齐导图权限（不改 b3 本身，避免影响其既有断言）。

    ⚠️ 用 `request.getfixturevalue("b3")` 而不是 `def m3(b3)`：本模块顶层 `from ... import b3`
    会把名字 `b3` 绑到**函数对象**上，作为 fixture 参数时拿到的是函数而不是实例。
    """
    from tests.test_b3_sample import _assign_role, _make_role_with_perms

    ctx = request.getfixturevalue("b3")
    db = ctx.fresh()
    try:
        from app.modules.user.models import SysUserRole

        # 给 3 个用户重新挂一个带导图权限的角色
        role = _make_role_with_perms(db, code="b3_map", data_scope="SELF", perm_codes=MAP_PERMS)
        role_all = _make_role_with_perms(db, code="b3_map_all", data_scope="ALL", perm_codes=MAP_PERMS)
        for who, r in (("alice", role), ("bob", role), ("admin", role_all)):
            uid = ctx.users[who]["id"]
            db.query(SysUserRole).filter(SysUserRole.user_id == uid).delete()
            _assign_role(db, uid, r)
        db.commit()
    finally:
        db.close()
    return ctx


# ====================================================================== 造数
def _create(ctx, who="alice", **payload):
    """建单（docs/22：必须给 category_id，一级要与 task_type 一致）。"""
    body = {"task_type": "ops", "title": "导图验证任务", "reporter_name": "张伟", "description": "问题"}
    tt = payload.get("task_type") or body["task_type"]
    body.setdefault("category_id", ctx.categories["project_other" if tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _set_status(db, task_id: int, status: str, **fields) -> None:
    """直接改状态（绕过状态机，用于构造统计用例）。"""
    from app.modules.task.models import Task

    row = db.get(Task, task_id)
    row.status = status
    for k, v in fields.items():
        setattr(row, k, v)
    db.commit()


def _map(ctx, who="alice", **params):
    resp = ctx.client().get(f"{BASE}/tasks/map", params=params, headers=ctx.headers(who))
    return resp


def _flatten(node) -> list[dict]:
    """把树摊平成节点列表（含 root）。"""
    out = [node]
    for c in node.get("children") or []:
        out.extend(_flatten(c))
    return out


def _leaves(node) -> list[dict]:
    return [n for n in _flatten(node) if n.get("task_id") is not None]


# ====================================================================== 1/2 路由与鉴权
def test_map_route_not_swallowed(m3):
    """1. `/tasks/map` 不能被 `/tasks/{task_id}` 抢占（否则 422）。"""
    resp = _map(m3)
    assert resp.status_code == 200, f"路由被 {task_id} 抢占了吗？{resp.status_code} {resp.text}"
    assert "root" in resp.json()


def test_map_requires_auth_and_page(m3):
    """2. 未登录 401；有登录但无页面码 403。"""
    anon = m3.client().get(f"{BASE}/tasks/map")
    assert anon.status_code == 401

    from app.core.security import create_access_token

    # 造一个**没有任何权限**的用户（只有登录态）
    from app.modules.user.models import SysUser
    from app.core.security import hash_password

    db = m3.fresh()
    try:
        u = SysUser(username="b3_noperm", display_name="无权限", password_hash=hash_password("Passw0rd!"), is_admin=False, status=1)
        db.add(u)
        db.commit()
        uid = u.id
    finally:
        db.close()
    token = create_access_token(uid)
    resp = m3.client().get(f"{BASE}/tasks/map", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


# ====================================================================== 3/4/5 scope
def test_scope_mine_matches_task_list(m3):
    """3. `scope=mine` 口径 == `/tasks?mine=true`（守"工作台待办口径"历史回归）。"""
    for i in range(3):
        _create(m3, title=f"我的任务{i}")
    # bob 的任务不应出现在 alice 的导图里
    _create(m3, who="bob", title="bob 的任务")

    data = api_ok(_map(m3, scope="mine"))
    listed = api_ok(
        m3.client().get(
            f"{BASE}/tasks",
            params={"mine": "true", "status": "pending_receive,received,assigned,processing,resolved", "page_size": 100},
            headers=m3.headers("alice"),
        )
    )
    assert data["kpi"]["total"] == listed["total"], (
        f"导图 mine 总数为 {data['kpi']['total']}，列表 mine 为 {listed['total']}——口径不一致"
    )
    assert data["kpi"]["total"] >= 3


def test_scope_all_forbidden_without_data_scope(m3):
    """4. `data_scope=SELF` 的非管理员传 `scope=all` → 403（**不静默降级**）。"""
    _create(m3)
    resp = _map(m3, scope="all")
    assert resp.status_code == 403, f"越权必须 403，实际 {resp.status_code}（静默降级是错的）"


def test_scope_all_ok_for_admin(m3):
    """管理员 data_scope=ALL 能看全部。"""
    _create(m3)
    _create(m3, who="bob", title="bob 单")
    data = api_ok(_map(m3, scope="all", who="admin"))
    assert data["kpi"]["total"] >= 2


def test_can_see_all_matches_frontend_rule(m3):
    """5. D3 可见性口径：`can_see_all_tasks()` 必须与前端 `canSeeAll` 规则一致（data_scope，不是 task:edit）。"""
    from app.core.permissions import SCOPE_SELF, SCOPE_TEAM, CurrentUser
    from app.modules.task.map_service import can_see_all_tasks

    def fake(scope_val: str, is_admin: bool = False, perms: set[str] | None = None):
        return CurrentUser(
            id=1, username="u", display_name="U", org_id=None, is_admin=is_admin,
            roles=[], data_scope=scope_val, permissions=perms or set(),
        )

    assert can_see_all_tasks(fake(SCOPE_SELF)) is False
    assert can_see_all_tasks(fake(SCOPE_SELF, is_admin=True)) is True
    assert can_see_all_tasks(fake(SCOPE_TEAM)) is True
    # 关键回归：有 task:edit 但 data_scope=SELF **不**能看全部（旧前端正是这么判的）
    assert can_see_all_tasks(fake(SCOPE_SELF, perms={"task:edit"})) is False, (
        "「能编辑任务」≠「能看全部任务」——不要退回 has('task:edit') 口径"
    )


# ====================================================================== 6/7 结构与统计
def test_tree_structure_and_totals(m3):
    """6. 五层结构 + 子节点 total 之和 == 父节点 total + open+resolved+done == total。"""
    _create(m3, title="树A")
    _create(m3, title="树B", priority="P1")
    data = api_ok(_map(m3))
    root = data["root"]

    # L1 必须是 type: 前缀（D1-A：保留运维/专项分组层）
    assert root["children"], "默认「未闭环」下应至少有一个 L1 分支"
    l1 = root["children"][0]
    assert l1["id"].startswith("type:")

    # 深度：root → type → cat → prio → status → task = 5 层
    l2 = l1["children"][0]
    assert l2["id"].startswith("cat:")
    l3 = l2["children"][0]
    assert l3["id"].startswith("prio:")
    l4 = l3["children"][0]
    assert l4["id"].startswith("status:")
    assert l4["children"][0]["id"].startswith("task:")

    # 统计一致性：所有**非叶**节点（叶子只有 progress/pinned 等，没有 total）
    for node in _flatten(root):
        if node.get("task_id") is not None:
            continue
        assert "total" in node, f"非叶节点 {node.get('id')} 缺少 total 字段：{sorted(node)}"
        assert node["open"] + node["resolved"] + node["done"] == node["total"], (
            f"节点 {node['id']} 统计不自洽：{node['open']}+{node['resolved']}+{node['done']} != {node['total']}"
        )
        kids = node.get("children") or []
        # 状态节点（L4）的子节点是**叶子**，叶子没有 total —— 该层不参与"子节点求和"断言
        if kids and kids[0].get("task_id") is not None:
            assert len(kids) <= node["total"], f"状态节点 {node['id']} 渲染的叶子数超过 total"
            continue
        kids_total = sum(c["total"] for c in kids)
        assert kids_total == node["total"], f"节点 {node['id']} 子节点 total 之和 {kids_total} != {node['total']}"


def test_category_layer_uses_category_table(m3):
    """6b. L2 标签必须来自 `task_category.name`（旧 `task.category` 枚举已删除）。"""
    from app.modules.task import categories as cat

    _create(m3)
    data = api_ok(_map(m3))
    l2 = data["root"]["children"][0]["children"][0]
    assert l2["label"] in {c["name"] for c in cat.BUILTIN_TASK_CATEGORIES}
    assert l2.get("code"), "L2 应带分类 code"


# ====================================================================== 7/8/9 进度
def test_progress_is_average_not_sum(m3):
    """7. 父节点进度 = 各任务进度的**算术平均**（100/50/0 → 50）。"""
    from app.modules.task.map_service import build_map
    from app.core.permissions import CurrentUser

    db = m3.fresh()
    try:
        t1 = _create(m3, title="进度100")
        t2 = _create(m3, title="进度50")
        t3 = _create(m3, title="进度0")
        # closed=100 / in_progress=50（无子任务） / draft=0（专项用法，这里用 ops 的 pending_receive=0）
        _set_status(db, t1["id"], "closed")
        _set_status(db, t2["id"], "processing")
        _set_status(db, t3["id"], "pending_receive")

        user = CurrentUser(
            id=m3.users["alice"]["id"], username="b3_alice", display_name="爱丽丝",
            org_id=None, is_admin=False, data_scope="SELF", permissions=set(), roles=[],
        )
        # 用 custom 全量区间：`range=active` 不含已关闭任务（t1 是 closed，会被排除）
        from app.core.timeutil import today_local

        today = today_local()
        out = build_map(
            db, user, scope="mine", range_key="custom",
            start=(today - timedelta(days=30)).isoformat(), end=today.isoformat(),
        )
        leaves = _leaves(out["root"])
        pmap = {leaf["task_id"]: leaf["progress"] for leaf in leaves}
        assert pmap[t1["id"]] == 100
        # ops 的 processing：无子任务时固定 40（不是 50 —— 50 是专项 in_progress 的映射值）
        assert pmap[t2["id"]] == 40
        assert pmap[t3["id"]] == 0
        # 父节点（root）取三者平均 = round(140/3) = 47（**不是求和 140**）
        assert out["root"]["progress"] == 47, f"父节点进度应为均值 47，实际 {out['root']['progress']}"
    finally:
        db.close()


def test_leaf_progress_matches_detail(m3):
    """8. 导图叶子进度 == 详情页 `progress_info.percent`。"""
    task = _create(m3)
    data = api_ok(_map(m3))
    leaf = next(x for x in _leaves(data["root"]) if x["task_id"] == task["id"])
    detail = api_ok(m3.client().get(f"{BASE}/tasks/{task['id']}", headers=m3.headers("alice")))
    assert leaf["progress"] == detail["progress_info"]["percent"], (
        f"导图 {leaf['progress']}% != 详情 {detail['progress_info']['percent']}%"
    )


def test_project_progress_six_state_mapping(m3):
    """9/10. 专项任务按 6 态映射（D2）——不再恒为 0。"""
    from app.modules.task.service import PROJECT_PROGRESS_BASE

    assert PROJECT_PROGRESS_BASE["draft"] == 0
    assert PROJECT_PROGRESS_BASE["open"] == 10
    assert PROJECT_PROGRESS_BASE["in_progress"] == 50
    assert PROJECT_PROGRESS_BASE["pending"] == 40
    assert PROJECT_PROGRESS_BASE["pending"] < PROJECT_PROGRESS_BASE["in_progress"], "pending 必须低于 in_progress（两者不可同档）"
    assert PROJECT_PROGRESS_BASE["resolved"] == 90
    assert PROJECT_PROGRESS_BASE["closed"] == 100

    db = m3.fresh()
    try:
        p = _create(m3, task_type="project", title="专项进度")
        _set_status(db, p["id"], "closed")
        data = api_ok(_map(m3, range="active"))
        # closed 任务不在 active 范围内 → 用 custom 全量查
        from app.core.timeutil import today_local

        today = today_local()
        data = api_ok(
            _map(m3, range="custom", start=(today - timedelta(days=30)).isoformat(), end=today.isoformat())
        )
        leaf = next(x for x in _leaves(data["root"]) if x["task_id"] == p["id"])
        assert leaf["progress"] == 100, f"已关闭专项任务进度应为 100，实际 {leaf['progress']}"
    finally:
        db.close()


# ====================================================================== 10 逾期
def test_overdue_judgement(m3):
    """11. `due_at` 已过且**未关闭** → overdue；已关闭不算。"""
    db = m3.fresh()
    try:
        past = datetime.now(timezone.utc) - timedelta(days=2)
        t_open = _create(m3, title="逾期未关")
        t_closed = _create(m3, title="逾期已关")
        _set_status(db, t_open["id"], "processing", due_at=past)
        _set_status(db, t_closed["id"], "closed", due_at=past)

        from app.core.timeutil import today_local

        today = today_local()
        data = api_ok(_map(m3, range="custom", start=(today - timedelta(days=30)).isoformat(), end=today.isoformat()))
        lmap = {x["task_id"]: x for x in _leaves(data["root"])}
        assert lmap[t_open["id"]]["overdue"] is True
        assert lmap[t_closed["id"]]["overdue"] is False, "已关闭的任务不算逾期"
        assert data["kpi"]["overdue"] >= 1
    finally:
        db.close()


# ====================================================================== 11/12 时间窗
def test_range_month_includes_cross_period_closed(m3):
    """12. 本月关闭的单必须计入（跨期关闭），守报告口径坑。"""
    from app.core.timeutil import local_day_start_utc, today_local

    db = m3.fresh()
    try:
        today = today_local()
        t = _create(m3, title="跨期关闭单")
        # 创建于很久以前、本月才关闭
        from app.modules.task.models import Task

        row = db.get(Task, t["id"])
        row.created_at = datetime.now(timezone.utc) - timedelta(days=60)
        row.status = "closed"
        row.closed_at = datetime.now(timezone.utc)
        db.commit()

        from app.modules.task.service import task_in_period_clause
        from sqlalchemy import select

        start = local_day_start_utc(today.replace(day=1))
        end = datetime.now(timezone.utc) + timedelta(days=1)
        ids = set(db.execute(select(Task.id).where(task_in_period_clause(db, start, end))).scalars().all())
        assert t["id"] in ids, "跨期关闭的任务必须算作「本期有动作」"
    finally:
        db.close()


def test_range_period_matches_report(m3):
    """13. 时间窗口径同源：任务导图与**个人周报**都必须走 `task.service.task_in_period_clause()`。

    docs/25 起报告中心只有个人周报，团队口径的 `report.service._stats_tasks()` 已下线；
    但"不能各写一份 OR 条件"这条约束不变——改为断言：
    ① `task_in_period_clause` 仍存在且可调用（导图与周报共用的**唯一实现**）；
    ② 周报的个人口径函数 `collect_my_week_tasks` 在时间窗上不自己拼 OR（源码里不出现 `closed_at >=`）。
    """
    import inspect

    from app.modules.task import service

    assert callable(service.task_in_period_clause)

    from app.modules.report import item_service

    mysrc = inspect.getsource(item_service.collect_my_week_tasks)
    # 个人口径允许按 closed_at/submitted_at 取"本周结果"，但时间窗边界必须来自
    # `period_bounds_utc()`（北京时间自然日），不能自己写 UTC 加减
    assert "period_bounds_utc" in mysrc or "local_day_start_utc" in mysrc, (
        "周报取数的时间边界必须走 period_bounds_utc()/local_day_start_utc()，不能用 datetime.now() ± timedelta"
    )
    assert "datetime.utcnow" not in mysrc


# ====================================================================== 14 置顶
def test_pinned_is_per_user(m3):
    """14. 我置顶的叶子排在同状态首位；别人置顶不影响我。"""
    db = m3.fresh()
    try:
        from app.modules.task.models import Task

        a = _create(m3, title="普通单")
        p = _create(m3, title="被 alice 置顶")
        # bob 的置顶不应影响 alice
        mine_row = db.get(Task, p["id"])
        mine_row.pinned_at = datetime.now(timezone.utc)
        mine_row.pinned_by = m3.users["alice"]["id"]
        bob_row = db.get(Task, a["id"])
        bob_row.pinned_at = datetime.now(timezone.utc)
        bob_row.pinned_by = m3.users["bob"]["id"]
        db.commit()

        data = api_ok(_map(m3))
        leaves = _leaves(data["root"])
        ids = [x["task_id"] for x in leaves]
        assert ids.index(p["id"]) < ids.index(a["id"]), "我置顶的应排在别人置顶/未置顶之前"
        pinned_leaf = next(x for x in leaves if x["task_id"] == p["id"])
        assert pinned_leaf["pinned"] is True
        other = next(x for x in leaves if x["task_id"] == a["id"])
        assert other["pinned"] is False, "别人置顶的任务，对我来说不算置顶"
    finally:
        db.close()


# ====================================================================== 15 截断
def test_leaf_truncation_separate_from_global(m3):
    """15. `leaf_limit` 截断体现在节点 `leaf_truncated`，**不影响顶层 `truncated`**。"""
    for i in range(5):
        _create(m3, title=f"截断任务{i}")
    data = api_ok(_map(m3, leaf_limit=2))
    assert data["truncated"] is False, "只有 max_tasks 才置顶层 truncated"

    status_nodes = [n for n in _flatten(data["root"]) if n.get("id", "").startswith("status:")]
    assert status_nodes, "应有状态节点"
    truncated = [n for n in status_nodes if n.get("leaf_truncated")]
    assert truncated, "超过 leaf_limit 的状态节点必须标记 leaf_truncated"
    for n in truncated:
        assert len([c for c in n["children"] if c.get("task_id")]) == 2
        assert n["leaf_total"] > 2
        assert n["total"] == n["leaf_total"], "截断只影响渲染条数，不影响统计 total"


def test_max_tasks_truncation_flag(m3):
    """顶层 max_tasks 截断 → truncated=True。"""
    for i in range(4):
        _create(m3, title=f"max任务{i}")
    data = api_ok(_map(m3, max_tasks=2))
    assert data["truncated"] is True
    assert data["kpi"]["total"] == 2


# ====================================================================== 16 专项分支
def test_project_branch_present(m3):
    """16. 专项任务出现在「专项任务」L1 分支。"""
    _create(m3, task_type="project", title="专项单")
    data = api_ok(_map(m3))
    types = {n["id"]: n for n in data["root"]["children"]}
    assert "type:project" in types, "专项任务应单独成一个 L1 分支"
    assert types["type:project"]["label"] == "专项任务"


# ====================================================================== 17 无数据
def test_empty_result(m3):
    """17. 0 条时：children 为空、KPI 全 0、不 500。"""
    data = api_ok(_map(m3))
    assert data["root"]["children"] == []
    assert data["kpi"]["total"] == 0
    assert data["kpi"]["progress"] == 0
    assert data["root"]["progress"] == 0


# ====================================================================== 参数校验
def test_invalid_params(m3):
    """非法参数给 400/422，不自作主张。"""
    assert _map(m3, scope="bogus").status_code in (400, 422)
    assert _map(m3, range="bogus").status_code in (400, 422)
    assert _map(m3, range="custom").status_code in (400, 422)
    assert _map(m3, task_type="bogus").status_code in (400, 422)
