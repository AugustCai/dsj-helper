"""专项「期 / 里程碑」回归测试（docs/20 §3.2 / §7 / §9.4，任务 后端C）。

覆盖（任务要求的用例逐条对应）：
1. `phase_no` 自增（同专项 max+1；不同专项各自从 1 起）；
2. **唯一 active**：`kind=phase` 已有 active → 409 `PHASE_ACTIVE_EXISTS`；维护期不受约束；
3. **全部闭环自动达成**（含创建人撤销的 `closed` 也算闭环）；
4. **`task_total=0` 不自动达成**；人工达成 → 422 `PHASE_NOT_ACHIEVABLE`；
5. **维护期不自动达成**；
6. **未闭环 409 `PHASE_HAS_OPEN_TASKS`**（`detail.tasks` 带列表；`force=true` 可强制达成）；
7. **`next` 复制**（phase_no+1、acceptance 留空、goal 沿用）且要求当前期已结束；
8. **关闭不删任务**（遗留任务仍在、计数不变）；
9. **钩子在任务不存在 / 异常时不抛**（`on_task_closed` / `on_task_phase_changed`）；
10. 达成通知**只含聚合信息**（不带任务标题/处理人）、**只发一条给全部 active 成员**；
11. `GET /phases/{id}/tasks` 走**参与口径**（非参与成员空列表）；
12. 路由顺序：`/phases/{id}/next` 等静态子路径不被 `/{phase_id}` 抢占；
13. worker 兜底 `recalc_all_phases`。

> 依赖：`task.task_phase_id`（同伴 A 的新列）与 `project.service._capability`。
> 前者若尚未落地，相关用例 `skip`（并提示），不会伪装成通过。
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.modules.project import phase_service
from app.modules.project.phase_models import (
    ACHIEVED_SOURCE_AUTO,
    ACHIEVED_SOURCE_MANUAL,
    PHASE_KIND_MAINTENANCE,
    ProjectPhase,
)
from app.modules.task.models import TASK_TYPE_OPS, Task

from tests.test_access_catalog import (  # noqa: F401 - 复用统一 fixture 构造
    _current,
    _make_user,
    seeded,
)

HAS_PHASE_COL = hasattr(Task, "task_phase_id")


def _require_col() -> None:
    if not HAS_PHASE_COL:
        pytest.skip("task.task_phase_id 尚未落地（同伴 A 的模型改造），归期类用例暂不可跑")


# ------------------------------------------------------------------ 造数
def _proj(db, *, owner_id: int, name: str = "专项A", status: str = "active") -> int:
    """直接建专项（不经过 service.create_project，避免依赖同伴 A 的入参口径）。"""
    from app.modules.project.models import Project, ProjectMember

    p = Project(code=f"SP-GC-{owner_id}-{name}", name=name, owner_id=owner_id, status=status, created_by=owner_id)
    db.add(p)
    db.flush()
    db.add(ProjectMember(project_id=p.id, user_id=owner_id, role="owner"))
    db.flush()
    return p.id


def _member(db, project_id: int, user_id: int) -> None:
    from app.modules.project.models import ProjectMember

    cols = {c.name for c in ProjectMember.__table__.columns}
    kw = {"status": "active"} if "status" in cols else {}
    db.add(ProjectMember(project_id=project_id, user_id=user_id, role="member", **kw))
    db.flush()


def _phase(db, *, project_id: int, phase_no: int = 1, status: str = "active", kind: str = "phase", **kw) -> ProjectPhase:
    ph = ProjectPhase(
        project_id=project_id,
        phase_no=phase_no,
        name=kw.pop("name", f"第 {phase_no} 期"),
        status=status,
        kind=kind,
        created_by=kw.pop("created_by", None),
        **kw,
    )
    db.add(ph)
    db.flush()
    return ph


def _task(db, *, task_no: str, owner_id: int, project_id: int | None = None, phase_id: int | None = None,
          status: str = "processing", **kw) -> Task:
    row = Task(
        task_no=task_no,
        title=kw.pop("title", f"敏感任务标题-{task_no}"),
        status=status,
        priority="P2",
        task_type=TASK_TYPE_OPS,
        category_id=kw.pop("category_id", None) or _task_category_id(db, TASK_TYPE_OPS),
        owner_id=owner_id,
        created_by=owner_id,
        received_by=kw.pop("received_by", owner_id),
        reporter_name="反馈人",
        project_id=project_id,
    )
    if HAS_PHASE_COL:
        row.task_phase_id = phase_id
    for k, v in kw.items():
        setattr(row, k, v)
    db.add(row)
    db.flush()
    return row


def _set_status(db, task_id: int, status: str) -> None:
    row = db.get(Task, task_id)
    row.status = status
    db.flush()


def _close(db, task_id: int) -> None:
    _set_status(db, task_id, "closed")


def _notices(db) -> list:
    from app.modules.alert.models import NotifyLog

    return list(db.execute(select(NotifyLog).order_by(NotifyLog.id)).scalars().all())


def _err_code(fn, *args, **kwargs) -> AppError:
    with pytest.raises(AppError) as ei:
        fn(*args, **kwargs)
    return ei.value


def _admin(db):
    return _current(db, _make_user(db, f"adm_{phase_service.__name__.split('.')[-1]}_{db.bind is not None}_phase", "admin", is_admin=True))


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


# ====================================================================== 1. 期号自增
class TestPhaseNo:
    def test_phase_no_increments_per_project(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner1", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        other = _proj(seeded, owner_id=owner.id, name="专项B")
        a = phase_service.create_phase(seeded, pid, {"name": "一期"}, owner)
        assert a.phase_no == 1
        # 一期未结束时**发起**二期（kind=phase 且已有 active）→ 409
        phase_service.start_phase(seeded, a.id, owner)
        second = _phase(seeded, project_id=pid, phase_no=2, status="planned")
        err = _err_code(phase_service.start_phase, seeded, second.id, owner)
        assert err.code == "PHASE_ACTIVE_EXISTS"
        assert err.status_code == 409
        # 维护期不受唯一 active 约束
        m = phase_service.create_phase(seeded, pid, {"kind": PHASE_KIND_MAINTENANCE}, owner)
        assert m.phase_no == 3  # 二期已建（phase_no=2），维护期接在它后面
        assert m.kind == PHASE_KIND_MAINTENANCE
        assert m.name == "第 3 期"  # 未给 name 时的默认（按期号）
        # 另一个专项各自从 1 起
        b = phase_service.create_phase(seeded, other, {}, owner)
        assert b.phase_no == 1

    def test_default_name_follows_no(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner2", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = phase_service.create_phase(seeded, pid, {}, owner)
        assert ph.name == "第 1 期"
        assert ph.status == "planned"

    def test_non_owner_member_cannot_create(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner3", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        other = _current(seeded, _make_user(seeded, "ph_member3", "operator"))
        _member(seeded, pid, other.id)
        err = _err_code(phase_service.create_phase, seeded, pid, {}, other)
        assert err.status_code == 403


# ====================================================================== 2. 唯一 active
class TestSingleActive:
    def test_start_rejects_when_other_active(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner4", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        p1 = _phase(seeded, project_id=pid, phase_no=1, status="planned")
        p2 = _phase(seeded, project_id=pid, phase_no=2, status="planned")
        phase_service.start_phase(seeded, p1.id, owner)
        err = _err_code(phase_service.start_phase, seeded, p2.id, owner)
        assert err.code == "PHASE_ACTIVE_EXISTS"

    def test_maintenance_active_does_not_block_new_phase(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner5", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        mnt = _phase(seeded, project_id=pid, phase_no=1, status="planned", kind=PHASE_KIND_MAINTENANCE)
        ph = _phase(seeded, project_id=pid, phase_no=2, status="planned")
        phase_service.start_phase(seeded, mnt.id, owner)
        phase_service.start_phase(seeded, ph.id, owner)  # 维护期 active 不占"唯一执行期"名额
        seeded.flush()
        assert seeded.get(ProjectPhase, mnt.id).status == "active"
        assert seeded.get(ProjectPhase, ph.id).status == "active"

    def test_start_requires_active_project(self, seeded):
        # 先建 active 专项再改成 archived：专项可见性可能排除归档库（同伴 A 的口径），
        # 这里绕过可见性直接改状态，专测"发起期"自身的前置校验
        owner = _current(seeded, _make_user(seeded, "ph_owner6", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="planned")
        from app.modules.project.models import Project

        seeded.get(Project, pid).status = "archived"
        seeded.flush()
        err = _err_code(phase_service.start_phase, seeded, ph.id, owner)
        assert err.code == "PROJECT_ARCHIVED"
        assert err.status_code == 422


# ====================================================================== 3/4/5. 自动达成
class TestAutoAchieve:
    def test_auto_achieve_when_all_tasks_closed_via_hook(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner7", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t1 = _task(seeded, task_no="PH-T1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="processing")
        t2 = _task(seeded, task_no="PH-T2", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="resolved")
        assert phase_service.try_auto_achieve(seeded, ph.id) is False  # 还有未闭环
        _close(seeded, t1.id)
        phase_service.on_task_closed(seeded, t1.id)
        assert seeded.get(ProjectPhase, ph.id).status == "active"
        _close(seeded, t2.id)
        phase_service.on_task_closed(seeded, t2.id)
        row = seeded.get(ProjectPhase, ph.id)
        assert row.status == "achieved"
        assert row.achieved_source == ACHIEVED_SOURCE_AUTO
        assert row.achieved_at is not None
        assert (row.task_total, row.task_done, row.progress) == (2, 2, 100)

    def test_revoked_task_counts_as_closed(self, seeded):
        """创建人撤销（`pending_receive → closed`）同样算闭环（决策 Q5）——状态就是 closed。"""
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner8", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t1 = _task(seeded, task_no="PH-R1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="pending_receive")
        _set_status(seeded, t1.id, "closed")  # 撤销的结果就是 closed
        phase_service.on_task_closed(seeded, t1.id)
        row = seeded.get(ProjectPhase, ph.id)
        assert row.status == "achieved"
        assert row.task_done == 1
        # 通知里注明"含撤销 N 条"属于附加信息（由取消动作的调用方传入），这里至少有聚合内容
        sent = _notices(seeded)
        assert len(sent) == 1
        assert "1/1" in sent[0].content

    def test_zero_task_phase_is_not_auto_achieved(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner9", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        assert phase_service.try_auto_achieve(seeded, ph.id) is False
        assert seeded.get(ProjectPhase, ph.id).status == "active"
        # 人工达成也不行：空期没意义 → 422
        err = _err_code(phase_service.achieve_phase, seeded, ph.id, {}, owner)
        assert err.code == "PHASE_NOT_ACHIEVABLE"
        assert err.status_code == 422

    def test_maintenance_phase_never_auto_achieved(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner10", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active", kind=PHASE_KIND_MAINTENANCE)
        t = _task(seeded, task_no="PH-M1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="processing")
        _close(seeded, t.id)
        phase_service.on_task_closed(seeded, t.id)
        row = seeded.get(ProjectPhase, ph.id)
        assert row.status == "active"  # 维护期不自动达成
        assert (row.task_total, row.task_done, row.progress) == (1, 1, 100)  # 进度照常算

    def test_planned_phase_not_auto_achieved(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner11", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="planned")
        t = _task(seeded, task_no="PH-P1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")
        phase_service.on_task_closed(seeded, t.id)
        assert seeded.get(ProjectPhase, ph.id).status == "planned"


# ====================================================================== 6. 人工达成 / 未闭环
class TestManualAchieve:
    def test_open_tasks_409_with_list(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner12", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        _task(seeded, task_no="PH-O1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="processing")
        _task(seeded, task_no="PH-O2", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")
        err = _err_code(phase_service.achieve_phase, seeded, ph.id, {}, owner)
        assert err.code == "PHASE_HAS_OPEN_TASKS"
        assert err.status_code == 409
        assert len(err.detail["tasks"]) == 1
        assert err.detail["tasks"][0]["task_no"] == "PH-O1"
        # 未闭环列表**不得带标题**（可能是非参与人调用）
        assert "title" not in err.detail["tasks"][0]

    def test_force_achieve_marks_manual_and_audits(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner13", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        _task(seeded, task_no="PH-F1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="processing")
        res = phase_service.achieve_phase(seeded, ph.id, {"force": True, "summary_md": "提前达成"}, owner)
        assert res["forced"] is True
        row = seeded.get(ProjectPhase, ph.id)
        assert row.status == "achieved"
        assert row.achieved_source == ACHIEVED_SOURCE_MANUAL
        assert row.achieved_by == owner.id
        assert row.summary_md == "提前达成"
        from app.modules.audit.models import AuditLog

        actions = [a.action for a in seeded.execute(select(AuditLog)).scalars()]
        assert "project_phase.achieve_forced" in actions

    def test_achieve_all_closed_is_manual_source(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner14", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t = _task(seeded, task_no="PH-A1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")
        res = phase_service.achieve_phase(seeded, ph.id, {}, owner)
        assert res["forced"] is False
        assert seeded.get(ProjectPhase, ph.id).achieved_source == ACHIEVED_SOURCE_MANUAL

    def test_achieve_twice_is_idempotent(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner15", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t = _task(seeded, task_no="PH-A2", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")
        phase_service.achieve_phase(seeded, ph.id, {}, owner)
        n1 = len(_notices(seeded))
        res = phase_service.achieve_phase(seeded, ph.id, {}, owner)
        assert res["already"] is True
        assert len(_notices(seeded)) == n1  # 不重复发通知


# ====================================================================== 7. next
class TestNextPhase:
    def test_next_requires_finished(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner16", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        err = _err_code(phase_service.next_phase, seeded, ph.id, {}, owner)
        assert err.code == "PHASE_NOT_FINISHED"
        assert err.status_code == 409

    def test_next_copies_goal_clears_acceptance(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner17", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(
            seeded, project_id=pid, phase_no=1, status="achieved",
            goal="完成迁移", acceptance="全部数据核对通过",
        )
        nxt = phase_service.next_phase(seeded, ph.id, {"start_at": "2027-01-01", "end_at": "2027-03-31"}, owner)
        assert nxt.phase_no == 2
        assert nxt.status == "planned"
        assert nxt.goal == "完成迁移"          # 目标沿用
        assert nxt.acceptance is None          # 验收标准刻意留空
        assert nxt.start_at == date(2027, 1, 1)
        assert nxt.name == "第 2 期"

    def test_next_to_maintenance(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner18", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="achieved")
        nxt = phase_service.next_phase(seeded, ph.id, {"kind": "maintenance"}, owner)
        assert nxt.kind == PHASE_KIND_MAINTENANCE
        assert nxt.name == "维护期"
        assert nxt.phase_no == 2

    def test_next_from_closed_allowed(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner19", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="closed")
        nxt = phase_service.next_phase(seeded, ph.id, {}, owner)
        assert nxt.phase_no == 2


# ====================================================================== 8. 关闭
class TestClose:
    def test_close_keeps_tasks(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner20", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t = _task(seeded, task_no="PH-C1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="processing")
        res = phase_service.close_phase(seeded, ph.id, {"reason": "提前收尾"}, owner)
        assert res["open_count"] == 1
        assert seeded.get(ProjectPhase, ph.id).status == "closed"
        kept = seeded.get(Task, t.id)
        assert kept is not None                     # 任务不删
        assert kept.task_phase_id == ph.id          # 归属保留
        assert kept.status == "processing"          # 状态不动
        assert "提前收尾" in (seeded.get(ProjectPhase, ph.id).summary_md or "")

    def test_close_achieved_is_rejected(self, seeded):
        owner = _current(seeded, _make_user(seeded, "ph_owner21", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="achieved")
        err = _err_code(phase_service.close_phase, seeded, ph.id, {}, owner)
        assert err.code == "PHASE_INVALID_STATUS"


# ====================================================================== 9. 钩子健壮性
class TestHookRobustness:
    def test_on_task_closed_missing_task_does_not_raise(self, seeded):
        phase_service.on_task_closed(seeded, 999999)  # 不抛
        phase_service.on_task_phase_changed(seeded, 999999)

    def test_on_task_closed_swallows_exceptions(self, seeded, monkeypatch):
        """即使底层重算炸了，钩子也不能把异常抛给任务流转。"""
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner22", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t = _task(seeded, task_no="PH-H1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")

        def boom(*_a, **_k):
            raise RuntimeError("模拟里程碑判定失败")

        monkeypatch.setattr(phase_service, "recalc_phase", boom)
        phase_service.on_task_closed(seeded, t.id)  # 不抛
        monkeypatch.setattr(phase_service, "recalc_phase", lambda *a, **k: None)
        monkeypatch.setattr(phase_service, "try_auto_achieve", boom)
        phase_service.on_task_closed(seeded, t.id)  # 不抛
        # 钩子**不得回滚**调用方事务：同事务内已 flush 的业务写入必须还在
        assert seeded.get(Task, t.id).status == "closed"

    def test_hook_does_not_rollback_callers_transaction(self, seeded, monkeypatch):
        """接在 `flow_confirm` 末尾时，钩子异常不能把任务状态一起回滚（真实踩点）。"""
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner22b", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t = _task(seeded, task_no="PH-H1b", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="processing")
        _close(seeded, t.id)  # 模拟 flow_confirm 已写入 closed

        def boom(*_a, **_k):
            raise RuntimeError("模拟失败")

        monkeypatch.setattr(phase_service, "phase_stats", boom)
        phase_service.on_task_closed(seeded, t.id)
        assert seeded.get(Task, t.id).status == "closed"

    def test_on_task_closed_noop_when_no_phase(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner23", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        t = _task(seeded, task_no="PH-H2", owner_id=owner.id, project_id=pid, phase_id=None, status="closed")
        phase_service.on_task_closed(seeded, t.id)  # 未归期 → 直接返回

    def test_recalc_all_phases(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner24", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        t = _task(seeded, task_no="PH-W1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")
        row = seeded.get(ProjectPhase, ph.id)
        row.task_total, row.task_done, row.progress = 0, 0, 0  # 模拟"手工改库/事务内异常"后的脏计数
        seeded.flush()
        res = phase_service.recalc_all_phases(seeded)
        assert res["scanned"] >= 1
        assert seeded.get(ProjectPhase, ph.id).status == "achieved"
        assert res["achieved"] >= 1


# ====================================================================== 10. 通知口径
class TestAchieveNotification:
    def test_one_notice_to_all_active_members_without_task_titles(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner25", "operator"))
        pid = _proj(seeded, owner_id=owner.id, name="数据治理")
        m1 = _current(seeded, _make_user(seeded, "ph_member25a", "operator"))
        m2 = _current(seeded, _make_user(seeded, "ph_member25b", "operator"))
        _member(seeded, pid, m1.id)
        _member(seeded, pid, m2.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active", name="一期")
        t = _task(
            seeded, task_no="PH-N1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed",
            title="生产库密码泄露排查", assignee_id=m1.id,
        )
        res = phase_service.achieve_phase(seeded, ph.id, {}, owner)
        assert res["phase"]["status"] == "achieved"
        sent = _notices(seeded)
        # 一条通知给 N 个人 = N 行 notify_log（send_inapp 按 user_ids 展开），内容完全相同
        assert len(sent) == 3
        assert {n.recipient_id for n in sent} == {owner.id, m1.id, m2.id}
        assert len({n.content for n in sent}) == 1
        body = sent[0].content
        assert "1/1" in body and "一期" in body and "数据治理" in body
        # **绝不带任务标题 / 处理人**
        assert "生产库密码泄露排查" not in body
        assert "敏感任务标题" not in body
        assert sent[0].link == f"/project/{pid}?tab=phases"


# ====================================================================== 11. 参与口径（期任务列表）
class TestPhaseTaskVisibility:
    def test_outsider_sees_empty_but_aggregate(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "ph_owner26", "operator"))
        outsider = _current(seeded, _make_user(seeded, "ph_member26", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, outsider.id)
        ph = _phase(seeded, project_id=pid, phase_no=1, status="active")
        _task(seeded, task_no="PH-V1", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="processing")
        _task(seeded, task_no="PH-V2", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")
        phase_service.recalc_phase(seeded, ph.id)
        # 专项成员但不是任何任务的参与人 → 期任务列表为空（参与口径），但能看聚合数字
        res = phase_service.list_phase_tasks(seeded, ph.id, outsider)
        assert res["items"] == [] and res["total"] == 0
        detail = phase_service.get_phase_detail(seeded, ph.id, outsider)
        assert detail["task_total"] == 2 and detail["task_done"] == 1
        # 负责人是任务参与人 → 能看到
        own_view = phase_service.list_phase_tasks(seeded, ph.id, owner)
        assert own_view["total"] == 2


# ====================================================================== 12. 路由顺序
class TestRouteOrder:
    def _paths(self):
        import app.modules.project.router_phase as rp

        return [r.path for r in rp.router.routes]

    def test_static_subpaths_before_dynamic(self):
        paths = self._paths()
        for verb in ("start", "achieve", "close", "next", "tasks"):
            static = f"/phases/{{phase_id}}/{verb}"
            assert static in paths, static
            assert paths.index(static) < paths.index("/phases/{phase_id}"), f"{static} 必须早于 /phases/{{phase_id}}"

    def test_expected_routes_registered(self):
        paths = self._paths()
        for p in (
            "/projects/{project_id}/phases",
            "/phases/{phase_id}",
            "/phases/{phase_id}/tasks",
            "/phases/{phase_id}/tasks/{task_id}",
            "/projects/{project_id}/tasks",
            "/projects/{project_id}/tasks/link",
        ):
            assert p in paths, p

    def test_next_not_swallowed_by_dynamic_route(self):
        """`/phases/1/next` 若被 `/phases/{phase_id}` 吞掉会 405/422；这里直接比对匹配顺序。"""
        from fastapi.routing import APIRoute

        import app.modules.project.router_phase as rp

        match_first = {}
        for r in rp.router.routes:
            if not isinstance(r, APIRoute):
                continue
            for m in r.methods:
                match_first.setdefault((r.path, m), None)  # noqa: PERF401
        order = [(r.path, sorted(r.methods)) for r in rp.router.routes]
        idx_next = next(i for i, (p, _m) in enumerate(order) if p == "/phases/{phase_id}/next")
        idx_dyn = next(i for i, (p, m) in enumerate(order) if p == "/phases/{phase_id}" and "PUT" in m)
        assert idx_next < idx_dyn
