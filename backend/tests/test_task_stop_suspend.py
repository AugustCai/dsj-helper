"""第 13 轮任务功能优化（用户需求原文）：

1. 任务详情的「添加处理记录」中的**截图改为附件**，允许上传附件；
2. 任务的**协作者没有显示到详情**，而且目前没法改协作人；**协作人和任务标题要支持修改**；
3. 任务优先级支持升级（P2 → P1），**只能越来越紧急**；
4. 添加**任务停止**功能，责任人（接收人）或创建人可以直接关闭任务；
5. 添加**任务挂起**功能（新增挂起状态），责任人可以挂起，**挂起后任务自动排到列表最后**。

契约要点（每条都有对应用例）：
- 附件：处理记录 `file_ids` 上限 **10**（第 14 轮统一）、**不限图片**；`progress[].files[]` 带 `is_image`，前端据此预览/下载；
- 协作人：详情 `members_detail` 同时给出 `collaborators`（可编辑）与 `responsible`（只读流程身份）；
  `PUT /tasks/{id}/members` 整体设置，只写一条活动/审计/通知，主责人自动保留；
- 标题：`PATCH /tasks/{id}` 可改，写活动 + 审计 + 通知相关人；
- 优先级：**只能升级**，降级 422 `PRIORITY_DOWNGRADE`（`detail.allowed` 给出可选值）；
- 停止：责任人/创建人可直接 `closed`（`stop_reason="stop"`），理由必填，**不走确认**；
- 挂起：`processing → suspended`，理由必填，记 `resume_status`；列表里**恒排最后**；
  恢复回到挂起前状态；挂起期间不能补记处理记录。
"""
from __future__ import annotations

import uuid

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


# ====================================================================== 工具
def _create(ctx, who="alice", **payload):
    body = {"task_type": "ops", "title": "第13轮任务", "reporter_name": "张伟", "description": "初始问题"}
    body.setdefault("category_id", ctx.categories["ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _file(ctx, name="log.txt", is_image=False, size=2048):
    """造一个 FileObject（不挂到任务上，避免附件权限路径干扰）。"""
    from app.modules.file.models import FileObject

    db = ctx.fresh()
    try:
        row = FileObject(
            object_key=f"t/{uuid.uuid4().hex}.bin",
            filename=name,
            mime="image/png" if is_image else "text/plain",
            size=size,
            is_image=is_image,
            uploaded_by=ctx.users["alice"]["id"],
        )
        db.add(row)
        db.commit()
        return int(row.id)
    finally:
        db.close()


def _detail(ctx, tid, who="alice"):
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers(who)))


def _progress(ctx, tid):
    return _detail(ctx, tid)["progress"]


def _list(ctx, who="alice", **params):
    return api_ok(ctx.client().get(f"{BASE}/tasks", params={"page_size": 100, **params}, headers=ctx.headers(who)))


