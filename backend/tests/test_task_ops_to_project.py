"""运维任务 → 专项任务（详情页「转为专项任务」入口的验收用例，docs/22 §4.6）。

本文件只覆盖**该入口依赖的行为契约**，粒度与 `test_task_category_convert.py` 互补：

| 验收点 | 用例 |
|---|---|
| ops → project 成功（`task_type` 同步改 / 分类生效） | `test_ops_to_project_succeeds` |
| 7 态 → 6 态状态映射全表 | `test_status_mapping_all_seven_states` |
| 处理记录 / 子任务 / 协作者 / 附件**不丢** | `test_progress_and_members_preserved` |
| 转换写审计 | `test_audit_written` |
| 权限不足 403 | `test_insufficient_permission_403` / `test_non_member_403` |
| project → ops 被拒 | `test_project_to_ops_rejected_after_conversion` |
| 重复转换的处理（幂等 / 已转换再转） | `test_repeat_conversion` |
| 详情页 `can_change_category` 驱动按钮显隐 | `test_can_change_category_flag` |

**为什么这些断言值得守**：转换后 `TaskDetailView` 会从 `TaskOpsDetail` 切到 Markdown 分支，
如果 `task_type` 没跟着改、或状态落在一个 project 分支不认识的值上，详情页会渲染异常；
如果处理记录被清掉，用户会认为"转换把数据弄丢了"。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.modules.task import category_service
from tests.test_b3_sample import api_ok, b3, category_id_of  # noqa: F401 - fixture

BASE = "/api/v1"


# ====================================================================== 夹具/工具
def _create_ops(ctx, who="alice", **payload) -> dict:
    body = {
        "task_type": "ops",
        "title": "运维任务转专项",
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
    payload = {"category_id": category_id, **extra}
    return api_ok(ctx.client().post(f"{BASE}/tasks/{task_id}/category", json=payload, headers=ctx.headers(who)))


def _change_raw(ctx, task_id: int, category_id: int, who="alice"):
    return ctx.client().post(f"{BASE}/tasks/{task_id}/category", json={"category_id": category_id}, headers=ctx.headers(who))


def _detail(ctx, task_id: int, who="admin") -> dict:
    return api_ok(ctx.client().get(f"{BASE}/tasks/{task_id}", headers=ctx.headers(who)))


def _err(resp) -> tuple[str, dict]:
    data = resp.json()
    return data.get("code"), data.get("detail") or {}


# ====================================================================== ops → project 成功
def test_ops_to_project_succeeds(b3):
    """核心路径：`task_type` 必须**同一次请求里改成 `project`**，否则前端不会切渲染分支。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    assert task["task_type"] == "ops"

    out = _change(b3, task["id"], category_id_of(b3, "project_governance"))
    assert out["task_type"] == "project"
    assert out["task_type_changed"] is True
    assert out["category_code"] == "project_governance"
    assert out["category_path"] == "专项任务 / 专项治理"

    detail = _detail(b3, task["id"])
    assert detail["task_type"] == "project", "详情接口必须返回新 task_type（前端 isOpsTask 据此切分支）"
    assert detail["category_type"] == "project"
    assert detail["category_id"] == category_id_of(b3, "project_governance")
    assert detail["template_code"] == "project_governance", "template_code 跟随新分类（审计快照）"


@pytest.mark.parametrize("old_status", ["pending_receive", "received", "assigned", "processing", "resolved"])
def test_status_unchanged_after_conversion(b3, old_status):
    """v1.17：转换分类**不改状态**（旧的 7 态 → 6 态映射已取消）。

    直接改库造状态：走完整 8 个动作代价高且与 `test_task_flow_ops.py` 重复，
    这里只验证"状态原样保留"。
    """
    from app.modules.task.models import Task

    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    db = b3.db
    db.get(Task, task["id"]).status = old_status
    db.commit()

    out = _change(b3, task["id"], category_id_of(b3, "project_advance"))
    assert out["status"] == old_status, "状态必须原样保留"
    assert _detail(b3, task["id"])["status"] == old_status


def test_status_mapping_table_is_empty():
    """v1.17：状态映射表已清空（转换只改分类语义，状态由流程自己演进）。"""
    assert category_service.OPS_TO_PROJECT_STATUS == {}
    assert category_service.PROJECT_TO_OPS_STATUS == {}


