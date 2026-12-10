"""问题描述可编辑 + 附件、子任务备注/附件、总体进度（docs/19 v1.1）。

覆盖：
1. **问题描述可改**：接收人/组长/管理员可改，每次修改写 `task_progress`；普通组员不能改；
2. **问题描述附件**：追加 / 移除；移除只是解绑不删文件；
3. **子任务备注与附件**：创建带备注/附件、单独改备注、附件整体覆盖与清空、上限校验；
4. **总体进度口径**：提出 0% → 接收 10% → 派发 20% → 处理中 30% 起按子任务完成度涨到 ≤89%（无子任务 40%）→ 待确认 90% → 关闭 100%；
5. **列表带进度**：`GET /tasks` 每行返回 `progress`，并验证批量计算（无 N+1 也不报错）。
"""
from __future__ import annotations

import uuid

import pytest

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "订单表数据未更新", "reporter_name": "张伟", "description": "昨日订单表数据未更新"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _file(ctx, name: str = "evidence.png", *, is_image: bool | None = None) -> int:
    from app.modules.file.models import FileObject

    db = ctx.fresh()
    try:
        image = (name.lower().endswith(".png")) if is_image is None else is_image
        row = FileObject(
            object_key=f"t/{uuid.uuid4().hex}.bin",
            filename=name,
            mime="image/png" if image else "text/plain",
            size=1234,
            is_image=image,
            uploaded_by=ctx.users["alice"]["id"],
        )
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _progress(ctx, tid):
    """总体进度字段是 `progress_info`（`progress` 是处理记录时间线，不能混用）。"""
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers("alice")))["progress_info"]


# ====================================================================== 1. 问题描述可改
def test_update_problem_content(b3):
    task = _create(b3)
    tid = task["id"]
    out = api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/problem", json={"content": "补充：下游报表从 10 点开始缺数"}, headers=b3.headers("alice"))
    )
    assert "下游报表" in out["content_md"]

    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert "下游报表" in detail["content_md"]
    # 每次修改都留处理记录
    assert any("问题描述" in (p["content"] or "") for p in detail["progress"])


def test_update_problem_empty_allowed_as_non_admin_path(b3):
    """清空问题描述内容也应允许（人工可能确实要清掉），但要走接口而不是报错。"""
    task = _create(b3)
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{task['id']}/problem", json={"content": "  "}, headers=b3.headers("alice")))
    assert out["content_md"] == ""


def test_update_problem_forbidden_for_unrelated_user(b3):
    task = _create(b3)
    resp = b3.client().patch(f"{BASE}/tasks/{task['id']}/problem", json={"content": "篡改"}, headers=b3.headers("bob"))
    assert resp.status_code in (403, 404), resp.text


def test_update_problem_allowed_for_project_task(b3):
    """v1.17：专项任务也使用「问题描述」（不再用正文编辑器），因此可以 PATCH problem。

    历史上这里断言 409 `NOT_OPS_TASK`，已随详情页统一放开。
    """
    proj = api_ok(
        b3.client().post(f"{BASE}/tasks", json={"title": "专项", "task_type": "project", "status": "open", "category_id": b3.categories["project_other"]}, headers=b3.headers("alice")), 201
    )
    resp = b3.client().patch(f"{BASE}/tasks/{proj['id']}/problem", json={"content": "已更新"}, headers=b3.headers("alice"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["content_md"] == "已更新"


# ====================================================================== 2. 问题描述附件
def test_problem_attach_and_remove_files(b3):
    task = _create(b3)
    tid = task["id"]
    f1, f2 = _file(b3, "a.png"), _file(b3, "b.png")

    out = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/problem", json={"file_ids": [f1, f2]}, headers=b3.headers("alice")))
    assert {s["id"] for s in out["screenshots"]} == {f1, f2}

    out2 = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/problem", json={"remove_file_ids": [f1]}, headers=b3.headers("alice")))
    assert {s["id"] for s in out2["screenshots"]} == {f2}

    # 移除仅是解绑，不删文件本体
    from app.modules.file.models import FileObject

    db = b3.fresh()
    try:
        assert db.get(FileObject, f1) is not None
    finally:
        db.close()


def test_problem_attach_rejects_missing_file(b3):
    task = _create(b3)
    resp = b3.client().patch(f"{BASE}/tasks/{task['id']}/problem", json={"file_ids": [999999]}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text


# ====================================================================== 3. 子任务备注与附件
def test_subtask_with_note_and_files(b3):
    task = _create(b3)
    tid = task["id"]
    fid = _file(b3, "log.txt")
    out = api_ok(
        b3.client().post(
            f"{BASE}/tasks/{tid}/subtasks",
            json={"title": "排查根因", "note": "已联系 DBA，等回执", "file_ids": [fid]},
            headers=b3.headers("alice"),
        ),
        201,
    )
    assert out["note"] == "已联系 DBA，等回执"
    assert out["file_ids"] == [fid]
    assert out["files"] and out["files"][0]["id"] == fid
    assert out["files"][0]["name"] == "log.txt"


def test_subtask_update_note_only(b3):
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "执行修复"}, headers=b3.headers("alice")), 201)
    out = api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"note": "已完成重跑"}, headers=b3.headers("alice"))
    )
    assert out["note"] == "已完成重跑"
    assert out["status"] == "todo", "只改备注不应影响状态"