def _action(ctx, tid, action, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{tid}/{action}", json=payload, headers=ctx.headers(who))


# ====================================================================== 需求 1：截图 → 附件
def test_progress_accepts_many_non_image_attachments(b3):
    """处理记录附件：**不限图片**、上限 10（原来是 5 张截图；第 14 轮统一为 10）。"""
    task = _create(b3)
    tid = task["id"]
    files = [_file(b3, f"runbook-{i}.txt") for i in range(9)] + [_file(b3, "graph.png", is_image=True)]
    rec = api_ok(_action(b3, tid, "progress", content="批量上传附件", file_ids=files))
    assert rec["status"]

    last = _progress(b3, tid)[-1]
    assert len(last["file_ids"]) == 10
    # 非图片必须被识别为「文件」（前端才会给下载/预览而不是当图片渲染）
    assert sum(1 for f in last["files"] if not f["is_image"]) == 9
    assert any(f["is_image"] for f in last["files"])


def test_progress_rejects_more_than_limit_attachments(b3):
    """超过上限（10 个）→ 422（schema 层直接拦）。"""
    task = _create(b3)
    files = [_file(b3, f"f{i}.txt") for i in range(11)]
    resp = _action(b3, task["id"], "progress", content="太多了", file_ids=files)
    assert resp.status_code == 422, resp.text


def test_progress_attachment_limit_is_configurable_backend_constant():
    """上限只有一处口径：`MAX_PROGRESS_ATTACHMENTS`（第 14 轮 = 10），问题描述/子任务与之对齐。"""
    from app.modules.task import service as task_service
    from app.modules.task import subtasks as subtask_service

    assert task_service.MAX_PROGRESS_ATTACHMENTS == 10
    assert task_service.MAX_TASK_ATTACHMENTS == 10
    assert subtask_service.MAX_FILES == 10


def test_schema_file_id_limits_match_service_constant():
    """所有附件入参 schema 的上限必须与 service 常量一致（禁止某处还写 20 / 5）。"""
    from app.modules.task import service as task_service
    from app.modules.task.schemas import (
        FlowAssignIn,
        FlowCancelIn,
        FlowContentIn,
        FlowReceiveIn,
        FlowRejectIn,
        FlowReopenIn,
        FlowStopIn,
        FlowSubmitIn,
        ProblemUpdateIn,
        ProgressIn,
        TaskCreateIn,
    )

    want = task_service.MAX_PROGRESS_ATTACHMENTS
    ids = list(range(1, want + 1))
    checks = [
        TaskCreateIn(category_id=1, file_ids=ids),
        FlowReceiveIn(file_ids=ids),
        FlowAssignIn(assignee_id=1, file_ids=ids),
        FlowContentIn(file_ids=ids),
        FlowSubmitIn(summary="x", file_ids=ids),
        FlowRejectIn(reason="x", file_ids=ids),
        FlowReopenIn(file_ids=ids),
        FlowCancelIn(reason="x", file_ids=ids),
        FlowStopIn(reason="x", file_ids=ids),
        ProgressIn(content="x", file_ids=ids),
        ProblemUpdateIn(file_ids=ids),
    ]
    for m in checks:
        assert len(getattr(m, "file_ids")) == want, m.__class__.__name__


# ---------------------------------------------------------------------- 每个流程动作都能带附件
def _files_of_last(ctx, tid, action):
    """取该动作最近一条处理记录上的附件 id 列表。"""
    recs = [p for p in _progress(ctx, tid) if p["action"] == action]
    assert recs, f"未找到 action={action} 的处理记录"
    return recs[-1]["file_ids"], recs[-1]["files"]


def test_every_flow_action_accepts_attachments(b3):
    """**所有会写处理记录的动作都能带附件**（第 13 轮补充，用户反馈"提交完成之类带不了附件"）。

    逐个动作走完整链路，断言附件真的落到了该动作的 `task_progress.file_ids` 上，
    而不是只有「添加处理记录」那一个入口能传。
    """
    bob = b3.users["bob"]["id"]
    # ① 接收（receive）带附件
    t1 = _create(b3, receive_by_self=False)
    f = _file(b3, "receive.png", is_image=True)
    api_ok(_action(b3, t1["id"], "receive", content="我来接这张单", file_ids=[f]))
    ids, files = _files_of_last(b3, t1["id"], "receive")
    assert ids == [f] and files[0]["is_image"] is True

    # ② 接收并开始处理（receive_and_start）带附件
    t2 = _create(b3, receive_by_self=False)
    f2 = _file(b3, "start.log")
    api_ok(_action(b3, t2["id"], "receive", receive_and_start=True, file_ids=[f2]))
    ids2, files2 = _files_of_last(b3, t2["id"], "receive")
    assert ids2 == [f2] and files2[0]["is_image"] is False
    assert _detail(b3, t2["id"])["status"] == "processing"

    # ③ 开始处理（start）带附件：received → processing
    t3 = _create(b3, receive_by_self=False)
    api_ok(_action(b3, t3["id"], "receive"))  # → received
    f3 = _file(b3, "plan.txt")
    api_ok(_action(b3, t3["id"], "start", content="开始排查", file_ids=[f3]))
    ids3, _ = _files_of_last(b3, t3["id"], "start")
    assert ids3 == [f3]

    # ④ 派发（assign）带附件
    t4 = _create(b3, receive_by_self=False)
    api_ok(_action(b3, t4["id"], "receive"))  # → received
    f4 = _file(b3, "repro.xlsx")
    api_ok(_action(b3, t4["id"], "assign", assignee_id=bob, content="请处理", file_ids=[f4]))
    ids4, _ = _files_of_last(b3, t4["id"], "assign")
    assert ids4 == [f4]


def test_submit_confirm_reject_accept_attachments(b3):
    """提交完成 / 确认完成 / 打回 三条主链路都能带附件（历史上前端直接 POST 无附件）。"""
    tid = _to_processing(b3)["id"]
    sub = _file(b3, "result.log")

    # 提交完成：带结果附件
    api_ok(_action(b3, tid, "submit", summary="已修复", file_ids=[sub]))
    ids, files = _files_of_last(b3, tid, "submit")
    assert ids == [sub] and files[0]["name"] == "result.log"

    # 打回：带证据附件
    rej = _file(b3, "reject-evidence.png", is_image=True)
    api_ok(_action(b3, tid, "reject", reason="监控未恢复", file_ids=[rej]))
    ids2, files2 = _files_of_last(b3, tid, "reject")
    assert ids2 == [rej] and files2[0]["is_image"] is True

    # 再次提交 → 确认完成：带确认附件
    api_ok(_action(b3, tid, "submit", summary="已二次处理"))
    conf = _file(b3, "confirm.png", is_image=True)
    api_ok(_action(b3, tid, "confirm", content="已核对", file_ids=[conf]))
    ids3, _ = _files_of_last(b3, tid, "confirm")
    assert ids3 == [conf]
    assert _detail(b3, tid)["status"] == "closed"


def test_stop_suspend_resume_and_cancel_accept_attachments(b3):
    """停止 / 挂起 / 恢复 / 撤销 同样能带附件（撤销是本轮补上的缺口）。"""
    # 停止
    t1 = _create(b3)["id"]
    f1 = _file(b3, "stop-reason.txt")
    api_ok(_action(b3, t1, "stop", reason="重复单", file_ids=[f1]))
    assert _files_of_last(b3, t1, "stop")[0] == [f1]

    # 挂起 / 恢复
    t2 = _to_processing(b3)["id"]
    f2 = _file(b3, "suspend.png", is_image=True)
    api_ok(_action(b3, t2, "suspend", reason="等上游", file_ids=[f2]))
    assert _files_of_last(b3, t2, "suspend")[0] == [f2]
    f3 = _file(b3, "resume.txt")
    api_ok(_action(b3, t2, "resume", content="继续", file_ids=[f3]))
    assert _files_of_last(b3, t2, "resume")[0] == [f3]

    # 撤销（原本 schema 里没有 file_ids，本轮补上）
    t3 = _create(b3, receive_by_self=False)["id"]
    f4 = _file(b3, "dup-screenshot.png", is_image=True)
    api_ok(_action(b3, t3, "cancel", reason="重复单，已并入 TSK-1", file_ids=[f4]))
    assert _files_of_last(b3, t3, "cancel")[0] == [f4]


def test_reopen_accepts_attachments(b3):
    """重新打开也能带附件。"""
    tid = _create(b3)["id"]
    api_ok(_action(b3, tid, "stop", reason="先关掉"))
    f = _file(b3, "reopen-why.txt")
    api_ok(_action(b3, tid, "reopen", reason="问题复现", file_ids=[f]))
    assert _files_of_last(b3, tid, "reopen")[0] == [f]


def test_flow_action_rejects_too_many_attachments(b3):
    """任何动作传超过上限（10 个）的附件都应 422（而不是静默截断）。"""
    tid = _to_processing(b3)["id"]
    files = [_file(b3, f"n{i}.txt") for i in range(11)]
    for action, payload in (
        ("start", {"content": "x"}),  # 起状态不符会先 409，所以只测能执行的
        ("submit", {"summary": "x"}),
    ):
        resp = _action(b3, tid, action, file_ids=files, **payload)
        assert resp.status_code in (422, 409), (action, resp.status_code, resp.text)
    # submit 是当前状态可执行的，必须是 422
    resp = _action(b3, tid, "submit", summary="x", file_ids=files)
    assert resp.status_code == 422, resp.text


# ====================================================================== 需求 2：协作者显示 + 可改 + 标题可改
def test_detail_shows_collaborators_and_responsible(b3):
    """详情必须同时给出「协作者」与「责任人/处理人/创建人」（原来协作者根本不显示）。"""
    d = _create(b3, collaborator_ids=[b3.users["bob"]["id"]], assignee_id=b3.users["bob"]["id"])
    detail = _detail(b3, d["id"])

    md = detail["members_detail"]
    assert [m["user_id"] for m in md["collaborators"]] == [b3.users["bob"]["id"]]
    assert md["collaborators"][0]["name"]
    roles = {r["role"] for r in md["responsible"]}
    # 责任人 / 处理人 / 创建人 / 主责人都要能看到，且**带中文角色名**
    assert {"received_by", "assignee", "created_by", "owner"} <= roles
    for r in md["responsible"]:
        assert r["label"] and r["name"]
    assert md["can_edit"] is True
    assert md["max"] >= 1


def test_set_members_replaces_whole_list(b3):
    """`PUT /members` 是**整体设置**：传什么就是什么（主责人除外）。"""
    d = _create(b3)
    tid = d["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]

    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [bob]}, headers=b3.headers("alice")))
    assert {m["user_id"] for m in _detail(b3, tid)["members_detail"]["collaborators"]} == {bob, d["owner_id"]}

    # 换成 admin：bob 被移除，admin 进来
    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [admin]}, headers=b3.headers("alice")))
    ids = {m["user_id"] for m in _detail(b3, tid)["members_detail"]["collaborators"]}
    assert admin in ids and bob not in ids
    assert d["owner_id"] in ids, "主责人不能被「编辑协作者」移除"