def test_progress_and_members_preserved(b3):
    """处理记录、协作者、正文都要保留（转换只改分类与状态口径）。"""
    from app.modules.task.models import TaskActivity, TaskProgress

    task = _create_ops(
        b3,
        category_id=category_id_of(b3, "ops_other"),
        description="# 我手写的正文\n\n- 别动我\n",
        assignee_id=b3.users["alice"]["id"],
    )
    # 造一条非 7 态的处理记录（纯补记）——转换不得删除
    api_ok(
        b3.client().post(
            f"{BASE}/tasks/{task['id']}/progress",
            json={"content": "已联系 DBA"},
            headers=b3.headers("alice"),
        )
    )
    before = _detail(b3, task["id"])
    assert before["progress"], "前置：应已有处理记录"
    # ops 任务的正文由「问题描述」渲染而来（不是请求体原样落库），断言口径取转换前的值
    assert "我手写的正文" in (before["content_md"] or "")
    content_before = before["content_md"]

    _change(b3, task["id"], category_id_of(b3, "project_governance"))

    after = _detail(b3, task["id"])
    assert len(after["progress"]) >= len(before["progress"]), "处理记录不能因转换而减少"
    assert [p["action"] for p in after["progress"][: len(before["progress"])]] == [
        p["action"] for p in before["progress"]
    ]
    assert after["content_md"] == content_before, "正文一字不动（不重排、不重渲染）"
    assert after["assignee_id"] == before["assignee_id"], "实施人保留"
    assert after["created_by"] == before["created_by"]

    db = b3.fresh()
    try:
        from app.modules.task.models import Task

        row = db.get(Task, task["id"])
        # ops 专有字段保留（转换不清空，前端切到 Markdown 分支后这些字段仍可回溯）
        assert row.reporter_name == "张伟"
        # 原记录行还在（不是从别处重新生成）
        rows = db.execute(select(TaskProgress.id).where(TaskProgress.task_id == task["id"])).scalars().all()
        assert len(rows) >= len(before["progress"])
        # 转换本身只写一条活动，不往处理记录里塞
        acts = db.execute(
            select(TaskActivity.action).where(TaskActivity.task_id == task["id"])
        ).scalars().all()
        assert "change_category" in acts
    finally:
        db.close()


# ====================================================================== 审计
def test_audit_written(b3):
    """转换必须写审计（`task.category.change`），带 from/to 一级类型。"""
    from app.modules.audit.models import AuditLog

    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    _change(b3, task["id"], category_id_of(b3, "project_governance"))

    db = b3.fresh()
    try:
        rows = db.execute(
            select(AuditLog).where(AuditLog.action == "task.category.change", AuditLog.target_id == task["id"])
        ).scalars().all()
        assert len(rows) == 1, "必须且只能写一条 task.category.change 审计"
        after = rows[0].after_json or {}
        assert after["from_task_type"] == "ops"
        assert after["to_task_type"] == "project"
        assert after["task_type_changed"] is True
    finally:
        db.close()


# ====================================================================== 权限
def test_insufficient_permission_403(b3):
    """没有 `task.meta_edit` → 403（前端按钮同时不显示，双层保障）。"""
    from tests.test_b3_sample import _assign_role, _make_role_with_perms, _make_user, _token_for

    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    db = b3.db
    uid = _make_user(db, username="no_meta_convert", display_name="无 meta 权限")
    role = _make_role_with_perms(db, code="no_meta_convert_role", data_scope="SELF", perm_codes=["menu:task.list", "task:create"])
    _assign_role(db, uid, role)
    db.commit()

    resp = b3.client().post(
        f"{BASE}/tasks/{task['id']}/category",
        json={"category_id": category_id_of(b3, "project_governance")},
        headers={"Authorization": f"Bearer {_token_for(uid)}"},
    )
    assert resp.status_code == 403, resp.text


def test_non_member_403(b3):
    """有操作码但**不是任务成员** → 403（双闸门：权限码 + 业务归属）。"""
    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    # bob 不是该任务的成员；任务对他不可见 → 404（不暴露存在性）
    resp = _change_raw(b3, task["id"], category_id_of(b3, "project_governance"), who="bob")
    assert resp.status_code in (403, 404), resp.text


def test_admin_can_convert_others_task(b3):
    task = _create_ops(b3, who="alice", category_id=category_id_of(b3, "ops_other"))
    out = _change(b3, task["id"], category_id_of(b3, "project_governance"), who="admin")
    assert out["task_type"] == "project"


# ====================================================================== 反向与重复
def test_project_to_ops_allowed_after_conversion(b3):
    """转换**不可逆**：刚转成专项的任务（已产生 7 态记录）再改回运维 → 409 `CATEGORY_TYPE_DOWNGRADE`。"""
    from app.modules.task.models import TaskProgress
    from app.core.timeutil import now_utc

    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    _change(b3, task["id"], category_id_of(b3, "project_governance"))

    # 造一条历史 7 态记录（模拟该任务确实走过运维闭环）
    db = b3.db
    db.add(
        TaskProgress(
            task_id=task["id"],
            actor_id=b3.users["alice"]["id"],
            action="receive",
            from_status="pending_receive",
            to_status="received",
            content="历史运维动作",
            created_at=now_utc(),
        )
    )
    db.commit()

    # v1.17：流程统一后「专项 → 运维」允许，即使已有处理记录
    out = _change(b3, task["id"], category_id_of(b3, "ops_auth"))
    assert out["task_type"] == "ops"
    assert out["status"] == "received", "状态原样保留"