def test_subtask_files_replace_and_clear(b3):
    task = _create(b3)
    tid = task["id"]
    f1, f2 = _file(b3), _file(b3)
    sub = api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤", "file_ids": [f1]}, headers=b3.headers("alice")), 201
    )
    # 整体覆盖
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"file_ids": [f2]}, headers=b3.headers("alice")))
    assert out["file_ids"] == [f2]
    # 清空
    out2 = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"file_ids": []}, headers=b3.headers("alice")))
    assert out2["file_ids"] == []
    assert out2["files"] == []


def test_subtask_files_limit(b3):
    task = _create(b3)
    resp = b3.client().post(
        f"{BASE}/tasks/{task['id']}/subtasks",
        json={"title": "太多附件", "file_ids": list(range(1, 12))},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text


def test_subtask_assignee_can_update_own_note_and_files(b3):
    """**该步骤处理人本人**可以改状态 / 备注 / 附件（干这活的人要能记录进展、传证据）。"""
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "我的步骤", "assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")),
        201,
    )
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"note": "我的进展"}, headers=b3.headers("bob")))
    assert out["note"] == "我的进展"

    fid = _file(b3, "evidence.txt")
    out2 = api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"file_ids": [fid]}, headers=b3.headers("bob"))
    )
    assert out2["file_ids"] == [fid]

    out3 = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"status": "doing"}, headers=b3.headers("bob")))
    assert out3["status"] == "doing"


def test_subtask_assignee_cannot_change_title_or_assignee(b3):
    """结构性字段（标题/说明/指派/排序）仍只允许接收人、组长、管理员。"""
    task = _create(b3)
    tid = task["id"]
    sub = api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "我的步骤", "assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")),
        201,
    )
    resp = b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"title": "改标题"}, headers=b3.headers("bob"))
    assert resp.status_code in (403, 404), resp.text
    resp2 = b3.client().patch(
        f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"assignee_id": b3.users["admin"]["id"]}, headers=b3.headers("bob")
    )
    assert resp2.status_code in (403, 404), resp2.text


# ====================================================================== 4. 总体进度
def test_progress_pending_receive_is_0(b3):
    task = _create(b3, receive_by_self=False)
    p = _progress(b3, task["id"])
    assert p["percent"] == 0
    assert p["stage"] == "待接收"


def test_progress_received_is_10(b3):
    task = _create(b3)  # 默认 received
    p = _progress(b3, task["id"])
    assert p["percent"] == 10
    assert p["stage"] == "已接收"


def test_progress_assigned_is_20(b3):
    task = _create(b3, assignee_id=b3.users["bob"]["id"])
    assert _progress(b3, task["id"])["percent"] == 20


def test_progress_processing_without_subtasks_is_40(b3):
    task = _create(b3)
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/start", json={}, headers=b3.headers("alice")))
    p = _progress(b3, task["id"])
    assert p["percent"] == 40
    assert p["stage"] == "处理中"


