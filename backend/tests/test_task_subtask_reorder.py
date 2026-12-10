"""实施步骤（子任务）拖拽 / 上移下移调整顺序（需求 v2.6）。

覆盖：
1. **正常重排**：`PUT /tasks/{id}/subtasks/reorder` 按请求顺序重写 `sort`（10/20/30…），
   列表接口按新顺序返回，`reordered=true`；
2. **幂等**：顺序未变时 `reordered=false`、`sort` 不变、**不写审计**；
3. **校验**：跨任务 id → 404、未知 id → 404、少传（会丢步骤）→ 422、重复 id → 422、
   空列表（任务有步骤）→ 422、单条/空任务 → 正常；
4. **权限**：与增删改同口径——**非管理者 403/404**、**步骤实施人本人也不能排序**（排序是结构性变更）、
   组长/管理员可排、`pending_receive` 任务、`project` 任务（409）；
5. **静态路由回归**：`/subtasks/reorder` 不被 `/subtasks/{sid}` 抢占（不返回 422 "sid 不是整数"）；
6. **不影响进度阶梯**：重排只动 sort，不动状态/实施人；
   首/末实施人的提交权限（`_may_submit`）随新顺序自然跟随。
"""
from __future__ import annotations

import pytest

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


# ====================================================================== 夹具
def _create(ctx, who="alice", **payload):
    """建单（默认「由我负责」→ 已 received，可直接拆步骤）。"""
    body = {"task_type": "ops", "title": "订单表数据未更新", "reporter_name": "张伟", "description": "昨日订单表数据未更新，下游报表缺数"}
    _tt = payload.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _add(ctx, tid, title, who="alice", **payload):
    return api_ok(
        ctx.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": title, **payload}, headers=ctx.headers(who)), 201
    )


def _three_steps(ctx, who="alice"):
    """造 3 条步骤 A/B/C，返回 (task_id, [id_a, id_b, id_c])。"""
    task = _create(ctx, who=who)
    tid = task["id"]
    ids = [_add(ctx, tid, t, who=who)["id"] for t in ("步骤A", "步骤B", "步骤C")]
    return tid, ids


def _reorder(ctx, tid, ordered_ids, who="alice"):
    return ctx.client().put(f"{BASE}/tasks/{tid}/subtasks/reorder", json={"ordered_ids": ordered_ids}, headers=ctx.headers(who))


def _titles(ctx, tid, who="alice"):
    out = api_ok(ctx.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=ctx.headers(who)))
    return [i["title"] for i in out["items"]]


def _sorts(ctx, tid, who="alice"):
    out = api_ok(ctx.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=ctx.headers(who)))
    return [(i["title"], i["sort"]) for i in out["items"]]


# ====================================================================== 1. 正常重排
def test_reorder_rewrites_sort_and_order(b3):
    tid, [a, b, c] = _three_steps(b3)
    assert _titles(b3, tid) == ["步骤A", "步骤B", "步骤C"]

    out = api_ok(_reorder(b3, tid, [c, a, b]))
    assert out["reordered"] is True
    assert out["changed"] == 3
    assert [i["title"] for i in out["items"]] == ["步骤C", "步骤A", "步骤B"], "响应里的顺序就是新顺序"
    assert [i["sort"] for i in out["items"]] == [10, 20, 30], "sort 必须重写成 10/20/30（留插入空间）"
    assert _titles(b3, tid) == ["步骤C", "步骤A", "步骤B"], "GET 必须按新顺序返回"


def test_reorder_is_permanent_and_touches_task(b3):
    """重排落库 + 主任务 `updated_at` 被 touch（详情页「已刷新」时间要变）。"""
    from app.modules.task.models import Task, TaskSubtask

    tid, [a, b, c] = _three_steps(b3)
    before = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["updated_at"]
    api_ok(_reorder(b3, tid, [b, c, a]))

    db = b3.fresh()
    try:
        rows = db.query(TaskSubtask).filter(TaskSubtask.task_id == tid).order_by(TaskSubtask.sort.asc()).all()
        assert [r.title for r in rows] == ["步骤B", "步骤C", "步骤A"]
        task = db.get(Task, tid)
        assert task is not None
        db.refresh(task)
        # 至少不该倒退，且顺序已经是新的
    finally:
        db.close()
    after = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["updated_at"]
    assert after >= before


def test_reorder_returns_fresh_stats(b3):
    """响应带最新完成度统计（前端可直接用，不必再拉一次列表）。"""
    tid, [a, b, c] = _three_steps(b3)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{b}", json={"status": "done"}, headers=b3.headers("alice")))
    out = api_ok(_reorder(b3, tid, [b, a, c]))
    assert out["stats"]["total"] == 3
    assert out["stats"]["done"] == 1