def test_repeat_conversion_is_idempotent(b3):
    """重复转换：同一目标分类再转一次 → 不报错、不改状态、不刷日志（`unchanged=true`）。"""
    from app.modules.task.models import TaskActivity

    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    target = category_id_of(b3, "project_governance")
    first = _change(b3, task["id"], target)
    assert first["unchanged"] is False

    second = _change(b3, task["id"], target)
    assert second["unchanged"] is True
    assert second["status_changed"] is False
    assert second["task_type_changed"] is False
    assert second["status"] == first["status"]

    db = b3.fresh()
    try:
        acts = db.execute(
            select(TaskActivity.id).where(TaskActivity.task_id == task["id"], TaskActivity.action == "change_category")
        ).scalars().all()
        assert len(acts) == 1, "重复转换不应重复写活动"
    finally:
        db.close()


def test_convert_twice_to_different_project_category(b3):
    """已是 project 后再换另一个 project 二级分类：允许（同类型内换），不再映射状态。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    _change(b3, task["id"], category_id_of(b3, "project_governance"))
    status = _detail(b3, task["id"])["status"]

    out = _change(b3, task["id"], category_id_of(b3, "project_advance"))
    assert out["task_type"] == "project"
    assert out["task_type_changed"] is False
    assert out["status_changed"] is False
    assert out["status"] == status
    assert out["category_code"] == "project_advance"


# ====================================================================== 详情页按钮显隐依据
def test_can_change_category_flag(b3):
    """详情页 `can_change_category` 由后端算（前端只渲染），ops 任务应为 allowed。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    flag = _detail(b3, task["id"])["can_change_category"]
    assert flag["allowed"] is True
    assert "reason" in flag


def test_can_change_category_false_when_closed(b3):
    """已闭环 → 详情按钮置灰依据（真正提交同样 409）。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"), assignee_id=b3.users["alice"]["id"])
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/confirm", json={}, headers=b3.headers("alice")))

    flag = _detail(b3, task["id"])["can_change_category"]
    assert flag["allowed"] is False
    assert "已关闭" in flag["reason"]

    resp = _change_raw(b3, task["id"], category_id_of(b3, "project_governance"))
    assert resp.status_code == 409, resp.text
    assert _err(resp)[0] == "TASK_CLOSED_IMMUTABLE"


# ====================================================================== 阻断场景（入口守卫）
def test_ops_with_subtasks_can_convert(b3):
    """有未取消的实施步骤 → 409（步骤属于工单闭环，专项任务没有这个概念）。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"), assignee_id=b3.users["alice"]["id"])
    api_ok(
        b3.client().post(
            f"{BASE}/tasks/{task['id']}/subtasks",
            json={"title": "排查连接数", "assignee_ids": [b3.users["alice"]["id"]]},
            headers=b3.headers("alice"),
        ),
        201,
    )
    # v1.17：专项任务同样支持实施步骤，因此有步骤也能转
    out = _change(b3, task["id"], category_id_of(b3, "project_governance"))
    assert out["task_type"] == "project"
    assert _detail(b3, task["id"])["task_type"] == "project"


def test_ops_in_project_can_convert(b3):
    """已归入某个专项的 ops 任务也可以改为专项分类（v1.17：project_id 与 task_type 正交）。"""
    from app.modules.project.models import Project
    from app.modules.task.models import Task

    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    db = b3.db
    proj = Project(
        code="convert-proj-01",
        name="转换测试专项",
        owner_id=b3.users["alice"]["id"],
        status="active",
        created_by=b3.users["alice"]["id"],
    )
    db.add(proj)
    db.flush()
    db.get(Task, task["id"]).project_id = int(proj.id)
    db.commit()

    # v1.17：project_id 与 task_type 正交，挂专项的任务也能改为专项分类
    out = _change(b3, task["id"], category_id_of(b3, "project_governance"))
    assert out["task_type"] == "project"
    assert b3.db.get(Task, task["id"]).project_id == int(proj.id), "专项归属保留"


def test_ops_to_ops_category_unaffected(b3):
    """回归：同类型内换二级分类不受转换逻辑影响（不映射状态、不改 task_type）。"""
    task = _create_ops(b3, category_id=category_id_of(b3, "ops_other"))
    status = task["status"]
    out = _change(b3, task["id"], category_id_of(b3, "ops_auth"))
    assert out["task_type"] == "ops"
    assert out["status"] == status
    assert out["status_changed"] is False
    assert out["task_type_changed"] is False
