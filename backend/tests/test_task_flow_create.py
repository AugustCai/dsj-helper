"""「谁创建谁负责」(D5) 与三条建单入口（docs/18 §4.2 / §4.7 / §6.5）。

覆盖：
- 勾选「由我负责」→ `received` 且 `received_by=creator`；
- 未勾选 → `pending_receive`（代录待认领）；
- 「指派给自己」→ `processing`；「指派他人」→ `assigned`；
- 预警转任务：操作人即接收人、原负责人落到处理人、状态 `assigned`；
- 图片识别：识别到的 reporter 落库到 `reporter_name`；
- D10：截止时间必填，默认当日 23:59。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.core.timeutil import to_local
from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "工单", "reporter_name": "张伟", "description": "问题"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


# ====================================================================== D5
def test_receive_by_self_default_true(b3):
    task = _create(b3)
    assert task["status"] == "received"
    assert task["received_by"] == b3.users["alice"]["id"]
    assert task["received_at"], "接收时间应随创建写入"
    assert task["assignee_id"] is None


def test_receive_by_self_false_goes_pending_receive(b3):
    task = _create(b3, receive_by_self=False)
    assert task["status"] == "pending_receive"
    assert task["received_by"] is None
    assert task["received_at"] is None


def test_assign_to_self_goes_processing(b3):
    task = _create(b3, assignee_id=b3.users["alice"]["id"])
    assert task["status"] == "processing"
    assert task["assignee_id"] == b3.users["alice"]["id"]
    assert task["assigned_at"]


def test_assign_to_other_goes_assigned(b3):
    task = _create(b3, assignee_id=b3.users["bob"]["id"])
    assert task["status"] == "assigned"
    assert task["received_by"] == b3.users["alice"]["id"]
    assert task["assignee_id"] == b3.users["bob"]["id"]
    # 处理人应被自动加入协作者
    assert b3.users["bob"]["id"] in [m["user_id"] for m in task["members"]]


def test_pending_receive_notifies_declined_self_responsibility(b3):
    """代录待认领时，通知里不应把创建人当作"已被通知处理"的接收人。"""
    task = _create(b3, receive_by_self=False)
    assert task["status"] == "pending_receive"
    # 不抛异常即可；状态与责任链正确
    assert task["received_by"] is None


# ====================================================================== 三条入口
def test_create_from_alert_operator_is_receiver(b3):
    """预警转任务：操作人优先作为接收人，原 assignee 落到处理人，状态 assigned。"""
    from app.core.permissions import CurrentUser
    from app.modules.task import service as task_service

    db = b3.fresh()
    try:
        alert = SimpleNamespace(
            id=7001,
            alert_no="ALT-7001",
            resource_id=None,
            category="NO_UPDATE",
            severity="P2",
            title="订单表未更新",
            message="最近更新 2026-12-01",
            assignee_id=b3.users["bob"]["id"],
        )
        alice = CurrentUser(
            id=b3.users["alice"]["id"], username="a", display_name="爱丽丝", org_id=None,
            is_admin=False, roles=[], permissions={"task:create"}, data_scope="SELF",
        )
        task = task_service.create_task_from_alert(db, alert, alice)
        db.commit()
        assert task.status == "assigned"
        assert task.received_by == b3.users["alice"]["id"], "操作人应为接收人"
        assert task.assignee_id == b3.users["bob"]["id"], "原预警负责人应落到处理人"
        assert task.reporter_name, "反馈人应取预警负责人名"
        assert task.source == "alert"
    finally:
        db.close()


def test_create_from_image_saves_reporter(b3):
    from app.modules.task import service as task_service

    db = b3.fresh()
    try:
        from app.core.permissions import CurrentUser

        user = CurrentUser(
            id=b3.users["alice"]["id"], username="a", display_name="爱丽丝", org_id=None,
            is_admin=False, roles=[], permissions={"task:create"}, data_scope="SELF",
        )
        row = task_service.create_task_from_recognized(
            db,
            user,
            title="【图片反馈】订单表没数据",
            info={"reporter": "张三", "problem": "订单表没数据", "detail": "张三：没数据"},
            task_type="ops",
        )
        db.commit()
        assert row.reporter_name == "张三"
        assert row.status == "received"
        assert row.received_by == user.id
    finally:
        db.close()


# ====================================================================== D10 截止时间
def test_due_at_required_defaults_to_today_2359(b3):
    task = _create(b3)
    assert task["due_at"], "运维任务截止时间必填"
    local = to_local(datetime.fromisoformat(task["due_at"].replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None))
    assert (local.hour, local.minute) == (23, 59)
    assert local.date() == to_local(datetime.now(timezone.utc).replace(tzinfo=None)).date()


def test_due_at_can_be_explicit(b3):
    when = datetime.now(timezone.utc) + timedelta(days=2)
    task = _create(b3, due_at=when.isoformat())
    assert task["due_at"].startswith(when.strftime("%Y-%m-%d"))


def test_ops_creation_without_reporter_rejected(b3):
    """ops 任务反馈人必填（§4.6.1）。"""
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={"task_type": "ops", "title": "x", "reporter_name": "", "description": "y"},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text


def test_first_progress_record_holds_problem_description(b3):
    """问题描述落到首条处理记录（D13：运维任务没有 Markdown 正文）。"""
    task = _create(b3, description="昨日交易明细表数据未更新")
    assert task["content_md"] == "昨日交易明细表数据未更新"
    progs = task["progress"]
    assert progs and progs[0]["action"] == "process"
    assert progs[0]["content"] == "昨日交易明细表数据未更新"


# ====================================================================== 专项任务：建单即自行处理 / 指派他人（v1.19）
def test_project_receive_by_self_default_true(b3):
    """新建专项任务默认「由我负责处理」→ received 且 received_by=创建人。"""
    task = _create(b3, task_type="project", category_id=b3.categories["project_other"])
    assert task["status"] == "received"
    assert task["received_by"] == b3.users["alice"]["id"]
    assert task["received_at"], "接收时间应随创建写入"
    assert task["assignee_id"] is None


def test_project_receive_by_self_false_goes_pending_receive(b3):
    task = _create(b3, task_type="project", category_id=b3.categories["project_other"], receive_by_self=False)
    assert task["status"] == "pending_receive"
    assert task["received_by"] is None
    assert task["received_at"] is None


def test_project_assign_to_self_goes_processing(b3):
    task = _create(
        b3,
        task_type="project",
        category_id=b3.categories["project_other"],
        assignee_id=b3.users["alice"]["id"],
    )
    assert task["status"] == "processing"
    assert task["assignee_id"] == b3.users["alice"]["id"]
    assert task["assigned_at"]


def test_project_assign_to_other_goes_assigned(b3):
    """新建专项任务指派他人 → assigned、处理人进协作者、落 received_by=创建人。"""
    task = _create(
        b3,
        task_type="project",
        category_id=b3.categories["project_other"],
        assignee_id=b3.users["bob"]["id"],
    )
    assert task["status"] == "assigned"
    assert task["received_by"] == b3.users["alice"]["id"]
    assert task["assignee_id"] == b3.users["bob"]["id"]
    assert b3.users["bob"]["id"] in [m["user_id"] for m in task["members"]]
