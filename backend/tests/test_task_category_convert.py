"""分类变更的单向约束与副作用（docs/22 §4.6，测试计划 §9）。

规则（§4.6.1 / §4.6.2）：

| 方向 | 结果 |
|---|---|
| 同 `task_type` 内换二级分类 | 允许（直接换） |
| `ops → project` | 允许（7 态 → 旧 6 态） |
| `project → ops` | 409 `CATEGORY_TYPE_DOWNGRADE`，**唯一例外**：`project_id IS NULL` 且从未产生过 7 态处理记录 |
| `ops → project` 且有未取消子任务 | 409 `HAS_SUBTASKS_CANNOT_CONVERT` |
| `ops → project` 且 `project_id` 非空 | 409 `TASK_IN_PROJECT`（任务已归入专项） |
| 已关闭任务 | 409 `TASK_CLOSED_IMMUTABLE` |

副作用（§4.6.4，**缺一项都算 bug**）：不重排正文（`content_md` 一字不动）+ 写
`task_activity(action=change_category)` + 审计 `task.category.change` + 通知相关人（排除操作人）。
另：`serialize_detail.can_change_category` 由**后端**算，前端只渲染（§5.4）。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.timeutil import now_utc
from app.modules.task import category_service
from tests.test_b3_sample import api_ok, b3, category_id_of  # noqa: F401 - fixture

BASE = "/api/v1"


def _create_ops(ctx, who="alice", **payload) -> dict:
    body = {
        "task_type": "ops",
        "title": "变更分类测试",
        "reporter_name": "张伟",
        "description": "原始问题描述",
        "category_id": category_id_of(ctx, "ops_other"),
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _create_project(ctx, who="alice", **payload) -> dict:
    body = {
        "task_type": "project",
        "title": "专项任务",
        "reporter_name": "张伟",
        "status": "open",
        "category_id": category_id_of(ctx, "project_other"),
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _change(ctx, task_id: int, category_id: int, who="alice", **extra) -> dict:
    payload = {"category_id": category_id}
    payload.update(extra)
    return api_ok(
        ctx.client().post(f"{BASE}/tasks/{task_id}/category", json=payload, headers=ctx.headers(who))
    )


def _change_raw(ctx, task_id: int, payload: dict, who="alice"):
    return ctx.client().post(f"{BASE}/tasks/{task_id}/category", json=payload, headers=ctx.headers(who))


def _detail(ctx, task_id: int, who="admin") -> dict:
    return api_ok(ctx.client().get(f"{BASE}/tasks/{task_id}", headers=ctx.headers(who)))


def _err(resp) -> tuple[str, dict]:
    data = resp.json()
    return data.get("code"), data.get("detail") or {}


def _make_project(ctx, name: str = "测试专项") -> int:
    """建一个专项（用于造「挂在专项下的任务」），返回 id。"""
    from app.modules.project.models import Project

    db = ctx.db
    row = Project(
        code=f"special-{abs(hash(name)) % 10**8:08d}",
        name=name,
        owner_id=ctx.users["alice"]["id"],
        status="active",
        created_by=ctx.users["alice"]["id"],
    )
    db.add(row)
    db.commit()
    return int(row.id)


def _add_flow_record(ctx, task_id: int, action: str = "receive") -> None:
    """给任务写一条 7 态处理记录（模拟「历史任务已进过运维闭环」）。"""
    from app.modules.task.models import TaskProgress

    db = ctx.db
    db.add(
        TaskProgress(
            task_id=task_id,
            actor_id=ctx.users["alice"]["id"],
            action=action,
            from_status="pending_receive",
            to_status="received",
            content="历史上的运维动作",
            created_at=now_utc(),
        )
    )
    db.commit()


# ====================================================================== 同类型内换分类
def test_same_type_secondary_change(b3):
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    out = _change(b3, task["id"], category_id_of(b3, "ops_governance"))
    assert out["category_code"] == "ops_governance"
    assert out["category_path"] == "运维任务 / 数据治理"
    assert out["task_type_changed"] is False
    assert out["status_changed"] is False
    assert out["task_type"] == "ops"
    assert out["from_category"]["category_code"] == "ops_other"
    assert out["to_category"]["category_code"] == "ops_governance"
    detail = _detail(b3, task["id"])
    assert detail["category_name"] == "数据治理"
    assert detail["template_code"] == "ops_governance", "template_code 跟随新分类（审计快照）"


def test_same_category_is_noop(b3):
    cid = category_id_of(b3, "ops_service")
    task = _create_ops(b3, category_id=cid)
    out = _change(b3, task["id"], cid)
    assert out["unchanged"] is True
    assert out["status_changed"] is False
    assert out["task_type_changed"] is False


def test_content_md_not_reordered(b3):
    """评审 Q6 / §4.6.4 第 4 条：**不重排正文**，只改分类。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"), description="我自己写的正文，别动")
    before = _detail(b3, task["id"])["content_md"]
    _change(b3, task["id"], category_id_of(b3, "ops_governance"))
    after = _detail(b3, task["id"])["content_md"]
    assert after == before, "变更分类不得重渲染/重排正文"