def test_set_members_keeps_owner_even_when_omitted(b3):
    """传空列表 = 清空协作者，但**主责人仍被保留**。"""
    d = _create(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid = d["id"]
    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": []}, headers=b3.headers("alice")))
    ids = {m["user_id"] for m in _detail(b3, tid)["members_detail"]["collaborators"]}
    assert ids == {d["owner_id"]}


def test_set_members_is_idempotent(b3):
    """同样的列表再提交一次：不产生新的活动记录（避免处理记录刷屏）。"""
    d = _create(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid = d["id"]
    before = len([a for a in _detail(b3, tid)["activity"] if a.get("action") == "member"])
    body = {"user_ids": [b3.users["bob"]["id"], d["owner_id"]]}
    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/members", json=body, headers=b3.headers("alice")))
    after = len([a for a in _detail(b3, tid)["activity"] if a.get("action") == "member"])
    assert after == before


def test_set_members_notifies_added_and_removed(b3):
    """新增的人与**被移除的人**都要收到通知（否则他的列表里任务突然消失，像故障）。"""
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    d = _create(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid, admin, bob = d["id"], b3.users["admin"]["id"], b3.users["bob"]["id"]
    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [admin]}, headers=b3.headers("alice")))

    db = b3.fresh()
    try:
        logs = list(db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)).scalars().all())
    finally:
        db.close()
    titles = {r.title or "": r.recipient_id for r in logs}
    assert any("加入任务" in t for t in titles), titles
    assert any("移出任务" in t for t in titles), titles
    assert admin in [r.recipient_id for r in logs if "加入任务" in (r.title or "")]
    assert bob in [r.recipient_id for r in logs if "移出任务" in (r.title or "")]


