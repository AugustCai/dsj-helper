"""专项「任务联动」回归测试（docs/20 §3.11 / §7.1 / §9.5，任务 后端C）。

覆盖：
1. **关联进专项**（`POST /projects/{id}/tasks/link`）：
   - `task_type=project` 的任务**也可以**挂专项（v1.16：project_id 与 task_type 正交）；
   - **不可见**的任务 → 422 `TASK_NOT_VISIBLE`（不暴露存在性，也不允许借专项把别人的任务挂进来）；
   - 不属于自己（无归属编辑权）的任务 → 403；
   - 已属于本专项 → 幂等跳过；已属于**其它**专项 → 422 `TASK_IN_OTHER_PROJECT`（不静默转移）；
   - 非 active 成员（无关人员）→ 403。
2. **任务可见性维持参与口径（用户决策 D2）**：
   - 专项成员 A 看不到与自己无关的专项任务（`GET /projects/{id}/tasks` 为空 + 详情 404）；
   - 但 **A 对自己参与的任务仍可正常流转**（这里用"确认完成"链路的等价判定：A 是协作者即可见）；
   - 反证：`scope_clause` / `can_view` 未被放宽——管理员能看到全部，成员只能看自己的。
3. **`task_phase_id` 计数**：归期后 `phase.task_total/task_done` 正确、`GET /phases/{id}/tasks` 只给可见集。
4. **worker 兜底**：`recalc_all_phases` 在计数脏了时能纠正。

> 文档对全成员可见的断言在同伴 B 的 `test_project_doc.py` 里，本文件不重复。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.modules.project import phase_service
from app.modules.project.phase_models import ProjectPhase
from app.modules.task.models import TASK_TYPE_OPS, TASK_TYPE_PROJECT, Task

from tests.test_access_catalog import (  # noqa: F401 - 复用统一 fixture 构造
    _current,
    _make_user,
    seeded,
)

HAS_PHASE_COL = hasattr(Task, "task_phase_id")


def _require_col() -> None:
    if not HAS_PHASE_COL:
        pytest.skip("task.task_phase_id 尚未落地（同伴 A 的模型改造），归期类用例暂不可跑")


def _proj(db, *, owner_id: int, name: str = "联动专项", status: str = "active") -> int:
    from app.modules.project.models import Project, ProjectMember

    p = Project(code=f"SP-LK-{owner_id}-{name}", name=name, owner_id=owner_id, status=status, created_by=owner_id)
    db.add(p)
    db.flush()
    db.add(ProjectMember(project_id=p.id, user_id=owner_id, role="owner"))
    db.flush()
    return p.id


def _member(db, project_id: int, user_id: int, role: str = "member") -> None:
    from app.modules.project.models import ProjectMember

    cols = {c.name for c in ProjectMember.__table__.columns}
    kw = {"status": "active"} if "status" in cols else {}
    db.add(ProjectMember(project_id=project_id, user_id=user_id, role=role, **kw))
    db.flush()


def _phase(db, *, project_id: int, status: str = "active", phase_no: int = 1) -> ProjectPhase:
    ph = ProjectPhase(project_id=project_id, phase_no=phase_no, name=f"第 {phase_no} 期", status=status, kind="phase")
    db.add(ph)
    db.flush()
    return ph


def _task(db, *, task_no: str, owner_id: int, project_id: int | None = None, phase_id: int | None = None,
          status: str = "processing", task_type: str = TASK_TYPE_OPS, **kw) -> Task:
    row = Task(
        task_no=task_no,
        title=kw.pop("title", f"人士不相关任务-{task_no}"),
        status=status,
        priority="P2",
        task_type=task_type,
        category_id=kw.pop("category_id", None) or _task_category_id(db, task_type),
        owner_id=owner_id,
        created_by=kw.pop("created_by", owner_id),
        received_by=kw.pop("received_by", None),
        assignee_id=kw.pop("assignee_id", None),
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


def _collaborator(db, task_id: int, user_id: int) -> None:
    """把用户加成任务协作者（docs/19 的口径：被指派进任务自动加入协作者 → 此后可见）。"""
    from app.modules.task.models import TaskMember

    db.add(TaskMember(task_id=task_id, user_id=user_id, role="collaborator"))
    db.flush()


def _err_code(fn, *args, **kwargs) -> AppError:
    with pytest.raises(AppError) as ei:
        fn(*args, **kwargs)
    return ei.value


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


# ====================================================================== 1. 关联进专项
class TestLinkTasks:
    def test_link_own_task(self, seeded):
        owner = _current(seeded, _make_user(seeded, "lk_owner1", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        t = _task(seeded, task_no="LK-1", owner_id=owner.id)  # 无 project_id
        res = phase_service.link_project_tasks(seeded, pid, [t.id], owner)
        assert res["linked"] == [t.id]
        assert seeded.get(Task, t.id).project_id == pid

    def test_project_type_task_can_be_linked(self, seeded):
        """v1.16：`project_id` 与 `task_type` 正交，`project` 类型任务**可以**挂专项。

        历史上这里返回 422 PROJECT_TASK_TYPE（docs/20 §3.11 旧不变量），
        随「专项内建单」口径调整放开——专项里既可能有工单（ops），也可能有长文档协作任务（project）。
        """
        owner = _current(seeded, _make_user(seeded, "lk_owner2", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        t = _task(seeded, task_no="LK-2", owner_id=owner.id, task_type=TASK_TYPE_PROJECT, status="pending")
        res = phase_service.link_project_tasks(seeded, pid, [t.id], owner)
        assert res["linked"] == [t.id]
        assert seeded.get(Task, t.id).project_id == pid

    def test_invisible_task_cannot_be_linked(self, seeded):
        """别人的任务（我不可见）不能被借专项挂进来——否则等于绕过可见性。"""
        owner = _current(seeded, _make_user(seeded, "lk_owner3", "operator"))
        stranger = _current(seeded, _make_user(seeded, "lk_stranger3", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, stranger.id)
        t = _task(seeded, task_no="LK-3", owner_id=owner.id)  # 只有 owner 可见
        err = _err_code(phase_service.link_project_tasks, seeded, pid, [t.id], stranger)
        # stranger 是专项成员（有 link_task 能力），但任务对他不可见 → 422
        assert err.code == "TASK_NOT_VISIBLE"
        assert seeded.get(Task, t.id).project_id is None

    def test_visible_but_no_ownership_rights(self, seeded):
        """可见但无归属编辑权（只是协作者）→ 403。"""
        owner = _current(seeded, _make_user(seeded, "lk_owner4", "operator"))
        member = _current(seeded, _make_user(seeded, "lk_member4", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, member.id)
        t = _task(seeded, task_no="LK-4", owner_id=owner.id)
        _collaborator(seeded, t.id, member.id)  # 可见，但既非创建人/接收人/负责人
        err = _err_code(phase_service.link_project_tasks, seeded, pid, [t.id], member)
        assert err.code == "FORBIDDEN"
        assert err.status_code == 403
        assert seeded.get(Task, t.id).project_id is None

    def test_link_is_idempotent_same_project(self, seeded):
        owner = _current(seeded, _make_user(seeded, "lk_owner5", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        t = _task(seeded, task_no="LK-5", owner_id=owner.id, project_id=pid)
        res = phase_service.link_project_tasks(seeded, pid, [t.id], owner)
        assert res["skipped"] == [t.id] and res["linked"] == []

    def test_other_project_task_rejected(self, seeded):
        """已在别的专项 → 422（转移归属要显式做，不能借"关联"悄悄搬走）。"""
        owner = _current(seeded, _make_user(seeded, "lk_owner6", "operator"))
        p1 = _proj(seeded, owner_id=owner.id, name="专项甲")
        p2 = _proj(seeded, owner_id=owner.id, name="专项乙")
        t = _task(seeded, task_no="LK-6", owner_id=owner.id, project_id=p1)
        err = _err_code(phase_service.link_project_tasks, seeded, p2, [t.id], owner)
        assert err.code == "TASK_IN_OTHER_PROJECT"
        assert seeded.get(Task, t.id).project_id == p1

    def test_non_member_cannot_link(self, seeded):
        owner = _current(seeded, _make_user(seeded, "lk_owner7", "operator"))
        outsider = _current(seeded, _make_user(seeded, "lk_outsider7", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        t = _task(seeded, task_no="LK-7", owner_id=outsider.id)  # 这个人自己的任务
        # 但他在专项里没有任何身份 → get_project 404
        err = _err_code(phase_service.link_project_tasks, seeded, pid, [t.id], outsider)
        assert err.status_code == 404

    def test_received_user_can_link_own_task(self, seeded):
        owner = _current(seeded, _make_user(seeded, "lk_owner8", "operator"))
        receiver = _current(seeded, _make_user(seeded, "lk_receiver8", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, receiver.id)
        t = _task(seeded, task_no="LK-8", owner_id=owner.id, received_by=receiver.id)
        res = phase_service.link_project_tasks(seeded, pid, [t.id], receiver)
        assert res["linked"] == [t.id]


# ====================================================================== 2. 可见性口径（D2）
class TestTaskVisibilityScopeUnchanged:
    def test_member_sees_only_own_tasks_in_project(self, seeded):
        """专项成员 A 只能看到自己参与的任务；`GET /projects/{id}/tasks` 不用全量充数。"""
        owner = _current(seeded, _make_user(seeded, "vs_owner1", "operator"))
        member = _current(seeded, _make_user(seeded, "vs_member1", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, member.id)
        mine = _task(seeded, task_no="VS-MINE", owner_id=owner.id, project_id=pid, received_by=member.id)
        theirs = _task(seeded, task_no="VS-THEIRS", owner_id=owner.id, project_id=pid)

        from app.core.pagination import parse_page

        params = parse_page(page=1, page_size=50, sort="priority,due_at")
        res = phase_service.list_project_tasks(seeded, pid, member, params=params)
        nos = {r["task_no"] for r in res["items"]}
        assert nos == {"VS-MINE"}
        assert res["total"] == 1  # 分页总数也用可见集（禁止"显示 2 个只列出 1 条"）

        # 负责人能看到两条
        own = phase_service.list_project_tasks(seeded, pid, owner, params=params)
        assert {r["task_no"] for r in own["items"]} == {"VS-MINE", "VS-THEIRS"}

    def test_member_sees_empty_when_no_participation(self, seeded):
        owner = _current(seeded, _make_user(seeded, "vs_owner2", "operator"))
        member = _current(seeded, _make_user(seeded, "vs_member2", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, member.id)
        _task(seeded, task_no="VS-OTHER", owner_id=owner.id, project_id=pid)

        from app.core.pagination import parse_page

        res = phase_service.list_project_tasks(seeded, pid, member, params=parse_page(page=1, page_size=20))
        assert res["items"] == [] and res["total"] == 0  # 空列表是**预期**，前端配空态文案

    def test_task_detail_404_for_non_participant(self, seeded):
        owner = _current(seeded, _make_user(seeded, "vs_owner3", "operator"))
        member = _current(seeded, _make_user(seeded, "vs_member3", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, member.id)
        t = _task(seeded, task_no="VS-DET", owner_id=owner.id, project_id=pid)

        from app.modules.task.service import get_task_or_404

        err = _err_code(get_task_or_404, seeded, t.id, member)
        assert err.status_code == 404

    def test_participation_still_works_after_joining_project(self, seeded):
        """A 被指派进任务（自动加协作者）后即可正常流转 —— 可见性没松动但入口是通的。"""
        owner = _current(seeded, _make_user(seeded, "vs_owner4", "operator"))
        member = _current(seeded, _make_user(seeded, "vs_member4", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        _member(seeded, pid, member.id)
        t = _task(seeded, task_no="VS-FLOW", owner_id=owner.id, project_id=pid, received_by=member.id)
        _collaborator(seeded, t.id, member.id)  # 文档/指派路径会做这件事

        from app.modules.task.service import can_view

        assert can_view(seeded.get(Task, t.id), seeded, member) is True

    def test_scope_clause_not_relaxed_by_project_module(self):
        """反证：专项模块**不得**改任务的可见性函数（用户决策 D2 / docs/20 §7.1 第 1 条）。

        用源码断言守住"没人顺手放宽"：`scope_clause` 里不能出现按 `project_id` 放行的写法。
        """
        import inspect

        from app.modules.task import service as task_service

        src = inspect.getsource(task_service.scope_clause)
        assert "project_id" not in src, "scope_clause 被改动了（专项归属不得影响任务可见性）"
        src_cv = inspect.getsource(task_service.can_view)
        assert "project_id" not in src_cv, "can_view 被改动了（专项归属不得影响任务可见性）"


# ====================================================================== 3. task_phase_id 计数
class TestPhaseTaskCount:
    def test_assign_tasks_recalculates(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "pt_owner1", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, status="active")
        t1 = _task(seeded, task_no="PT-1", owner_id=owner.id, project_id=pid, status="processing")
        t2 = _task(seeded, task_no="PT-2", owner_id=owner.id, project_id=pid, status="closed")
        res = phase_service.add_phase_tasks(seeded, ph.id, [t1.id, t2.id], owner)
        assert res["added"] == 2
        row = seeded.get(ProjectPhase, ph.id)
        assert (row.task_total, row.task_done, row.progress) == (2, 1, 50)

    def test_assign_rejects_other_project_tasks(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "pt_owner2", "operator"))
        p1 = _proj(seeded, owner_id=owner.id, name="甲")
        p2 = _proj(seeded, owner_id=owner.id, name="乙")
        ph = _phase(seeded, project_id=p1, status="active")
        t = _task(seeded, task_no="PT-3", owner_id=owner.id, project_id=p2)
        err = _err_code(phase_service.add_phase_tasks, seeded, ph.id, [t.id], owner)
        assert err.code == "TASK_NOT_IN_PROJECT"

    def test_assign_to_non_active_phase_rejected(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "pt_owner3", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, status="planned")
        t = _task(seeded, task_no="PT-4", owner_id=owner.id, project_id=pid)
        err = _err_code(phase_service.add_phase_tasks, seeded, ph.id, [t.id], owner)
        assert err.code == "PHASE_NOT_ACTIVE"

    def test_assign_invisible_task_rejected(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "pt_owner4", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, status="active")
        t = _task(seeded, task_no="PT-5", owner_id=owner.id, project_id=pid)  # 只有 owner 可见
        # 用一个"专项管理员但非任务参与人"的人来试：截至当前能力模型，管理员是负责人；
        # 这里直接以 owner 卸掉归属后用成员身份构造不可见
        member = _current(seeded, _make_user(seeded, "pt_member4", "operator"))
        _member(seeded, pid, member.id)
        err = _err_code(phase_service.add_phase_tasks, seeded, ph.id, [t.id], member)
        assert err.status_code == 403  # 成员没有 manage_phase → 先被能力闸门拦下

    def test_remove_task_from_phase(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "pt_owner5", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, status="active")
        t = _task(seeded, task_no="PT-6", owner_id=owner.id, project_id=pid, phase_id=ph.id)
        phase_service.recalc_phase(seeded, ph.id)
        assert seeded.get(ProjectPhase, ph.id).task_total == 1
        res = phase_service.remove_phase_task(seeded, ph.id, t.id, owner)
        assert res["stats"]["task_total"] == 0
        assert seeded.get(Task, t.id) is not None  # 任务不删
        assert seeded.get(Task, t.id).task_phase_id is None

    def test_moving_task_between_phases_updates_both(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "pt_owner6", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        p1 = _phase(seeded, project_id=pid, status="achieved", phase_no=1)
        p2 = _phase(seeded, project_id=pid, status="active", phase_no=2)
        t = _task(seeded, task_no="PT-7", owner_id=owner.id, project_id=pid, phase_id=p1.id, status="closed")
        phase_service.recalc_phase(seeded, p1.id)
        assert seeded.get(ProjectPhase, p1.id).task_total == 1
        res = phase_service.add_phase_tasks(seeded, p2.id, [t.id], owner)
        assert res["moved"] == 1
        assert seeded.get(ProjectPhase, p1.id).task_total == 0  # 旧期计数回落
        assert seeded.get(ProjectPhase, p2.id).task_total == 1
        assert seeded.get(ProjectPhase, p2.id).status == "achieved"  # 全闭环 → 自动达成

    def test_worker_recalc(self, seeded):
        _require_col()
        owner = _current(seeded, _make_user(seeded, "pt_owner7", "operator"))
        pid = _proj(seeded, owner_id=owner.id)
        ph = _phase(seeded, project_id=pid, status="active")
        _task(seeded, task_no="PT-8", owner_id=owner.id, project_id=pid, phase_id=ph.id, status="closed")
        row = seeded.get(ProjectPhase, ph.id)
        row.task_total = 0  # 模拟脏计数
        seeded.flush()
        phase_service.recalc_all_phases(seeded)
        assert seeded.get(ProjectPhase, ph.id).task_total == 1


# ====================================================================== 4. 路由（HTTP 层最小巡检）
class TestLinkRoutes:
    def test_routes_present(self):
        import app.modules.project.router_phase as rp

        paths = {(r.path, tuple(sorted(r.methods))) for r in rp.router.routes}
        assert ("/projects/{project_id}/tasks", ("GET",)) in paths
        assert ("/projects/{project_id}/tasks/link", ("POST",)) in paths

    def test_task_link_static_path_not_swallowed(self):
        """`/projects/{id}/tasks/link` 不能被别的动态路由抢先匹配。"""
        import app.modules.project.router_phase as rp

        order = [r.path for r in rp.router.routes]
        assert order.index("/projects/{project_id}/tasks/link") >= 0
        # 同前缀的动态路由只有 `/projects/{project_id}/tasks`（多一段的 /link 不会被它匹配）
        assert "/projects/{project_id}/tasks/{task_id}" not in order