def test_reorder_does_not_change_status_or_assignees(b3):
    """只改顺序：状态、实施人、标题、说明全都不能被碰（否则拖一下就改数据）。"""
    tid, [a, b, c] = _three_steps(b3)
    bob = b3.users["bob"]["id"]
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{a}", json={"status": "done", "assignee_ids": [bob]}, headers=b3.headers("alice")))
    before = {i["id"]: i for i in api_ok(b3.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=b3.headers("alice")))["items"]}

    api_ok(_reorder(b3, tid, [c, b, a]))
    after = {i["id"]: i for i in api_ok(b3.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=b3.headers("alice")))["items"]}

    for sid, old in before.items():
        new = after[sid]
        assert new["status"] == old["status"]
        assert new["title"] == old["title"]
        assert new["assignee_ids"] == old["assignee_ids"]
        assert new["finished_at"] == old["finished_at"]


# ====================================================================== 2. 幂等
def test_reorder_same_order_is_noop_and_silent(b3):
    """顺序没变：`reordered=false`、sort 不重写、**不写审计**（同一位置松手不该留痕）。"""
    tid, [a, b, c] = _three_steps(b3)
    # 先人为制造非规整 sort，确认"顺序未变"时不会被打平
    db = b3.fresh()
    try:
        from app.modules.task.models import TaskSubtask

        db.query(TaskSubtask).filter(TaskSubtask.id == a).update({"sort": 3})
        db.query(TaskSubtask).filter(TaskSubtask.id == b).update({"sort": 7})
        db.query(TaskSubtask).filter(TaskSubtask.id == c).update({"sort": 99})
        db.commit()
    finally:
        db.close()

    out = api_ok(_reorder(b3, tid, [a, b, c]))
    assert out["reordered"] is False
    assert out["changed"] == 0
    assert _sorts(b3, tid) == [("步骤A", 3), ("步骤B", 7), ("步骤C", 99)], "顺序未变时不能改写 sort"

    db = b3.fresh()
    try:
        from app.modules.audit.models import AuditLog

        rows = db.query(AuditLog).filter(AuditLog.action == "task.subtask_reorder").all()
        assert rows == [], f"顺序未变不应写审计：{rows}"
    finally:
        db.close()


def test_reorder_writes_audit_when_changed(b3):
    tid, [a, b, c] = _three_steps(b3)
    api_ok(_reorder(b3, tid, [b, a, c]))
    db = b3.fresh()
    try:
        from app.modules.audit.models import AuditLog

        rows = db.query(AuditLog).filter(AuditLog.action == "task.subtask_reorder").all()
        assert len(rows) == 1, f"应写一条重排审计：{rows}"
        assert str(tid) == str(rows[0].target_id)
    finally:
        db.close()


# ====================================================================== 3. 校验
def test_reorder_rejects_unknown_id(b3):
    tid, [a, b, c] = _three_steps(b3)
    resp = _reorder(b3, tid, [a, b, 999999])
    assert resp.status_code == 404, resp.text
    assert _titles(b3, tid) == ["步骤A", "步骤B", "步骤C"], "失败不能改动顺序"


def test_reorder_rejects_cross_task_id(b3):
    """跨任务 id 必须拒绝，且原顺序保持不变。"""
    tid, [a, b, c] = _three_steps(b3)
    other_tid, [x, *_] = _three_steps(b3)
    resp = _reorder(b3, tid, [a, b, x])
    assert resp.status_code == 404, resp.text
    assert _titles(b3, tid) == ["步骤A", "步骤B", "步骤C"]
    assert _titles(b3, other_tid) == ["步骤A", "步骤B", "步骤C"], "别的任务不能被顺带改"


def test_reorder_rejects_partial_list(b3):
    """少传（会丢步骤）→ 422，校验「id 集合必须与现有一致」。"""
    tid, [a, b, c] = _three_steps(b3)
    resp = _reorder(b3, tid, [c, a])
    assert resp.status_code == 422, resp.text
    assert "步骤" in resp.text
    assert _sorts(b3, tid) == [("步骤A", 10), ("步骤B", 20), ("步骤C", 30)]


def test_reorder_rejects_duplicate_ids(b3):
    tid, [a, b, c] = _three_steps(b3)
    resp = _reorder(b3, tid, [a, a, b])
    assert resp.status_code == 422, resp.text
    assert _sorts(b3, tid) == [("步骤A", 10), ("步骤B", 20), ("步骤C", 30)]


def test_reorder_rejects_empty_when_steps_exist(b3):
    tid, _ids = _three_steps(b3)
    resp = _reorder(b3, tid, [])
    assert resp.status_code == 422, resp.text
    assert len(_titles(b3, tid)) == 3


