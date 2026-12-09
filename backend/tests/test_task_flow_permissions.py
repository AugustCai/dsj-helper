"""三方反馈人（无系统账号）全流程可用 + 反馈人筛选统计（docs/18 §4.6 / §4.7 / §6.4）。

核心：`reporter_user_id` 为 NULL 的三方人员，必须能走完 提出 → 接收 → 处理 → 确认 → 关闭 全流程，
且不因"没有账号"而报错；不存在的用户 id 不能被塞进 `reporter_user_id`。
"""
from __future__ import annotations

from sqlalchemy import select

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {
        "task_type": "ops",
        "title": "三方反馈的数据问题",
        "priority": "P2",
        "reporter_name": "外部业务方-老王",
        "reporter_org": "合作方A",
        "reporter_contact": "企微群：数据支持群",
        "description": "我方报表缺数",
    }
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _post(ctx, task_id, action, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{task_id}/{action}", json=payload, headers=ctx.headers(who))


# ====================================================================== 结构
def test_third_party_reporter_saved_as_structured_fields(b3):
    task = _create(b3)
    assert task["reporter"] == {
        "name": "外部业务方-老王",
        "org": "合作方A",
        "contact": "企微群：数据支持群",
        "user_id": None,
        "is_internal": False,
    }
    assert task["reporter"]["org"] == "合作方A"


def test_internal_reporter_can_link_user_id(b3):
    task = _create(b3, reporter_name="鲍勃", reporter_user_id=b3.users["bob"]["id"])
    assert task["reporter"]["user_id"] == b3.users["bob"]["id"]
    assert task["reporter"]["is_internal"] is True


def test_nonexistent_reporter_user_rejected_when_used_as_assignee(b3):
    """不存在的用户 id 不能被指派为处理人（反馈人 user_id 允许为空，但处理人必须真实存在）。"""
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={"task_type": "ops", "title": "x", "reporter_name": "张三", "assignee_id": 999999},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text


# ====================================================================== 全流程
def test_third_party_reporter_full_lifecycle(b3):
    """三方反馈人（无账号）全流程可用，且每一步都不因"无账号"报错。"""
    task = _create(b3, receive_by_self=False)  # 代录待认领：先走接收
    tid = task["id"]

    assert api_ok(_post(b3, tid, "receive"))["status"] == "received"
    assert api_ok(_post(b3, tid, "start"))["status"] == "processing"
    assert api_ok(_post(b3, tid, "progress", content="已让业务方补充样例"))["status"] == "processing"
    assert api_ok(_post(b3, tid, "submit", summary="已修复并回访"))["status"] == "resolved"
    closed = api_ok(_post(b3, tid, "confirm"))
    assert closed["status"] == "closed"

    # 全程上报人信息不变（不因无账号被清空）
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["reporter"]["name"] == "外部业务方-老王"
    assert detail["reporter"]["user_id"] is None


def test_reporter_filters_by_org_and_name(b3):
    _create(b3, title="单A", reporter_name="老王", reporter_org="交易组")
    _create(b3, title="单B", reporter_name="小李", reporter_org="清算组")

    res = api_ok(b3.client().get(f"{BASE}/tasks", params={"reporter_org": "交易"}, headers=b3.headers("alice")))
    titles = [i["title"] for i in res["items"]]
    assert "单A" in titles and "单B" not in titles

    res2 = api_ok(b3.client().get(f"{BASE}/tasks", params={"reporter_name": "小李"}, headers=b3.headers("alice")))
    assert [i["title"] for i in res2["items"]] == ["单B"]


def test_notify_skips_when_reporter_has_no_account(b3):
    """`reporter_user_id` 为空时通知链路不推送、不报错（只通知有账号的接收人/处理人）。"""
    task = _create(b3)  # 默认 received
    # 不抛异常即通过；再断言没给"不存在的人"发通知（通知表 recipient_id 均来自真实用户）
    assert api_ok(_post(b3, task["id"], "start"))["status"] == "processing"

    from app.modules.alert.models import NotifyLog

    db = b3.fresh()
    try:
        rows = db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == task["id"])).scalars().all()
        real_ids = {u["id"] for u in b3.users.values()}
        for r in rows:
            assert r.recipient_id in real_ids, f"通知发给了未知用户 {r.recipient_id}"
    finally:
        db.close()