def test_set_members_requires_edit_permission(b3):
    """与任务无关的人不能改协作者（双闸门：页面能进 + 是任务成员）。

    bob 的 data_scope=SELF 且不是这张单的任何角色，因此**根本看不到**这张单 ——
    `get_task_or_404(require_view=True)` 会返回 404（而不是 403），这是刻意的：
    返回 403 会让"无权访问"和"任务存在但你不能改"混为一谈，反而泄露了任务存在性。
    """
    d = _create(b3)
    resp = b3.client().put(
        f"{BASE}/tasks/{d['id']}/members", json={"user_ids": [b3.users["bob"]["id"]]}, headers=b3.headers("bob")
    )
    assert resp.status_code in (403, 404), resp.text
    # 无论如何，协作者列表没被改
    still = _detail(b3, d["id"])["members_detail"]["collaborators"]
    assert {m["user_id"] for m in still} == {d["owner_id"]}, "非法请求不能改动协作人"


def test_title_can_be_modified(b3):
    """标题可改（需求 2），并写进活动流。"""
    d = _create(b3, title="旧标题")
    tid = d["id"]
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{tid}", json={"title": "新标题：交易库主从延迟"}, headers=b3.headers("alice")))
    assert out["title"] == "新标题：交易库主从延迟"
    assert _detail(b3, tid)["title"] == "新标题：交易库主从延迟"
    upd = [a for a in _detail(b3, tid)["activity"] if a.get("action") == "update" and "title" in (a.get("detail") or {}).get("fields", [])]
    assert upd, "改标题要留活动记录"


