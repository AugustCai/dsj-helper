"""专项「期 / 里程碑」+ 任务联动 HTTP 路由（docs/20 §9.4 / §9.5）。

**路由顺序铁律**（AGENTS.md 路由约定）：
- `/phases/{phase_id}/next|start|achieve|close|tasks` 等**静态子路径**必须排在
  `/phases/{phase_id}` **之前**，否则 `next` 会被当成 `phase_id` 解析 → 422；
- 本文件的路由在 `registry.py` 中注册顺序**必须晚于** `project.router`，
  保证同前缀的 `/projects/{id}/tasks` 不被同伴的 `/projects/{project_id}` 吞掉（那是不同层级，无冲突，
  但同层的 `/projects/phases/x` 这类路径必须让静态段先匹配）。

鉴权（双闸门）：
- 路由层 `require_project_access()` / `require_project_action("proj.phase.manage")` / `require_project_action("proj.task.link")`；
- 人级资格（负责人 / 专项管理员 / 管理员）在 `phase_service.assert_can_manage` 里二次判定。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.pagination import parse_page
from app.core.permissions import CurrentUser
from app.modules.project.access import require_project_access, require_project_action
from app.db.session import get_db
from app.modules.project import phase_service

router = APIRouter()


# ------------------------------------------------------------------ 入参（只本文件使用，不污染同伴的 schemas.py）
class PhaseCreateIn(BaseModel):
    name: str | None = Field(default=None, max_length=64, description="留空默认「第 N 期」/「维护期」")
    goal: str | None = Field(default=None, max_length=512)
    acceptance: str | None = None
    kind: str = Field(default="phase", description="phase 执行期 / maintenance 维护期")
    start_at: str | None = Field(default=None, description="YYYY-MM-DD")
    end_at: str | None = Field(default=None, description="YYYY-MM-DD")


class PhaseUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    goal: str | None = Field(default=None, max_length=512)
    acceptance: str | None = None
    kind: str | None = None
    start_at: str | None = None
    end_at: str | None = None
    summary_md: str | None = None


class PhaseAchieveIn(BaseModel):
    summary_md: str | None = None
    force: bool = Field(default=False, description="有未闭环任务时强制达成（留痕）")


class PhaseCloseIn(BaseModel):
    reason: str | None = Field(default=None, max_length=255, description="关闭原因（写入期总结留痕）")


class PhaseNextIn(BaseModel):
    kind: str | None = Field(default=None, description="留空沿用当前期；phase / maintenance")
    name: str | None = Field(default=None, max_length=64)
    goal: str | None = Field(default=None, max_length=512)
    start_at: str | None = None
    end_at: str | None = None


class PhaseTasksIn(BaseModel):
    task_ids: list[int] = Field(min_length=1, description="批量归期的任务 id")


class TaskLinkIn(BaseModel):
    task_ids: list[int] = Field(min_length=1, description="关联进专项的任务 id")


# ====================================================================== 期与里程碑
@router.get("/projects/{project_id}/phases")
def list_phases(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> list[dict[str, Any]]:
    return phase_service.list_phases(db, project_id, user)


@router.post("/projects/{project_id}/phases", status_code=201)
def create_phase(
    project_id: int,
    data: PhaseCreateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    ph = phase_service.create_phase(db, project_id, data.model_dump(exclude_unset=True), user)
    db.commit()
    return phase_service.serialize_phase(db, ph)


# ----------------------------------------------------------------- 静态子路径：必须早于 `/phases/{phase_id}`
@router.post("/phases/{phase_id}/start")
def start_phase(
    phase_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    ph = phase_service.start_phase(db, phase_id, user)
    db.commit()
    return phase_service.serialize_phase(db, ph)


@router.post("/phases/{phase_id}/achieve")
def achieve_phase(
    phase_id: int,
    data: PhaseAchieveIn | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    result = phase_service.achieve_phase(db, phase_id, (data or PhaseAchieveIn()).model_dump(exclude_unset=True), user)
    db.commit()
    return result


@router.post("/phases/{phase_id}/close")
def close_phase(
    phase_id: int,
    data: PhaseCloseIn | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    result = phase_service.close_phase(db, phase_id, (data or PhaseCloseIn()).model_dump(exclude_unset=True), user)
    db.commit()
    return result


@router.post("/phases/{phase_id}/next", status_code=201)
def next_phase(
    phase_id: int,
    data: PhaseNextIn | None = None,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    ph = phase_service.next_phase(db, phase_id, (data or PhaseNextIn()).model_dump(exclude_unset=True), user)
    db.commit()
    return phase_service.serialize_phase(db, ph)


@router.post("/phases/{phase_id}/tasks")
def add_phase_tasks(
    phase_id: int,
    data: PhaseTasksIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    result = phase_service.add_phase_tasks(db, phase_id, data.task_ids, user)
    db.commit()
    return result


@router.delete("/phases/{phase_id}/tasks/{task_id}")
def remove_phase_task(
    phase_id: int,
    task_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    result = phase_service.remove_phase_task(db, phase_id, task_id, user)
    db.commit()
    return result


# ---- 动态路由：必须排在上述静态子路径之后
@router.get("/phases/{phase_id}")
def get_phase(
    phase_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    return phase_service.get_phase_detail(db, phase_id, user)


@router.put("/phases/{phase_id}")
def update_phase(
    phase_id: int,
    data: PhaseUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.phase.manage")),
) -> dict[str, Any]:
    ph = phase_service.update_phase(db, phase_id, data.model_dump(exclude_unset=True), user)
    db.commit()
    return phase_service.serialize_phase(db, ph)


@router.get("/phases/{phase_id}/tasks")
def list_phase_tasks(
    phase_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    sort: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    """期内任务列表（参与口径：只返回我可见的任务；非参与成员为空列表，属预期）。"""
    params = parse_page(page=page, page_size=page_size, sort=sort or "priority,due_at")
    return phase_service.list_phase_tasks(db, phase_id, user, params=params)


# ====================================================================== 任务联动
@router.get("/projects/{project_id}/tasks")
def list_project_tasks(
    project_id: int,
    status: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    task_type: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    sort: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    """专项任务列表：内部转调 `task_service.list_tasks(project_id=...)`，**参与口径不变**。"""
    params = parse_page(page=page, page_size=page_size, sort=sort or "priority,due_at")
    return phase_service.list_project_tasks(
        db,
        project_id,
        user,
        params=params,
        status=status,
        priority=priority,
        keyword=keyword,
        task_type=task_type,
    )


@router.post("/projects/{project_id}/tasks/link")
def link_project_tasks(
    project_id: int,
    data: TaskLinkIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.task.link")),
) -> dict[str, Any]:
    result = phase_service.link_project_tasks(db, project_id, data.task_ids, user)
    db.commit()
    return result
