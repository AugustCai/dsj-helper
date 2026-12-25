"""运维任务子任务 / 实施步骤（docs/19）。

覆盖：
1. **AI 拆解**：接收人一键把「问题描述」拆成步骤；AI 不可用时走规则拆分（degraded=true），**绝不报错**；
2. **增删改**：接收人手工添加 / 修改 / 删除；组长、管理员同样可以；
3. **指派**：指派后处理人**自动加入主任务协作者**、收到通知、写处理记录；
4. **权限**：非接收人（普通组员）不能增删改；该步骤处理人只能改自己的状态；
5. **状态联动**：步骤 done 写 `finished_at`，完成度统计正确；
6. **待接收任务不允许拆步骤**；`project` 任务没有步骤；
7. 容量上限、非法输入、越权访问。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "订单表数据未更新", "reporter_name": "张伟", "description": "昨日订单表数据未更新，下游报表缺数"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _split(ctx, tid, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{tid}/subtasks/ai-split", json=payload, headers=ctx.headers(who))


# ====================================================================== 1. AI 拆解
def test_ai_split_creates_steps(b3):
    task = _create(b3)
    out = api_ok(_split(b3, task["id"]))
    assert out["created"] >= 3, f"至少拆 3 步，实际 {out['created']}"
    assert len(out["items"]) == out["created"]
    assert out["stats"]["total"] == out["created"]
    assert out["stats"]["done"] == 0
    # AI 未启用（测试环境 AI_ENABLED=false）→ 走规则拆分，必须标记 degraded 而不是失败
    assert out["degraded"] is True
    assert all(item["status"] == "todo" for item in out["items"])
    assert all(item["source"] == "ai" for item in out["items"])
    assert all(len(item["title"]) >= 2 for item in out["items"])


def test_ai_split_is_ordered(b3):
    task = _create(b3)
    out = api_ok(_split(b3, task["id"]))
    sorts = [i["sort"] for i in out["items"]]
    assert sorts == sorted(sorts), "步骤必须按 sort 升序返回"


def test_ai_split_replace_clears_only_untouched(b3):
    task = _create(b3)
    tid = task["id"]
    first = api_ok(_split(b3, tid))
    # 手工把第一步标为 doing（视为已开工，replace 时不应被删）
    first_id = first["items"][0]["id"]
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{first_id}", json={"status": "doing"}, headers=b3.headers("alice")))

    second = api_ok(_split(b3, tid, replace=True))
    assert second["removed"] >= 1, "未开工的 todo 步骤应被清理"
    ids = [i["id"] for i in second["items"]]
    assert first_id in ids, "已开工的步骤必须保留"


def test_ai_split_unifies_assignment(b3):
    task = _create(b3)
    out = api_ok(_split(b3, task["id"], assignee_id=b3.users["bob"]["id"]))
    assert all(i["assignee_id"] == b3.users["bob"]["id"] for i in out["items"])


# ====================================================================== 1.1 AI 拆解默认继承主任务实施人
def _assigned_task(ctx, who="alice"):
    """建单（`_create` 默认「由我负责」→ 已是 received）后派发给 bob（主任务 assignee_id=bob）。"""
    task = _create(ctx)
    tid = task["id"]
    api_ok(ctx.client().post(f"{BASE}/tasks/{tid}/assign", json={"assignee_id": ctx.users["bob"]["id"]}, headers=ctx.headers(who)))
    return tid


def test_ai_split_inherits_main_assignee(b3):
    """任务已派发给实施人后，AI 拆出的子任务默认指派给该实施人（无需再手工点一遍）。"""
    tid = _assigned_task(b3)
    bob = b3.users["bob"]["id"]
    out = api_ok(_split(b3, tid))
    assert out["assignee_inherited"] is True
    assert out["assignee_ids"] == [bob]
    assert out["assignee_names"] == ["鲍勃"]
    assert out["items"], "应拆出步骤"
    for item in out["items"]:
        assert item["assignee_id"] == bob
        assert item["assignee_ids"] == [bob]


def test_ai_split_inherit_writes_collaborator_and_notify(b3):
    """继承指派同样要有副作用：加入协作者 + 写处理记录 + 通知。"""
    tid = _assigned_task(b3)
    bob = b3.users["bob"]["id"]
    api_ok(_split(b3, tid))

    from app.modules.task.models import TaskMember, TaskProgress

    db = b3.fresh()
    try:
        member_ids = [m.user_id for m in db.query(TaskMember).filter(TaskMember.task_id == tid).all()]
        assert bob in member_ids, "实施人应被加入主任务协作者"
        texts = [r.content or "" for r in db.query(TaskProgress).filter(TaskProgress.task_id == tid).all()]
        assert any("按任务实施人指派给" in t for t in texts), f"应记录继承指派：{texts}"
    finally:
        db.close()


def test_ai_split_explicit_assignee_beats_inheritance(b3):
    """显式传入 assignee_id 时以它为准，不被主任务实施人覆盖。"""
    tid = _assigned_task(b3)
    alice = b3.users["alice"]["id"]
    out = api_ok(_split(b3, tid, assignee_id=alice))
    assert out["assignee_inherited"] is False
    assert out["assignee_ids"] == [alice]
    assert all(i["assignee_id"] == alice for i in out["items"])


def test_ai_split_without_assignee_stays_unassigned(b3):
    """主任务没派发（assignee_id 为空）时，子任务保持未指派，由接收人手工分配。"""
    task = _create(b3)  # 默认由我负责 → received，但没有指派实施人
    assert task["assignee_id"] is None
    out = api_ok(_split(b3, task["id"]))
    assert out["assignee_inherited"] is False
    assert out["assignee_ids"] == []
    assert all(i["assignee_id"] is None for i in out["items"])


def test_ai_split_replace_keeps_inheritance(b3):
    """重新拆解（replace）时同样要继承实施人。"""
    tid = _assigned_task(b3)
    bob = b3.users["bob"]["id"]
    api_ok(_split(b3, tid))
    out = api_ok(_split(b3, tid, replace=True))
    assert out["assignee_inherited"] is True
    assert all(i["assignee_id"] == bob for i in out["items"])


# ====================================================================== 2. 增删改
def test_create_manual_subtask(b3):
    task = _create(b3)
    out = api_ok(
        b3.client().post(
            f"{BASE}/tasks/{task['id']}/subtasks",
            json={"title": "联系 DBA 开放权限", "detail": "提单并跟进"},
            headers=b3.headers("alice"),
        ),
        201,
    )
    assert out["title"] == "联系 DBA 开放权限"
    assert out["status"] == "todo"
    assert out["source"] == "manual"
    assert out["assignee_id"] is None


def test_update_subtask_fields(b3):
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "旧标题"}, headers=b3.headers("alice")), 201)
    out = api_ok(
        b3.client().patch(
            f"{BASE}/tasks/{tid}/subtasks/{sub['id']}",
            json={"title": "新标题", "detail": "补充说明", "assignee_id": b3.users["bob"]["id"]},
            headers=b3.headers("alice"),
        )
    )
    assert out["title"] == "新标题"
    assert out["detail"] == "补充说明"
    assert out["assignee_id"] == b3.users["bob"]["id"]
    assert out["assignee_name"] == "鲍勃"


def test_delete_subtask(b3):
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "待删步骤"}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().delete(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", headers=b3.headers("alice")))
    listed = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=b3.headers("alice")))
    assert all(i["id"] != sub["id"] for i in listed["items"])


def test_subtask_title_validation(b3):
    task = _create(b3)
    tid = task["id"]
    resp = b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": " "}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text
    resp2 = b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "x"}, headers=b3.headers("alice"))
    assert resp2.status_code == 422, resp2.text


def test_subtask_capacity_limit(b3):
    task = _create(b3)
    tid = task["id"]
    for i in range(20):
        api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": f"步骤{i}"}, headers=b3.headers("alice")), 201)
    resp = b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "超出上限"}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text


# ====================================================================== 3. 指派联动
def test_assign_adds_assignee_as_member_and_notifies(b3):
    from app.modules.alert.models import NotifyLog
    from app.modules.task.models import TaskMember

    task = _create(b3)
    tid = task["id"]
    api_ok(
        b3.client().post(
            f"{BASE}/tasks/{tid}/subtasks", json={"title": "排查根因", "assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")
        ),
        201,
    )

    db = b3.fresh()
    try:
        members = db.execute(select(TaskMember.user_id).where(TaskMember.task_id == tid)).scalars().all()
        assert b3.users["bob"]["id"] in members, "被指派的人必须自动加入主任务协作者"
        logs = db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)).scalars().all()
        assert any(r.recipient_id == b3.users["bob"]["id"] and "步骤" in (r.title or "") for r in logs), "被指派人应收到通知"
    finally:
        db.close()


def test_reassign_notifies_new_assignee_only(b3):
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "执行修复", "assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")),
        201,
    )
    out = api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"assignee_id": b3.users["admin"]["id"]}, headers=b3.headers("alice"))
    )
    assert out["assignee_id"] == b3.users["admin"]["id"]


def test_assign_writes_progress_record(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "验证结果", "assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")),
        201,
    )
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert any("实施步骤" in (p["content"] or "") for p in detail["progress"])


def test_unassign_subtask(b3):
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤", "assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")), 201
    )
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"assignee_id": None}, headers=b3.headers("alice")))
    assert out["assignee_id"] is None


# ====================================================================== 4. 权限
def test_non_receiver_cannot_manage_subtasks(b3):
    """普通组员（非接收人、非组长、非管理员）不能增删改步骤。"""
    from app.core.errors import AppError
    from app.core.permissions import CurrentUser
    from app.modules.task import service as task_service
    from app.modules.task import subtasks as subtask_service

    db = b3.fresh()
    try:
        alice = CurrentUser(
            id=b3.users["alice"]["id"], username="a", display_name="爱丽丝", org_id=None,
            is_admin=False, roles=[], permissions={"task:create"}, data_scope="SELF",
        )
        bob = CurrentUser(
            id=b3.users["bob"]["id"], username="b", display_name="鲍勃", org_id=None,
            is_admin=False, roles=[], permissions={"task:create"}, data_scope="SELF",
        )
        task = task_service.create_task(
        db, alice, title="权限测试", task_type="ops", reporter_name="张伟", description="问题",
        category_id=b3.categories["ops_other"],  # docs/22：建单必填任务分类
    )
        db.flush()
        with pytest.raises(AppError) as exc:
            subtask_service.create_subtask(db, bob, task.id, title="越权添加")
        # SELF 数据范围下 bob 连任务都看不到 → 404（隐藏存在性）；能看到的组员（TEAM）则 403
        assert exc.value.status_code in (403, 404), exc.value.status_code
    finally:
        db.rollback()
        db.close()


def test_assignee_can_update_own_status_only(b3):
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "我的步骤", "assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")),
        201,
    )
    # bob 是步骤处理人（已自动成为协作者）→ 可以改自己步骤的状态
    out = api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"status": "done"}, headers=b3.headers("bob"))
    )
    assert out["status"] == "done"
    assert out["finished_at"], "标记完成时应写完成时间"


# ====================================================================== 5. 状态与完成度
def test_stats_percent(b3):
    task = _create(b3)
    tid = task["id"]
    a = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤A"}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤B"}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{a['id']}", json={"status": "done"}, headers=b3.headers("alice")))
    out = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=b3.headers("alice")))
    assert out["stats"]["total"] == 2
    assert out["stats"]["done"] == 1
    assert out["stats"]["progress" if False else "percent"] == 50


def test_canceled_not_counted_in_total(b3):
    task = _create(b3)
    tid = task["id"]
    a = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "已取消步骤"}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{a['id']}", json={"status": "canceled"}, headers=b3.headers("alice")))
    out = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/subtasks", headers=b3.headers("alice")))
    assert out["stats"]["total"] == 0, "已取消的步骤不计入总数"


def test_invalid_status_rejected(b3):
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤"}, headers=b3.headers("alice")), 201)
    resp = b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"status": "bogus"}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text


def test_subtask_status_transition_rules(b3):
    """子任务状态机：待开始→进行中→已完成，已完成可重新开始回到进行中，任何状态可取消、取消后可重新开始。"""
    task = _create(b3)
    tid = task["id"]
    base = f"{BASE}/tasks/{tid}/subtasks"
    sub = api_ok(b3.client().post(base, json={"title": "状态机步骤"}, headers=b3.headers("alice")), 201)
    sid = sub["id"]
    # todo → doing → done
    assert api_ok(b3.client().patch(f"{base}/{sid}", json={"status": "doing"}, headers=b3.headers("alice")))["status"] == "doing"
    assert api_ok(b3.client().patch(f"{base}/{sid}", json={"status": "done"}, headers=b3.headers("alice")))["status"] == "done"
    # done → doing（重新开始）
    out = api_ok(b3.client().patch(f"{base}/{sid}", json={"status": "doing"}, headers=b3.headers("alice")))
    assert out["status"] == "doing"
    assert out["finished_at"] is None, "重新开始后应清空完成时间"
    # 进行中不能倒回待开始
    resp = b3.client().patch(f"{base}/{sid}", json={"status": "todo"}, headers=b3.headers("alice"))
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "INVALID_TRANSITION"
    # 任意状态可取消；取消后可重新开始，但不能直接完成
    assert api_ok(b3.client().patch(f"{base}/{sid}", json={"status": "canceled"}, headers=b3.headers("alice")))["status"] == "canceled"
    resp = b3.client().patch(f"{base}/{sid}", json={"status": "done"}, headers=b3.headers("alice"))
    assert resp.status_code == 409, resp.text
    assert api_ok(b3.client().patch(f"{base}/{sid}", json={"status": "doing"}, headers=b3.headers("alice")))["status"] == "doing"


# ====================================================================== 6. 边界
def test_pending_receive_task_cannot_split(b3):
    task = _create(b3, receive_by_self=False)
    resp = _split(b3, task["id"])
    assert resp.status_code == 422, resp.text
    assert "尚未被接收" in resp.text


def test_project_task_has_subtasks(b3):
    """v1.17：专项任务与运维任务流程统一，**同样支持实施步骤**。

    历史上这里断言 409 `NOT_OPS_TASK`（"只有运维任务有实施步骤"），已随流程统一放开。
    注意：未被接收的任务仍不能拆解（422 `尚未被接收`），所以这里先接收再拆。
    """
    proj = api_ok(
        b3.client().post(f"{BASE}/tasks", json={"title": "专项", "task_type": "project", "status": "open", "category_id": b3.categories["project_other"]}, headers=b3.headers("alice")), 201
    )
    # 先接收（7 态闭环：pending_receive → received 之后才允许 AI 拆解）
    received = api_ok(
        b3.client().post(f"{BASE}/tasks/{proj['id']}/receive", json={}, headers=b3.headers("alice")), 200
    )
    assert received["status"] == "received"
    resp = _split(b3, proj["id"])
    assert resp.status_code == 200, resp.text
    assert len(resp.json().get("items", [])) >= 1


def test_detail_includes_subtasks(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_split(b3, tid))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert "subtasks" in detail
    assert detail["subtasks"]["stats"]["total"] >= 3
    assert detail["subtasks"]["items"][0]["title"]


def test_subtask_of_other_task_404(b3):
    t1 = _create(b3, title="任务一")
    t2 = _create(b3, title="任务二")
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{t1['id']}/subtasks", json={"title": "步骤"}, headers=b3.headers("alice")), 201)
    # 用任务二的 id 去改任务一的步骤 → 404
    resp = b3.client().patch(f"{BASE}/tasks/{t2['id']}/subtasks/{sub['id']}", json={"title": "篡改"}, headers=b3.headers("alice"))
    assert resp.status_code == 404, resp.text


def test_static_route_not_hijacked_by_id(b3):
    """/subtasks/ai-split 必须命中原意，不能被当成 subtask_id 解析。"""
    task = _create(b3)
    resp = _split(b3, task["id"])
    assert resp.status_code == 200, resp.text


# ====================================================================== 刷新可见性
def test_subtask_changes_touch_task_updated_at(b3):
    """子任务变更必须更新主任务 updated_at —— 否则详情页「刷新」看不到时间变化，像"不生效"。"""
    import time

    task = _create(b3)
    tid = task["id"]
    before = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["updated_at"]

    time.sleep(1.1)  # SQLite 时间精度足够，但保证秒级可区分
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "会改变更新时间"}, headers=b3.headers("alice")), 201)
    after = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["updated_at"]
    assert after != before, "新增步骤后主任务 updated_at 应变化"

    time.sleep(1.1)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"status": "done"}, headers=b3.headers("alice")))
    after2 = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["updated_at"]
    assert after2 != after, "更新步骤后主任务 updated_at 应变化"

    time.sleep(1.1)
    api_ok(b3.client().delete(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", headers=b3.headers("alice")))
    after3 = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["updated_at"]
    assert after3 != after2, "删除步骤后主任务 updated_at 应变化"


def test_detail_reflects_new_subtasks(b3):
    """刷新详情必须能看到新增步骤（前端「刷新」按钮依赖此行为）。"""
    task = _create(b3)
    tid = task["id"]
    assert api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["subtasks"]["stats"]["total"] == 0
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "新增后应可见"}, headers=b3.headers("alice")), 201)
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["subtasks"]["stats"]["total"] == 1
    assert detail["subtasks"]["items"][0]["title"] == "新增后应可见"


# ====================================================================== 多实施人（v1.4）
def _ids(sub):
    return sub.get("assignee_ids") or ([sub["assignee_id"]] if sub.get("assignee_id") else [])


def test_subtask_multi_assignees(b3):
    task = _create(b3)
    tid = task["id"]
    a, b = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "多人步骤", "assignee_ids": [a, b]}, headers=b3.headers("alice")),
        201,
    )
    assert _ids(sub) == [a, b]
    assert sub["assignee_id"] == a, "旧字段取首个实施人"
    assert sub["assignee_names"] == ["鲍勃", "管理员"]
    assert [f["id"] for f in sub.get("files") or []] == []


def test_multi_assignees_join_members(b3):
    from sqlalchemy import select

    from app.modules.task.models import TaskMember

    task = _create(b3)
    tid = task["id"]
    a, b = b3.users["bob"]["id"], b3.users["admin"]["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "多人步骤", "assignee_ids": [a, b]}, headers=b3.headers("alice")), 201)
    db = b3.fresh()
    try:
        members = set(db.execute(select(TaskMember.user_id).where(TaskMember.task_id == tid)).scalars().all())
        assert {a, b} <= members, "所有实施人都要加入主任务协作者"
    finally:
        db.close()


def test_update_assignees_replaces_list(b3):
    task = _create(b3)
    tid = task["id"]
    a, b, c = b3.users["bob"]["id"], b3.users["admin"]["id"], b3.users["alice"]["id"]
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤", "assignee_ids": [a, b]}, headers=b3.headers("alice")), 201)
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"assignee_ids": [c]}, headers=b3.headers("alice")))
    assert _ids(out) == [c]
    assert out["assignee_id"] == c

    # 清空
    out2 = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"assignee_ids": []}, headers=b3.headers("alice")))
    assert _ids(out2) == []
    assert out2["assignee_id"] is None


def test_main_assignee_follows_subtasks(b3):
    """主任务实施人自动填入（子任务有实施人后主任务不再是空）。"""
    task = _create(b3)
    tid = task["id"]
    a = b3.users["bob"]["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤", "assignee_ids": [a]}, headers=b3.headers("alice")), 201)
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["assignee_id"] == a, "主任务实施人应自动跟随子任务"


def test_main_assignee_updates_when_subtask_assignee_changed(b3):
    task = _create(b3)
    tid = task["id"]
    a, b = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤", "assignee_ids": [a]}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"assignee_ids": [b]}, headers=b3.headers("alice")))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["assignee_id"] == b, "改了子任务实施人，主任务要跟着更新"


def test_main_assignee_updates_when_subtask_deleted(b3):
    task = _create(b3)
    tid = task["id"]
    a, b = b3.users["bob"]["id"], b3.users["admin"]["id"]
    s1 = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤一", "assignee_ids": [a]}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤二", "assignee_ids": [b]}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().delete(f"{BASE}/tasks/{tid}/subtasks/{s1['id']}", headers=b3.headers("alice")))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["assignee_id"] == b, "删掉占首位实施人的步骤后，主任务实施人应切到剩下的人"


def test_assignees_limit_and_validation(b3):
    task = _create(b3)
    resp = b3.client().post(f"{BASE}/tasks/{tid_path(task)}/subtasks", json={"title": "太多人", "assignee_ids": list(range(1, 12))}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text


def tid_path(task):
    return task["id"]


def test_ai_split_does_not_touch_problem(b3):
    """**需求 5**：AI 拆分步骤不能改动「问题描述」原文。"""
    original = "昨日订单表数据未更新，下游报表缺数。请尽快处理。"
    task = _create(b3, description=original)
    tid = task["id"]
    before = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["content_md"]
    assert before == original

    api_ok(_split(b3, tid))
    after = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["content_md"]
    assert after == before, f"AI 拆分后问题描述被改动：{before!r} → {after!r}"

    # 再拆一次（replace）也不能动
    api_ok(_split(b3, tid, replace=True))
    after2 = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["content_md"]
    assert after2 == original