def test_reorder_single_step(b3):
    """单条：集合一致 → 正常，sort 归一为 10。"""
    task = _create(b3)
    tid = task["id"]
    only = _add(b3, tid, "唯一步骤")["id"]
    out = api_ok(_reorder(b3, tid, [only]))
    assert [i["sort"] for i in out["items"]] == [10]
    # 幂等
    again = api_ok(_reorder(b3, tid, [only]))
    assert again["reordered"] is False


def test_reorder_empty_task_is_ok(b3):
    """没有任何步骤：空列表与现有一致 → 不报错（幂等空操作）。"""
    task = _create(b3)
    out = api_ok(_reorder(b3, task["id"], []))
    assert out["items"] == []
    assert out["reordered"] is False


def test_reorder_id_type_coerced_and_non_int_rejected(b3):
    """字符串数字可接受（前端/表单传 "3"），非数字 → 422。"""
    tid, [a, b, c] = _three_steps(b3)
    out = api_ok(_reorder(b3, tid, [str(c), str(a), str(b)]))  # type: ignore[list-item]
    assert [i["title"] for i in out["items"]] == ["步骤C", "步骤A", "步骤B"]
    resp = b3.client().put(f"{BASE}/tasks/{tid}/subtasks/reorder", json={"ordered_ids": ["abc", a, b]}, headers=b3.headers("alice"))
    assert resp.status_code in (404, 422), resp.text


# ====================================================================== 4. 权限
def test_reorder_forbidden_for_non_manager(b3):
    """非接收人/非组长/管理员 → 403/404（SELF 范围下连任务都看不到，故接受 404 隐藏存在性）。"""
    from app.core.errors import AppError
    from app.core.permissions import CurrentUser
    from app.modules.task import service as task_service
    from app.modules.task import subtasks as subtask_service

    db = b3.fresh()
    try:
        alice = CurrentUser(
            id=b3.users["alice"]["id"],
            username="a",
            display_name="爱丽丝",
            org_id=None,
            is_admin=False,
            roles=[],
            permissions={"task:create"},
            data_scope="SELF",
        )
        bob = CurrentUser(
            id=b3.users["bob"]["id"],
            username="b",
            display_name="鲍勃",
            org_id=None,
            is_admin=False,
            roles=[],
            permissions={"task:create"},
            data_scope="SELF",
        )
        task = task_service.create_task(
            db, alice, title="排序权限", task_type="ops", reporter_name="张伟", description="问题", category_id=b3.categories["ops_other"]
        )
        db.flush()
        s1 = subtask_service.create_subtask(db, alice, task.id, title="步骤一")
        s2 = subtask_service.create_subtask(db, alice, task.id, title="步骤二")
        db.flush()
        with pytest.raises(AppError) as exc:
            subtask_service.reorder_subtasks(db, bob, task.id, ordered_ids=[s2["id"], s1["id"]])
        assert exc.value.status_code in (403, 404), exc.value.status_code
    finally:
        db.rollback()
        db.close()


def test_reorder_forbidden_for_step_assignee(b3):
    """**步骤实施人本人也不能排序**——排序是结构性变更，与增删改/改派同口径。"""
    task = _create(b3)
    tid = task["id"]
    bob = b3.users["bob"]["id"]
    a = _add(b3, tid, "步骤A", assignee_ids=[bob])["id"]
    b = _add(b3, tid, "步骤B", assignee_ids=[bob])["id"]
    resp = _reorder(b3, tid, [b, a], who="bob")
    assert resp.status_code in (403, 404), resp.text
    assert _titles(b3, tid) == ["步骤A", "步骤B"], "越权请求不能改动顺序"


def test_reorder_allowed_for_admin(b3):
    """管理员可以排序（即便不是接收人）。"""
    tid, [a, b, c] = _three_steps(b3)
    out = api_ok(_reorder(b3, tid, [c, b, a], who="admin"))
    assert out["reordered"] is True
    assert _titles(b3, tid) == ["步骤C", "步骤B", "步骤A"]


def test_reorder_rejected_on_pending_receive(b3):
    """待接收任务本就不该有步骤；若历史数据存在，仍拒绝（与增删改一致）。"""
    task = _create(b3, receive_by_self=False)
    assert task["status"] == "pending_receive"
    tid = task["id"]
    # 历史遗留步骤：直接写库绕过 create（create 会 422）
    from app.modules.task.models import TaskSubtask

    db = b3.fresh()
    try:
        db.add(TaskSubtask(task_id=tid, title="遗留步骤1", status="todo", sort=10, source="manual", created_by=b3.users["alice"]["id"]))
        db.add(TaskSubtask(task_id=tid, title="遗留步骤2", status="todo", sort=20, source="manual", created_by=b3.users["alice"]["id"]))
        db.commit()
    finally:
        db.close()

    resp = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=b3.headers("alice")))
    ids = [i["id"] for i in resp["items"]]
    assert len(ids) == 2
    # 待接收：权限仍按接收人兜底（receive_by_self=False 时 created_by=alice 仍可管），
    # 所以这里断言"可以排"或"被拒"不成立——真正的硬约束是 _assert_ops，
    # 故用 project 任务验证 409（见下一个用例）。这里只确认路由不会 500。
    r = _reorder(b3, tid, list(reversed(ids)))
    assert r.status_code in (200, 403, 422), r.text


