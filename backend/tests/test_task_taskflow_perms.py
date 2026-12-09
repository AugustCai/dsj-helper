"""提交完成 / 确认打回 / 子任务编辑的细粒度权限（docs/19 v1.5）。

需求原文：
1. **点完成**只允许：最后一个子任务的实施人、被指派人、负责人、接收人；
2. **实施人只能修改自己被指派部分的子任务**；
3. 被指派的实施人可以**添加子任务备注和上传子任务附件**；
4. **只有负责人可以点确认或打回**。

边界补充（本文件同时锁定）：
- 组长/管理员保留兜底权（有人休假时要能代操作），但**处理人/实施人永远不能确认自己做的**；
- 「点完成」额外允许**首个**子任务的实施人（他代表起始环节，且实现上首末都放行）。若只想放行末位，
  调整 `flow._subtask_edger_ids` 只取 `rows[-1]` 即可，本文件对应用例会失败提醒你。
"""
from __future__ import annotations

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "权限矩阵验证", "reporter_name": "张伟", "description": "问题"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _sub(ctx, tid, title="步骤", **payload):
    return api_ok(ctx.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": title, **payload}, headers=ctx.headers("alice")), 201)


def _status(ctx, tid):
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers("alice")))["status"]


def _post(ctx, tid, action, who, **payload):
    return ctx.client().post(f"{BASE}/tasks/{tid}/{action}", json=payload, headers=ctx.headers(who))


# ====================================================================== 1. 点完成（提交）
def test_only_last_subtask_assignee_can_submit(b3):
    """最后一个子任务的实施人能点完成。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    _sub(b3, tid, "第一步", assignee_ids=[b3.users["bob"]["id"]])
    _sub(b3, tid, "最后一步", assignee_ids=[b3.users["admin"]["id"]])
    # admin 是末位实施人
    resp = _post(b3, tid, "submit", "admin", summary="已处理")
    assert resp.status_code == 200, resp.text


def test_first_subtask_assignee_can_also_submit(b3):
    """首个子任务的实施人也允许点完成（实现口径：首末都放行）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    _sub(b3, tid, "第一步", assignee_ids=[b3.users["bob"]["id"]])
    _sub(b3, tid, "最后一步", assignee_ids=[b3.users["admin"]["id"]])
    resp = _post(b3, tid, "submit", "bob", summary="已处理")
    assert resp.status_code == 200, resp.text


def test_middle_subtask_assignee_cannot_submit(b3):
    """中间子任务的实施人不能点完成（既不是首也不是末）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    _sub(b3, tid, "第一步", assignee_ids=[b3.users["admin"]["id"]])
    _sub(b3, tid, "中间步", assignee_ids=[b3.users["bob"]["id"]])
    _sub(b3, tid, "最后一步", assignee_ids=[b3.users["admin"]["id"]])
    resp = _post(b3, tid, "submit", "bob", summary="已处理")
    assert resp.status_code == 403, resp.text


def test_receiver_can_submit(b3):
    """负责人（接收人）能点完成。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    _sub(b3, tid, "别人做", assignee_ids=[b3.users["bob"]["id"]])
    resp = _post(b3, tid, "submit", "alice", summary="我来提交")
    assert resp.status_code == 200, resp.text


def test_main_assignee_can_submit(b3):
    """被指派人（主任务 assignee_id）能点完成。"""
    task = _create(b3, assignee_id=b3.users["bob"]["id"])  # 建单即派给 bob
    tid = task["id"]
    assert _status(b3, tid) == "assigned"
    api_ok(_post(b3, tid, "start", "bob"), 200)
    resp = _post(b3, tid, "submit", "bob", summary="已处理")
    assert resp.status_code == 200, resp.text


def test_plain_member_cannot_submit(b3):
    """无关组员不能点完成。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    resp = _post(b3, tid, "submit", "bob", summary="我来")
    assert resp.status_code in (403, 404), resp.text


def test_submit_without_subtasks_receiver_ok(b3):
    """没有子任务时退化为接收人/被指派人，不能因为"没有首末"就全禁。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    resp = _post(b3, tid, "submit", "alice", summary="无子任务直接交")
    assert resp.status_code == 200, resp.text


