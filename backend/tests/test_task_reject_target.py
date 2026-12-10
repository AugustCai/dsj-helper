"""打回目标：退回**处理人**而不是负责人（本任务 / docs/19 v1.6）。

历史行为（v1.4）：`flow_reject` 后 `assignee_id` 改回 `received_by`（接收人/负责人），
于是"负责人确认打回 → 任务又回到负责人 → 负责人重新派发"多绕一圈。
新口径：打回退给**实际处理人**——`task_progress` 里最近一条 `ACT_SUBMIT` 的作者
（实现在 `flow._reject_target_id()`）。本文件锁定该语义。

覆盖：
1. 打回后 `assignee_id` == 最近 submit 的提交人（不是 received_by）；
2. 负责人自己提交、自己打回时，任务回到正确处理人（= 提交人本人）；
3. 打回后状态 `processing`、`rejected_count + 1`、可再次提交；
4. 通知发给正确的收件人（打回后的处理人 + 负责人），文案写"处理人"不是"接收人"；
5. 既有实施步骤时，已完成的步骤退回「进行中」，避免"主任务被打回但步骤全打勾"的矛盾；
6. 降级路径：无 submit 记录时退到原 assignee_id，不再退 received_by。
"""
from __future__ import annotations

from sqlalchemy import select

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


# ====================================================================== 工具
def _create(ctx, who="alice", **payload):
    body = {"task_type": "ops", "title": "打回目标验证", "priority": "P2", "reporter_name": "张伟", "description": "数据未更新"}
    body.setdefault("category_id", ctx.categories["ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _post(ctx, tid, action, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{tid}/{action}", json=payload, headers=ctx.headers(who))


def _detail(ctx, tid, who="alice"):
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers(who)))


def _inapp_titles(ctx, user_id):
    """取该用户收到的站内信标题（直接读库，不依赖列表接口的分页/已读状态）。"""
    from app.modules.alert.models import NotifyLog

    rows = ctx.db.execute(select(NotifyLog).where(NotifyLog.recipient_id == int(user_id))).scalars().all()
    return [r.title or "" for r in rows]


def _reject_notices(ctx, user_id):
    """该用户收到的「任务被打回」类通知（含正文，用于断言文案）。"""
    from app.modules.alert.models import NotifyLog

    rows = (
        ctx.db.execute(
            select(NotifyLog).where(
                NotifyLog.recipient_id == int(user_id),
                NotifyLog.title.like("%被打回%"),
            )
        )
        .scalars()
        .all()
    )
    return [(r.title, r.content or "") for r in rows]


def _sub(ctx, tid, title="步骤", who="alice", **payload):
    return api_ok(ctx.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": title, **payload}, headers=ctx.headers(who)), 201)


# ====================================================================== 1. 打回退给 submit 人，不是 received_by
def test_reject_returns_to_submit_author_not_receiver(b3):
    """bob 被派发并提交，alice（负责人）打回 → 任务挂在 bob 身上（不是 alice）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)  # bob 开始处理 → assignee_id = bob
    api_ok(_post(b3, tid, "submit", "bob", summary="已修复"), 200)

    body = api_ok(_post(b3, tid, "reject", "alice", reason="数据还有偏差，请补充核对"), 200)

    assert body["status"] == "processing"
    assert body["rejected_count"] == 1
    # 核心断言：打回后处理人是提交人 bob，**不是**负责人 alice
    assert body["assignee_id"] == b3.users["bob"]["id"], "打回应退回提交人（处理人）"
    assert body["received_by"] == b3.users["alice"]["id"], "接收人/负责人不应被改动"
    assert body["assignee_id"] != body["received_by"], "打回后处理人不能等于负责人"


def test_reject_target_ignores_stale_assignee(b3):
    """处理人被改过（submit 人 ≠ 当前 assignee_id）时，仍以 submit 作者为准。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="已修复"), 200)
    # 待确认阶段处理人被改成了别人（resolved 态已不允许 assign，直接改库模拟"提交后改派"）
    from app.modules.task.models import Task

    _row = b3.db.get(Task, tid)
    _row.assignee_id = b3.users["admin"]["id"]
    b3.db.flush()

    body = api_ok(_post(b3, tid, "reject", "alice", reason="重做"), 200)
    assert body["assignee_id"] == b3.users["bob"]["id"], "应退回给真正交结果的人（submit 作者）"