def test_same_type_change_does_not_touch_progress(b3):
    """同类型换分类不是流程动作：不写 `task_progress`（§4.6.4 第 3 条）。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    before = _detail(b3, task["id"])["progress"]
    _change(b3, task["id"], category_id_of(b3, "ops_auth"))
    after = _detail(b3, task["id"])["progress"]
    assert len(after) == len(before), "变更分类不能往处理记录里塞一条"


# ====================================================================== ops → project
def test_ops_to_project_allowed_and_status_mapped(b3):
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    assert task["status"] == "received"
    out = _change(b3, task["id"], category_id_of(b3, "project_governance"))
    assert out["task_type"] == "project"
    assert out["task_type_changed"] is True
    assert out["status_changed"] is True
    assert out["status"] == "open", "received → open（OPS_TO_PROJECT_STATUS）"
    detail = _detail(b3, task["id"])
    assert detail["task_type"] == "project"
    assert detail["category_type"] == "project"
    assert detail["category_path"] == "专项任务 / 专项治理"
    assert detail["template_code"] == "project_governance"


def test_ops_pending_receive_to_project_maps_to_draft(b3):
    task = _create_ops(b3, receive_by_self=False, category_id=category_id_of(b3, "ops_other"))
    assert task["status"] == "pending_receive"
    out = _change(b3, task["id"], category_id_of(b3, "project_advance"))
    assert out["status"] == "draft", "pending_receive → draft"


def test_ops_processing_to_project_maps_to_in_progress(b3):
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"), assignee_id=b3.users["alice"]["id"])
    assert task["status"] == "processing"
    out = _change(b3, task["id"], category_id_of(b3, "project_data_access"))
    assert out["status"] == "in_progress"


def test_ops_to_project_with_subtasks_rejected(b3):
    """§4.6.5：有实施步骤的运维任务不能转专项（步骤只在 ops 上可用）。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    api_ok(
        b3.client().post(
            f"{BASE}/tasks/{task['id']}/subtasks", json={"title": "第一步：排查"}, headers=b3.headers("alice")
        ),
        201,
    )
    resp = _change_raw(b3, task["id"], {"category_id": category_id_of(b3, "project_governance")})
    assert resp.status_code == 409, resp.text
    code, detail = _err(resp)
    assert code == "HAS_SUBTASKS_CANNOT_CONVERT"
    assert detail["task_id"] == task["id"]
    assert _detail(b3, task["id"])["task_type"] == "ops", "失败不能改半截"


