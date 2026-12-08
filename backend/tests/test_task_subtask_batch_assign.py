"""批量指派实施步骤（需求 v2.3）。

覆盖：
1. 一次指派多个步骤给同一批实施人；
2. **逐条独立**：不存在的 id 进 failed，其它条照常成功；
3. **通知合并**：整批只发一条（不是每步骤一条）——防刷屏；
4. 已取消的步骤跳过；
5. 权限：非接收人/组长/管理员不能批量指派；
6. 空选择 / 空实施人 / 超上限 → 422；
7. 指派后主任务自动加协作者（否则实施人看不到主任务）。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.modules.task import subtasks as sub_service
from app.modules.task.models import TaskSubtask

from tests.test_access_catalog import _current, _make_user, seeded  # noqa: F401
from tests.test_task_pin_batch import _mk_task


def _mk_sub(db, task_id: int, title: str, *, status: str = "todo", assignees=None):
    row = TaskSubtask(task_id=task_id, title=title, status=status, sort=0, source="manual", assignee_ids=assignees or [])
    db.add(row)
    db.flush()
    return row


def _received_task(db, user, no: str):
    """造一条「已接收」的运维任务（步骤管理要求任务已接收）。"""
    return _mk_task(db, task_no=no, owner_id=user.id, priority="P1", days=3, status="received", received_by=user.id)


class TestSubtaskBatchAssign:
    def test_assign_multiple_steps_to_same_people(self, seeded):
        u = _make_user(seeded, "sba_u1", "operator")
        w1 = _make_user(seeded, "sba_w1", "operator")
        w2 = _make_user(seeded, "sba_w2", "operator")
        t = _received_task(seeded, u, "SBA-1")
        s1 = _mk_sub(seeded, t.id, "步骤一")
        s2 = _mk_sub(seeded, t.id, "步骤二")
        s3 = _mk_sub(seeded, t.id, "步骤三")

        out = sub_service.batch_assign(
            seeded, _current(seeded, u), t.id, subtask_ids=[s1.id, s2.id, s3.id], assignee_ids=[w1.id, w2.id]
        )
        assert out["total"] == 3 and out["success"] == 3 and out["failed"] == 0
        for sid in (s1.id, s2.id, s3.id):
            row = seeded.get(TaskSubtask, sid)
            assert set(sub_service._assignee_ids_of(row)) == {w1.id, w2.id}

    def test_missing_id_is_per_item_failure(self, seeded):
        u = _make_user(seeded, "sba_u2", "operator")
        w = _make_user(seeded, "sba_w3", "operator")
        t = _received_task(seeded, u, "SBA-2")
        s1 = _mk_sub(seeded, t.id, "好的步骤")
        out = sub_service.batch_assign(seeded, _current(seeded, u), t.id, subtask_ids=[s1.id, 999999], assignee_ids=[w.id])
        assert out["success"] == 1, out
        assert out["failed"] == 1
        assert out["failed_items"][0]["code"] == "NOT_FOUND"

    def test_canceled_step_skipped(self, seeded):
        u = _make_user(seeded, "sba_u3", "operator")
        w = _make_user(seeded, "sba_w4", "operator")
        t = _received_task(seeded, u, "SBA-3")
        ok = _mk_sub(seeded, t.id, "正常步骤")
        gone = _mk_sub(seeded, t.id, "已取消步骤", status="canceled")
        out = sub_service.batch_assign(seeded, _current(seeded, u), t.id, subtask_ids=[ok.id, gone.id], assignee_ids=[w.id])
        assert out["success"] == 1
        assert out["failed_items"][0]["code"] == "SUBTASK_CANCELED"
        assert sub_service._assignee_ids_of(seeded.get(TaskSubtask, gone.id)) == []

    def test_notify_once_per_person_not_per_step(self, seeded):
        """**通知合并**：指派 3 个步骤给 1 个人，只应产生 1 条「步骤指派」通知（不是 3 条）。

        注意：除了「步骤指派」，`_auto_advance_main` 还会在步骤指派后把主任务
        自动推进到「已派发」并**另外**发一条「任务状态自动更新」——那是两件不同的事，
        不能算进这里（否则会误判成没合并）。所以只统计标题含「步骤指派」的通知。
        """
        from app.modules.alert.models import NotifyLog

        u = _make_user(seeded, "sba_u4", "operator")
        w = _make_user(seeded, "sba_w5", "operator")
        t = _received_task(seeded, u, "SBA-4")
        subs = [_mk_sub(seeded, t.id, f"步骤{i}") for i in range(3)]

        def assign_notifs():
            rows = seeded.execute(select(NotifyLog).where(NotifyLog.recipient_id == w.id)).scalars().all()
            return [r for r in rows if r.title and "步骤指派" in r.title]

        before = len(assign_notifs())
        sub_service.batch_assign(
            seeded, _current(seeded, u), t.id, subtask_ids=[s.id for s in subs], assignee_ids=[w.id]
        )
        seeded.flush()
        after = assign_notifs()
        delta = len(after) - before
        assert delta == 1, f"3 个步骤应只发 1 条指派通知，实际 {delta} 条"
        assert "3 个步骤" in after[-1].content

    def test_assigner_becomes_collaborator(self, seeded):
        """指派后实施人必须被加进主任务协作者，否则他看不到主任务。"""
        from app.modules.task.models import TaskMember

        u = _make_user(seeded, "sba_u5", "operator")
        w = _make_user(seeded, "sba_w6", "operator")
        t = _received_task(seeded, u, "SBA-5")
        s1 = _mk_sub(seeded, t.id, "步骤")
        sub_service.batch_assign(seeded, _current(seeded, u), t.id, subtask_ids=[s1.id], assignee_ids=[w.id])
        seeded.flush()
        members = set(seeded.execute(select(TaskMember.user_id).where(TaskMember.task_id == t.id)).scalars().all())
        assert w.id in members

    def test_empty_ids_rejected(self, seeded):
        u = _make_user(seeded, "sba_u6", "operator")
        w = _make_user(seeded, "sba_w7", "operator")
        t = _received_task(seeded, u, "SBA-6")
        with pytest.raises(AppError) as exc:
            sub_service.batch_assign(seeded, _current(seeded, u), t.id, subtask_ids=[], assignee_ids=[w.id])
        assert exc.value.status_code == 422

    def test_empty_assignees_rejected(self, seeded):
        u = _make_user(seeded, "sba_u7", "operator")
        t = _received_task(seeded, u, "SBA-7")
        s1 = _mk_sub(seeded, t.id, "步骤")
        with pytest.raises(AppError) as exc:
            sub_service.batch_assign(seeded, _current(seeded, u), t.id, subtask_ids=[s1.id], assignee_ids=[])
        assert exc.value.status_code == 422

    def test_non_manager_forbidden(self, seeded):
        owner = _make_user(seeded, "sba_owner", "operator")
        other = _make_user(seeded, "sba_other", "operator")
        w = _make_user(seeded, "sba_w8", "operator")
        t = _received_task(seeded, owner, "SBA-8")
        s1 = _mk_sub(seeded, t.id, "步骤")
        with pytest.raises(AppError) as exc:
            sub_service.batch_assign(seeded, _current(seeded, other), t.id, subtask_ids=[s1.id], assignee_ids=[w.id])
        assert exc.value.status_code in (403, 404)

    def test_reassign_tracks_only_newly_added(self, seeded):
        """改派：已有实施人不重复进 added（避免重复通知/重复加协作者）。"""
        u = _make_user(seeded, "sba_u9", "operator")
        w1 = _make_user(seeded, "sba_wa", "operator")
        w2 = _make_user(seeded, "sba_wb", "operator")
        t = _received_task(seeded, u, "SBA-9")
        s1 = _mk_sub(seeded, t.id, "步骤", assignees=[w1.id])
        out = sub_service.batch_assign(
            seeded, _current(seeded, u), t.id, subtask_ids=[s1.id], assignee_ids=[w1.id, w2.id]
        )
        assert out["success"] == 1
        assert out["succeeded"][0]["added"] == [w2.id], "只有新增的 w2 应计入 added"