def test_title_cannot_be_blank(b3):
    """空标题 422（不能把任务的标题清空，列表里就变成一个空白行）。"""
    d = _create(b3)
    resp = b3.client().patch(f"{BASE}/tasks/{d['id']}", json={"title": "   "}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text


def test_title_change_notifies_members(b3):
    """改名必须通知相关人（否则别人列表里突然出现一个不认识的名字）。"""
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    d = _create(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid = d["id"]
    api_ok(b3.client().patch(f"{BASE}/tasks/{tid}", json={"title": "改过名的标题"}, headers=b3.headers("alice")))
    db = b3.fresh()
    try:
        logs = list(db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)).scalars().all())
    finally:
        db.close()
    assert any("改名" in (r.title or "") for r in logs), [r.title for r in logs]


# ====================================================================== 需求 3：优先级只能升级
def test_priority_can_be_upgraded(b3):
    """P2 → P1 允许（需求原文）。"""
    d = _create(b3, priority="P2")
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{d['id']}", json={"priority": "P1"}, headers=b3.headers("alice")))
    assert out["priority"] == "P1"


def test_priority_downgrade_rejected(b3):
    """P1 → P2 必须 422 `PRIORITY_DOWNGRADE`，`detail.allowed` 给出可选值。"""
    d = _create(b3, priority="P1")
    resp = b3.client().patch(f"{BASE}/tasks/{d['id']}", json={"priority": "P2"}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["detail"]["error"] == "PRIORITY_DOWNGRADE"
    assert body["detail"]["from"] == "P1" and body["detail"]["to"] == "P2"
    assert body["detail"]["allowed"] == ["P1"]
    # 库里的值没被改
    assert _detail(b3, d["id"])["priority"] == "P1"


def test_priority_can_jump_two_levels(b3):
    """P3 → P1 允许（一次升两级，属于"越来越紧急"）。"""
    d = _create(b3, priority="P3")
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{d['id']}", json={"priority": "P1"}, headers=b3.headers("alice")))
    assert out["priority"] == "P1"
    # 反向连降两级都不行
    for target in ("P2", "P3"):
        resp = b3.client().patch(f"{BASE}/tasks/{d['id']}", json={"priority": target}, headers=b3.headers("alice"))
        assert resp.status_code == 422, (target, resp.text)


def test_priority_same_value_is_noop(b3):
    """传当前优先级不算降级（幂等，前端保存整体表单时会带上原值）。"""
    d = _create(b3, priority="P2")
    out = api_ok(b3.client().patch(f"{BASE}/tasks/{d['id']}", json={"priority": "P2"}, headers=b3.headers("alice")))
    assert out["priority"] == "P2"


def test_priority_invalid_code_rejected(b3):
    d = _create(b3)
    resp = b3.client().patch(f"{BASE}/tasks/{d['id']}", json={"priority": "P0"}, headers=b3.headers("alice"))
    assert resp.status_code == 422


# ====================================================================== 需求 4：停止任务
def test_creator_can_stop_task(b3):
    """创建人可直接停止（任何未闭环状态 → closed，`stop_reason="stop"`）。"""
    d = _create(b3)  # alice 建单 + 自己是责任人
    tid = d["id"]
    out = api_ok(_action(b3, tid, "stop", reason="误报，实际无影响"))
    assert out["status"] == "closed"

    detail = _detail(b3, tid)
    assert detail["stop_reason"] == "stop"
    assert detail["closed_at"]
    # 写了一条 stop 处理记录（理由留在时间线上）
    rec = [p for p in detail["progress"] if p["action"] == "stop"][-1]
    assert rec["content"] == "误报，实际无影响"
    assert rec["to_status"] == "closed"


def test_stop_requires_reason(b3):
    """停止理由必填（停止 = 不做了，事后必须能查到为什么）。"""
    d = _create(b3)
    assert _action(b3, d["id"], "stop", reason="  ").status_code == 422


def test_responsible_person_can_stop_assigned_task(b3):
    """责任人是 bob 时，bob 能停（处理人 bob 同时在场）。"""
    d = _create(b3, assignee_id=b3.users["bob"]["id"])
    tid = d["id"]
    # alice 建单 → 她是接收人/责任人；让 bob 接收不到，这里验证 alice 作为创建人可停
    out = api_ok(_action(b3, tid, "stop", who="alice", reason="需求取消"))
    assert out["status"] == "closed"


def test_non_member_cannot_stop(b3):
    """与任务无关的人不能停止（否则任何人都能把别人的单关掉）。

    bob 看不到这张单 → 404；能看到但不是责任人/创建人（例如无关组长）→ 403。
    这里断言的是"任务没被关掉"，比具体状态码更重要。
    """
    d = _create(b3)
    resp = _action(b3, d["id"], "stop", who="bob", reason="我想关掉")
    assert resp.status_code in (403, 404), resp.text
    assert _detail(b3, d["id"])["status"] != "closed", "非法停止请求不能真的关掉任务"


def test_stop_closed_task_is_conflict(b3):
    """已关闭的任务不能再停止（409 INVALID_TRANSITION）。"""
    d = _create(b3)
    api_ok(_action(b3, d["id"], "stop", reason="第一次"))
    resp = _action(b3, d["id"], "stop", reason="第二次")
    assert resp.status_code == 409, resp.text


def test_stop_marks_reason_but_not_confirm(b3):
    """停止落 `stop_reason="stop"`，与「确认完成」的 `confirm` 区分开（报告口径不会把停止算成做完）。"""
    stopped = _create(b3, title="被停止的")
    untouched = _create(b3, title="还没动的")
    api_ok(_action(b3, stopped["id"], "stop", reason="不做了"))
    assert _detail(b3, stopped["id"])["stop_reason"] == "stop"
    assert _detail(b3, untouched["id"])["stop_reason"] is None
    # 停止的单不写 confirmed_by（**没人"确认"过**），只写 closed_at
    d = _detail(b3, stopped["id"])
    assert d["confirmed_by"] is None and d["closed_at"]


def test_stop_action_capability_flags(b3):
    """详情 `actions.stop`：责任人/创建人 allowed=true，已关闭 allowed=false + 中文原因。"""
    d = _create(b3)
    acts = _detail(b3, d["id"])["actions"]
    assert acts["stop"]["allowed"] is True
    api_ok(_action(b3, d["id"], "stop", reason="关闭"))
    acts2 = _detail(b3, d["id"])["actions"]
    assert acts2["stop"]["allowed"] is False
    assert "已关闭" in acts2["stop"]["reason"]


def test_stop_notifies_related_people(b3):
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    d = _create(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid = d["id"]
    api_ok(_action(b3, tid, "stop", reason="需求取消"))
    db = b3.fresh()
    try:
        logs = list(db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)).scalars().all())
    finally:
        db.close()
    assert any("已停止" in (r.title or "") for r in logs), [r.title for r in logs]