def test_progress_processing_scales_with_subtasks(b3):
    """处理中：30% 起，按子任务完成率最多涨到 80%（不越过待确认 90%）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    subs = []
    for i in range(4):
        subs.append(api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": f"步骤{i}号"}, headers=b3.headers("alice")), 201))

    assert _progress(b3, tid)["percent"] == 40, "0/4 完成 → 40%（与无子任务一致，拆分不倒退）"

    for idx, s in enumerate(subs):
        api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s['id']}", json={"status": "done"}, headers=b3.headers("alice")))
        expect = {0: 50, 1: 60, 2: 70, 3: 80}[idx]
        p = _progress(b3, tid)
        assert p["percent"] == expect, f"完成 {idx+1}/4 应为 {expect}%，实际 {p['percent']}"
        assert p["percent"] < 90, "处理中不能越过待确认的 90%"


def test_progress_resolved_is_90_and_closed_100(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/submit", json={"summary": "已修复"}, headers=b3.headers("alice")))
    assert _progress(b3, tid)["percent"] == 90
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/confirm", json={}, headers=b3.headers("alice")))
    p = _progress(b3, tid)
    assert p["percent"] == 100
    assert p["stage"] == "已关闭"


def test_progress_includes_subtask_counts(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    s1 = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤A"}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "步骤B"}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s1['id']}", json={"status": "done"}, headers=b3.headers("alice")))
    p = _progress(b3, tid)
    assert p["subtask_total"] == 2
    assert p["subtask_done"] == 1


# ====================================================================== 5. 列表带进度
def test_list_includes_progress(b3):
    t1 = _create(b3)  # received → 10
    t2 = _create(b3, receive_by_self=False)  # pending_receive → 0
    res = api_ok(b3.client().get(f"{BASE}/tasks", headers=b3.headers("alice")))
    by_id = {i["id"]: i for i in res["items"]}
    assert by_id[t1["id"]]["progress_info"]["percent"] == 10
    assert by_id[t2["id"]]["progress_info"]["percent"] == 0


def test_list_progress_reflects_subtasks(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    s = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": "唯一步骤"}, headers=b3.headers("alice")), 201)
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}/subtasks/{s['id']}", json={"status": "done"}, headers=b3.headers("alice")))
    res = api_ok(b3.client().get(f"{BASE}/tasks", headers=b3.headers("alice")))
    row = next(i for i in res["items"] if i["id"] == tid)
    assert row["progress_info"]["percent"] == 80, "1/1 完成 → 40+40=80%"
    assert row["progress_info"]["subtask_total"] == 1


def test_list_progress_no_n_plus_1_regression(b3):
    """多个任务同时有子任务时批量计算不报错、结果正确。"""
    ids = []
    for i in range(3):
        t = _create(b3, title=f"任务{i}")
        ids.append(t["id"])
        api_ok(b3.client().post(f"{BASE}/tasks/{t['id']}/start", json={}, headers=b3.headers("alice")))
        api_ok(b3.client().post(f"{BASE}/tasks/{t['id']}/subtasks", json={"title": "步骤"}, headers=b3.headers("alice")), 201)
    res = api_ok(b3.client().get(f"{BASE}/tasks", headers=b3.headers("alice")))
    rows = {i["id"]: i for i in res["items"]}
    for tid in ids:
        assert rows[tid]["progress_info"]["subtask_total"] == 1
        assert rows[tid]["progress_info"]["percent"] == 40


def test_progress_does_not_regress_when_splitting(b3):
    """拆分瞬间进度不能倒退：无子任务 40% → 拆完仍是 40%（而不是掉到更低）。"""
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("alice")))
    before = _progress(b3, tid)["percent"]
    assert before == 40
    for i in range(3):
        api_ok(b3.client().post(f"{BASE}/tasks/{tid}/subtasks", json={"title": f"拆步骤{i}号"}, headers=b3.headers("alice")), 201)
    assert _progress(b3, tid)["percent"] >= before, "拆分子任务后进度不应倒退"


def test_progress_monotonic_through_lifecycle(b3):
    """全生命周期进度必须单调不减：提出 0 → 接收 10 → 派发 20 → 处理 40 → 待确认 90 → 关闭 100。"""
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    seq = [_progress(b3, tid)["percent"]]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/receive", json={}, headers=b3.headers("alice")))
    seq.append(_progress(b3, tid)["percent"])
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/assign", json={"assignee_id": b3.users["bob"]["id"]}, headers=b3.headers("alice")))
    seq.append(_progress(b3, tid)["percent"])
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/start", json={}, headers=b3.headers("bob")))
    seq.append(_progress(b3, tid)["percent"])
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/submit", json={"summary": "已处理"}, headers=b3.headers("bob")))
    seq.append(_progress(b3, tid)["percent"])
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/confirm", json={}, headers=b3.headers("alice")))
    seq.append(_progress(b3, tid)["percent"])

    assert seq == [0, 10, 20, 40, 90, 100], f"进度阶梯不符：{seq}"
    assert seq == sorted(seq), "进度必须单调不减"


# ====================================================================== 建单附件（v1.8）
def test_create_task_accepts_up_to_10_attachments(b3):
    """「问题截图」改为「问题描述附件」后，上限从 5 提到 10（与详情页附件同口径）。"""
    ids = [_file(b3, f"f{i}.txt") for i in range(10)]
    task = _create(b3, file_ids=ids)
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("alice")))
    assert {s["id"] for s in detail["screenshots"]} == set(ids)


def test_create_task_rejects_more_than_10_attachments(b3):
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={"task_type": "ops", "title": "超限", "reporter_name": "张", "file_ids": list(range(1, 12))},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text


def test_attachments_expose_is_image(b3):
    """详情附件必须带 `is_image`——前端靠它决定「在线预览」还是「下载」（v1.8 附件化后）。"""
    img = _file(b3, "shot.png")
    doc = _file(b3, "log.txt")
    task = _create(b3, file_ids=[img, doc])
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("alice")))
    by_id = {s["id"]: s for s in detail["screenshots"]}
    assert by_id[img]["is_image"] is True
    assert by_id[doc]["is_image"] is False