def test_ops_to_project_with_canceled_subtasks_allowed(b3):
    """步骤全取消 = 视同没有步骤（与 AGENTS.md §5.19 v2.4 同口径）。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    sub = api_ok(
        b3.client().post(
            f"{BASE}/tasks/{task['id']}/subtasks", json={"title": "第一步：排查"}, headers=b3.headers("alice")
        ),
        201,
    )
    api_ok(
        b3.client().patch(
            f"{BASE}/tasks/{task['id']}/subtasks/{sub['id']}",
            json={"status": "canceled"},
            headers=b3.headers("alice"),
        )
    )
    out = _change(b3, task["id"], category_id_of(b3, "project_governance"))
    assert out["task_type"] == "project"


def test_ops_task_in_project_cannot_become_project_category(b3):
    """挂在专项下的运维任务不能改成专项分类（§4.6.5：先移出专项）。"""
    from app.modules.task.models import Task

    project_id = _make_project(b3, "测试专项")
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    db = b3.db
    db.get(Task, task["id"]).project_id = project_id
    db.commit()

    resp = _change_raw(b3, task["id"], {"category_id": category_id_of(b3, "project_governance")})
    assert resp.status_code == 409, resp.text
    assert _err(resp)[0] == "TASK_IN_PROJECT"
    assert _err(resp)[1]["project_id"] == project_id


# ====================================================================== project → ops（禁止 + 唯一例外）
def test_project_to_ops_rejected_when_entered_flow(b3):
    """§4.6.1：**专项任务不能改回运维任务**（用户原话「不能反过来」）。"""
    task = _create_project(b3, category_id=category_id_of(b3, "project_other"))
    _add_flow_record(b3, task["id"], "receive")
    from app.modules.task.models import Task

    assert b3.db.get(Task, task["id"]).project_id is None

    resp = _change_raw(b3, task["id"], {"category_id": category_id_of(b3, "ops_auth")})
    assert resp.status_code == 409, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_TYPE_DOWNGRADE"
    assert detail["reason"] == "has_flow_progress"


def test_project_to_ops_allowed_when_never_entered_flow(b3):
    """唯一例外（§4.6.2）：`project_id IS NULL` 且从未产生 7 态处理记录 → 允许，并做状态映射。"""
    task = _create_project(b3, category_id=category_id_of(b3, "project_other"), status="open")
    out = _change(b3, task["id"], category_id_of(b3, "ops_auth"))
    assert out["task_type"] == "ops"
    assert out["task_type_changed"] is True
    assert out["status"] == "received", "open → received"
    detail = _detail(b3, task["id"])
    assert detail["received_by"] == b3.users["alice"]["id"], "open → received 需补「谁接收的」（D5）"
    assert detail["category_path"] == "运维任务 / 数据授权"


@pytest.mark.parametrize(
    ("legacy_status", "expected"),
    [
        ("open", "received"),
        ("in_progress", "processing"),
        ("pending", "received"),
        ("resolved", "resolved"),
        ("draft", "pending_receive"),
    ],
)
def test_project_to_ops_status_mapping(b3, legacy_status, expected):
    """§4.6.2 的 6 条状态映射（`PROJECT_TO_OPS_STATUS`；closed 在入口就被拦）。"""
    from app.modules.task.models import Task

    task = _create_project(b3, category_id=category_id_of(b3, "project_other"), status="open")
    db = b3.db
    db.get(Task, task["id"]).status = legacy_status
    db.commit()

    assert category_service.PROJECT_TO_OPS_STATUS[legacy_status] == expected
    out = _change(b3, task["id"], category_id_of(b3, "ops_service"))
    assert out["status"] == expected
    if expected == "received":
        assert _detail(b3, task["id"])["received_by"] == b3.users["alice"]["id"]
    assert _detail(b3, task["id"])["category_code"] == "ops_service"


def test_project_in_project_cannot_downgrade(b3):
    """挂在专项下的任务必须保持 ops（§4.6.2 末段：请先移出专项）。"""
    from app.modules.task.models import Task

    project_id = _make_project(b3, "专项A")
    # 直接造一条「project 类型但挂在专项下」的脏数据（正常链路不会产生，用于验证防御）
    task = _create_project(b3, category_id=category_id_of(b3, "project_other"))
    db = b3.db
    db.get(Task, task["id"]).project_id = project_id
    db.commit()

    resp = _change_raw(b3, task["id"], {"category_id": category_id_of(b3, "ops_other")})
    assert resp.status_code == 409, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_TYPE_DOWNGRADE"
    assert detail["reason"] == "in_project"
    assert detail["project_id"] == project_id


def test_project_to_ops_keeps_content_md(b3):
    """project → ops 也不重排正文（正文由 Markdown 编辑器拥有，不被分类模板覆盖）。"""
    content = "# 历史正文\n\n- 原始内容不能动\n"
    task = _create_project(b3, category_id=category_id_of(b3, "project_other"), content_md=content)
    _change(b3, task["id"], category_id_of(b3, "ops_other"))
    assert _detail(b3, task["id"])["content_md"] == content


# ====================================================================== 已关闭
def test_closed_task_cannot_change_category(b3):
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"), assignee_id=b3.users["alice"]["id"])
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/confirm", json={}, headers=b3.headers("alice")))
    assert _detail(b3, task["id"])["status"] == "closed"

    resp = _change_raw(b3, task["id"], {"category_id": category_id_of(b3, "ops_auth")})
    assert resp.status_code == 409, resp.text
    code, detail = _err(resp)
    assert code == "TASK_CLOSED_IMMUTABLE"
    assert detail["status"] == "closed"


# ====================================================================== 目标分类校验
def test_disabled_target_category_rejected(b3):
    cid = category_id_of(b3, "ops_platform")
    api_ok(b3.client().patch(f"{BASE}/task-categories/{cid}", json={"enabled": False}, headers=b3.headers("admin")))
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    resp = _change_raw(b3, task["id"], {"category_id": cid})
    assert resp.status_code == 422, resp.text
    assert _err(resp)[0] == "CATEGORY_DISABLED"


def test_unknown_target_category_rejected(b3):
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    resp = _change_raw(b3, task["id"], {"category_id": 424242})
    assert resp.status_code == 422, resp.text
    assert _err(resp)[0] == "CATEGORY_NOT_FOUND"


def test_missing_category_id_422(b3):
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    resp = _change_raw(b3, task["id"], {"note": "x"})
    assert resp.status_code == 422, resp.text


# ====================================================================== 权限
def test_non_member_cannot_change_category(b3):
    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    resp = _change_raw(b3, task["id"], {"category_id": category_id_of(b3, "ops_auth")}, who="bob")
    assert resp.status_code in (403, 404), resp.text
    if resp.status_code == 403:
        assert resp.json()["code"] == "FORBIDDEN"


def test_creator_can_change_category(b3):
    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    out = _change(b3, task["id"], category_id_of(b3, "ops_auth"), who="alice")
    assert out["category_code"] == "ops_auth"


def test_admin_can_change_any_category(b3):
    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    out = _change(b3, task["id"], category_id_of(b3, "ops_delivery"), who="admin")
    assert out["category_code"] == "ops_delivery"


def test_requires_meta_edit_action(b3):
    """接口鉴权码是 `task.list.meta_edit`（与改优先级/截止同一入口）。"""
    from tests.test_b3_sample import _assign_role, _make_role_with_perms, _make_user, _token_for

    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    db = b3.db
    uid = _make_user(db, username="no_meta", display_name="无 meta 权限")
    role = _make_role_with_perms(
        db, code="no_meta_role", data_scope="SELF", perm_codes=["menu:task.list", "task:create"]
    )
    _assign_role(db, uid, role)
    db.commit()
    headers = {"Authorization": f"Bearer {_token_for(uid)}"}
    resp = b3.client().post(
        f"{BASE}/tasks/{task['id']}/category",
        json={"category_id": category_id_of(b3, "ops_auth")},
        headers=headers,
    )
    assert resp.status_code == 403, resp.text


# ====================================================================== 副作用
def test_activity_audit_and_notify_written(b3):
    from app.modules.alert.models import NotifyLog
    from app.modules.audit.models import AuditLog
    from app.modules.task.models import TaskActivity

    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    _change(b3, task["id"], category_id_of(b3, "ops_auth"), who="admin")

    db = b3.fresh()
    try:
        activity = db.execute(
            select(TaskActivity).where(TaskActivity.task_id == task["id"], TaskActivity.action == "change_category")
        ).scalars().all()
        assert len(activity) == 1, "必须写一条 task_activity(action=change_category)"
        detail = activity[0].detail or {}
        assert detail["from"]["category_code"] == "ops_other"
        assert detail["to"]["category_code"] == "ops_auth"
        assert detail["from"]["category_path"] == "运维任务 / 其他工作"
        assert detail["to"]["category_path"] == "运维任务 / 数据授权"
        assert detail["task_type_changed"] is False
        assert activity[0].user_id == b3.users["admin"]["id"]

        audit = db.execute(
            select(AuditLog).where(
                AuditLog.action == "task.category.change", AuditLog.target_id == str(task["id"])
            )
        ).scalars().all()
        assert len(audit) == 1, "必须写审计 task.category.change"
        after = audit[0].after_json or {}
        assert after["from_category_id"] == category_id_of(b3, "ops_other")
        assert after["to_category_id"] == category_id_of(b3, "ops_auth")
        assert after["from_path"] == "运维任务 / 其他工作"
        assert after["to_path"] == "运维任务 / 数据授权"

        logs = db.execute(
            select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == task["id"])
        ).scalars().all()
        titles = [log.title or "" for log in logs]
        assert any("分类变更" in t for t in titles), f"必须通知相关人，实际通知：{titles}"
        assert any(f"/task/{task['id']}" == log.link for log in logs)
        target_ids = {log.recipient_id for log in logs if log.recipient_id}
        assert b3.users["admin"]["id"] not in target_ids, "通知排除操作人本人"
        assert b3.users["alice"]["id"] in target_ids, "创建人必须收到通知"
    finally:
        db.close()


def test_cross_type_change_activity_records_task_type(b3):
    from app.modules.task.models import TaskActivity

    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    _change(b3, task["id"], category_id_of(b3, "project_governance"))
    db = b3.fresh()
    try:
        activity = (
            db.execute(
                select(TaskActivity).where(
                    TaskActivity.task_id == task["id"], TaskActivity.action == "change_category"
                )
            )
            .scalars()
            .first()
        )
        detail = activity.detail or {}
        assert detail["task_type_changed"] is True
        assert detail["from_task_type"] == "ops"
        assert detail["to_task_type"] == "project"
        assert detail["from_status"] == "received"
        assert detail["to_status"] == "open"
    finally:
        db.close()


def test_note_recorded_in_activity(b3):
    from app.modules.task.models import TaskActivity

    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    _change(b3, task["id"], category_id_of(b3, "ops_auth"), note="用户反馈实际是授权问题")
    db = b3.fresh()
    try:
        activity = (
            db.execute(
                select(TaskActivity).where(
                    TaskActivity.task_id == task["id"], TaskActivity.action == "change_category"
                )
            )
            .scalars()
            .first()
        )
        assert (activity.detail or {}).get("note") == "用户反馈实际是授权问题"
    finally:
        db.close()


def test_no_activity_when_unchanged(b3):
    from app.modules.task.models import TaskActivity

    cid = category_id_of(b3, "ops_service")
    task = _create_ops(b3, category_id=cid)
    _change(b3, task["id"], cid)
    db = b3.fresh()
    try:
        rows = (
            db.execute(
                select(TaskActivity).where(
                    TaskActivity.task_id == task["id"], TaskActivity.action == "change_category"
                )
            )
            .scalars()
            .all()
        )
    finally:
        db.close()
    assert rows == [], "目标分类与当前一致 → 幂等返回，不写活动/审计（避免刷日志）"


# ====================================================================== PATCH /tasks/{id} 通道
def test_patch_task_meta_category_uses_same_rules(b3):
    """`PATCH /tasks/{id}` 的 `category_id` 走同一套单向规则（不能绕开 §4.6）。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    out = api_ok(
        b3.client().patch(
            f"{BASE}/tasks/{task['id']}",
            json={"category_id": category_id_of(b3, "ops_auth")},
            headers=b3.headers("alice"),
        )
    )
    assert out["category_id"] == category_id_of(b3, "ops_auth")

    project_task = _create_project(b3, category_id=category_id_of(b3, "project_other"))
    _add_flow_record(b3, project_task["id"], "receive")
    resp = b3.client().patch(
        f"{BASE}/tasks/{project_task['id']}",
        json={"category_id": category_id_of(b3, "ops_other")},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "CATEGORY_TYPE_DOWNGRADE"


# ====================================================================== 详情按钮判定（后端算）
def test_can_change_category_flag(b3):
    """`can_change_category` 由后端算（§5.4：前端只渲染，不自行推断单向规则）。"""
    ops_task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    flag = _detail(b3, ops_task["id"])["can_change_category"]
    assert flag["allowed"] is True

    project_task = _create_project(b3, category_id=category_id_of(b3, "project_other"))
    flag = _detail(b3, project_task["id"])["can_change_category"]
    assert flag["allowed"] is True, "无专项归属、未进过 7 态的专项任务允许改回（§4.6.2 例外）"

    # 非成员拿不到权限判定（详情本身 404 —— 不可见任务不暴露存在性）
    assert b3.client().get(f"{BASE}/tasks/{ops_task['id']}", headers=b3.headers("bob")).status_code == 404


def test_can_change_category_false_when_closed(b3):
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"), assignee_id=b3.users["alice"]["id"])
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/confirm", json={}, headers=b3.headers("alice")))
    flag = _detail(b3, task["id"])["can_change_category"]
    assert flag["allowed"] is False
    assert "已关闭" in flag["reason"]


def test_can_change_category_false_when_in_project(b3):
    from app.modules.task.models import Task

    project_id = _make_project(b3, "专项B")
    task = _create_project(b3, category_id=category_id_of(b3, "project_other"))
    db = b3.db
    db.get(Task, task["id"]).project_id = project_id
    db.commit()
    flag = _detail(b3, task["id"])["can_change_category"]
    assert flag["allowed"] is False
    assert "专项" in flag["reason"]


def test_can_change_category_false_when_has_flow_progress(b3):
    task = _create_project(b3, category_id=category_id_of(b3, "project_other"))
    _add_flow_record(b3, task["id"], "start")
    flag = _detail(b3, task["id"])["can_change_category"]
    assert flag["allowed"] is False
    assert "处理记录" in flag["reason"]


# ====================================================================== 单元：状态映射表
def test_status_mapping_tables_match_spec():
    assert category_service.OPS_TO_PROJECT_STATUS == {
        "pending_receive": "draft",
        "received": "open",
        "assigned": "open",
        "processing": "in_progress",
        "resolved": "resolved",
        "closed": "closed",
    }
    assert category_service.PROJECT_TO_OPS_STATUS == {
        "open": "received",
        "in_progress": "processing",
        "pending": "received",
        "resolved": "resolved",
        "closed": "closed",
        "draft": "pending_receive",
    }
    assert set(category_service.SEVEN_STATE_ACTIONS) == {
        "receive",
        "assign",
        "start",
        "submit",
        "confirm",
        "reject",
        "reopen",
        "cancel",
    }