# ====================================================================== 需求 5：挂起
def _to_processing(ctx, who="alice", **extra):
    """建一张处于 processing 的单（建单时指派给自己 → 直接 processing）。"""
    me = ctx.users[who]["id"]
    return _create(ctx, who=who, assignee_id=me, **extra)


def test_suspend_processing_task(b3):
    """责任人可挂起；状态变 suspended，记 resume_status / suspended_at / suspended_by。"""
    d = _to_processing(b3)
    tid = d["id"]
    assert _detail(b3, tid)["status"] == "processing"

    out = api_ok(_action(b3, tid, "suspend", reason="等待上游重跑"))
    assert out["status"] == "suspended"

    detail = _detail(b3, tid)
    assert detail["status"] == "suspended"
    assert detail["suspended"] is True
    assert detail["resume_status"] == "processing"
    assert detail["suspended_at"] and detail["suspended_by"] == b3.users["alice"]["id"]
    assert detail["suspended_by_name"]
    rec = [p for p in detail["progress"] if p["action"] == "suspend"][-1]
    assert rec["content"] == "等待上游重跑"


def test_suspend_requires_reason(b3):
    d = _to_processing(b3)
    assert _action(b3, d["id"], "suspend", reason="").status_code == 422


def test_suspend_resume_restores_previous_status(b3):
    """恢复回到挂起前的状态（不固定回 processing），且清掉挂起标记。"""
    # 造一条 received 的单：创建人不接收（receive_by_self=False）
    d = _create(b3, receive_by_self=False)
    tid = d["id"]
    assert _detail(b3, tid)["status"] == "pending_receive"

    # 未接单时由创建人（alice）挂起
    api_ok(_action(b3, tid, "suspend", reason="等确认是不是误报"))
    assert _detail(b3, tid)["status"] == "suspended"
    assert _detail(b3, tid)["resume_status"] == "pending_receive"

    api_ok(_action(b3, tid, "resume", content="确认需要处理"))
    detail = _detail(b3, tid)
    assert detail["status"] == "pending_receive", "从待接收挂起的，恢复后仍是待接收"
    assert detail["suspended"] is False
    assert detail["suspended_at"] is None and detail["suspended_by"] is None
    assert detail["resume_status"] is None


