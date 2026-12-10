"""运维任务 7 态状态机（docs/18 §4.1 / §4.4 / §4.5）。

覆盖：
1. 7 态**全部合法转移**按 §4.4 表格逐条走通；
2. 非法转移 → 409 `INVALID_TRANSITION`，返回 `{from, to, allowed}`；
3. **关键约束（差距 G5）**：`pending_receive` / `received` 不允许直接跳到 `resolved` / `closed`；
4. 权限矩阵：**处理人不能确认自己提交的结果**（D1 / 差距 G4）、非创建人不能撤销；
5. 确认人 = 接收人；组长/管理员可代确认（D1）；
6. 打回 `rejected_count + 1` 且回到 `processing`；重开保留 `rejected_count`。
"""
from __future__ import annotations

import pytest

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


# ====================================================================== 工具
def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {
        "task_type": "ops",
        "title": "交易表数据未更新",
        "priority": "P2",
        "reporter_name": "张伟",
        "reporter_org": "交易组",
        "description": "昨日数据未更新",
    }
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _post(ctx, task_id, action, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{task_id}/{action}", json=payload, headers=ctx.headers(who))


def _walk_to(ctx, status, who="alice"):
    """把任务推进到指定状态，返回 (task, 其接收人 key)。"""
    task = _create(ctx, who=who)
    tid = task["id"]
    if status == "received":
        return api_ok(_post(ctx, tid, "receive", who)), who
    if status == "assigned":
        _post(ctx, tid, "receive", who)
        return api_ok(_post(ctx, tid, "assign", who, assignee_id=ctx.users["bob"]["id"])), who
    if status == "processing":
        _post(ctx, tid, "receive", who)
        return api_ok(_post(ctx, tid, "start", who)), who
    if status == "resolved":
        _post(ctx, tid, "receive", who)
        _post(ctx, tid, "start", who)
        return api_ok(_post(ctx, tid, "submit", who, summary="已修复")), who
    if status == "closed":
        _post(ctx, tid, "receive", who)
        _post(ctx, tid, "start", who)
        _post(ctx, tid, "submit", who, summary="已修复")
        return api_ok(_post(ctx, tid, "confirm", who)), who
    raise AssertionError(status)


# ====================================================================== 1. 合法转移全表
def test_create_defaults_to_received_for_self(b3):
    """D5：勾选「由我负责处理」→ 初始 received，且 received_by = 创建人。"""
    task = _create(b3)
    assert task["status"] == "received"
    assert task["received_by"] == b3.users["alice"]["id"]
    assert task["assignee_id"] is None
    assert task["rejected_count"] == 0
    assert task["task_type"] == "ops"
    # D10：截止时间必填，默认当日 23:59
    assert task["due_at"], "运维任务截止时间应自动填充"


def test_create_without_self_assign_is_pending_receive(b3):
    """D5 路径 B：未勾选「由我负责处理」→ pending_receive（代录待认领）。"""
    task = _create(b3, receive_by_self=False)
    assert task["status"] == "pending_receive"
    assert task["received_by"] is None


def test_create_with_assign_self_goes_processing(b3):
    task = _create(b3, assignee_id=b3.users["alice"]["id"])
    assert task["status"] == "processing"
    assert task["assignee_id"] == b3.users["alice"]["id"]


def test_create_with_assign_other_goes_assigned(b3):
    task = _create(b3, assignee_id=b3.users["bob"]["id"])
    assert task["status"] == "assigned"
    assert task["assignee_id"] == b3.users["bob"]["id"]
    assert task["received_by"] == b3.users["alice"]["id"]


def test_full_happy_path_all_seven_states(b3):
    """待接收 → 已接收 → 处理中 → 待确认 → 已关闭，逐步校验。"""
    task = _create(b3, receive_by_self=False)
    tid = task["id"]

    r = _post(b3, tid, "receive")
    assert api_ok(r)["status"] == "received"

    r = _post(b3, tid, "start")
    assert api_ok(r)["status"] == "processing"

    r = _post(b3, tid, "progress", content="已联系 DBA")
    assert api_ok(r)["status"] == "processing", "补记不改变状态"

    r = _post(b3, tid, "submit", summary="已重启节点并重跑分区")
    assert api_ok(r)["status"] == "resolved"

    r = _post(b3, tid, "confirm")
    body = api_ok(r)
    assert body["status"] == "closed"
    assert body["detail"]["confirmed_by"] == b3.users["alice"]["id"]


def test_assign_then_start_by_assignee(b3):
    task = _create(b3)
    tid = task["id"]
    body = api_ok(_post(b3, tid, "assign", assignee_id=b3.users["bob"]["id"]))
    assert body["status"] == "assigned"

    r = _post(b3, tid, "start", who="bob")
    body = api_ok(r)
    assert body["status"] == "processing"
    assert body["assignee_id"] == b3.users["bob"]["id"]


def test_receive_and_start_one_step(b3):
    task = _create(b3, receive_by_self=False)
    body = api_ok(_post(b3, task["id"], "receive", receive_and_start=True))
    assert body["status"] == "processing"
    assert body["assignee_id"] == b3.users["alice"]["id"]


# ====================================================================== 2. 非法转移
def test_closed_reopen_preserves_rejected_count(b3):
    task, _ = _walk_to(b3, "closed")
    tid = task["id"]
    # 先制造一次打回
    _post(b3, tid, "reopen", reason="问题复现")
    _post(b3, tid, "submit", summary="再次提交")
    _post(b3, tid, "reject", reason="仍有偏差")
    closed = api_ok(_post(b3, tid, "submit", summary="第三次提交"))
    assert closed["status"] == "resolved"
    api_ok(_post(b3, tid, "confirm"))
    reopened = api_ok(_post(b3, tid, "reopen", reason="又复现"))
    assert reopened["status"] == "processing"
    assert reopened["rejected_count"] == 1, "重开保留原 rejected_count"


def test_pending_receive_cannot_jump_to_resolved(b3):
    """关键约束（差距 G5）：待接收不允许直接跳 resolved（无对应动作）。"""
    task = _create(b3, receive_by_self=False)
    resp = b3.client().put(
        f"{BASE}/tasks/{task['id']}/status", json={"status": "resolved", "note": "跳过"}, headers=b3.headers("alice")
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "INVALID_TRANSITION"


def test_pending_receive_to_closed_is_cancel_not_confirm(b3):
    """pending_receive → closed 只有一种合法解释：创建人撤销（不能借道「确认完成」）。"""
    task = _create(b3, receive_by_self=False)
    resp = b3.client().put(
        f"{BASE}/tasks/{task['id']}/status", json={"status": "closed", "note": "误报"}, headers=b3.headers("alice")
    )
    body = api_ok(resp)
    assert body["status"] == "closed"
    actions = [p["action"] for p in body["progress"]]
    assert "cancel" in actions, f"应走撤销而非确认，实际动作：{actions}"
    assert "confirm" not in actions


def test_received_cannot_jump_to_resolved(b3):
    task = _create(b3)
    resp = b3.client().put(
        f"{BASE}/tasks/{task['id']}/status", json={"status": "resolved", "note": "x"}, headers=b3.headers("alice")
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "INVALID_TRANSITION"


def test_action_on_wrong_state_returns_409_with_detail(b3):
    task = _create(b3)  # received
    resp = _post(b3, task["id"], "submit", summary="x")
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "INVALID_TRANSITION"
    assert body["detail"]["action"] == "submit"
    assert body["detail"]["from"] == "received"


def test_submit_requires_summary(b3):
    task, _ = _walk_to(b3, "processing")
    resp = _post(b3, task["id"], "submit", summary="   ")
    assert resp.status_code == 422, resp.text


def test_reject_requires_reason(b3):
    task, _ = _walk_to(b3, "resolved")
    resp = _post(b3, task["id"], "reject", reason="  ")
    assert resp.status_code == 422, resp.text


def test_cancel_requires_reason_and_creator(b3):
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    # 非创建人（bob）不能撤销：SELF 数据范围下连任务都看不到 → 404 隐藏（不泄露存在性）
    resp = _post(b3, tid, "cancel", who="bob", reason="误报")
    assert resp.status_code in (403, 404), resp.text
    # 创建人可以撤销
    body = api_ok(_post(b3, tid, "cancel", reason="误报，重复反馈"))
    assert body["status"] == "closed"


# ====================================================================== 3. 权限矩阵
def test_assignee_cannot_confirm_own_submission(b3):
    """D1 / 差距 G4：处理人自己确认 = 自己关自己的单，必须 403（服务层直接验证，绕开数据范围）。"""
    from app.core.permissions import CurrentUser
    from app.modules.task import flow as flow_service
    from app.modules.task import service as task_service

    db = b3.fresh()
    alice = CurrentUser(
        id=b3.users["alice"]["id"], username="alice", display_name="爱丽丝", org_id=None,
        is_admin=False, roles=[], permissions={"task:create"}, data_scope="SELF",
    )
    bob = CurrentUser(
        id=b3.users["bob"]["id"], username="bob", display_name="鲍勃", org_id=None,
        is_admin=False, roles=[], permissions={"task:create"}, data_scope="SELF",
    )
    task = task_service.create_task(
        db, alice, title="派发场景", task_type="ops", reporter_name="张伟", description="问题", assignee_id=bob.id,
        category_id=b3.categories["ops_other"],  # docs/22：建单必填任务分类
    )
    db.flush()
    tid = task.id
    # 直接构造 assigned 状态并让 bob 提交完成
    task.status = "assigned"
    db.flush()
    flow_service.flow_start(db, bob, tid)
    flow_service.flow_submit(db, bob, tid, summary="已处理")
    # bob 是处理人但不是接收人（接收人=alice）→ 不能确认
    import pytest as _pytest

    from app.core.errors import AppError

    with _pytest.raises(AppError) as exc:
        flow_service.flow_confirm(db, bob, tid)
    assert exc.value.status_code == 403
    db.rollback()
    db.close()


def test_receiver_confirms_after_assignee_submits(b3):
    task = _create(b3)
    tid = task["id"]
    _post(b3, tid, "assign", assignee_id=b3.users["bob"]["id"])
    _post(b3, tid, "start", who="bob")
    _post(b3, tid, "submit", who="bob", summary="已处理")
    body = api_ok(_post(b3, tid, "confirm", who="alice"))  # 接收人确认
    assert body["status"] == "closed"


def test_admin_can_confirm_on_behalf(b3):
    task, _ = _walk_to(b3, "resolved")
    body = api_ok(_post(b3, task["id"], "confirm", who="admin"))
    assert body["status"] == "closed"


def test_reject_by_processor_forbidden(b3):
    task, _ = _walk_to(b3, "resolved")
    # alice 既是接收人也是处理人 —— 别人（bob，非接收人非组长）既不能确认也不能打回
    resp = _post(b3, task["id"], "reject", who="bob", reason="不合格")
    assert resp.status_code in (403, 404), resp.text


def test_only_member_or_manager_can_add_progress(b3):
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    _post(b3, tid, "receive")
    _post(b3, tid, "start")
    # 无关的 bob 既非接收人也非处理人 → 403（SELF 数据范围也看不到 → 404）
    resp = _post(b3, tid, "progress", who="bob", content="我来插一句")
    assert resp.status_code in (403, 404), resp.text


# ====================================================================== 4. 打回
def test_reject_increments_count_and_returns_processing(b3):
    task, _ = _walk_to(b3, "resolved")
    tid = task["id"]
    assert task["rejected_count"] == 0
    body = api_ok(_post(b3, tid, "reject", reason="截图不清晰，请补充"))
    assert body["status"] == "processing"
    assert body["rejected_count"] == 1

    # 打回后可再次提交
    assert api_ok(_post(b3, tid, "submit", summary="补充了截图"))["status"] == "resolved"


def test_reject_records_rejected_from(b3):
    task, _ = _walk_to(b3, "resolved")
    tid = task["id"]
    api_ok(_post(b3, tid, "reject", reason="重做"))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    rejects = [p for p in detail["progress"] if p["action"] == "reject"]
    assert rejects and rejects[-1]["rejected_from"], "打回记录应指向被打回的上一条提交记录"


# ====================================================================== 5. 非 ops 任务
def test_project_task_uses_ops_flow(b3):
    """v1.17：专项任务与运维任务**流程统一**，同样走 7 态闭环。

    历史上这里断言 409 `NOT_OPS_TASK`（专项任务不走运维流程）；口径调整为
    「两类任务流程一致，只是专项任务额外显示归属专项」，因此 receive 应当成功。
    """
    proj = api_ok(
        b3.client().post(
            f"{BASE}/tasks",
            json={"title": "专项任务", "task_type": "project", "status": "open", "category_id": b3.categories["project_other"]},
            headers=b3.headers("alice"),
        ),
        201,
    )
    resp = _post(b3, proj["id"], "receive")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "received"
