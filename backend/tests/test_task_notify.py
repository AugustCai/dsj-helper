"""任务通知必须真正写入 `notify_log`（docs/18 §6.2 / R7 存量缺陷回归）。

历史缺陷：`task/service.py` 的 `_notify()` 曾 `from app.modules.notify.service import notify_inapp`，
而实际导出名是 `send_inapp`；`ImportError` 被 `except ImportError: return` 静默吞掉，
导致**全部任务通知从未真正发出**。本文件守住这一点：
- 建任务、流转、评论、协作者、编辑权申请都必须落 `notify_log`；
- 通知带 `link=/task/{id}`（点开可直达）；
- 试运行模式（docs/06 §9）下静默：`status='skipped'`，不产生 `sent`。
"""
from __future__ import annotations

from sqlalchemy import select

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "通知测试任务", "reporter_name": "张伟", "description": "问题"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _logs(ctx, task_id):
    from app.modules.alert.models import NotifyLog

    db = ctx.fresh()
    try:
        return list(
            db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == task_id)).scalars().all()
        )
    finally:
        db.close()


def _post(ctx, task_id, action, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{task_id}/{action}", json=payload, headers=ctx.headers(who))


# ====================================================================== 回归
def test_notify_helper_imports_existing_symbol():
    """直接回归：`_notify` 导入的符号必须真实存在（防止再次写错函数名）。"""
    import app.modules.notify.service as notify_service

    assert hasattr(notify_service, "send_inapp")
    assert not hasattr(notify_service, "notify_inapp")

    from app.modules.task import service as task_service

    src = open(task_service.__file__, encoding="utf-8").read()
    assert "send_inapp" in src
    # 不允许再出现「从 notify 模块 import notify_inapp」这种写法（注释里提到历史缺陷不算）
    assert "import notify_inapp" not in src


def test_create_notifies_assignee_and_writes_log(b3):
    task = _create(b3, assignee_id=b3.users["bob"]["id"])
    logs = _logs(b3, task["id"])
    assert logs, "建任务必须落通知（历史缺陷：通知被静默吞掉）"
    assert all(r.status != "skipped" for r in logs)
    bob_logs = [r for r in logs if r.recipient_id == b3.users["bob"]["id"]]
    assert bob_logs, "被指派处理的人应收到通知"
    assert any(r.link and f"/task/{task['id']}" in r.link for r in logs), "通知应带任务跳转链接"


def test_flow_actions_write_notifications(b3):
    # 代录待认领：由**他人**认领，才会产生"接收"通知（自己接自己的单不通知自己）
    task = _create(b3, receive_by_self=False)
    tid = task["id"]
    api_ok(_post(b3, tid, "receive", who="admin"))
    logs = _logs(b3, tid)
    titles = " ".join(r.title or "" for r in logs)
    assert "接收" in titles, titles

    api_ok(_post(b3, tid, "start", who="admin"))
    api_ok(_post(b3, tid, "submit", who="admin", summary="已处理"))
    titles2 = " ".join(r.title or "" for r in _logs(b3, tid))
    assert "处理中" in titles2 or "开始处理" in titles2, titles2
    assert "待确认" in titles2 or "提交" in titles2, titles2

    api_ok(_post(b3, tid, "confirm", who="admin"))
    logs2 = _logs(b3, tid)
    assert any("已关闭" in (r.title or "") or "确认" in (r.title or "") for r in logs2)


def test_comment_notifies_members(b3):
    task = _create(b3, collaborator_ids=[b3.users["bob"]["id"]])
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/comments", json={"content": "请看一下"}, headers=b3.headers("alice")), 201)
    logs = _logs(b3, tid)
    assert any(r.recipient_id == b3.users["bob"]["id"] and "评论" in (r.title or "") for r in logs)


def test_add_member_notifies_new_member(b3):
    task = _create(b3)
    tid = task["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/members", json={"user_ids": [b3.users["bob"]["id"]]}, headers=b3.headers("alice")))
    logs = _logs(b3, tid)
    assert any(r.recipient_id == b3.users["bob"]["id"] and "加入任务" in (r.title or "") for r in logs)


def test_trial_mode_silences_task_notifications(b3):
    """试运行模式下任务通知同样静默（status=skipped），不产生 sent。"""
    from app.modules.audit.router import set_config

    db = b3.fresh()
    try:
        set_config(db, "trial.enabled", True, description="test")
        db.commit()
    finally:
        db.close()

    task = _create(b3, assignee_id=b3.users["bob"]["id"])
    logs = _logs(b3, task["id"])
    assert logs, "试运行下也应落库（便于追溯）"
    assert all(r.status == "skipped" for r in logs), [(r.status, r.error) for r in logs]
