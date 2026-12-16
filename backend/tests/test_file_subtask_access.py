"""子任务附件「上传者 ≠ 下载者」的读取权限回归（bug：任务负责人下载子任务附件报 403）。

用户反馈：**被指派人在实施步骤里上传附件后，任务负责人下载报 403**；上传者本人一切正常。

根因（`file/service.can_read`）：早期只拿 `file_object.biz_id` 去 `task` 表查一条任务，
查到且 `can_view` 才放行。于是只要 `biz_id` 不是"这条子任务所属的任务 id"，负责人就永远读不到：

1. **存量数据**：旧前端 `TaskSubtaskPanel.vue` 上传时**没带** `biz_type`/`biz_id` →
   两个字段都是 NULL，除上传者与管理员外**任何人不��读**；
2. **存成了子任务 id**：`biz_id` 指向 `task_subtask.id` 而不是 `task.id`，
   拿子任务 id 去 `task` 表查 → 查到的是**另一条毫不相干的任务**（或查不到）→ 负责人被拒，
   更糟的是 id 恰好撞上一条"该用户可见的任务"时会**静默越权放行**。

为什么只在"别人下载"时暴露：`can_read` 第一分支是 `uploaded_by == current.id`，
**上传者本人短路放行**，所以指派人在自己那里看永远是 200，负责人一打开就 403。

修复（`_owning_task_ids`）：先认真实任务，其次把子任务 id 换算成其 `task_id`，
最后反查"哪个子任务的 `file_ids` 引用了这个文件"作为兜底；解析不出归属的仍不放行（不静默放开）。
"""
from __future__ import annotations

import pytest

from tests.test_b3_sample import api_ok, b3, category_id_of  # noqa: F401  - fixture

BASE = "/api/v1"


# ====================================================================== 工具
def _task(ctx, who: str = "alice", **extra) -> int:
    body = {
        "task_type": "ops",
        "title": "订单表数据未更新",
        "reporter_name": "张伟",
        "description": "昨日订单表数据未更新",
        "category_id": category_id_of(ctx),
        "receive_by_self": True,
    }
    body.update(extra)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)["id"]


def _subtask(ctx, tid: int, assignee: str, who: str = "alice") -> int:
    res = api_ok(
        ctx.client().post(
            f"{BASE}/tasks/{tid}/subtasks",
            json={"title": "核查源库", "assignee_id": ctx.users[assignee]["id"]},
            headers=ctx.headers(who),
        ),
        201,
    )
    return res["id"]


def _upload(ctx, who: str, *, name: str = "证据.txt", biz: dict | None = None) -> int:
    """走真实上传接口（与前端 `upload('/files', ...)` 同路径）。`biz=None` 模拟旧前端不带归属。"""
    res = api_ok(
        ctx.client().post(
            f"{BASE}/files",
            files={"file": (name, b"hello", "text/plain")},
            data=biz or {},
            headers=ctx.headers(who),
        ),
        201,
    )
    return res["id"]


def _attach(ctx, tid: int, sid: int, fid: int, who: str = "alice") -> None:
    api_ok(
        ctx.client().patch(
            f"{BASE}/tasks/{tid}/subtasks/{sid}",
            json={"file_ids": [fid]},
            headers=ctx.headers(who),
        )
    )


def _download(ctx, who: str, fid: int) -> int:
    return ctx.client().get(f"{BASE}/files/{fid}?download=1", headers=ctx.headers(who)).status_code


def _extra_user(ctx, username: str) -> str:
    """新建一个与任务毫无关系的账号（无角色 → 数据范围 SELF、看不到别人的任务）。"""
    from tests.test_b3_sample import _make_user, _token_for

    uid = _make_user(ctx.db, username=username, display_name=username)
    ctx.db.commit()
    ctx.users[username] = {"id": uid, "token": _token_for(uid)}
    return username


