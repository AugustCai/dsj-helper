"""专项 HTTP 路由（docs/10 §5、docs/20 §9.1）。

**路由顺序铁律**（AGENTS.md）：静态子路径必须定义在 `{project_id}` 动态路由之前，
否则 `/projects/doc-kinds` 会被当成 `project_id` 解析 → 422。本文件里
`/projects/doc-kinds` 与 `/projects/{id}/xxx` 都排在 `/projects/{project_id}` **上方或下方**时
要逐个确认：路径段前缀不同（`doc-kinds` vs `{id}`）时 Starlette 按声明顺序匹配，仍需静态在前。

`DELETE /projects/{id}` **保留路由**（前端可能探测），但只返回 **410 PROJECT_ARCHIVE_ONLY**——
专项只能归档（docs/20 §8.1）。**不要**在别处再实现"真删专项"。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import make_page, parse_page
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.modules.project.access import require_project_access
from app.db.session import get_db
from app.modules.project import service
from app.modules.project.schemas import (
    ArchiveIn,
    ProjectCreateIn,
    ProjectOut,
    ProjectUpdateIn,
    RenewIn,
    ResourceIdsIn,
)

router = APIRouter()

# 归档/到期专项的写操作闸门集中在 service.assert_writable / _capability


def _one(db: Session, project, user: CurrentUser, *, with_members: bool = False) -> dict[str, Any]:
    """序列化单个专项（含计数、能力快照与负责人姓名）。

    `capabilities` 与 `my_capabilities` **同时返回**：前者是前端详情页约定的键名
    （docs/20 §9.1「详情返回 capabilities[]」），后者是列表页用的同一份数据（历史键名），
    两者内容完全一致，避免两个页面各拿一份口径。
    """
    member_map = service._user_map(db, {project.owner_id})
    rc, mc, pc = service._counts(db, [project.id])
    doc_cnt, doc_bytes = service._doc_stats(db, [project.id])
    caps = sorted(service._capability(db, project, user))
    data = service.serialize_project(
        db,
        project,
        member_map=member_map,
        resource_count=rc.get(project.id, 0),
        member_count=mc.get(project.id, 0),
        pending_member_count=pc.get(project.id, 0),
        capabilities=caps,
        doc_count=doc_cnt.get(project.id, 0),
        storage_bytes=doc_bytes.get(project.id, 0),
    )
    data["capabilities"] = caps
    if with_members:
        data["members"] = service.list_members(db, project.id, user)
    return data


def _is_settings_only(payload: dict[str, Any]) -> bool:
    """`PUT /projects/{id}` 是否只改了"设置类"字段（决定用哪个权限点鉴权）。

    路由层只有两个动作可依赖：`proj.settings`（期限/组长策略/邀请开关）与 `proj.write`
    （名称/说明/负责人/纳管）。混合修改时**按更严的 `proj.write` 鉴权**，service 里再按字段二次判定。
    """
    setting_fields = {"duration_type", "end_at", "leader_policy", "member_invite"}
    return bool(payload) and set(payload.keys()) <= setting_fields


# ------------------------------------------------------------------ 静态子路径（必须在 /projects/{id} 之前）
# docs/20 §5.1：文档类型三档的**唯一事实来源在后端**；前端不硬编码扩展名。
# 同伴（be-doc）会在 router_doc 里提供更完整的 `/projects/doc-kinds`；本路由**不注册**同名端点，
# 只在这里留注释，避免两个模块抢同一个路径（FastAPI 先注册的生效，症状是"改了一处不生效"）。
# 需要的常量见 `app.modules.project.doc_kinds`（若存在）。


@router.get("/projects")
def list_projects(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("proj.list")),
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None, description="active/expired/archived；空=不含已归档"),
    owner_id: int | None = Query(default=None),
    duration_type: str | None = Query(default=None, description="ongoing/fixed"),
    mine: bool | None = Query(default=None, description="true 时只看我负责/参与"),
    role: str | None = Query(default=None, description="我在此专项的角色 owner/manager/member/viewer"),
    include_archived: bool = Query(default=False, description="status 为空时是否带出已归档"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    all: bool = Query(default=False, description="true 时返回全部（下拉选择用）"),
) -> Any:
    params = parse_page(page=1 if all else page, page_size=500 if all else page_size)
    items, total = service.list_projects(
        db,
        user,
        keyword=keyword,
        status=status,
        owner_id=owner_id,
        duration_type=duration_type,
        mine=mine,
        role=role,
        include_archived=include_archived,
        page=params.page,
        page_size=params.limit,
    )
    if all:
        return items
    return make_page(items, total, params)


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(
    data: ProjectCreateIn,
    db: Session = Depends(get_db),
    # 入口开放到角色级：**授了就 201、没授就 403**（决策 D1，不在代码里替管理员做默认授权）
    user: CurrentUser = Depends(require_action("proj.create")),
) -> dict[str, Any]:
    payload = data.model_dump(exclude_unset=True)
    project = service.create_project(db, payload, user)
    if data.member_ids:
        # 建单时带的成员由"建者"拉入：建者此时是 owner/manager → 直接 active
        service.add_members(db, project.id, data.member_ids, user)
    db.commit()
    return _one(db, project, user)


# ------------------------------------------------------------------ 详情/更新/删除
@router.get("/projects/{project_id}")
def get_project(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    """专项详情（含成员与能力快照）。不可见 → 404（防探测）。"""
    project = service.get_project(db, project_id, user)
    return _one(db, project, user, with_members=True)


@router.put("/projects/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: int,
    data: ProjectUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(
        # 只改设置 → proj.settings；其余（或混合）→ proj.write。两者都授的人不受影响。
        require_action("proj.write", "proj.settings")
    ),
) -> dict[str, Any]:
    project = service.update_project(db, project_id, data.model_dump(exclude_unset=True), user)
    db.commit()
    return _one(db, project, user)


@router.delete("/projects/{project_id}")
def delete_project(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """**专项不支持删除**（docs/20 §8.1）：保留路由以便前端探测，一律 410 引导归档。

    为什么保留而不是删掉端点：删掉会返回 405/404，前端只能显示"接口不存在"，
    用户得不到"请改用归档"的引导；410 Gone 语义正好是"这里原来有删除，现在不再提供"。

    鉴权：**只要求登录**。理由：只剩 `proj.list` 页面权限的角色点旧界面的"删除"按钮时，
    应当收到"专项只能归档，不能删除"这条明确引导，而不是"无页面权限"（后者会让人以为是权限问题）。
    专项不可见 → 404（防探测），可见 → 一律 410。
    """
    service.get_project(db, project_id, user)  # 不可见 → 404（先防探测）
    raise service.archive_only_error(project_id)


# ------------------------------------------------------------------ 归档 / 恢复 / 续期（docs/20 §8）
@router.post("/projects/{project_id}/archive")
def archive_project(
    project_id: int,
    data: ArchiveIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.archive")),
) -> dict[str, Any]:
    project = service.archive_project(db, project_id, user, note=(data.note if data else None))
    db.commit()
    return _one(db, project, user)


@router.post("/projects/{project_id}/restore")
def restore_project(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.archive")),
) -> dict[str, Any]:
    project = service.restore_project(db, project_id, user)
    db.commit()
    return _one(db, project, user)


@router.post("/projects/{project_id}/renew")
def renew_project(
    project_id: int,
    data: RenewIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("proj.settings")),
) -> dict[str, Any]:
    project = service.renew_project(db, project_id, user, data.end_at)
    db.commit()
    return _one(db, project, user)


# ------------------------------------------------------------------ 动态时间线
@router.get("/projects/{project_id}/logs")
def list_project_logs(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> Any:
    """专项动态（docs/20 §9.1）：由既有数据聚合，供概览页时间线使用。

    注意**必须在 `/projects/{project_id}` 系列之后、但本文件内无冲突**（`logs` 是静态子路径，
    若将来新增 `/projects/{project_id}/{something}` 动态路由，仍要保证静态路由在前）。
    """
    params = parse_page(page=page, page_size=page_size)
    items, total = service.list_logs(db, project_id, user, page=params.page, page_size=params.limit)
    return make_page(items, total, params)


# ------------------------------------------------------------------ 纳管资源
@router.get("/projects/{project_id}/resources")
def list_project_resources(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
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
