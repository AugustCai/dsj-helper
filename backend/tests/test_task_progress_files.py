"""处理记录的附件与「子任务变更留痕」（第 12 轮）。

用户诉求原话：「处理记录把子任务上传附件、修改操作记录下来，显示出来，附件要可以预览下载」。

契约：
- `GET /tasks/{id}` 的 `progress[]` 每条记录都带 **`files[]` 元信息**（`id/name/size/is_image/mime`），
  前端不必再逐个请求 `GET /files/{id}/meta`；
- 子任务里**上传附件 / 改状态 / 改备注**都要在主任务「处理记录」里留一条 `action=process` 的记录，
  内容以「【实施步骤】」开头并带书名号步骤名；
- 该记录**把新上传的附件挂进 `file_ids`**（所以处理记录里能预览/下载）；
- **没有变化就不写记录**（重复保存同一个备注不该刷屏）；
- 记录**不推进主任务状态**（from_status == to_status）；
- 附件元信息查询失败**不能拖垮时间线**（记录本身照常返回）。
"""
from __future__ import annotations

import uuid

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    body = {"task_type": "ops", "title": "留痕测试任务", "reporter_name": "张伟", "description": "初始问题"}
    body.setdefault("category_id", ctx.categories["ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _file(ctx, name="log.txt", is_image=False):
    """造一个 FileObject（挂到任务上，免掉附件权限问题）。"""
    from app.modules.file.models import FileObject

    db = ctx.fresh()
    try:
        row = FileObject(
            object_key=f"t/{uuid.uuid4().hex}.bin",
            filename=name,
            mime="image/png" if is_image else "text/plain",
            size=2048,
            is_image=is_image,
            uploaded_by=ctx.users["alice"]["id"],
        )
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _detail(ctx, tid, who="alice"):
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers(who)))


def _subtask(ctx, tid, title="排查上游任务", who="alice", **payload):
    body = {"title": title, "assignee_id": ctx.users["bob"]["id"], **payload}
    return api_ok(ctx.client().post(f"{BASE}/tasks/{tid}/subtasks", json=body, headers=ctx.headers(who)), 201)


def _patch(ctx, tid, sid, who="alice", **payload):
    return api_ok(ctx.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sid}", json=payload, headers=ctx.headers(who)))


def _progress_of(ctx, tid):
    return _detail(ctx, tid)["progress"]


# ====================================================================== 附件元信息
def test_progress_returns_file_meta(b3):
    """处理记录附件必须带 `files[]`（名字/大小/是否图片），前端才能正确渲染预览与下载。"""
    task = _create(b3)
    tid = task["id"]
    img = _file(b3, "screenshot.png", is_image=True)
    doc = _file(b3, "dba-log.txt", is_image=False)
    api_ok(
        b3.client().post(
            f"{BASE}/tasks/{tid}/progress",
            json={"content": "已联系 DBA", "file_ids": [img, doc]},
            headers=b3.headers("alice"),
        )
    )
    rec = _progress_of(b3, tid)[-1]
    assert rec["file_ids"] == [img, doc]
    files = rec["files"]
    assert [f["id"] for f in files] == [img, doc]
    assert files[0]["is_image"] is True and files[0]["name"] == "screenshot.png"
    assert files[1]["is_image"] is False and files[1]["name"] == "dba-log.txt"
    assert files[1]["size"] == 2048
    assert files[1]["download_url"].endswith(f"/files/{doc}")


def test_progress_without_files_has_empty_list(b3):
    task = _create(b3)
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/progress", json={"content": "口头沟通"}, headers=b3.headers("alice")))
    rec = _progress_of(b3, task["id"])[-1]
    assert rec["file_ids"] == []
    assert rec["files"] == []


def test_progress_file_meta_failure_does_not_break_timeline(b3, monkeypatch):
    """附件元信息查不出来时，时间线照样返回（只是 `files` 少几条），不能 500。"""
    import app.modules.task.subtasks as sub_mod

    task = _create(b3)
    tid = task["id"]
    fid = _file(b3, "x.txt")
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/progress", json={"content": "带附件", "file_ids": [fid]}, headers=b3.headers("alice")))

    def boom(*_a, **_k):
        raise RuntimeError("file table down")

    monkeypatch.setattr(sub_mod, "file_brief", boom)
    detail = _detail(b3, tid)
    assert detail["status"]
    rec = detail["progress"][-1]
    assert rec["content"] == "带附件"
    assert rec["file_ids"] == [fid]
    assert rec["files"] == []