# ====================================================================== 三条归属路径
@pytest.mark.parametrize(
    "biz_kind",
    ["normal", "legacy_null", "subtask_id"],
    ids=["正常(biz_id=任务id)", "存量(biz_type/biz_id 为 NULL)", "误存(biz_id=子任务id)"],
)
def test_owner_can_download_assignee_attachment(b3, biz_kind):
    """**负责人**必须能下载**被指派人**上传的子任务附件 —— 三种归属形态都要放行。"""
    ctx = b3
    tid = _task(ctx)
    sid = _subtask(ctx, tid, "bob")

    if biz_kind == "normal":
        fid = _upload(ctx, "bob", biz={"biz_type": "task", "biz_id": str(tid)})
    elif biz_kind == "legacy_null":
        fid = _upload(ctx, "bob")  # 旧前端：不带 biz_type/biz_id
    else:
        fid = _upload(ctx, "bob", biz={"biz_type": "task", "biz_id": str(sid)})  # 误存子任务 id

    _attach(ctx, tid, sid, fid, who="bob")

    assert _download(ctx, "alice", fid) == 200, "任务负责人读不到被指派人上传的子任务附件"
    assert _download(ctx, "bob", fid) == 200, "上传者本人应始终可读"
    assert _download(ctx, "admin", fid) == 200, "管理员应始终可读"


def test_assignee_can_download_owner_attachment(b3):
    """反向同样要求：负责人上传的附件，被指派人也能读（子任务附件对任务参与者互通）。"""
    ctx = b3
    tid = _task(ctx)
    sid = _subtask(ctx, tid, "bob")
    fid = _upload(ctx, "alice", name="负责人补充.txt", biz={"biz_type": "task", "biz_id": str(tid)})
    _attach(ctx, tid, sid, fid, who="alice")

    assert _download(ctx, "bob", fid) == 200


# ====================================================================== 不能放宽
def test_unrelated_user_still_forbidden(b3):
    """**修复不能变成"谁都能读"**：与任务无关的人必须 403（含存量 NULL 归属的附件）。"""
    ctx = b3
    tid = _task(ctx)
    sid = _subtask(ctx, tid, "bob")
    fid_legacy = _upload(ctx, "bob")  # 归属为 NULL —— 兜底逻辑最容易被写宽的那一类
    fid_normal = _upload(ctx, "bob", biz={"biz_type": "task", "biz_id": str(tid)})
    _attach(ctx, tid, sid, fid_legacy, who="bob")

    outsider = _extra_user(ctx, "b3_outsider")
    assert _download(ctx, outsider, fid_legacy) == 403, "无关用户不能因为附件挂在别人的步骤上就读到"
    assert _download(ctx, outsider, fid_normal) == 403


def test_unowned_attachment_not_readable_by_strangers(b3):
    """既没有归属、也没有任何子任务引用的"孤儿"附件 → 除上传者/管理员外一律 403。"""
    ctx = b3
    fid = _upload(ctx, "bob")
    outsider = _extra_user(ctx, "b3_stranger")
    assert _download(ctx, "bob", fid) == 200
    assert _download(ctx, "admin", fid) == 200
    assert _download(ctx, outsider, fid) == 403


def test_subtask_id_does_not_leak_other_task(b3):
    """`biz_id` 误存子任务 id 时，**不能**因为 id 恰好撞上另一条任务而把可见性算错。

    早期实现直接 `db.get(Task, biz_id)`：id 撞上 b 的任务就会按 b 的可见性判定，
    属于**静默越权**；修复后按真实归属（子任务的 `task_id`）判定。
    """
    ctx = b3
    # bob 自己的任务（alice 不可见）
    bob_tid = _task(ctx, who="bob")
    # alice 的任务 + 子任务，附件 biz_id 故意写成 bob 的任务 id
    alice_tid = _task(ctx, who="alice")
    sid = _subtask(ctx, alice_tid, "bob")
    fid = _upload(ctx, "bob", biz={"biz_type": "task", "biz_id": str(bob_tid)})
    _attach(ctx, alice_tid, sid, fid, who="alice")

    # 负责人（alice）要能读：真实归属是 alice 的任务
    assert _download(ctx, "alice", fid) == 200
    # 上传者 bob 也能读（上传者短路）
    assert _download(ctx, "bob", fid) == 200


def test_json_payload_attachment_still_works(b3):
    """任务正文/处理记录里引用的附件（正常 `biz_type=task` + 真实任务）不受重构影响。"""
    ctx = b3
    tid = _task(ctx)
    fid = _upload(ctx, "alice", name="正文附件.txt", biz={"biz_type": "task", "biz_id": str(tid)})
    # 子任务没有引用它，仅靠 biz_id 命中
    assert _download(ctx, "alice", fid) == 200


