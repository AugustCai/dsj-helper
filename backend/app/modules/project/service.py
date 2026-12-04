"""专项/成员/纳管资源 业务层（docs/10 §5）。

可见性：
- admin / leader：全部或本组（leader 通过 data_scope=TEAM 看到本组成员参与的专项）；
- operator：自己负责的专项 + 自己是成员的专项（否则 404，防探测）。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import conflict, forbidden, not_found, validation_error
from app.core.permissions import CurrentUser, SCOPE_ALL, SCOPE_TEAM, team_user_ids
from app.core.timeutil import as_iso, now_utc
from app.modules.project.models import MEMBER_ROLES, PROJECT_STATUS, Project, ProjectMember, ProjectResource


# ====================================================================== 序列化
def _user_map(db: Session, ids: set[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    from app.modules.user.models import SysUser

    rows = db.execute(select(SysUser).where(SysUser.id.in_(ids))).scalars().all()
    return {u.id: {"id": u.id, "username": u.username, "display_name": u.display_name, "org_id": u.org_id} for u in rows}


def serialize_project(
    db: Session,
    p: Project,
    *,
    member_map: dict[int, dict[str, Any]],
    resource_count: int = 0,
    member_count: int = 0,
) -> dict[str, Any]:
    owner = member_map.get(p.owner_id)
    return {
        "id": p.id,
        "code": p.code,
        "name": p.name,
        "description": p.description,
        "owner_id": p.owner_id,
        "owner_name": owner.get("display_name") if owner else None,
        "status": p.status,
        "templates_json": p.templates_json,
        "start_at": p.start_at.isoformat() if isinstance(p.start_at, date) else p.start_at,
        "end_at": p.end_at.isoformat() if isinstance(p.end_at, date) else p.end_at,
        "resource_count": resource_count,
        "member_count": member_count,
        "created_at": as_iso(p.created_at),
        "updated_at": as_iso(p.updated_at),
    }


def _counts(db: Session, project_ids: list[int]) -> tuple[dict[int, int], dict[int, int]]:
    if not project_ids:
        return {}, {}
    rc = dict(
        db.execute(
            select(ProjectResource.project_id, func.count())
            .where(ProjectResource.project_id.in_(project_ids))
            .group_by(ProjectResource.project_id)
        ).all()
    )
    mc = dict(
        db.execute(
            select(ProjectMember.project_id, func.count()).where(ProjectMember.project_id.in_(project_ids)).group_by(ProjectMember.project_id)
        ).all()
    )
    return {int(k): int(v) for k, v in rc.items()}, {int(k): int(v) for k, v in mc.items()}


# ====================================================================== 可见性
def _visible_stmt(db: Session, user: CurrentUser):
    stmt = select(Project)
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return stmt
    scope_ids = team_user_ids(db, user)
    if scope_ids is None:
        return stmt
    mine = select(Project.id).where(
        or_(
            Project.owner_id.in_(scope_ids),
            Project.id.in_(select(ProjectMember.project_id).where(ProjectMember.user_id.in_(scope_ids))),
        )
    )
    return stmt.where(Project.id.in_(mine))


def get_project(db: Session, project_id: int, user: CurrentUser | None = None) -> Project:
    p = db.get(Project, project_id)
    if p is None:
        raise not_found("专项")
    if user is not None:
        visible = db.execute(_visible_stmt(db, user).where(Project.id == project_id)).scalars().first()
        if visible is None:
            raise not_found("专项")
    return p


def _is_project_admin(db: Session, p: Project, user: CurrentUser) -> bool:
    if user.is_admin:
        return True
    return p.owner_id == user.id


def _ensure_write(db: Session, p: Project, user: CurrentUser) -> None:
    if not user.has("project:write"):
        raise forbidden("缺少权限：project:write")
    if _is_project_admin(db, p, user):
        return
    if user.data_scope == SCOPE_ALL:
        return
    raise forbidden("仅专项负责人可编辑该专项")


# ====================================================================== CRUD
def list_projects(
    db: Session,
    user: CurrentUser,
    *,
    keyword: str | None = None,
    status: str | None = None,
    owner_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    stmt = _visible_stmt(db, user)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(Project.name.like(like), Project.code.like(like), Project.description.like(like)))
    if status:
        stmt = stmt.where(Project.status == status)
    if owner_id:
        stmt = stmt.where(Project.owner_id == owner_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = db.execute(stmt.order_by(Project.id.desc()).offset((max(page, 1) - 1) * page_size).limit(page_size)).scalars().all()
    rc, mc = _counts(db, [r.id for r in rows])
    uids = {r.owner_id for r in rows}
    umap = _user_map(db, uids)
    return [serialize_project(db, r, member_map=umap, resource_count=rc.get(r.id, 0), member_count=mc.get(r.id, 0)) for r in rows], total


def _assert_code(db: Session, code: str, exclude: int | None = None) -> None:
    stmt = select(Project.id).where(Project.code == code)
    if exclude:
        stmt = stmt.where(Project.id != exclude)
    if db.execute(stmt).scalars().first():
        raise conflict("PROJECT_CODE_TAKEN", f"专项编码「{code}」已存在")


def create_project(db: Session, data: dict[str, Any], user: CurrentUser) -> Project:
    if not user.has("project:write"):
        raise forbidden("缺少权限：project:write")
    code = (data.get("code") or "").strip()
    if not code:
        code = _auto_code(db)
    _assert_code(db, code)
    status = data.get("status") or "active"
    if status not in PROJECT_STATUS:
        raise validation_error("status 仅支持 active/archived")
    owner_id = int(data.get("owner_id") or user.id)
    p = Project(
        code=code,
        name=data["name"],
        description=data.get("description"),
        owner_id=owner_id,
        status=status,
        templates_json=data.get("templates_json"),
        start_at=data.get("start_at"),
        end_at=data.get("end_at"),
        created_by=user.id,
    )
    db.add(p)
    db.flush()
    db.add(ProjectMember(project_id=p.id, user_id=owner_id, role="owner", joined_at=now_utc()))
    if owner_id != user.id:
        db.add(ProjectMember(project_id=p.id, user_id=user.id, role="member", joined_at=now_utc()))
    db.flush()
    return p


def _auto_code(db: Session) -> str:
    from app.core.timeutil import today_local

    head = f"special-{today_local().strftime('%Y%m%d')}-"
    last = db.execute(select(func.max(Project.code)).where(Project.code.like(f"{head}%"))).scalar()
    seq = 1
    if last:
        try:
            seq = int(last.rsplit("-", 1)[1]) + 1
        except (ValueError, IndexError):
            seq = 1
    return f"{head}{seq:03d}"


def update_project(db: Session, project_id: int, data: dict[str, Any], user: CurrentUser) -> Project:
    p = get_project(db, project_id, user)
    _ensure_write(db, p, user)
    if data.get("code"):
        _assert_code(db, data["code"], exclude=project_id)
        p.code = data["code"]
    if data.get("status") and data["status"] not in PROJECT_STATUS:
        raise validation_error("status 仅支持 active/archived")
    old_owner = p.owner_id
    for k in ("name", "description", "status", "templates_json", "start_at", "end_at", "owner_id"):
        if k in data and data[k] is not None:
            setattr(p, k, data[k])
    if "owner_id" in data and data["owner_id"] and int(data["owner_id"]) != old_owner:
        from app.modules.user.models import SysUser

        if db.get(SysUser, int(data["owner_id"])) is None:
            raise validation_error("负责人不存在")
        row = db.get(ProjectMember, {"project_id": project_id, "user_id": p.owner_id})
        if row is None:
            db.add(ProjectMember(project_id=project_id, user_id=p.owner_id, role="owner", joined_at=now_utc()))
        else:
            row.role = "owner"
    db.flush()
    return p


def delete_project(db: Session, project_id: int, user: CurrentUser) -> None:
    p = get_project(db, project_id, user)
    if not user.is_admin and p.owner_id != user.id:
        raise forbidden("仅专项负责人或管理员可删除专项")
    db.execute(delete(ProjectMember).where(ProjectMember.project_id == project_id))
    db.execute(delete(ProjectResource).where(ProjectResource.project_id == project_id))
    db.delete(p)
    db.flush()


# ====================================================================== 成员
def list_members(db: Session, project_id: int, user: CurrentUser) -> list[dict[str, Any]]:
    get_project(db, project_id, user)
    rows = db.execute(select(ProjectMember).where(ProjectMember.project_id == project_id)).scalars().all()
    umap = _user_map(db, {r.user_id for r in rows})
    return [
        {
            "user_id": r.user_id,
            "username": umap.get(r.user_id, {}).get("username"),
            "display_name": umap.get(r.user_id, {}).get("display_name"),
            "role": r.role,
            "joined_at": as_iso(r.joined_at),
        }
        for r in rows
    ]


def add_members(db: Session, project_id: int, user_ids: list[int], user: CurrentUser, role: str = "member") -> list[dict[str, Any]]:
    p = get_project(db, project_id, user)
    _ensure_write(db, p, user)
    if role not in MEMBER_ROLES:
        raise validation_error("role 仅支持 owner/member")
    from app.modules.user.models import SysUser

    ids = list(dict.fromkeys(int(u) for u in user_ids))
    if not ids:
        raise validation_error("user_ids 不能为空")
    found = set(db.execute(select(SysUser.id).where(SysUser.id.in_(ids))).scalars().all())
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(f"用户不存在：{missing}")
    existing = set(
        db.execute(select(ProjectMember.user_id).where(ProjectMember.project_id == project_id, ProjectMember.user_id.in_(ids)))
        .scalars()
        .all()
    )
    for uid in ids:
        if uid in existing:
            continue
        db.add(ProjectMember(project_id=project_id, user_id=uid, role=role, joined_at=now_utc()))
    db.flush()
    return list_members(db, project_id, user)


def remove_member(db: Session, project_id: int, user_id: int, user: CurrentUser) -> None:
    p = get_project(db, project_id, user)
    _ensure_write(db, p, user)
    if user_id == p.owner_id:
        raise conflict("PROJECT_OWNER_CANNOT_REMOVE", "不能移除专项负责人，请先转移负责人")
    row = db.get(ProjectMember, {"project_id": project_id, "user_id": user_id})
    if row is None:
        raise not_found("专项成员")
    db.delete(row)
    db.flush()


# ====================================================================== 纳管资源
def list_project_resources(db: Session, project_id: int, user: CurrentUser) -> list[dict[str, Any]]:
    get_project(db, project_id, user)
    rows = db.execute(select(ProjectResource).where(ProjectResource.project_id == project_id)).scalars().all()
    ids = [r.resource_id for r in rows]
    if not ids:
        return []
    from app.modules.resource.service import serialize_many
    from app.modules.resource.models import Resource

    resources = db.execute(select(Resource).where(Resource.id.in_(ids)).order_by(Resource.id.asc())).scalars().all()
    return serialize_many(db, list(resources))


def add_resources(db: Session, project_id: int, resource_ids: list[int], user: CurrentUser) -> dict[str, Any]:
    p = get_project(db, project_id, user)
    _ensure_write(db, p, user)
    from app.modules.resource.models import Resource

    ids = list(dict.fromkeys(int(r) for r in resource_ids))
    if not ids:
        raise validation_error("resource_ids 不能为空")
    found = set(db.execute(select(Resource.id).where(Resource.id.in_(ids))).scalars().all())
    missing = [i for i in ids if i not in found]
    existing = set(
        db.execute(select(ProjectResource.resource_id).where(ProjectResource.project_id == project_id, ProjectResource.resource_id.in_(ids)))
        .scalars()
        .all()
    )
    added = 0
    for rid in ids:
        if rid in missing or rid in existing:
            continue
        db.add(ProjectResource(project_id=project_id, resource_id=rid))
        added += 1
    db.flush()
    return {"added": added, "skipped": len(missing) + len(existing), "missing": missing}


def remove_resources(db: Session, project_id: int, resource_ids: list[int], user: CurrentUser) -> dict[str, Any]:
    p = get_project(db, project_id, user)
    _ensure_write(db, p, user)
    ids = [int(r) for r in resource_ids]
    if not ids:
        raise validation_error("resource_ids 不能为空")
    res = db.execute(
        delete(ProjectResource).where(ProjectResource.project_id == project_id, ProjectResource.resource_id.in_(ids))
    )
    db.flush()
    return {"removed": int(res.rowcount or 0)}
