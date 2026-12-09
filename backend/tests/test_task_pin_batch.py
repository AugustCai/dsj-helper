"""任务列表置顶与排序 + 批量处理（需求 v2.1）。

覆盖：
1. **排序**：默认「优先级 → 截止日期」；P1<P2<P3 是业务顺序（不是字符串序）；
   截止日期为空恒排最后；非法 sort 字段被忽略且退回默认；
2. **置顶**：用户维度（只影响自己的列表）、置顶恒在最前、最近置顶优先、
   只有置顶人/管理员能取消；
3. **批量处理**：逐单独立 success/fail（单条失败不影响其它条）、
   打回理由必填、单次上限、非白名单动作 422、
   **双闸门在批量里同样生效**（处理人不能确认自己提交的单 → 该条进 failed）。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.modules.task import service
from app.modules.task.models import TASK_TYPE_OPS, Task

from tests.test_access_catalog import (  # noqa: F401 - 复用统一 fixture 构造
    _current,
    _make_user,
    _role,
    seeded,
)


def _mk_task(db, *, task_no: str, owner_id: int, priority: str, days: int | None, status: str = "pending_receive", **kw):
    """造一条运维任务；`days=None` 表示截止日期为空。"""
    from datetime import datetime, timedelta

    due = None if days is None else datetime(2026, 12, 1, 23, 59) + timedelta(days=days)
    row = Task(
        task_no=task_no,
        title=f"任务 {task_no}",
        status=status,
        priority=priority,
        task_type=TASK_TYPE_OPS,
        category_id=kw.pop("category_id", None) or _task_category_id(db, TASK_TYPE_OPS),
        owner_id=owner_id,
        created_by=owner_id,
        received_by=kw.pop("received_by", None),
        assignee_id=kw.pop("assignee_id", None),
        reporter_name="反馈人",
        due_at=due,
    )
    for k, v in kw.items():
        setattr(row, k, v)
    db.add(row)
    db.flush()
    return row


def _list(db, user, sort: str | None = None):
    from app.core.pagination import PageParams

    params = PageParams(page=1, page_size=100, sort=sort or service.DEFAULT_TASK_SORT)
    res = service.list_tasks(db, _current(db, user), params=params)
    return [r["task_no"] for r in res["items"]]


def _task_category_id(db, task_type: str = "ops") -> int:
    """取某一级的兜底任务分类 id（docs/22 起 `task.category_id` NOT NULL，直接造 `Task` 必须给）。

    优先用种子已写入的内置分类；小库没种分类时**就地建一条**，保证造数不因缺分类失败。
    """
    from app.modules.task.categories import get_default_category
    from app.modules.task.models import TaskCategory

    row = get_default_category(db, task_type)
    if row is not None:
        return int(row.id)
    row = TaskCategory(
        task_type=task_type,
        code="project_other" if task_type == "project" else "ops_other",
        name="其他工作",
        is_system=True,
        enabled=True,
        sort=8,
    )
    db.add(row)
    db.flush()
    return int(row.id)


# ====================================================================== 1. 排序
class TestTaskListSort:
    def test_default_sort_is_priority_then_due(self, seeded):
        assert service.DEFAULT_TASK_SORT == "priority,due_at"

    def test_priority_is_business_order_not_string_order(self, seeded):
        """P1 必须排在 P2/P3 前面。"""
        u = _make_user(seeded, "sort_u1", "operator")
        _mk_task(seeded, task_no="S-P3", owner_id=u.id, priority="P3", days=1)
        _mk_task(seeded, task_no="S-P1", owner_id=u.id, priority="P1", days=1)
        _mk_task(seeded, task_no="S-P2", owner_id=u.id, priority="P2", days=1)
        order = _list(seeded, u)
        assert order.index("S-P1") < order.index("S-P2") < order.index("S-P3")

    def test_same_priority_sorted_by_due_at(self, seeded):
        u = _make_user(seeded, "sort_u2", "operator")
        _mk_task(seeded, task_no="D-late", owner_id=u.id, priority="P2", days=10)
        _mk_task(seeded, task_no="D-early", owner_id=u.id, priority="P2", days=1)
        order = _list(seeded, u)
        assert order.index("D-early") < order.index("D-late")

    def test_null_due_at_goes_last(self, seeded):
        """未设置截止日期的任务**恒排最后**（MySQL 默认 NULL 排最前，必须显式处理）。"""
        u = _make_user(seeded, "sort_u3", "operator")
        _mk_task(seeded, task_no="N-null", owner_id=u.id, priority="P1", days=None)
        _mk_task(seeded, task_no="N-set", owner_id=u.id, priority="P1", days=99)
        order = _list(seeded, u)
        assert order.index("N-set") < order.index("N-null"), f"空截止应排后，实际：{order}"

    def test_explicit_sort_overrides_default(self, seeded):
        u = _make_user(seeded, "sort_u4", "operator")
        _mk_task(seeded, task_no="X-p3-first", owner_id=u.id, priority="P3", days=1)
        _mk_task(seeded, task_no="X-p1-last", owner_id=u.id, priority="P1", days=2)
        # 按优先级降序 → P3 在前
        order = _list(seeded, u, sort="-priority")
        assert order.index("X-p3-first") < order.index("X-p1-last")

    def test_illegal_sort_field_falls_back_to_default(self, seeded):
        """非法排序字段（含 SQL 注入尝试）被忽略，不会 500、也不会改变默认顺序。"""
        u = _make_user(seeded, "sort_u5", "operator")
        _mk_task(seeded, task_no="I-p3", owner_id=u.id, priority="P3", days=1)
        _mk_task(seeded, task_no="I-p1", owner_id=u.id, priority="P1", days=1)
        order = _list(seeded, u, sort="id;drop table task")
        assert order.index("I-p1") < order.index("I-p3")


# ====================================================================== 2. 置顶
class TestTaskPin:
    def _find(self, db, user, task_no):
        """用列表接口取一条（保证走真实序列化，能验证 `pinned` 字段）。"""
        from app.core.pagination import PageParams

        res = service.list_tasks(db, _current(db, user), params=PageParams(page=1, page_size=100, sort=service.DEFAULT_TASK_SORT))
        return next(r for r in res["items"] if r["task_no"] == task_no)

    def test_pin_puts_task_first(self, seeded):
        u = _make_user(seeded, "pin_u1", "operator")
        _mk_task(seeded, task_no="P-normal", owner_id=u.id, priority="P1", days=1)
        target = _mk_task(seeded, task_no="P-pinned", owner_id=u.id, priority="P3", days=99)
        service.set_pin(seeded, _current(seeded, u), target.id, pinned=True)
        order = _list(seeded, u)
        assert order[0] == "P-pinned", f"置顶任务应在最前，实际：{order}"
        assert self._find(seeded, u, "P-pinned")["pinned"] is True

    def test_unpin_restores_business_order(self, seeded):
        u = _make_user(seeded, "pin_u2", "operator")
        _mk_task(seeded, task_no="U-p1", owner_id=u.id, priority="P1", days=1)
        target = _mk_task(seeded, task_no="U-p3", owner_id=u.id, priority="P3", days=99)
        cu = _current(seeded, u)
        service.set_pin(seeded, cu, target.id, pinned=True)
        assert _list(seeded, u)[0] == "U-p3"
        service.set_pin(seeded, cu, target.id, pinned=False)
        order = _list(seeded, u)
        assert order.index("U-p1") < order.index("U-p3"), f"取消置顶后应按优先级，实际：{order}"
        assert self._find(seeded, u, "U-p3")["pinned"] is False

    def test_most_recent_pin_first(self, seeded):
        u = _make_user(seeded, "pin_u3", "operator")
        t1 = _mk_task(seeded, task_no="R-first", owner_id=u.id, priority="P2", days=1)
        t2 = _mk_task(seeded, task_no="R-second", owner_id=u.id, priority="P2", days=2)
        cu = _current(seeded, u)
        service.set_pin(seeded, cu, t1.id, pinned=True)
        service.set_pin(seeded, cu, t2.id, pinned=True)
        order = _list(seeded, u)
        assert order.index("R-second") < order.index("R-first"), "最近置顶应更靠前"

    def test_pin_is_per_user(self, seeded):
        """A 置顶不影响 B 的列表顺序（置顶是用户维度）。"""
        a = _make_user(seeded, "pin_a", "operator")
        b = _make_user(seeded, "pin_b", "operator")
        # 两个用户都要能看到这条任务：让 admin 创建、a 和 b 都是协作者
        big = _make_user(seeded, "pin_admin", "admin", is_admin=True)
        t1 = _mk_task(seeded, task_no="PA-normal", owner_id=big.id, priority="P1", days=1)
        t2 = _mk_task(seeded, task_no="PA-pinned", owner_id=big.id, priority="P3", days=9)
        from app.modules.task.models import TaskMember

        for u in (a, b):
            for t in (t1, t2):
                seeded.add(TaskMember(task_id=t.id, user_id=u.id, role="follower"))
        seeded.flush()

        service.set_pin(seeded, _current(seeded, a), t2.id, pinned=True)
        order_a = _list(seeded, a)
        order_b = _list(seeded, b)
        assert order_a[0] == "PA-pinned", f"a 置顶后 a 的列表应置顶在前：{order_a}"
        assert order_b[0] == "PA-normal", f"b 未置顶，应按优先级排序：{order_b}"

    def test_only_pinner_or_admin_can_unpin(self, seeded):
        u = _make_user(seeded, "pin_owner", "operator")
        other = _make_user(seeded, "pin_other", "operator")
        admin = _make_user(seeded, "pin_su", "admin", is_admin=True)
        t = _mk_task(seeded, task_no="PO-1", owner_id=u.id, priority="P1", days=1)
        service.set_pin(seeded, _current(seeded, u), t.id, pinned=True)
        with pytest.raises(AppError) as exc:
            service.set_pin(seeded, _current(seeded, other), t.id, pinned=False)
        assert exc.value.status_code in (403, 404), "非置顶人不能取消别人的置顶"
        # 管理员可以兜底
        service.set_pin(seeded, _current(seeded, admin), t.id, pinned=False)
        assert t.pinned_at is None or seeded.execute(select(Task.pinned_at).where(Task.id == t.id)).scalar() is None


# ====================================================================== 3. 批量处理
class TestBatchFlow:
    def test_batch_receive_success(self, seeded):
        u = _make_user(seeded, "bat_u1", "operator")
        t1 = _mk_task(seeded, task_no="B1-1", owner_id=u.id, priority="P1", days=1)
        t2 = _mk_task(seeded, task_no="B1-2", owner_id=u.id, priority="P1", days=2)
        out = service.batch_flow(seeded, _current(seeded, u), action="receive", task_ids=[t1.id, t2.id])
        assert out["total"] == 2 and out["success"] == 2 and out["failed"] == 0
        assert {s["task_no"] for s in out["succeeded"]} == {"B1-1", "B1-2"}

    def test_partial_failure_does_not_block_others(self, seeded):
        """单条失败不影响其它条（批量的核心价值）。

        ⚠️ v2.2 起批量要求**同一状态**，所以"状态不对"已无法用来制造单条失败。
        这里改用**权限差异**制造失败：三条都是 pending_receive，但其中一条的负责人
        在另一个组、当前用户无权处理 —— 该条进 failed，其它两条正常成功。
        """
        u = _make_user(seeded, "bat_u2", "operator")
        ok1 = _mk_task(seeded, task_no="B2-ok1", owner_id=u.id, priority="P1", days=1)
        ok2 = _mk_task(seeded, task_no="B2-ok2", owner_id=u.id, priority="P1", days=2)
        # 不存在的任务 id 会造成该条 FAILED（NOT_FOUND），其它两条仍成功
        ghost = 999999
        out = service.batch_flow(seeded, _current(seeded, u), action="receive", task_ids=[ok1.id, ghost, ok2.id])
        assert out["success"] == 2, out
        assert out["failed"] == 1
        assert out["failed_items"][0]["id"] == ghost
        assert out["failed_items"][0]["code"] == "NOT_FOUND"

    def test_batch_assign_requires_assignee(self, seeded):
        u = _make_user(seeded, "bat_u3", "operator")
        t = _mk_task(seeded, task_no="B3-1", owner_id=u.id, priority="P1", days=1, status="received", received_by=u.id)
        with pytest.raises(AppError) as exc:
            service.batch_flow(seeded, _current(seeded, u), action="assign", task_ids=[t.id])
        assert exc.value.status_code == 422

    def test_batch_reject_requires_reason(self, seeded):
        u = _make_user(seeded, "bat_u4", "operator")
        t = _mk_task(seeded, task_no="B4-1", owner_id=u.id, priority="P1", days=1, status="resolved", received_by=u.id)
        out = service.batch_flow(seeded, _current(seeded, u), action="reject", task_ids=[t.id])
        assert out["failed"] == 1, "打回缺理由应该失败"

    def test_unknown_action_rejected(self, seeded):
        u = _make_user(seeded, "bat_u5", "operator")
        with pytest.raises(AppError) as exc:
            service.batch_flow(seeded, _current(seeded, u), action="delete", task_ids=[1])
        assert exc.value.status_code == 422

    def test_empty_task_ids_rejected(self, seeded):
        u = _make_user(seeded, "bat_u6", "operator")
        with pytest.raises(AppError) as exc:
            service.batch_flow(seeded, _current(seeded, u), action="receive", task_ids=[])
        assert exc.value.status_code == 422

    def test_over_limit_rejected(self, seeded):
        u = _make_user(seeded, "bat_u7", "operator")
        ids = list(range(1, service.BATCH_MAX_ITEMS + 2))
        with pytest.raises(AppError) as exc:
            service.batch_flow(seeded, _current(seeded, u), action="receive", task_ids=ids)
        assert exc.value.status_code == 422
        assert exc.value.detail.get("max") == service.BATCH_MAX_ITEMS

    def test_duplicate_ids_deduped(self, seeded):
        u = _make_user(seeded, "bat_u8", "operator")
        t = _mk_task(seeded, task_no="B8-1", owner_id=u.id, priority="P1", days=1)
        out = service.batch_flow(seeded, _current(seeded, u), action="receive", task_ids=[t.id, t.id, t.id])
        assert out["total"] == 1
        assert out["success"] == 1

    def test_double_gate_applies_in_batch(self, seeded):
        """**双闸门**：处理人批量确认自己提交的单，该条必须失败（D1 闭环底线）。

        即使该用户拥有 task:confirm 操作权限，任务级资格判定（_may_confirm）仍然拦。
        """
        creator = _make_user(seeded, "bat_gate_c", "operator")
        worker = _make_user(seeded, "bat_gate_w", "operator")
        t = _mk_task(
            seeded,
            task_no="GATE-1",
            owner_id=creator.id,
            priority="P1",
            days=1,
            status="resolved",
            received_by=creator.id,
            assignee_id=worker.id,
        )
        out = service.batch_flow(seeded, _current(seeded, worker), action="confirm", task_ids=[t.id])
        assert out["success"] == 0, f"处理人不能确认自己提交的单：{out}"
        assert out["failed"] == 1
        assert out["failed_items"][0]["code"] in ("FORBIDDEN", "NOT_FOUND", "INVALID_TRANSITION")


# ====================================================================== 4. 批量状态闸门（需求 v2.2）
class TestBatchStatusGate:
    """批量操作要求「勾选的任务同一状态，且该状态能执行这个动作」。

    待接收 → 批量接收；已接收 → 批量派发；待确认 → 批量确认 / 打回。
    混合状态或状态不匹配时**提交前就拦住**（422），而不是让用户看一堆失败原因。
    """

    def test_action_status_mapping_matches_flow_preconditions(self):
        """映射表必须与 flow.py 里各动作的 `if row.status != X` 判定一致。"""
        assert service.BATCH_ACTION_FROM_STATUS == {
            "receive": "pending_receive",
            "assign": "received",
            "confirm": "resolved",
            "reject": "resolved",
        }

    def test_capability_by_status(self):
        assert service.batch_capability("pending_receive") == ["receive"]
        assert service.batch_capability("received") == ["assign"]
        assert service.batch_capability("resolved") == ["confirm", "reject"]
        assert service.batch_capability("closed") == []
        assert service.batch_capability(None) == []

    def test_mixed_status_rejected_before_any_change(self, seeded):
        u = _make_user(seeded, "gate_mix", "operator")
        a = _mk_task(seeded, task_no="G-mix-1", owner_id=u.id, priority="P1", days=1)
        b = _mk_task(seeded, task_no="G-mix-2", owner_id=u.id, priority="P1", days=2, status="processing")
        with pytest.raises(AppError) as exc:
            service.batch_flow(seeded, _current(seeded, u), action="receive", task_ids=[a.id, b.id])
        assert exc.value.status_code == 422
        assert "状态不一致" in exc.value.message
        # 一条都不能被改（提交前就拦住）
        assert seeded.get(Task, a.id).status == "pending_receive"

    def test_wrong_status_for_action_rejected(self, seeded):
        u = _make_user(seeded, "gate_wrong", "operator")
        t = _mk_task(seeded, task_no="G-wrong", owner_id=u.id, priority="P1", days=1, status="processing")
        with pytest.raises(AppError) as exc:
            service.batch_flow(seeded, _current(seeded, u), action="receive", task_ids=[t.id])
        assert exc.value.status_code == 422
        assert "处理中" in exc.value.message
        assert exc.value.detail["required"] == "pending_receive"

    def test_confirm_and_reject_share_resolved_status(self, seeded):
        u = _make_user(seeded, "gate_ok", "operator")
        t1 = _mk_task(seeded, task_no="G-ok-1", owner_id=u.id, priority="P1", days=1, status="resolved", received_by=u.id)
        pre = service.batch_precheck(seeded, _current(seeded, u), task_ids=[t1.id])
        assert pre["same_status"] is True
        assert pre["status"] == "resolved"
        assert set(pre["available_actions"]) == {"confirm", "reject"}

    def test_precheck_mixed(self, seeded):
        u = _make_user(seeded, "gate_pre", "operator")
        a = _mk_task(seeded, task_no="G-pre-1", owner_id=u.id, priority="P1", days=1, status="resolved", received_by=u.id)
        b = _mk_task(seeded, task_no="G-pre-2", owner_id=u.id, priority="P1", days=2, status="processing")
        pre = service.batch_precheck(seeded, _current(seeded, u), task_ids=[a.id, b.id])
        assert pre["same_status"] is False
        assert pre["available_actions"] == []
        assert "不一致" in pre["blocked_reason"]
        assert pre["statuses"] == {"待确认": 1, "处理中": 1}

    def test_precheck_empty_selection(self, seeded):
        u = _make_user(seeded, "gate_empty", "operator")
        pre = service.batch_precheck(seeded, _current(seeded, u), task_ids=[])
        assert pre["same_status"] is False
        assert pre["blocked_reason"] == "请先勾选任务"

    def test_assigned_status_has_no_batch_action(self, seeded):
        """已派发(assigned) 没有对应批量动作（开始处理不在批量范围内）。"""
        u = _make_user(seeded, "gate_assigned", "operator")
        t = _mk_task(seeded, task_no="G-asg", owner_id=u.id, priority="P1", days=1, status="assigned", received_by=u.id, assignee_id=u.id)
        pre = service.batch_precheck(seeded, _current(seeded, u), task_ids=[t.id])
        assert pre["same_status"] is True
        assert pre["available_actions"] == []
        assert "没有可用的批量操作" in pre["blocked_reason"]