# ====================================================================== 处理记录 / 流程动作附件（v1.20 回归）
def _raw_status(ctx, who: str, fid: int) -> int:
    return ctx.client().get(f"{BASE}/files/{fid}/raw", headers=ctx.headers(who)).status_code


def test_progress_attachment_readable_by_subtask_assignee(b3):
    """任务详情「添加处理记录」上传的附件：子任务被指派人预览/下载不能 403。

    复现路径（用户反馈）：弹窗 `AddProgressDialog` 上传时没带 `biz_type/biz_id`，
    后端只把 file_id 写进 `task_progress.file_ids` → 上传者本人能看，
    任务里其他可见人（被指派实施人）打开详情预览就 403。
    修复后写入时挂到任务上；存量 NULL 归属由 `_owning_task_ids` 反查处理记录兜底。
    """
    ctx = b3
    tid = _task(ctx)
    _subtask(ctx, tid, "bob")
    fid = _upload(ctx, "alice", name="处理记录附件.txt")  # 模拟弹窗：不带 biz_*
    api_ok(
        ctx.client().post(
            f"{BASE}/tasks/{tid}/progress",
            json={"content": "已排查源库连接", "file_ids": [fid]},
            headers=ctx.headers("alice"),
        )
    )

    # 新写入：bob（子任务被指派人，非上传者）也能预览与下载
    assert _raw_status(ctx, "bob", fid) == 200
    assert _download(ctx, "bob", fid) == 200
    assert _raw_status(ctx, "alice", fid) == 200

    # 存量数据兼容：把 biz_* 清空（历史弹窗上传的形态），仍应通过 task_progress 反查放行
    from app.modules.file.models import FileObject

    sess = ctx.fresh()
    row = sess.get(FileObject, fid)
    row.biz_type = None
    row.biz_id = None
    sess.commit()
    sess.close()
    assert _raw_status(ctx, "bob", fid) == 200

    # 无关用户仍然 403
    outsider = _extra_user(ctx, "b3_progress_outsider")
    assert _raw_status(ctx, outsider, fid) == 403


def test_assign_attachment_readable_by_assignee(b3):
    """「派发任务」弹窗上传的附件：被派发处理人必须能预览/下载（同样无 biz_* 上传）。"""
    ctx = b3
    tid = _task(ctx)
    fid = _upload(ctx, "alice", name="派发说明.txt")
    api_ok(
        ctx.client().post(
            f"{BASE}/tasks/{tid}/assign",
            json={"assignee_id": ctx.users["bob"]["id"], "content": "材料见附件", "file_ids": [fid]},
            headers=ctx.headers("alice"),
        )
    )
    assert _raw_status(ctx, "bob", fid) == 200
    assert _download(ctx, "bob", fid) == 200
    assert _raw_status(ctx, "alice", fid) == 200

    outsider = _extra_user(ctx, "b3_assign_outsider")
    assert _raw_status(ctx, outsider, fid) == 403


def test_subtask_create_attachment_without_biz_is_readable_by_assignee(b3):
    """新建步骤时随请求带来的附件（旧客户端不带 biz_*）也必须挂到任务上，被指派人可读。"""
    ctx = b3
    tid = _task(ctx)
    fid = _upload(ctx, "alice", name="步骤材料.txt")
    api_ok(
        ctx.client().post(
            f"{BASE}/tasks/{tid}/subtasks",
            json={"title": "核查源库", "assignee_id": ctx.users["bob"]["id"], "file_ids": [fid]},
            headers=ctx.headers("alice"),
        ),
        201,
    )
    assert _raw_status(ctx, "bob", fid) == 200
    assert _download(ctx, "bob", fid) == 200


def test_task_problem_attachment_readable_by_subtask_assignee(b3):
    """建单时上传的问题描述附件：子任务被指派人进入任务详情可预览/下载（端到端）。"""
    ctx = b3
    fid = _upload(ctx, "alice", name="建单材料.txt", biz=None)
    tid = _task(ctx, file_ids=[fid])
    _subtask(ctx, tid, "bob")
    assert _raw_status(ctx, "bob", fid) == 200
    assert _download(ctx, "bob", fid) == 200