# ====================================================================== 2. 负责人自己提交自己打回
def test_self_submit_reject_returns_to_self(b3):
    """负责人自己做完自己提交（alice 提交），打回后任务挂在 alice 自己身上——不会凭空变成别人。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    api_ok(_post(b3, tid, "submit", "alice", summary="我处理完了"), 200)
    # 派给别人？不派。负责人自己确认时打回
    body = api_ok(_post(b3, tid, "reject", "alice", reason="自己回看发现还有问题"), 200)
    assert body["status"] == "processing"
    assert body["assignee_id"] == b3.users["alice"]["id"]  # submit 作者就是 alice


def test_reject_after_processor_changed_back_to_submitter(b3):
    """场景回归：负责人先派给 bob → bob 提交 → 负责人打回 → 处理人仍是 bob。

    这正是用户报的"打回又回到负责人重新分派"的问题；修复后必须直接回到 bob。
    """
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="第一版"), 200)

    api_ok(_post(b3, tid, "reject", "alice", reason="第一版不对"), 200)
    assert _detail(b3, tid)["assignee_id"] == b3.users["bob"]["id"]

    # bob 能直接再次提交（说明他真的拿回了责任，不需要负责人重新派发）
    again = _post(b3, tid, "submit", "bob", summary="第二版")
    assert again.status_code == 200, again.text
    assert api_ok(again)["status"] == "resolved"


# ====================================================================== 3. 状态与计数
def test_reject_state_and_count(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="完成"), 200)
    assert _detail(b3, tid)["rejected_count"] == 0

    body = api_ok(_post(b3, tid, "reject", "alice", reason="不合格"), 200)
    assert body["status"] == "processing"
    assert body["rejected_count"] == 1
    assert body["assignee_id"] == b3.users["bob"]["id"]


def test_repeat_reject_targets_latest_submitter(b3):
    """两次打回都退给最近一次的提交人（每次重新取，不复用第一次的结果）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="v1"), 200)
    api_ok(_post(b3, tid, "reject", "alice", reason="v1 不行"), 200)

    # 打回后 bob 就是处理人，直接再提交一次（无需负责人重新派发 —— 这正是修复点）
    api_ok(_post(b3, tid, "submit", "bob", summary="v2"), 200)
    body = api_ok(_post(b3, tid, "reject", "alice", reason="v2 也不行"), 200)

    assert body["rejected_count"] == 2
    assert body["assignee_id"] == b3.users["bob"]["id"]

    # 再由 admin 接手提交一次，验证"打回目标是每次重新取的最近 submit 作者"
    from app.modules.task.models import TASK_STATUS_PROCESSING, Task

    _row = b3.db.get(Task, tid)
    _row.assignee_id = b3.users["admin"]["id"]
    b3.db.flush()
    # 直接构造 admin 的提交（processed 态已非 assigned，走不到 assign）
    api_ok(_post(b3, tid, "submit", "admin", summary="v3"), 200)
    body = api_ok(_post(b3, tid, "reject", "alice", reason="v3 也不行"), 200)
    assert body["rejected_count"] == 3
    assert body["assignee_id"] == b3.users["admin"]["id"], "第三次打回应退给最新的提交人 admin"


# ====================================================================== 4. 通知
def test_notify_goes_to_submitter_and_receiver(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="完成"), 200)
    api_ok(_post(b3, tid, "reject", "alice", reason="请返工"), 200)

    bob_notices = _reject_notices(b3, b3.users["bob"]["id"])
    assert bob_notices, "处理人（提交人）必须收到打回通知"
    title, content = bob_notices[-1]
    assert task["task_no"] in title
    assert "退回处理人" in content, f"文案应为退回处理人：{content}"
    assert "退回接收人" not in content, "不应再写『退回接收人』"
    assert "鲍勃" in content, "文案里应带上打回后的处理人姓名"

    # 负责人 alice 是打回操作人，自己被排除；管理员无关，不应收到
    assert not _reject_notices(b3, b3.users["admin"]["id"]), "无关人员不应收到打回通知"


