"""整单派发 vs 子任务指派（需求 v2.4）—— 消除双重派发。

规则：
- **没有实施步骤** → 允许整单派发（`received → assigned`），兜底"一个人干完"的简单单子；
- **已有实施步骤** → 禁止整单派发（422 `HAS_SUBTASKS`），引导去步骤面板指派；
- 步骤**全部取消** → 视同没有步骤，允许整单派发；
- 专项任务（project）没有步骤概念，不受此限；
- 列表/详情必须返回 `has_subtasks`，前端据此隐藏按钮。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.modules.task import flow as flow_service
from app.modules.task import service
from app.modules.task import subtasks as sub_service
from app.modules.task.models import TaskSubtask

from tests.test_access_catalog import _current, _make_user, seeded  # noqa: F401
from tests.test_task_pin_batch import _mk_task


def _received(db, user, no: str, **kw):
    return _mk_task(db, task_no=no, owner_id=user.id, priority="P1", days=3, status="received", received_by=user.id, **kw)


def _sub(db, task_id: int, title: str, status: str = "todo"):
    row = TaskSubtask(task_id=task_id, title=title, status=status, sort=0, source="manual", assignee_ids=[])
    db.add(row)
    db.flush()
    return row


class TestAssignWithoutSubtasks:
    def test_assign_allowed_when_no_subtasks(self, seeded):
        """兜底路径：没有步骤的单子可以整单派发给一个人。"""
        u = _make_user(seeded, "v4_u1", "operator")
        w = _make_user(seeded, "v4_w1", "operator")
        t = _received(seeded, u, "V4-1")
        out = flow_service.flow_assign(seeded, _current(seeded, u), t.id, assignee_id=w.id)
        assert out["status"] == "assigned"
        assert seeded.get(type(t), t.id).assignee_id == w.id

    def test_assign_allowed_when_all_subtasks_canceled(self, seeded):
        """步骤全被取消 = 视同没有步骤，允许整单派发。"""
        u = _make_user(seeded, "v4_u2", "operator")
        w = _make_user(seeded, "v4_w2", "operator")
        t = _received(seeded, u, "V4-2")
        _sub(seeded, t.id, "会被取消的步骤", status="canceled")
        out = flow_service.flow_assign(seeded, _current(seeded, u), t.id, assignee_id=w.id)
        assert out["status"] == "assigned"


class TestAssignBlockedBySubtasks:
    def test_assign_rejected_when_has_subtasks(self, seeded):
        """有步骤时整单派发必须 422，并给出可操作的提示。"""
        u = _make_user(seeded, "v4_u3", "operator")
        w = _make_user(seeded, "v4_w3", "operator")
        t = _received(seeded, u, "V4-3")
        _sub(seeded, t.id, "步骤一")
        _sub(seeded, t.id, "步骤二")
        with pytest.raises(AppError) as exc:
            flow_service.flow_assign(seeded, _current(seeded, u), t.id, assignee_id=w.id)
        assert exc.value.status_code == 422
        assert exc.value.detail["reason"] == "HAS_SUBTASKS"
        assert exc.value.detail["subtask_total"] == 2
        assert "实施步骤" in exc.value.message
        # 状态没被动过
        assert seeded.get(type(t), t.id).status == "received"

    def test_assign_still_works_after_deleting_all_subtasks(self, seeded):
        """删光步骤后又可以整单派发（引导用户走的路是通的）。"""
        u = _make_user(seeded, "v4_u4", "operator")
        w = _make_user(seeded, "v4_w4", "operator")
        t = _received(seeded, u, "V4-4")
        s = _sub(seeded, t.id, "唯一步骤")
        with pytest.raises(AppError):
            flow_service.flow_assign(seeded, _current(seeded, u), t.id, assignee_id=w.id)
        seeded.delete(seeded.get(TaskSubtask, s.id))
        seeded.flush()
        out = flow_service.flow_assign(seeded, _current(seeded, u), t.id, assignee_id=w.id)
        assert out["status"] == "assigned"

    def test_batch_assign_per_item_failure_when_subtasks_exist(self, seeded):
        """批量派发里带步骤的那条单独失败，不影响没步骤的那条。"""
        u = _make_user(seeded, "v4_u5", "operator")
        w = _make_user(seeded, "v4_w5", "operator")
        t_ok = _received(seeded, u, "V4-5a")
        t_bad = _received(seeded, u, "V4-5b")
        _sub(seeded, t_bad.id, "有步骤的")
        out = service.batch_flow(
            seeded, _current(seeded, u), action="assign", task_ids=[t_ok.id, t_bad.id], assignee_id=w.id
        )
        assert out["success"] == 1
        assert out["failed"] == 1
        assert out["failed_items"][0]["code"] == "VALIDATION_ERROR"
        assert out["failed_items"][0]["id"] == t_bad.id

    def test_project_task_also_blocked_by_subtasks(self, seeded):
        """专项任务**同样**受"有实施步骤时禁止整单派发"约束（v1.17 两类任务流程统一）。

        v1.17 之前专项任务走旧 6 态，`flow_assign` 会先被 `_assert_flow_task` 拦成
        409 `NOT_OPS_TASK`；迁移 `0014_unify_project_task_flow` 后两类任务共用同一套 7 态流程，
        `NOT_OPS_TASK` 闸门已移除，所以专项任务与运维任务**走同一道校验**：
        有步骤 → 拒绝整单派发（`HAS_SUBTASKS`），避免与步骤指派互相覆盖 `task.assignee_id`。
        """
        u = _make_user(seeded, "v4_u6", "admin", is_admin=True)
        w = _make_user(seeded, "v4_w6", "operator")
        t = _mk_task(seeded, task_no="V4-6", owner_id=u.id, priority="P1", days=3, status="received", received_by=u.id)
        t.task_type = "project"
        seeded.flush()
        _sub(seeded, t.id, "异常的步骤")
        with pytest.raises(AppError) as exc:
            flow_service.flow_assign(seeded, _current(seeded, u), t.id, assignee_id=w.id)
        # 与运维任务同一道校验：422 + detail.reason = HAS_SUBTASKS（见 test_blocked_when_has_subtasks）
        assert exc.value.status_code == 422
        assert exc.value.detail["reason"] == "HAS_SUBTASKS"


class TestHasSubtasksFlag:
    def test_list_returns_has_subtasks(self, seeded):
        u = _make_user(seeded, "v4_u7", "operator")
        t_no = _mk_task(seeded, task_no="V4-7a", owner_id=u.id, priority="P1", days=1)
        t_yes = _mk_task(seeded, task_no="V4-7b", owner_id=u.id, priority="P1", days=2)
        _sub(seeded, t_yes.id, "步骤")
        from app.core.pagination import PageParams

        res = service.list_tasks(seeded, _current(seeded, u), params=PageParams(page=1, page_size=50, sort="created_at"))
        by_no = {r["task_no"]: r for r in res["items"]}
        assert by_no["V4-7a"]["has_subtasks"] is False
        assert by_no["V4-7b"]["has_subtasks"] is True

    def test_detail_returns_has_subtasks(self, seeded):
        u = _make_user(seeded, "v4_u8", "operator")
        t = _received(seeded, u, "V4-8")
        _sub(seeded, t.id, "步骤")
        out = service.get_task(seeded, _current(seeded, u), t.id)
        assert out["has_subtasks"] is True

    def test_precheck_drops_assign_when_all_have_subtasks(self, seeded):
        u = _make_user(seeded, "v4_u9", "operator")
        t1 = _received(seeded, u, "V4-9a")
        t2 = _received(seeded, u, "V4-9b")
        _sub(seeded, t1.id, "a")
        _sub(seeded, t2.id, "b")
        pre = service.batch_precheck(seeded, _current(seeded, u), task_ids=[t1.id, t2.id])
        assert "assign" not in pre["available_actions"]
        assert pre["has_subtasks"] == 2
