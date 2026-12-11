"""任务看板 + 人员归属口径（docs/24，C 口径）回归测试。

**这一组用例的核心使命**：把 2026-12-12 用真实数据核对出来的结论**钉死**，防止后来的人
"顺手"把口径改回去（历史上三处 bug 都是这么来的）。

被锁死的结论
------------
1. **只按 `task.assignee_id` 统计会漏人**：一条任务拆成 3 步派给张三/王五/李四时，
   `assignee_id` 只有一个值（首个实施人），王五这类**只做中间步骤**的人会整个消失。
2. **`owner_id` 不能当"谁在干活"**：它建单后基本不变，运维任务普遍是"接收人建单、
   再拆步骤派给多人"，按它统计等于统计"谁建的单"。
3. **超期必须与未闭环同口径**：历史实现 `_team_load` 的 `open` 用三列 OR、`overdue` 只按
   `received_by`，会出现「超期 > 未闭环」。
4. **无主清单必须有**：待接收 / 已接收未拆步骤的单，两个口径都算不出人，
   实测占未闭环的一半以上；只给承办人矩阵会让组长以为"组里没人干活"。

夹具自造数据（不依赖开发库），用真服务函数建单/拆步骤，保证协作者、自动推进等副作用真实发生。
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.test_b3_sample import api_ok, b3  # noqa: F401 - fixture
from tests.test_b3_sample import B3_PERMS

pytestmark = pytest.mark.usefixtures("b3")

#: 任务看板页面 + 操作码（docs/24 §3.3）
BOARD_PERMS = ["menu:board.task", "task_board:view", "task_board:export"]


# ====================================================================== 辅助
def _role(db, *, code: str, scope: str, perms: list[str]) -> int:
    from tests.test_b3_sample import _make_role_with_perms

    return _make_role_with_perms(db, code=code, data_scope=scope, perm_codes=perms)


def _user(db, ctx, *, username: str, display_name: str, role_id: int) -> int:
    """建用户 + 分配角色 + 造 token（与 `b3` 夹具同一路径）。"""
    from tests.test_b3_sample import _assign_role, _make_user, _token_for

    uid = _make_user(db, username=username, display_name=display_name)
    _assign_role(db, uid, role_id)
    ctx.users[username] = {"id": uid, "token": _token_for(uid)}
    return uid


def _mk_users(db, n: int, prefix: str = "tb_m") -> list[int]:
    """建 n 个真实用户并返回 id。

    ⚠️ 不能用假 id：`create_subtask` 会 `_ensure_user` 校验实施人真实存在（正确行为，别改）。
    这些用户不挂角色，只作为「被指派的人」，权限判定不会被触发。
    """
    from tests.test_b3_sample import _make_user

    return [_make_user(db, username=f"{prefix}{i}", display_name=f"{prefix}{i}") for i in range(n)]


def _actor(uid: int, *, scope: str = "SELF", perms: set[str] | None = None, org_id: int | None = None):
    from app.core.permissions import CurrentUser

    return CurrentUser(
        id=uid, username=f"u{uid}", display_name=f"U{uid}", org_id=org_id,
        is_admin=False, roles=[], data_scope=scope, permissions=perms or {"task:create", "task:edit"},
    )


def _task(db, actor, title: str, *, category_id: int, due_days: float = 3, receive_by_self: bool = True):
    """建一张运维任务（走真实 `create_task`）。"""
    from app.core.timeutil import now_utc
    from app.modules.task import service as svc

    return svc.create_task(
        db, actor,
        title=title,
        category_id=category_id,
        reporter_name="反馈人",
        due_at=now_utc() + timedelta(days=due_days),
        receive_by_self=receive_by_self,
        description="问题描述",
    )


def _step(db, actor, task_id: int, title: str, assignees: list[int]):
    from app.modules.task import subtasks as sub

    return sub.create_subtask(db, actor, task_id, title=title, assignee_ids=assignees)


def _set_due(db, task, days: float) -> None:
    from app.core.timeutil import now_utc

    task.due_at = now_utc() + timedelta(days=days)
    db.flush()


def _hosts_of(db, task_id: int) -> list[int]:
    from app.modules.task.service import host_user_ids_of

    return host_user_ids_of(db, [task_id]).get(task_id) or []


def _only_assignee_hosts(db, task_ids: list[int]) -> dict[int, int]:
    """「只按 assignee_id 统计」的对照实现（用它证明 C 口径确实多算到了人）。"""
    from sqlalchemy import select

    from app.modules.task.models import Task

    out: dict[int, int] = {}
    for _tid, uid in db.execute(select(Task.id, Task.assignee_id).where(Task.id.in_(task_ids))).all():
        if uid:
            out[int(uid)] = out.get(int(uid), 0) + 1
    return out


# ====================================================================== ① 承办人
class TestHostClause:
    def test_middle_step_assignee_is_counted(self, b3):
        """**核心回归（王五场景）**：只做中间步骤的人必须被算作承办人。

        这是 docs/24 全部结论的起点 —— 按 `assignee_id` 统计时王五完全消失。
        """
        from app.modules.task.subtasks import _sync_main_assignees

        db = b3.db
        cat = b3.categories["ops_other"]
        zhang, wang, li = _mk_users(db, 3, "h1u")
        t = _task(db, _actor(zhang), "三步骤并行任务", category_id=cat)
        _step(db, _actor(zhang), t.id, "步骤一", [li])
        _step(db, _actor(zhang), t.id, "步骤二", [wang])   # 王五：只做中间步骤
        _step(db, _actor(zhang), t.id, "步骤三", [li])
        _sync_main_assignees(db, t)
        db.flush()

        assert wang in _hosts_of(db, t.id), "王五只做中间步骤，必须算承办人"
        # 对照：只按 assignee_id 统计根本看不到王五（这正是漏人的原因）
        assert t.assignee_id == li, "主任务 assignee_id 只留首个实施人"
        assert wang not in _only_assignee_hosts(db, [t.id]), "对照实现不包含王五（证明该口径会漏）"

    def test_multi_assignee_step_counts_everyone(self, b3):
        """一个步骤多个实施人：每人各算一次。"""
        db = b3.db
        cat = b3.categories["ops_other"]
        boss, u1, u2 = _mk_users(db, 3, "h2u")
        t = _task(db, _actor(boss), "多人协作", category_id=cat)
        _step(db, _actor(boss), t.id, "联合排查", [u1, u2])
        db.flush()
        assert set(_hosts_of(db, t.id)) == {u1, u2}

    def test_canceled_step_not_counted_done_step_counted(self, b3):
        """已取消步骤不算（这活不干了）；已完成步骤仍算（人还挂在单上推进）。"""
        from app.modules.task import subtasks as sub

        db = b3.db
        cat = b3.categories["ops_other"]
        boss, u1, u2 = _mk_users(db, 3, "h3u")
        t = _task(db, _actor(boss), "取消与完成", category_id=cat)
        s1 = _step(db, _actor(boss), t.id, "会被取消的步骤", [u1])
        s2 = _step(db, _actor(boss), t.id, "会完成的步骤", [u2])
        db.flush()
        sub.update_subtask(db, _actor(boss), t.id, s1["id"], status="canceled")
        sub.update_subtask(db, _actor(u2), t.id, s2["id"], status="doing")
        sub.update_subtask(db, _actor(u2), t.id, s2["id"], status="done")
        db.flush()

        hosts = _hosts_of(db, t.id)
        assert u1 not in hosts, "已取消步骤的实施人不应算承办人"
        assert u2 in hosts, "已完成步骤的实施人仍在推进这张单，要算"

    def test_no_step_falls_back_to_assignee(self, b3):
        """没有步骤（整单派发）时退化为 `assignee_id`。"""
        db = b3.db
        cat = b3.categories["ops_other"]
        boss, u1 = _mk_users(db, 2, "h4u")
        t = _task(db, _actor(boss), "整单派发", category_id=cat)
        t.assignee_id = u1
        db.flush()
        assert _hosts_of(db, t.id) == [u1]

    def test_all_steps_canceled_is_same_as_no_step(self, b3):
        """步骤全取消 = 视同没有步骤 → 退回 assignee_id（与派发闸门口径一致）。"""
        from app.modules.task import subtasks as sub

        db = b3.db
        cat = b3.categories["ops_other"]
        boss, u1, u2 = _mk_users(db, 3, "h5u")
        t = _task(db, _actor(boss), "步骤全取消", category_id=cat)
        s = _step(db, _actor(boss), t.id, "唯一步骤", [u1])
        db.flush()
        sub.update_subtask(db, _actor(boss), t.id, s["id"], status="canceled")
        t.assignee_id = u2
        db.flush()
        assert _hosts_of(db, t.id) == [u2], "全取消后应回落 assignee_id，而不是空"

    def test_host_clause_matches_host_map(self, b3):
        """SQL 口径（`task_host_clause`）与内存口径（`host_user_ids_of`）必须一致。

        两者分叉 = 看板与列表各说各话，正是本项目反复踩的坑，必须锁住。
        """
        from sqlalchemy import select

        from app.modules.task.models import Task
        from app.modules.task.service import task_host_clause

        db = b3.db
        cat = b3.categories["ops_other"]
        boss, u1, u2 = _mk_users(db, 3, "h6u")
        t1 = _task(db, _actor(boss), "多步骤", category_id=cat)
        _step(db, _actor(boss), t1.id, "步骤甲", [u1])
        _step(db, _actor(boss), t1.id, "步骤乙", [u2])
        t2 = _task(db, _actor(boss), "单步骤", category_id=cat)
        _step(db, _actor(boss), t2.id, "步骤甲", [u1])
        db.flush()

        for uid in (u1, u2, boss, 999999):
            via_sql = set(db.execute(select(Task.id).where(task_host_clause(db, uid))).scalars().all())
            via_map = {tid for tid in (t1.id, t2.id) if uid in _hosts_of(db, tid)}
            assert via_sql == via_map, f"用户 {uid} 两种口径不一致：sql={via_sql} map={via_map}"

    def test_unknown_role_rejected(self, b3):
        from app.core.errors import AppError
        from app.modules.task.service import task_person_clause

        with pytest.raises(AppError):
            task_person_clause(b3.db, 1, role="nobody")


# ====================================================================== ② 决策人
class TestDeciderClause:
    def test_receiver_is_decider(self, b3):
        """接收人即决策人（建单时勾了「由我负责」）。"""
        from sqlalchemy import select

        from app.modules.task.models import Task
        from app.modules.task.service import task_decider_clause

        db = b3.db
        cat = b3.categories["ops_other"]
        boss = _mk_users(db, 1, "d1u")[0]
        t = _task(db, _actor(boss), "有人接收", category_id=cat)
        db.flush()

        assert t.received_by == boss
        ids = set(db.execute(select(Task.id).where(task_decider_clause(boss))).scalars().all())
        assert t.id in ids

    def test_unreceived_falls_back_to_creator(self, b3):
        """待接收的单没有 received_by → 决策人退化为创建人（与 `_may_confirm` 兜底一致）。"""
        from app.modules.dashboard.task_board import build_task_board

        db = b3.db
        cat = b3.categories["ops_other"]
        boss = _mk_users(db, 1, "d2u")[0]
        t = _task(db, _actor(boss), "代录待认领", category_id=cat, receive_by_self=False)
        db.flush()
        assert t.received_by is None and t.created_by == boss

        out = build_task_board(db, _actor(boss, scope="ALL"), scope="team")
        rows = {r["user_id"]: r for r in out["decider_matrix"]}
        assert boss in rows, "未接收时创建人要作为决策人出现，否则这张单在两个矩阵里都消失"


# ====================================================================== ③ 无主清单
class TestOrphans:
    def test_unclaimed_and_no_step_are_listed(self, b3):
        """待接收 + 已接收未拆步骤：两个口径都算不出人，必须进无主清单。"""
        from app.modules.dashboard.task_board import build_task_board

        db = b3.db
        cat = b3.categories["ops_other"]
        boss = _mk_users(db, 1, "o1u")[0]
        unclaimed = _task(db, _actor(boss), "没人接", category_id=cat, receive_by_self=False)
        received = _task(db, _actor(boss), "接了没拆", category_id=cat)
        db.flush()

        out = build_task_board(db, _actor(boss, scope="ALL"), scope="team")
        ids_unclaimed = {x["task_id"] for x in out["orphans"]["unclaimed"]}
        ids_no_step = {x["task_id"] for x in out["orphans"]["received_no_steps"]}
        assert unclaimed.id in ids_unclaimed
        assert received.id in ids_no_step
        assert out["orphans"]["no_host_count"] == len(ids_unclaimed) + len(ids_no_step)

    def test_task_with_steps_not_in_orphans(self, b3):
        """拆了步骤的单不属于无主（有人接了活）。"""
        from app.modules.dashboard.task_board import build_task_board

        db = b3.db
        cat = b3.categories["ops_other"]
        boss, u1 = _mk_users(db, 2, "o2u")
        t = _task(db, _actor(boss), "拆过步骤", category_id=cat)
        _step(db, _actor(boss), t.id, "干活工作", [u1])
        db.flush()

        out = build_task_board(db, _actor(boss, scope="ALL"), scope="team")
        all_orphan_ids = {x["task_id"] for x in out["orphans"]["unclaimed"]} | {
            x["task_id"] for x in out["orphans"]["received_no_steps"]
        }
        assert t.id not in all_orphan_ids


# ====================================================================== ④ 看板接口
class TestTaskBoardApi:
    def _setup(self, b3):
        """建 leader（TEAM）+ 两个组员，挂在同一个组织下。"""
        from app.modules.user.models import SysOrganization, SysUser

        db = b3.db
        org = SysOrganization(name="看板测试组", parent_id=None, leader_id=None, sort=1)
        db.add(org)
        db.flush()
        leader_role = _role(db, code="tb_leader_role", scope="TEAM", perms=B3_PERMS + BOARD_PERMS)
        member_role = _role(db, code="tb_member_role", scope="SELF", perms=B3_PERMS)
        leader = _user(db, b3, username="tb_leader", display_name="组长", role_id=leader_role)
        a = _user(db, b3, username="tb_a", display_name="成员甲", role_id=member_role)
        b = _user(db, b3, username="tb_b", display_name="成员乙", role_id=member_role)
        for uid in (leader, a, b):
            db.get(SysUser, uid).org_id = org.id
        db.flush()
        return leader, a, b

    def test_route_not_hijacked_by_board_id(self, b3):
        """`/boards/task-board` 必须排在 `/boards/{board_id}` 之前，否则被当 id 解析 → 422。"""
        self._setup(b3)
        b3.db.commit()
        resp = b3.client().get(
            "/api/v1/boards/task-board", params={"scope": "team"}, headers=b3.headers("tb_leader")
        )
        api_ok(resp, 200)

    def test_operator_forbidden(self, b3):
        """运维人员（SELF）没有 `board.task` 页面码 → 403（不给入口）。"""
        self._setup(b3)
        b3.db.commit()
        resp = b3.client().get("/api/v1/boards/task-board", headers=b3.headers("tb_a"))
        assert resp.status_code == 403, resp.text

    def test_leader_sees_team_matrix(self, b3):
        """组长能看到**组员**的承办任务（含只做中间步骤的那个人）。"""
        leader, a, b = self._setup(b3)
        db = b3.db
        cat = b3.categories["ops_other"]
        t = _task(db, _actor(leader), "组内协作单", category_id=cat)
        _step(db, _actor(leader), t.id, "甲的任务", [a])
        _step(db, _actor(leader), t.id, "乙的任务", [b])
        db.commit()

        resp = b3.client().get(
            "/api/v1/boards/task-board", params={"scope": "team", "range": "month"},
            headers=b3.headers("tb_leader"),
        )
        data = api_ok(resp, 200)
        names = {row["user_id"]: row for row in data["host_matrix"]}
        assert a in names and b in names, f"两个组员都要出现在承办人矩阵：{names}"
        assert names[a]["doing"] == 1 and names[b]["doing"] == 1

    def test_scope_team_requires_team_scope(self, b3):
        """`scope=team` 但账号只有 SELF → 拒绝，**不静默降级成"只看自己"**。

        这里直接构造 CurrentUser 调服务层，绕开"给运维人员补授权"会触发
        `set_role_permissions` 的防锁死保护（那是权限功能的既有约束，与本用例无关）。
        """
        from app.core.errors import AppError
        from app.modules.dashboard.task_board import build_task_board
        from app.modules.task.map_service import can_see_all_tasks

        db = b3.db
        cat = b3.categories["ops_other"]
        boss, member = _mk_users(db, 2, "s1u")
        t = _task(db, _actor(boss), "组内单", category_id=cat)
        _step(db, _actor(boss), t.id, "干活工作", [member])
        db.flush()

        self_only = _actor(member, scope="SELF")
        assert can_see_all_tasks(self_only) is False
        with pytest.raises(AppError):
            build_task_board(db, self_only, scope="team")

        # 对照：同一份数据，有团队范围就能看到
        team_user = _actor(boss, scope="TEAM")
        out = build_task_board(db, team_user, scope="team")
        assert out["kpi"]["todo"] >= 1

    def test_kpi_overdue_never_exceeds_todo(self, b3):
        """KPI 自洽：超期 ⊆ 未闭环，且承办人分桶之和 == 超期数。"""
        leader, a, _b = self._setup(b3)
        db = b3.db
        cat = b3.categories["ops_other"]
        for i in range(3):
            t = _task(db, _actor(leader), f"普通单{i}", category_id=cat, due_days=5)
            _step(db, _actor(leader), t.id, "步骤甲", [a])
        late = _task(db, _actor(leader), "超期单", category_id=cat)
        _step(db, _actor(leader), late.id, "步骤甲", [a])
        _set_due(db, late, -2)
        db.commit()

        data = api_ok(
            b3.client().get(
                "/api/v1/boards/task-board", params={"scope": "team"}, headers=b3.headers("tb_leader")
            )
        )
        kpi = data["kpi"]
        assert kpi["overdue"] <= kpi["todo"]
        assert kpi["overdue"] == 1
        for row in data["host_matrix"]:
            buckets = row["overdue_1_3"] + row["overdue_4_7"] + row["overdue_gt_7"]
            assert buckets == row["overdue"], f"分桶之和应等于超期数：{row}"
            assert row["overdue"] <= row["doing"]

    def test_ontime_rate_null_when_no_sample(self, b3):
        """没有关闭样本时按期率是 None（不是 0%）。"""
        self._setup(b3)
        b3.db.commit()
        data = api_ok(
            b3.client().get(
                "/api/v1/boards/task-board", params={"scope": "team"}, headers=b3.headers("tb_leader")
            )
        )
        assert data["kpi"]["ontime_sample"] == 0
        assert data["kpi"]["ontime_rate"] is None

    def test_custom_range_requires_dates(self, b3):
        self._setup(b3)
        b3.db.commit()
        resp = b3.client().get(
            "/api/v1/boards/task-board", params={"scope": "team", "range": "custom"},
            headers=b3.headers("tb_leader"),
        )
        assert resp.status_code == 422

    def test_invalid_range_rejected(self, b3):
        self._setup(b3)
        b3.db.commit()
        resp = b3.client().get(
            "/api/v1/boards/task-board", params={"scope": "team", "range": "year"},
            headers=b3.headers("tb_leader"),
        )
        assert resp.status_code == 422


# ====================================================================== ⑤ 既有口径修复
class TestLegacyClauseFixes:
    def test_team_load_overdue_not_exceed_open(self, b3):
        """`_team_load`：超期必须 ≤ 未闭环（历史实现两列口径不同，会超）。"""
        from app.modules.dashboard.service import _team_load

        db = b3.db
        cat = b3.categories["ops_other"]
        boss, worker = _mk_users(db, 2, "l1u")
        for i in range(3):
            t = _task(db, _actor(boss), f"给B干的{i}", category_id=cat)
            _step(db, _actor(boss), t.id, "干活工作", [worker])
            _set_due(db, t, -1 - i)
        db.flush()

        rows = _team_load(db, _actor(1, scope="ALL"))
        by_id = {r["id"]: r for r in rows}
        for row in rows:
            assert row["overdue"] <= row["open"], f"超期不能大于未闭环：{row}"
        # 真正干活的人必须有数（历史实现里 worker 的 open 只按 received_by 算 → 0）
        assert worker in by_id and by_id[worker]["open"] >= 3
        assert by_id[worker]["overdue"] == 3

    def test_rank_tasks_counts_middle_step_people(self, b3, monkeypatch):
        """`rank.tasks` 面板：王五型选手必须上榜（历史按 owner_id 统计会漏）。

        ⚠️ 这里 stub 掉 `has_table`：它在 SQLite 内存库（`StaticPool`）上会因 `inspect()`
        另开连接而**清空整个内存库**，导致面板必然返回空表。这是测试基础设施的坑，
        与生产无关（生产是 MySQL 真表）。回归点在「归集口径」，stub 不影响该结论。
        """
        from datetime import date

        from app.modules.dashboard import datasets

        monkeypatch.setattr(datasets, "has_table", lambda *_a, **_k: True)

        db = b3.db
        cat = b3.categories["ops_other"]
        boss, u1, u2 = _mk_users(db, 3, "l2u")
        t = _task(db, _actor(boss), "多人单", category_id=cat)
        _step(db, _actor(boss), t.id, "步骤一", [u1])
        _step(db, _actor(boss), t.id, "步骤二", [u2])   # 中间步骤
        db.flush()

        out = datasets._ds_rank_tasks(
            db, _actor(1, scope="ALL"), {}, date.today() - timedelta(days=30), date.today()
        )
        ids = {row["user_id"] for row in out["rows"]}
        assert {u1, u2} <= ids, f"两个实施人都要上榜：{out['rows']}"
        # 只做 owner 的人（建单人）不应顶替真正干活的人
        assert boss not in ids