def test_notify_includes_receiver_when_operator_is_leader(b3):
    """组长/管理员代打回时，负责人（接收人）也要收到通知。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="完成"), 200)
    # admin 代打回
    api_ok(_post(b3, tid, "reject", "admin", reason="管理员复核不通过"), 200)

    alice_notices = _reject_notices(b3, b3.users["alice"]["id"])
    assert alice_notices, "负责人应被告知任务被打回"
    assert "退回处理人" in alice_notices[-1][1]
    assert _detail(b3, tid)["assignee_id"] == b3.users["bob"]["id"]


# ====================================================================== 5. 子任务联动
def test_reject_reverts_done_subtasks_to_doing(b3):
    """打回时已完成步骤退回「进行中」，否则出现"主任务被打回但步骤全打勾"的矛盾。"""
    task = _create(b3)
    tid = task["id"]
    # 不手动 start：子任务指派会把主任务 received→assigned，步骤转 doing 时再自动进 processing
    s1 = _sub(b3, tid, "第一步", assignee_ids=[b3.users["bob"]["id"]])
    s2 = _sub(b3, tid, "第二步", assignee_ids=[b3.users["bob"]["id"]])
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s1['id']}", json={"status": "done"}, headers=b3.headers("bob")), 200)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s2['id']}", json={"status": "done"}, headers=b3.headers("bob")), 200)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s1['id']}", json={"status": "doing"}, headers=b3.headers("bob")), 200)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s1['id']}", json={"status": "done"}, headers=b3.headers("bob")), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="两步都做完了"), 200)
    before = _detail(b3, tid)
    assert before["subtasks"]["stats"]["done"] == 2
    assert before["progress_info"]["percent"] == 90  # resolved 固定 90

    api_ok(_post(b3, tid, "reject", "alice", reason="第二步仍有问题"), 200)
    after = _detail(b3, tid)
    assert after["status"] == "processing"
    assert after["subtasks"]["stats"]["done"] == 0, "打回后不应还有「已完成」步骤"
    assert after["subtasks"]["stats"]["doing"] == 2
    # 进度回到 processing 区间且不能是"处理中却 80%"
    assert after["progress_info"]["percent"] == 40, "步骤全部退回后进度应为 40"
    assert after["assignee_id"] == b3.users["bob"]["id"]


def test_reject_keeps_todo_and_canceled_subtasks(b3):
    """只退 done；todo 保持 todo、canceled 不能被复活。"""
    task = _create(b3)
    tid = task["id"]
    s1 = _sub(b3, tid, "已完成步骤", assignee_ids=[b3.users["bob"]["id"]])
    s2 = _sub(b3, tid, "还没做的步骤", assignee_ids=[b3.users["bob"]["id"]])
    s3 = _sub(b3, tid, "取消的步骤", assignee_ids=[b3.users["bob"]["id"]])
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s1['id']}", json={"status": "done"}, headers=b3.headers("bob")), 200)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s3['id']}", json={"status": "canceled"}, headers=b3.headers("bob")), 200)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s2['id']}", json={"status": "doing"}, headers=b3.headers("bob")), 200)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s2['id']}", json={"status": "todo"}, headers=b3.headers("bob")), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="做完了"), 200)

    api_ok(_post(b3, tid, "reject", "alice", reason="返工"), 200)
    items = {i["id"]: i for i in _detail(b3, tid)["subtasks"]["items"]}
    assert items[s1["id"]]["status"] == "doing", "done → doing"
    assert items[s2["id"]]["status"] == "todo", "todo 保持不变"
    assert items[s3["id"]]["status"] == "canceled", "canceled 不能被复活"


def test_reject_without_subtasks_keeps_assignee(b3):
    """无实施步骤时同样退回提交人（走 assignee_id 口径）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="完成"), 200)
    assert _detail(b3, tid)["subtasks"]["stats"]["total"] == 0

    body = api_ok(_post(b3, tid, "reject", "alice", reason="重做"), 200)
    assert body["assignee_id"] == b3.users["bob"]["id"]


# ====================================================================== 6. 降级路径（直接构造脏数据）
def test_reject_falls_back_to_current_assignee_without_submit_record(b3):
    """没有 submit 处理记录（历史脏数据）时降级为原 assignee_id，**绝不退回 received_by**。"""
    from app.modules.task.flow import _reject_target_id
    from app.modules.task.models import TASK_STATUS_RESOLVED, Task

    task = _create(b3)
    tid = task["id"]
    row = b3.db.get(Task, tid)
    row.status = TASK_STATUS_RESOLVED
    row.received_by = b3.users["alice"]["id"]
    row.assignee_id = b3.users["bob"]["id"]
    b3.db.flush()

    class _U:
        id = b3.users["alice"]["id"]

    target = _reject_target_id(b3.db, row, _U())
    assert target == b3.users["bob"]["id"], "无 submit 记录时退到原处理人"
    assert target != b3.users["alice"]["id"], "不能退回负责人"


def test_reject_target_prefers_submit_record_over_assignee(b3):
    """判定规则优先级：存在 submit 记录时，即使 assignee_id 指向别人也以 submit 作者为准。"""
    from app.modules.task.flow import _reject_target_id
    from app.modules.task.models import TASK_STATUS_RESOLVED, Task

    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="完成"), 200)

    row = b3.db.get(Task, tid)
    row.status = TASK_STATUS_RESOLVED
    row.assignee_id = b3.users["admin"]["id"]  # 人为把处理人改成别人
    b3.db.flush()

    class _U:
        id = b3.users["alice"]["id"]

    assert _reject_target_id(b3.db, row, _U()) == b3.users["bob"]["id"]