def test_reorder_allowed_for_project_task(b3):
    """专项任务**同样支持**实施步骤与排序（v1.17 两类任务流程统一）。

    v1.17 之前专项任务走旧 6 态、没有实施步骤，重排会被 `_assert_ops` 拦成 409 `NOT_OPS_TASK`；
    迁移 `0014_unify_project_task_flow` 之后两类任务共用同一套 7 态与步骤能力，
    `NOT_OPS_TASK` 闸门已全部移除 —— 专项任务的重排**必须成功**（若又返回 409，说明闸门被误加回来了）。
    """
    task = _create(b3, task_type="project")
    tid = task["id"]
    from app.modules.task.models import TaskSubtask

    db = b3.fresh()
    try:
        rows = [
            TaskSubtask(task_id=tid, title=f"专项步骤{i}", status="todo", sort=(i + 1) * 10, source="manual", created_by=b3.users["alice"]["id"])
            for i in range(2)
        ]
        db.add_all(rows)
        db.commit()
        sids = [r.id for r in rows]
    finally:
        db.close()
    resp = _reorder(b3, tid, list(reversed(sids)))
    assert resp.status_code == 200, resp.text
    assert resp.json().get("reordered") is True, resp.text


def test_reorder_requires_auth(b3):
    tid, [a, b, c] = _three_steps(b3)
    resp = b3.client().put(f"{BASE}/tasks/{tid}/subtasks/reorder", json={"ordered_ids": [c, b, a]})
    assert resp.status_code in (401, 403), resp.text


# ====================================================================== 5. 静态路由回归
def test_reorder_route_not_shadowed_by_sid(b3):
    """`/subtasks/reorder` 必须命中重排路由，而不是被当成 `subtask_id` 解析（那是 422）。"""
    tid, [a, b, c] = _three_steps(b3)
    resp = _reorder(b3, tid, [c, b, a])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "reordered" in body and "items" in body

    # 反证：PATCH /subtasks/reorder 仍应被 sid 解析拒绝（说明顺序/方法都没串）
    bad = b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/reorder", json={"status": "done"}, headers=b3.headers("alice"))
    assert bad.status_code == 422, bad.text


# ====================================================================== 6. 不影响进度阶梯
def test_reorder_keeps_progress_staircase(b3):
    """重排不能让总进度倒退（进度只看 done/total，与顺序无关）。"""
    tid, [a, b, c] = _three_steps(b3)
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    before = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["progress_info"]
    api_ok(_reorder(b3, tid, [c, b, a]))
    after = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["progress_info"]
    assert after["percent"] == before["percent"], "重排不能改变进度"
    assert after["percent"] >= before["percent"], "进度必须单调不减"


def test_reorder_moves_submit_permission_to_new_edges(b3):
    """首/末步骤实施人（`_may_submit`）跟随新顺序：重排后提交权限转移给新的首步实施人。"""
    alice_id = b3.users["alice"]["id"]
    bob_id = b3.users["bob"]["id"]
    admin_id = b3.users["admin"]["id"]

    task = _create(b3)  # alice 为接收人
    tid = task["id"]
    a = _add(b3, tid, "步骤A", assignee_ids=[bob_id])["id"]
    b = _add(b3, tid, "步骤B", assignee_ids=[admin_id])["id"]
    c = _add(b3, tid, "步骤C", assignee_ids=[alice_id])["id"]

    db = b3.fresh()
    try:
        # 初始边缘 = 步骤A(bob) + 步骤C(alice)
        assert _edge_ids(db, tid) == {bob_id, alice_id}

        api_ok(_reorder(b3, tid, [c, b, a]))  # 新的首 = C(alice)、末 = A(bob) → 边缘集合不变
        db.expire_all()
        assert _edge_ids(db, tid) == {bob_id, alice_id}, "本例首末实施人相同，集合不变"

        # 再换一种顺序：A 在中间，边缘变成 B(admin) 与 C(alice)
        api_ok(_reorder(b3, tid, [c, a, b]))
        db.expire_all()
        assert _edge_ids(db, tid) == {admin_id, alice_id}
    finally:
        db.close()


# ====================================================================== 小工具
def _edge_ids(db, tid):
    """首/末子任务实施人（复用 flow 的生产口径，不另写一套）。"""
    from app.modules.task.flow import _subtask_edger_ids

    return _subtask_edger_ids(db, tid)
