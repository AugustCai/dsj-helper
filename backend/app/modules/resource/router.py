"""资源台账 HTTP 路由（docs/10 §4）。

覆盖：资源 CRUD / 批量 / 导入导出；分类与标签。
注意：`/resources/{id}/timeline|series|partitions|check-now` 由 inspect 模块（backend-2）注册，
这里**不重复注册**，避免路由冲突。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import make_page, parse_page
from app.core.permissions import CurrentUser, get_current_user, require_perm
from app.db.session import get_db
from app.modules.resource import service
from app.modules.resource.schemas import (
    BatchResourceIn,
    CategoryCreateIn,
    CategoryOut,
    CategoryUpdateIn,
    ImportResultOut,
    ResourceCreateIn,
    ResourceOut,
    ResourceUpdateIn,
    TagCreateIn,
    TagOut,
    TagUpdateIn,
)

router = APIRouter()

EXCEL_ACCEPT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _parse_ids(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError as exc:
            raise validation_error(f"tag_ids 含非法值：{part}") from exc
    return ids or None


# ------------------------------------------------------------------ 资源
@router.get("/resources", response_model=dict)
def list_resources(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
    ds_id: int | None = Query(default=None),
    category_id: int | None = Query(default=None),
    update_mode: str | None = Query(default=None),
    level: str | None = Query(default=None),
    state: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    owner_id: int | None = Query(default=None),
    project_id: int | None = Query(default=None),
    tag_ids: str | None = Query(default=None, description="逗号分隔"),
    enabled: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    sort: str = Query(default="-updated_at"),
) -> dict[str, Any]:
    params = parse_page(page=page, page_size=page_size, sort=sort)
    items, total = service.list_resources(
        db,
        user,
        ds_id=ds_id,
        category_id=category_id,
        update_mode=update_mode,
        level=level,
        state=state,
        keyword=keyword,
        owner_id=owner_id,
        project_id=project_id,
        tag_ids=_parse_ids(tag_ids),
        enabled=enabled,
        page=params.page,
        page_size=params.limit,
        sort=params.sort,
    )
    return make_page(items, total, params)


@router.post("/resources", response_model=ResourceOut, status_code=201)
def create_resource(
    data: ResourceCreateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    resource = service.create_resource(db, data.model_dump(exclude_unset=True), user)
    db.commit()
    db.refresh(resource)
    return service.serialize(db, resource)


@router.post("/resources/import", response_model=ImportResultOut)
async def import_resources(
    file: UploadFile,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:import")),
) -> dict[str, Any]:
    content = await file.read()
    if not content:
        raise validation_error("上传文件为空")
    result = service.import_excel(db, content, user)
    db.commit()
    return result


@router.get("/resources/import-template")
def download_import_template() -> Response:
    data = service.build_import_template()
    return Response(
        content=data,
        media_type=EXCEL_ACCEPT,
        headers={"Content-Disposition": 'attachment; filename="resource-import-template.xlsx"'},
    )


@router.get("/resources/export")
def export_resources(
    request: Request,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
) -> Response:
    q = request.query_params
    ids = _parse_ids(q.get("ids"))

    def _int(name: str) -> int | None:
        v = q.get(name)
        if not v:
            return None
        try:
            return int(v)
        except ValueError:
            return None

    data = service.export_excel(
        db,
        user,
        ids=ids,
        ds_id=_int("ds_id"),
        category_id=_int("category_id"),
        update_mode=q.get("update_mode") or None,
        level=q.get("level") or q.get("resource_level") or None,
        state=q.get("state") or None,
        keyword=q.get("keyword") or None,
    )
    return Response(
        content=data,
        media_type=EXCEL_ACCEPT,
        headers={"Content-Disposition": 'attachment; filename="resources.xlsx"'},
    )


@router.get("/resources/{resource_id}", response_model=dict)
def get_resource(
    resource_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:read")),
) -> dict[str, Any]:
    return service.get_detail(db, resource_id, user)


@router.put("/resources/{resource_id}", response_model=ResourceOut)
def update_resource(
    resource_id: int,
    data: ResourceUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    resource = service.update_resource(db, resource_id, data.model_dump(exclude_unset=True), user)
    db.commit()
    db.refresh(resource)
    return service.serialize(db, resource)


@router.delete("/resources/{resource_id}", response_model=dict)
def delete_resource(
    resource_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:delete")),
) -> dict[str, Any]:
    service.delete_resource(db, resource_id, user)
    db.commit()
    return {"ok": True}


@router.post("/resources/batch", response_model=dict)
def batch_resources(
    data: BatchResourceIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    result = service.batch(
        db,
        data.action,
        data.ids,
        user=user,
        owner_ids=data.owner_ids or None,
        category_id=data.category_id,
    )
    db.commit()
    return result


# ------------------------------------------------------------------ 分类
@router.get("/categories", response_model=list[dict])
def list_categories(
    tree: bool = Query(default=True),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> list[dict[str, Any]]:
    return service.category_tree(db) if tree else service.list_categories_flat(db)


@router.post("/categories", response_model=CategoryOut, status_code=201)
def create_category(
    data: CategoryCreateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    item = service.create_category(db, data.model_dump(exclude_unset=True))
    db.commit()
    return {"id": item.id, "code": item.code, "name": item.name, "parent_id": item.parent_id}


@router.put("/categories/{category_id}", response_model=CategoryOut)
def update_category(
    category_id: int,
    data: CategoryUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    item = service.update_category(db, category_id, data.model_dump(exclude_unset=True))
    db.commit()
    return {"id": item.id, "code": item.code, "name": item.name, "parent_id": item.parent_id}


@router.delete("/categories/{category_id}", response_model=dict)
def delete_category(
    category_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    service.delete_category(db, category_id)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ 标签
@router.get("/tags", response_model=list[TagOut])
def list_tags(db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    return service.list_tags(db)


@router.post("/tags", response_model=TagOut, status_code=201)
def create_tag(
    data: TagCreateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    item = service.create_tag(db, data.model_dump(exclude_unset=True))
    db.commit()
    return {"id": item.id, "name": item.name, "color": item.color}


@router.put("/tags/{tag_id}", response_model=TagOut)
def update_tag(
    tag_id: int,
    data: TagUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    item = service.update_tag(db, tag_id, data.model_dump(exclude_unset=True))
    db.commit()
    return {"id": item.id, "name": item.name, "color": item.color}


@router.delete("/tags/{tag_id}", response_model=dict)
def delete_tag(
    tag_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("resource:write")),
) -> dict[str, Any]:
    service.delete_tag(db, tag_id)
    db.commit()
    return {"ok": True}