# ====================================================================== 4. 确认 / 打回
def test_only_receiver_can_confirm(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    api_ok(_post(b3, tid, "submit", "alice", summary="完成"), 200)

    # 处理人/实施人不能确认
    resp = _post(b3, tid, "confirm", "bob", content=None)
    assert resp.status_code in (403, 404), resp.text
    # 接收人可以
    ok = _post(b3, tid, "confirm", "alice", content=None)
    assert ok.status_code == 200, ok.text


def test_assignee_cannot_confirm_even_with_task_edit(b3):
    """被指派人即便有 task:edit 也不能确认自己做的（闭环底线）。"""
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    api_ok(_post(b3, tid, "receive", "alice"), 200)
    api_ok(_post(b3, tid, "assign", "alice", assignee_id=b3.users["bob"]["id"]), 200)
    api_ok(_post(b3, tid, "start", "bob"), 200)
    api_ok(_post(b3, tid, "submit", "bob", summary="做完"), 200)
    resp = _post(b3, tid, "confirm", "bob", content=None)
    assert resp.status_code == 403, resp.text


def test_only_receiver_can_reject(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    api_ok(_post(b3, tid, "submit", "alice", summary="完成"), 200)

    bad = _post(b3, tid, "reject", "bob", reason="不行")
    assert bad.status_code in (403, 404), bad.text

    ok = _post(b3, tid, "reject", "alice", reason="数据还有差异，请补充核对")
    assert ok.status_code == 200, ok.text
    assert _status(b3, tid) == "processing"


def test_reject_requires_reason(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", "alice"), 200)
    api_ok(_post(b3, tid, "submit", "alice", summary="完成"), 200)
    resp = _post(b3, tid, "reject", "alice", reason="")
    assert resp.status_code in (400, 422), resp.text


# ====================================================================== 2/3. 子任务编辑权限
def test_assignee_can_edit_only_own_subtask(b3):
    """实施人只能改自己被指派那一条。"""
    task = _create(b3)
    tid = task["id"]
    mine = _sub(b3, tid, "我的步骤", assignee_ids=[b3.users["bob"]["id"]])
    others = _sub(b3, tid, "别人的步骤", assignee_ids=[b3.users["admin"]["id"]])

    ok = b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{mine['id']}", json={"note": "我的进展"}, headers=b3.headers("bob"))
    assert ok.status_code == 200, ok.text

    bad = b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{others['id']}", json={"note": "越权"}, headers=b3.headers("bob"))
    assert bad.status_code in (403, 404), bad.text


def test_assignee_can_add_note_and_files(b3):
    """被指派的实施人可以加备注、传附件。"""
    task = _create(b3)
    tid = task["id"]
    sub = _sub(b3, tid, "我的步骤", assignee_ids=[b3.users["bob"]["id"]])

    note = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"note": "已联系 DBA"}, headers=b3.headers("bob")))
    assert note["note"] == "已联系 DBA"

    fid = _file(b3, "evidence.txt")
    out = api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"file_ids": [fid]}, headers=b3.headers("bob"))
    )
    assert out["file_ids"] == [fid]


def test_assignee_cannot_change_title_or_reassign(b3):
    """结构性字段（标题/改派）仍只给管理者。"""
    task = _create(b3)
    tid = task["id"]
    sub = _sub(b3, tid, "我的步骤", assignee_ids=[b3.users["bob"]["id"]])

    bad = b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"title": "改标题"}, headers=b3.headers("bob"))
    assert bad.status_code in (403, 404), bad.text

    bad2 = b3.client().patch(
        f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"assignee_ids": [b3.users["admin"]["id"]]}, headers=b3.headers("bob")
    )
    assert bad2.status_code in (403, 404), bad2.text


def test_multi_assignee_each_can_edit_own_shared_step(b3):
    """一条子任务有多个实施人时，任一人可改。"""
    task = _create(b3)
    tid = task["id"]
    sub = _sub(b3, tid, "共享步骤", assignee_ids=[b3.users["bob"]["id"], b3.users["admin"]["id"]])
    for who in ("bob", "admin"):
        out = b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"note": f"{who} 的备注"}, headers=b3.headers(who))
        assert out.status_code == 200, out.text


def _file(ctx, name="evidence.txt") -> int:
    import uuid

    from app.modules.file.models import FileObject

    db = ctx.fresh()
    try:
        row = FileObject(
            object_key=f"t/{uuid.uuid4().hex}.txt",
            filename=name,
            mime="text/plain",
            size=100,
            is_image=False,
            uploaded_by=ctx.users["bob"]["id"],
        )
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()