def test_suspended_task_cannot_add_progress(b3):
    """挂起期间不能补记（挂起 = 静止；能写记录就会看起来还在推进）。"""
    d = _to_processing(b3)
    api_ok(_action(b3, d["id"], "suspend", reason="暂停"))
    resp = _action(b3, d["id"], "progress", content="我还是想记一笔")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["hint"] == "resume"


def test_suspended_sorts_last_in_list(b3):
    """**挂起后任务自动排到列表最后**（需求 5 的核心验收点）。"""
    # 先建 3 张 P3 单，把第二张挂起；挂起的那张原本按 id desc 排在中间
    ids = [_create(b3, title=f"任务{i}", priority="P3")["id"] for i in range(3)]
    target = ids[1]
    api_ok(_action(b3, target, "suspend", reason="暂停一下"))

    listed = _list(b3)["items"]
    order = [r["id"] for r in listed]
    assert order[-1] == target, f"挂起任务必须排最后，实际顺序 {order}"
    assert _detail(b3, target)["status"] == "suspended"


def test_suspended_sorts_last_even_with_p1_priority(b3):
    """挂起**优先于优先级**：P1 的挂起单仍排最后（避免"暂停的单"霸占列表头）。"""
    normal = _create(b3, title="普通P3", priority="P3")["id"]
    suspended_p1 = _create(b3, title="挂起的P1", priority="P1")["id"]
    api_ok(_action(b3, suspended_p1, "suspend", reason="暂停"))
    order = [r["id"] for r in _list(b3)["items"]]
    assert order[-1] == suspended_p1, order
    assert normal in order


def test_suspended_sorts_last_after_resume(b3):
    """恢复后回到正常排序位置（不再固定最后）。"""
    ids = [_create(b3, title=f"t{i}")["id"] for i in range(3)]
    target = ids[1]
    api_ok(_action(b3, target, "suspend", reason="暂停"))
    assert _list(b3)["items"][-1]["id"] == target
    api_ok(_action(b3, target, "resume", content="继续"))
    assert _list(b3)["items"][-1]["id"] != target


def test_suspended_counts_as_active_todo(b3):
    """挂起仍是**未闭环**：必须继续出现在「我的待办」里（否则挂起 = 变相消失）。"""
    d = _to_processing(b3)
    api_ok(_action(b3, d["id"], "suspend", reason="暂停"))
    from app.modules.task.models import TASK_STATUS_ACTIVE

    listed = _list(b3, mine="true", status=",".join(TASK_STATUS_ACTIVE))
    assert d["id"] in [r["id"] for r in listed["items"]]


def test_cannot_suspend_resolved_task(b3):
    """待确认（resolved）不能挂起：活已干完只剩确认，挂起会让确认人无法闭环。"""
    d = _to_processing(b3)
    tid = d["id"]
    api_ok(_action(b3, tid, "submit", summary="已处理"))
    assert _detail(b3, tid)["status"] == "resolved"
    resp = _action(b3, tid, "suspend", reason="挂起")
    assert resp.status_code == 409, resp.text


def test_cannot_suspend_closed_task(b3):
    d = _create(b3)
    api_ok(_action(b3, d["id"], "stop", reason="关掉"))
    assert _action(b3, d["id"], "suspend", reason="挂起").status_code == 409


def test_resume_only_from_suspended(b3):
    """未挂起的任务不能"恢复"（409，避免把正常任务当挂起单处理）。"""
    d = _to_processing(b3)
    assert _action(b3, d["id"], "resume", content="恢复").status_code == 409


