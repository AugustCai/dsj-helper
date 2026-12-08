"""专项 HTTP 路由（docs/10 §5）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import make_page, parse_page
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.db.session import get_db
from app.modules.project import service
from app.modules.project.schemas import (
    MemberAddIn,
    ProjectCreateIn,
    ProjectOut,
    ProjectUpdateIn,
    ResourceIdsIn,
)

router = APIRouter()


def _one(db: Session, project, user: CurrentUser) -> dict[str, Any]:
    """序列化单个专项（含成员/资源计数与负责人姓名）。"""
    from sqlalchemy import func, select

    from app.modules.project.models import ProjectMember, ProjectResource

    member_map = service._user_map(db, {project.owner_id})
    resource_count = (
        db.execute(select(func.count()).select_from(ProjectResource).where(ProjectResource.project_id == project.id)).scalar()
        or 0
    )
    member_count = (
        db.execute(select(func.count()).select_from(ProjectMember).where(ProjectMember.project_id == project.id)).scalar()
        or 0
    )
    return service.serialize_project(
        db, project, member_map=member_map, resource_count=int(resource_count), member_count=int(member_count)
    )


@router.get("/projects")
def list_projects(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("proj.list")),
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    owner_id: int | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    all: bool = Query(default=False, description="true 时返回全部（下拉选择用）"),
) -> Any:
    params = parse_page(page=1 if all else page, page_size=500 if all else page_size)
    items, total = service.list_projects(
        db, user, keyword=keyword, status=status, owner_id=owner_id, page=params.page, page_size=params.limit
    )
    if all:
        return items
    return make_page(items, total, params)


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(
    data: ProjectCreateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.write")),
) -> dict[str, Any]:
    project = service.create_project(db, data.model_dump(exclude_unset=True), user)
    if data.member_ids:
        service.add_members(db, project.id, data.member_ids, user)
    db.commit()
    return _one(db, project, user)


@router.get("/projects/{project_id}")
def get_project(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("proj.list")),
) -> dict[str, Any]:
    project = service.get_project(db, project_id, user)
    data = _one(db, project, user)
    data["members"] = service.list_members(db, project_id, user)
    return data


@router.put("/projects/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: int,
    data: ProjectUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.write")),
) -> dict[str, Any]:
    project = service.update_project(db, project_id, data.model_dump(exclude_unset=True), user)
    db.commit()
    return _one(db, project, user)


@router.delete("/projects/{project_id}")
def delete_project(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.write")),
) -> dict[str, Any]:
    service.delete_project(db, project_id, user)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ 成员
@router.get("/projects/{project_id}/members")
def list_members(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("proj.list")),
) -> list[dict]:
    return service.list_members(db, project_id, user)


@router.post("/projects/{project_id}/members")
def add_members(
    project_id: int,
    data: MemberAddIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.write")),
) -> list[dict]:
    result = service.add_members(db, project_id, data.user_ids, user, role=data.role)
    db.commit()
    return result


@router.delete("/projects/{project_id}/members/{user_id}")
def remove_member(
    project_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.write")),
) -> dict[str, Any]:
    service.remove_member(db, project_id, user_id, user)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ 纳管资源
@router.get("/projects/{project_id}/resources")
def list_project_resources(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("proj.list")),
) -> list[dict]:
    return service.list_project_resources(db, project_id, user)


@router.post("/projects/{project_id}/resources")
def add_project_resources(
    project_id: int,
    data: ResourceIdsIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.write")),
) -> dict[str, Any]:
    result = service.add_resources(db, project_id, data.resource_ids, user)
    db.commit()
    return result


@router.delete("/projects/{project_id}/resources")
def remove_project_resources(
    project_id: int,
    data: ResourceIdsIn | None = Body(default=None),
    resource_ids: str | None = Query(
        default=None,
        description="CSV 形式的资源 id（如 12,13）；DELETE 不便带 body 时使用，优先取 body",
    ),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.write")),
) -> dict[str, Any]:
    """移出专项资源。支持 JSON body `{"resource_ids":[...]}` 或查询参数 `?resource_ids=1,2`。"""
    ids: list[int] = list(data.resource_ids) if data is not None else []
    if not ids and resource_ids:
        try:
            ids = [int(x) for x in str(resource_ids).replace(" ", "").split(",") if x]
        except ValueError as exc:
            raise validation_error("resource_ids 必须是逗号分隔的整数") from exc
    if not ids:
        raise validation_error("resource_ids 不能为空")
    result = service.remove_resources(db, project_id, ids, user)
    db.commit()
    return result
