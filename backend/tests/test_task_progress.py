"""节点处理记录 `task_progress`（docs/18 §13.3 / §20.2 / §20.4）。

覆盖：
- 添加处理记录（不改状态，可带截图）；
- 每个流转动作**自动写一条** `task_progress`（含 from/to）；
- 截图挂接（≤5 张，file 存在性校验）；
- 记录不可篡改（没有更新/删除接口），按时间正序返回；
- `GET /tasks/{id}` 返回 `progress[]` 与 `flow`。
"""
from __future__ import annotations

from sqlalchemy import select

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "处理记录测试", "reporter_name": "张伟", "description": "初始问题"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _post(ctx, task_id, action, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{task_id}/{action}", json=payload, headers=ctx.headers(who))


# ====================================================================== 基础
def test_create_writes_problem_as_first_record(b3):
    task = _create(b3, description="昨日数据未更新")
    progs = task["progress"]
    assert progs
    assert progs[0]["action"] == "process"
    assert progs[0]["content"] == "昨日数据未更新"
    assert progs[0]["actor_name"] == "爱丽丝"


def test_add_progress_does_not_change_status(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start"))
    before = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["status"]

    out = api_ok(_post(b3, tid, "progress", content="已联系 DBA，等待授权"))
    assert out["status"] == before == "processing"

    progs = out["progress"]
    assert progs[-1]["action"] == "process"
    assert progs[-1]["content"] == "已联系 DBA，等待授权"
    assert progs[-1]["from_status"] == "processing" and progs[-1]["to_status"] == "processing"


def test_each_flow_action_writes_a_record(b3):
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    api_ok(_post(b3, tid, "receive"))
    api_ok(_post(b3, tid, "assign", assignee_id=b3.users["bob"]["id"]))
    api_ok(_post(b3, tid, "start", who="bob"))
    api_ok(_post(b3, tid, "progress", who="bob", content="处理中"))
    api_ok(_post(b3, tid, "submit", who="bob", summary="已修复"))
    api_ok(_post(b3, tid, "reject", reason="还有问题"))
    # 打回后责任回到接收人（docs/19 v1.4），状态为 processing：
    # 接收人自己接着处理并再次提交（bob 已不是处理人，提交会被 403）
    api_ok(_post(b3, tid, "submit", who="alice", summary="二次修复"))
    api_ok(_post(b3, tid, "confirm"))
    api_ok(_post(b3, tid, "reopen", reason="复现"))

    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    actions = [p["action"] for p in detail["progress"]]
    for expected in ("receive", "assign", "start", "process", "submit", "reject", "confirm", "reopen"):
        assert expected in actions, f"缺少 {expected} 记录：{actions}"


def test_records_are_chronological(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start"))
    api_ok(_post(b3, tid, "progress", content="第二条"))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    times = [p["created_at"] for p in detail["progress"]]
    assert times == sorted(times), "处理记录必须按时间正序"


def test_progress_endpoint_lists_records(b3):
    task = _create(b3)
    tid = task["id"]
    out = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/progress", headers=b3.headers("alice")))
    assert out["items"]
    assert {"id", "action", "action_label", "actor_name", "content", "created_at"} <= set(out["items"][0])


# ====================================================================== 截图
def test_progress_with_file_ids(b3):
    from app.modules.file.models import FileObject

    db = b3.fresh()
    try:
        f = FileObject(object_key="t/x.png", filename="x.png", mime="image/png", size=10, is_image=True, uploaded_by=b3.users["alice"]["id"])
        db.add(f)
        db.commit()
        fid = f.id
    finally:
        db.close()

    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start"))
    out = api_ok(_post(b3, tid, "progress", content="截图为证", file_ids=[fid]))
    assert out["progress"][-1]["file_ids"] == [fid]


def test_progress_rejects_too_many_files(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start"))
    resp = _post(b3, tid, "progress", content="x", file_ids=[1, 2, 3, 4, 5, 6])
    assert resp.status_code == 422, resp.text


def test_progress_rejects_missing_file(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(_post(b3, tid, "start"))
    resp = _post(b3, tid, "progress", content="x", file_ids=[987654])
    assert resp.status_code == 422, resp.text
    assert "附件不存在" in resp.text


# ====================================================================== 不可篡改
def test_progress_has_no_update_or_delete_endpoint(b3):
    """记录不可篡改：只有 GET/POST，没有 PUT/DELETE。"""
    task = _create(b3)
    tid = task["id"]
    client = b3.client()
    prog_id = task["progress"][0]["id"]
    assert client.put(f"{BASE}/tasks/{tid}/progress/{prog_id}", json={"content": "改"}, headers=b3.headers("alice")).status_code in (404, 405)
    assert client.delete(f"{BASE}/tasks/{tid}/progress/{prog_id}", headers=b3.headers("alice")).status_code in (404, 405)


def test_progress_written_to_db(b3):
    from app.modules.task.models import TaskProgress

    task = _create(b3)
    db = b3.fresh()
    try:
        rows = db.execute(select(TaskProgress).where(TaskProgress.task_id == task["id"])).scalars().all()
        assert rows, "处理记录必须落库"
        assert all(r.actor_id for r in rows)
    finally:
        db.close()


# ====================================================================== flow 字段
def test_detail_includes_flow(b3):
    task = _create(b3)
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("alice")))
    flow = detail["flow"]
    assert flow["steps"]
    keys = [s["key"] for s in flow["steps"]]
    assert keys == ["submit", "receive", "assign", "process", "confirm", "close"]
    assert all({"state", "actor_name", "at", "skipped", "timeout"} <= set(s) for s in flow["steps"])


def test_flow_merge_frame_when_created_is_received(b3):
    """D5：创建即接单时 ① 提出 与 ② 接收 合并为一帧（§5.2.1），且信息不丢失。"""
    task = _create(b3)  # received 且 received_by == created_by
    flow = task["flow"]
    assert flow["merged_receive"] is True
    submit_step = next(s for s in flow["steps"] if s["key"] == "submit")
    assert submit_step["label"] == "提出·接收"
    assert len(submit_step["records"]) == 2, "合并帧仍需分别列出提出与接收两条记录"
    receive_step = next(s for s in flow["steps"] if s["key"] == "receive")
    assert receive_step["detail"]["merged_into"] == "submit"


def test_flow_no_merge_when_pending_then_received_by_other(b3):
    task = _create(b3, receive_by_self=False)
    api_ok(_post(b3, task["id"], "receive", who="admin"))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("alice")))
    assert detail["flow"]["merged_receive"] is False


def test_flow_current_step_tracks_status(b3):
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    assert api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["flow"]["current_step_key"] == "receive"
    api_ok(_post(b3, tid, "receive"))
    assert api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["flow"]["current_step_key"] == "assign"
    api_ok(_post(b3, tid, "start"))
    assert api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))["flow"]["current_step_key"] == "process"


def test_flow_self_processing_marks_skip(b3):
    """接收人自处理：派发步显示为「自处理」并标记 skipped（§4.3）。"""
    task = _create(b3, assignee_id=b3.users["alice"]["id"])  # 直接 processing，assignee == received_by
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("alice")))
    assign_step = next(s for s in detail["flow"]["steps"] if s["key"] == "assign")
    assert assign_step["skipped"] is True
    assert assign_step["label"] == "自处理"