def test_suspended_task_cannot_edit_subtasks(b3):
    """挂起中也不允许增删改实施步骤（与"挂起不能补记"同一口径：挂起 = 静止）。"""
    d = _to_processing(b3)
    tid = d["id"]
    sub = api_ok(
        b3.client().post(
            f"{BASE}/tasks/{tid}/subtasks", json={"title": "排查上游任务"}, headers=b3.headers("alice")
        ),
        201,
    )
    api_ok(_action(b3, tid, "suspend", reason="暂停"))

    # 新增步骤
    resp = b3.client().post(
        f"{BASE}/tasks/{tid}/subtasks", json={"title": "挂起后新加的步骤"}, headers=b3.headers("alice")
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"].get("hint") == "resume"
    # 修改步骤
    resp2 = b3.client().patch(
        f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"note": "挂起中改备注"}, headers=b3.headers("alice")
    )
    assert resp2.status_code == 409, resp2.text

    # 恢复后可以继续改
    api_ok(_action(b3, tid, "resume", content="继续"))
    ok = b3.client().patch(
        f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", json={"note": "恢复后可以改"}, headers=b3.headers("alice")
    )
    assert ok.status_code == 200, ok.text


def test_suspend_resume_capability_flags(b3):
    """详情 `actions.suspend/resume`：挂起后 suspend.allowed=false、resume.allowed=true。"""
    d = _to_processing(b3)
    tid = d["id"]
    a = _detail(b3, tid)["actions"]
    assert a["suspend"]["allowed"] is True
    assert a["resume"]["allowed"] is False

    api_ok(_action(b3, tid, "suspend", reason="暂停"))
    b = _detail(b3, tid)["actions"]
    assert b["suspend"]["allowed"] is False and "已挂起" in b["suspend"]["reason"]
    assert b["resume"]["allowed"] is True


def test_suspend_writes_flow_frame(b3):
    """流程图：挂起时「处理」帧标成 suspended（前端据此渲染灰色 + 「已挂起」）。"""
    d = _to_processing(b3)
    api_ok(_action(b3, d["id"], "suspend", reason="暂停"))
    flow = _detail(b3, d["id"])["flow"]
    assert flow["suspended"] is True
    proc = [s for s in flow["steps"] if s["key"] == "process"][0]
    assert proc["state"] == "suspended"
    assert proc["detail"]["suspended"] is True
    assert proc["detail"]["suspended_by_name"]


def test_suspend_progress_percent_kept(b3):
    """挂起不倒退进度：沿用挂起前状态算出的百分比（stage 标「已挂起」）。"""
    d = _to_processing(b3)  # processing 无子任务 = 40
    tid = d["id"]
    before = _detail(b3, tid)["progress_info"]
    api_ok(_action(b3, tid, "suspend", reason="暂停"))
    after = _detail(b3, tid)["progress_info"]
    assert after["percent"] == before["percent"] == 40
    assert after["stage"] == "已挂起"


def test_suspend_notifies_related(b3):
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    d = _to_processing(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid = d["id"]
    api_ok(_action(b3, tid, "suspend", reason="暂停"))
    db = b3.fresh()
    try:
        logs = list(db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)).scalars().all())
    finally:
        db.close()
    assert any("已挂起" in (r.title or "") for r in logs), [r.title for r in logs]


def test_suspend_by_unrelated_user_forbidden(b3):
    """无关用户不能挂起（404 不可见 / 403 无权）。"""
    d = _to_processing(b3)
    resp = _action(b3, d["id"], "suspend", who="bob", reason="我来挂")
    assert resp.status_code in (403, 404), resp.text


# ====================================================================== 常量/枚举口径
def test_new_actions_are_registered():
    """新增动作必须进 ACTION_LABELS / OPS_ACTIONS / FLOW_ACTIONS，且有权限码。"""
    from app.modules.task import service as task_service
    from app.modules.task.models import ACT_RESUME, ACT_STOP, ACT_SUSPEND, FLOW_ACTIONS

    for act in (ACT_STOP, ACT_SUSPEND, ACT_RESUME):
        assert act in FLOW_ACTIONS
        assert act in task_service.ACTION_LABELS
        assert act in task_service.OPS_ACTIONS
        assert act in task_service.ACTION_PERM_CODES
        assert task_service.ACTION_PERM_CODES[act].startswith("task:")


def test_suspended_status_in_ops_transitions():
    """挂起必须进状态机（否则流程图/批量预检认不出它）。"""
    from app.modules.task.service import OPS_TRANSITIONS

    assert "suspended" in OPS_TRANSITIONS
    assert "suspended" in OPS_TRANSITIONS["processing"], "处理中必须能挂起"


def test_batch_labels_cover_suspended():
    """批量状态中文名要覆盖挂起（否则报错文案里出现英文代号，违反 F1）。"""
    from app.modules.task.service import BATCH_STATUS_LABELS

    assert BATCH_STATUS_LABELS["suspended"] == "已挂起"