# ====================================================================== 子任务变更留痕
def test_subtask_upload_files_writes_progress_with_files(b3):
    task = _create(b3)
    tid = task["id"]
    sub = _subtask(b3, tid)
    img = _file(b3, "evidence.png", is_image=True)

    _patch(b3, tid, sub["id"], file_ids=[img])

    recs = [p for p in _progress_of(b3, tid) if (p.get("content") or "").startswith("【实施步骤】")]
    assert recs, "子任务上传附件必须在处理记录里留痕"
    rec = recs[-1]
    assert "上传了 1 个附件" in rec["content"]
    assert "排查上游任务" in rec["content"]
    assert rec["file_ids"] == [img], "附件必须挂到处理记录上，才能预览/下载"
    assert [f["id"] for f in rec["files"]] == [img]
    assert rec["files"][0]["is_image"] is True
    # 补记语义：不推进主任务状态
    assert rec["from_status"] == rec["to_status"] == _detail(b3, tid)["status"]


def test_subtask_status_change_writes_labeled_progress(b3):
    task = _create(b3)
    tid = task["id"]
    sub = _subtask(b3, tid)
    _patch(b3, tid, sub["id"], who="bob", status="doing")
    rec = [p for p in _progress_of(b3, tid) if "步骤状态" in (p.get("content") or "")][-1]
    assert "进行中" in rec["content"], "状态要用中文名，不能甩 done/doing 代号（F1）"
    assert "待处理 → 进行中" in rec["content"]


def test_subtask_note_change_writes_progress(b3):
    task = _create(b3)
    tid = task["id"]
    sub = _subtask(b3, tid)
    _patch(b3, tid, sub["id"], who="bob", note="已联系上游，等待重跑")
    rec = [p for p in _progress_of(b3, tid) if "备注" in (p.get("content") or "")][-1]
    assert "已联系上游，等待重跑" in rec["content"]


def test_subtask_no_change_writes_nothing(b3):
    """重复保存同样的备注 / 不传附件时，不应产生新记录（避免刷屏）。"""
    task = _create(b3)
    tid = task["id"]
    sub = _subtask(b3, tid)
    _patch(b3, tid, sub["id"], who="bob", note="一样的内容")
    before = len(_progress_of(b3, tid))
    _patch(b3, tid, sub["id"], who="bob", note="一样的内容")
    _patch(b3, tid, sub["id"], who="bob", file_ids=[])
    assert len(_progress_of(b3, tid)) == before


def test_subtask_remove_files_is_recorded(b3):
    task = _create(b3)
    tid = task["id"]
    fid = _file(b3, "a.txt")
    sub = _subtask(b3, tid, file_ids=[fid])
    _patch(b3, tid, sub["id"], file_ids=[])
    recs = [p for p in _progress_of(b3, tid) if "移除" in (p.get("content") or "")]
    assert recs and "移除了 1 个附件" in recs[-1]["content"]


def test_subtask_change_notifies_members(b3):
    """改状态/传附件要通知相关人（协作者），但**不通知操作人自己**。"""
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    task = _create(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid = task["id"]
    sub = _subtask(b3, tid)
    _patch(b3, tid, sub["id"], who="alice", status="done")

    db = b3.fresh()
    try:
        logs = list(db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)).scalars().all())
    finally:
        db.close()
    titles = [r.title or "" for r in logs]
    assert any("步骤有更新" in t for t in titles), titles
    assert b3.users["alice"]["id"] not in [r.recipient_id for r in logs if "步骤有更新" in (r.title or "")], "不该通知操作人自己"


def test_change_record_precedes_auto_advance(b3):
    """留痕记录必须写在自动流转**之前**（顺序错了会出现"步骤状态已变、记录里却是新状态"的自相矛盾）。

    场景：任务 `received` 且已指派 → 唯一子任务进入 doing → `_auto_advance_main` 会把主任务推到 processing。
    留痕记录的 from/to 取的应是**推进前**的状态。
    """
    task = _create(b3, assignee_id=b3.users["bob"]["id"])
    tid = task["id"]
    sub = _subtask(b3, tid)
    api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))  # 走通读路径

    _patch(b3, tid, sub["id"], who="bob", status="doing")

    progs = _progress_of(b3, tid)
    change = [p for p in progs if "步骤状态" in (p.get("content") or "")][-1]
    auto = [p for p in progs if (p.get("content") or "").startswith("【自动流转】") and p["action"] == "start"]
    assert auto, "本场景应触发主任务自动流转"
    # 留痕的 from/to = 操作发生时的主任务状态（此处是 assigned），且它排在自动流转记录**之前**
    assert change["from_status"] == change["to_status"] == "assigned", (change["from_status"], change["to_status"])
    assert change["id"] < auto[-1]["id"], "留痕记录必须早于自动流转记录"

