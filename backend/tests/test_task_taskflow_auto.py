"""子任务派发/开始 → 主任务自动流转（docs/19 v1.2 / 需求 3）。

规则：
- 子任务**被指派**给人：主任务 `received → assigned`（已有个主责处理人 = 已派发）；
- 子任务进入 `doing`：主任务 `received/assigned → processing`（已经开干了）；
- 主任务已在 `processing/resolved/closed` 或 `pending_receive` 时**不动**（不倒退、不接管）。
"""
from __future__ import annotations

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "自动流转任务", "reporter_name": "张伟", "description": "问题"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _status(ctx, tid, who="alice"):
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers(who)))["status"]


def _sub(ctx, tid, title="步骤一", **payload):
    return api_ok(ctx.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": title, **payload}, headers=ctx.headers("alice")), 201)


def _patch(ctx, tid, sid, payload, who="alice"):
    return ctx.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sid}", json=payload, headers=ctx.headers(who))


# ====================================================================== 派发
def test_assign_subtask_advances_received_to_assigned(b3):
    task = _create(b3)  # 默认 received
    tid = task["id"]
    assert _status(b3, tid) == "received"
    _sub(b3, tid, assignee_id=b3.users["bob"]["id"])
    assert _status(b3, tid) == "assigned", "子任务被指派后主任务应自动变为已派发"


def test_assign_writes_progress_and_sets_assignee(b3):
    task = _create(b3)
    tid = task["id"]
    _sub(b3, tid, assignee_id=b3.users["bob"]["id"])
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["assignee_id"] == b3.users["bob"]["id"], "主任务处理人应随子任务指派一起设置"
    assert any("自动流转" in (p["content"] or "") for p in detail["progress"]), "应写自动流转记录"


def test_reassign_subtask_does_not_move_main_backwards(b3):
    task = _create(b3)
    tid = task["id"]
    _sub(b3, tid, assignee_id=b3.users["bob"]["id"])
    assert _status(b3, tid) == "assigned"
    _sub(b3, tid, title="步骤二", assignee_id=b3.users["admin"]["id"])
    assert _status(b3, tid) == "assigned", "已是 assigned，再派发不应变化"


# ====================================================================== 开始处理
def test_doing_subtask_advances_to_processing(b3):
    task = _create(b3)
    tid = task["id"]
    sub = _sub(b3, tid)
    assert _status(b3, tid) == "received"
    api_ok(_patch(b3, tid, sub["id"], {"status": "doing"}))
    assert _status(b3, tid) == "processing", "子任务进入进行中，主任务应自动变处理中"


def test_doing_advances_from_assigned_to_processing(b3):
    task = _create(b3)
    tid = task["id"]
    sub = _sub(b3, tid, assignee_id=b3.users["bob"]["id"])
    assert _status(b3, tid) == "assigned"
    api_ok(_patch(b3, tid, sub["id"], {"status": "doing"}, who="bob"))
    assert _status(b3, tid) == "processing"


# ====================================================================== 不覆盖的情形
def test_pending_receive_not_auto_advanced(b3):
    """还没人接单时，子任务不会把主任务从 pending_receive 推走（责任未落）。"""
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    # 待接收不允许拆步骤（422），这里直接验证状态没被改
    resp = b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤"}, headers=b3.headers("alice"))
    assert resp.status_code == 422
    assert _status(b3, tid) == "pending_receive"


def test_auto_advance_never_goes_past_processing(b3):
    """主任务已在处理中/待确认时，子任务流转不会把它推向更后段，也不会倒退。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    assert _status(b3, tid) == "processing"
    sub = _sub(b3, tid, assignee_id=b3.users["bob"]["id"])
    api_ok(_patch(b3, tid, sub["id"], {"status": "doing"}))
    assert _status(b3, tid) == "processing", "处理中不应被子任务动作改变"


def test_auto_advance_does_not_touch_closed(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/confirm", json={}, headers=b3.headers("alice")))
    assert _status(b3, tid) == "closed"
    # 已关闭后新增子任务并改状态，主任务仍应 closed
    sub = _sub(b3, tid, title="收尾步骤")
    api_ok(_patch(b3, tid, sub["id"], {"status": "doing"}))
    assert _status(b3, tid) == "closed"


def test_auto_advance_notifies_receiver(b3):
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    task = _create(b3)
    tid = task["id"]
    _sub(b3, tid, assignee_id=b3.users["bob"]["id"])
    db = b3.fresh()
    try:
        logs = db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)).scalars().all()
        assert any("自动更新" in (r.title or "") for r in logs), "自动流转应通知相关人"
    finally:
        db.close()
