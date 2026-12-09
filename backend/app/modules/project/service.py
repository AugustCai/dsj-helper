"""专项业务层（docs/10 §5、docs/20 §3/§4/§8）。

## 本文件负责的三件事（docs/20 后端 A 范围）

1. **归档优先的生命周期**：`active → expired(派生) / archived`，**专项只能归档不能删除**（§8.1）。
   `DELETE /projects/{id}` 一律 410 `PROJECT_ARCHIVE_ONLY`。
2. **成员状态机与拉人规则**（§3.10 / §4.4）：负责人拉人直接 `active`，普通成员邀请进 `pending`，
   待负责人确认；移出不删行（`left` 留痕）；`pending/left` **不进可见性**（§4.5）。
3. **专项内角色能力矩阵 `_capability()`**（§4.3，双闸门业务层）：接口鉴权只管"角色能不能做这个动作"，
   "这个人能不能对这个专项做"由这里判定。**组长判定不看角色码**，看 `sys_organization.leader_id`。

## 双闸门与 D1/D2 决策

- **D1（用户拍板）**：新权限点只声明在 `permission_def` 里，`ROLE_DEFAULT_CODES` 一行不改。
  因此"普通成员建不了专项/拉不了人"在管理员补授权前是**预期行为**，本文件不替管理员做默认授权。
- **D2（用户拍板）**：任务可见性维持参与口径，`_capability` 只描述**文档/成员/里程碑**能力，
  **不含**任何"能看本专项全部任务"的放行 —— 任务列表永远走 `task_service.scope_clause()`（本文件不碰）。

## 踩坑点（改代码前必读）

- `expired` 是**派生态**：DB 里的 `status` 可能还是 `active`（worker 没跑/跨零点），
  所以**所有闸门都走 `Project.derive_status()`**，不要直接读 `p.status` 判断"能不能写"。
- 可见性必须过滤 `ProjectMember.status == 'active'`：老的可见性只判"成员表有这行"，
  加了 pending 之后，如果不带 status 过滤，**待确认的人立刻就能看到整库文档**。
- 组长判定**不能用角色码**（角色可改），也不能用 `assignee_id` 之类业务字段冒充（docs/19 踩过）。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, conflict, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.permissions import SCOPE_ALL, SCOPE_TEAM, CurrentUser, team_user_ids
from app.core.timeutil import as_iso, now_utc, today_local
from app.modules.project.models import (
    DURATION_FIXED,
    DURATION_ONGOING,
    DURATION_TYPES,
    LEADER_ASSIST,
    LEADER_POLICIES,
    LEADER_SUPERVISE,
    MAX_ACTIVE_MEMBERS,
    MAX_PENDING_MEMBERS,
    MEMBER_ROLE_MANAGER,
    MEMBER_ROLE_MEMBER,
    MEMBER_ROLE_OWNER,
    MEMBER_ROLE_VIEWER,
    MEMBER_ROLES,
    MEMBER_STATUS_ACTIVE,
    MEMBER_STATUS_LEFT,
    MEMBER_STATUS_PENDING,
    MEMBER_STATUSES,
    PROJECT_STATUS_ACTIVE,
    PROJECT_STATUS_ARCHIVED,
    PROJECT_STATUS_EXPIRED,
    PROJECT_STATUS,
    Project,
    ProjectMember,
    ProjectResource,
)

logger = get_logger(__name__)

# ====================================================================== 能力名（docs/20 §4.3）
# 前端按这份快照显示/隐藏按钮；**后端每个接口仍二次校验**（D1：授了角色码 ≠ 能操作别人的专项）。
# 取值刻意用前端友好的短名，避免 `view/detail/member_view` 之类的重复口径。
CAP_VIEW = "view"                    # 看专项基本信息/成员/文档列表
CAP_UPLOAD = "upload"                # 上传文档（含重传新版本）
CAP_DOWNLOAD = "download"            # 下载文档 / 在线预览字节
CAP_EDIT = "edit"                    # 在线编辑文本 / 重命名 / 移动 / 新建文件夹
CAP_DELETE_DOC = "delete_doc"        # 移入回收站（仅自己的 or 全部，另见 delete_doc_any） / 恢复
CAP_PURGE_DOC = "purge_doc"          # 彻底删除（只给 owner/manager/管理员）
CAP_MANAGE_MEMBER = "manage_member"  # 确认待加入 / 移出 / 改角色
CAP_INVITE = "invite"                # 拉人（负责人/管理员；普通成员受 member_invite 开关，且进 pending）
CAP_ARCHIVE = "archive"              # 归档 / 恢复
CAP_SETTINGS = "settings"            # 期限与续期 / 组长策略 / 邀请开关
CAP_MANAGE_PHASE = "manage_phase"    # 期与里程碑
CAP_LINK_TASK = "link_task"          # 专项内建任务 / 关联任务
CAPABILITIES: tuple[str, ...] = (
    CAP_VIEW,
    CAP_UPLOAD,
    CAP_DOWNLOAD,
    CAP_EDIT,
    CAP_DELETE_DOC,
    CAP_PURGE_DOC,
    CAP_MANAGE_MEMBER,
    CAP_INVITE,
    CAP_ARCHIVE,
    CAP_SETTINGS,
    CAP_MANAGE_PHASE,
    CAP_LINK_TASK,
)

_MEMBER_ROLE_LABEL = {
    MEMBER_ROLE_OWNER: "负责人",
    MEMBER_ROLE_MANAGER: "专项管理员",
    MEMBER_ROLE_MEMBER: "成员",
    MEMBER_ROLE_VIEWER: "只读成员",
}

# 组长归档必须写原因（docs/20 §4.3）：组长不是专项负责人，归档是"越界治理"动作，必须留痕可追溯
LEADER_ARCHIVE_NOTE_MIN = 5


# ====================================================================== 序列化
def _user_map(db: Session, ids: Iterable[int | None]) -> dict[int, dict[str, Any]]:
    """批量取用户展示信息（一次查询；逐行 `db.get` 会 N+1）。"""
    wanted = {int(i) for i in ids if i}
    if not wanted:
        return {}
    from app.modules.user.models import SysUser

    rows = db.execute(select(SysUser).where(SysUser.id.in_(wanted))).scalars().all()
    return {u.id: {"id": u.id, "username": u.username, "display_name": u.display_name, "org_id": u.org_id} for u in rows}


def _date_iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, date) else value


def effective_status(p: Project, today: date | None = None) -> str:
    """对外口径的状态（含派生 `expired`）。所有闸门与序列化都必须用它，不要直接读 `p.status`。"""
    return p.derive_status(today)


def _days_left(p: Project, today: date | None = None) -> int | None:
    """距结束日期还有几天（负数=已超期 N 天）；长期/无结束日为 None。"""
    if p.duration_type != DURATION_FIXED or p.end_at is None:
        return None
    today = today or today_local()
    return (p.end_at - today).days


def serialize_project(
    db: Session,
    p: Project,
    *,
    member_map: dict[int, dict[str, Any]],
    resource_count: int = 0,
    member_count: int = 0,
    pending_member_count: int = 0,
    capabilities: Iterable[str] | None = None,
    doc_count: int = 0,
    storage_bytes: int = 0,
) -> dict[str, Any]:
    owner = member_map.get(p.owner_id)
    eff = effective_status(p)
    return {
        "id": p.id,
        "code": p.code,
        "name": p.name,
        "description": p.description,
        "owner_id": p.owner_id,
        "owner_name": owner.get("display_name") if owner else None,
        # `status` 保留 DB 值（兼容老前端筛选），`effective_status` 才是展示口径
        "status": p.status,
        "effective_status": eff,
        "duration_type": p.duration_type or DURATION_ONGOING,
        "leader_policy": p.leader_policy or LEADER_SUPERVISE,
        "member_invite": bool(p.member_invite if p.member_invite is not None else 1),
        "archived_at": as_iso(p.archived_at),
        "archived_by": p.archived_by,
        "archive_note": p.archive_note,
        "templates_json": p.templates_json,
        "start_at": _date_iso(p.start_at),
        "end_at": _date_iso(p.end_at),
        "days_left": _days_left(p),
        "resource_count": resource_count,
        "member_count": member_count,
        "pending_member_count": pending_member_count,
        # 文档库统计（docs/20 §9.1）：列表卡片显示"文档数 + 占用进度条"
        "doc_count": doc_count,
        "storage_bytes": storage_bytes,
        "storage_quota_bytes": int(getattr(settings, "PROJECT_QUOTA_BYTES", 20 * 1024**3) or 0),
        "my_capabilities": sorted(capabilities) if capabilities is not None else [],
        "created_at": as_iso(p.created_at),
        "updated_at": as_iso(p.updated_at),
    }


def _counts(db: Session, project_ids: list[int]) -> tuple[dict[int, int], dict[int, int], dict[int, int]]:
    """(资源数, active 成员数, pending 成员数)。**只算 active 才是"成员数"**（pending 未生效）。"""
    if not project_ids:
        return {}, {}, {}
    rc = dict(
        db.execute(
            select(ProjectResource.project_id, func.count())
            .where(ProjectResource.project_id.in_(project_ids))
            .group_by(ProjectResource.project_id)
        ).all()
    )
    rows = db.execute(
        select(ProjectMember.project_id, ProjectMember.status, func.count())
        .where(ProjectMember.project_id.in_(project_ids))
        .group_by(ProjectMember.project_id, ProjectMember.status)
    ).all()
    active: dict[int, int] = {}
    pending: dict[int, int] = {}
    for pid, st, cnt in rows:
        if st == MEMBER_STATUS_PENDING:
            pending[int(pid)] = int(cnt)
        elif st == MEMBER_STATUS_LEFT:
            continue
        else:  # active 或历史空值（老库未回填时也不能把成员数算丢）
            active[int(pid)] = active.get(int(pid), 0) + int(cnt)
    return {int(k): int(v) for k, v in rc.items()}, active, pending


def _doc_stats(db: Session, project_ids: list[int]) -> tuple[dict[int, int], dict[int, int]]:
    """(文档数, 字节数)——**只算未删除的文档**，一次分组查询（禁止逐行查，N+1）。

    博客列表/详情都要显示"文档数 + 占用"，前端已按缺失显示"—"，但既然是网盘就该给真实值。
    文档模块的表可能尚未迁移（老库）→ 异常时返回空字典，列表照常出（不因统计失败白屏）。
    """
    if not project_ids:
        return {}, {}
    try:
        from app.modules.project.document_models import ProjectDocument
    except Exception:  # noqa: BLE001
        return {}, {}
    try:
        rows = db.execute(
            select(ProjectDocument.project_id, func.count(), func.coalesce(func.sum(ProjectDocument.size), 0))
            .where(ProjectDocument.project_id.in_(project_ids), ProjectDocument.deleted_at.is_(None))
            .group_by(ProjectDocument.project_id)
        ).all()
    except Exception:  # noqa: BLE001 - 表不存在（未迁移）时不影响列表
        db.rollback()
        return {}, {}
    counts = {int(pid): int(cnt) for pid, cnt, _sz in rows}
    sizes = {int(pid): int(sz or 0) for pid, _cnt, sz in rows}
    return counts, sizes


# ====================================================================== 可见性（docs/20 §4.5）
def visible_filter(db: Session, user: CurrentUser):
    """专项可见性 SQL 条件；`None` 表示不过滤（管理员 / data_scope=ALL）。

    与旧 `_visible_stmt` 的**唯一差异**：成员子查询带 `status='active'`。
    **pending（被邀请未确认）与 left（已移出）都不进可见性** —— 否则"拉人"就等于直接给了
    整库文档的读权限，审批形同虚设。
    """
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return None
    active_member = select(ProjectMember.project_id).where(
        ProjectMember.user_id == user.id, ProjectMember.status == MEMBER_STATUS_ACTIVE
    )
    clauses = [Project.owner_id == user.id, Project.id.in_(active_member)]
    if user.data_scope == SCOPE_TEAM:
        # 组长：本组及子组成员**负责或参与**的专项（监督态，能看不能改）
        scope_ids = team_user_ids(db, user) or [user.id]
        clauses.append(Project.owner_id.in_(scope_ids))
        clauses.append(
            Project.id.in_(
                select(ProjectMember.project_id).where(
                    ProjectMember.user_id.in_(scope_ids), ProjectMember.status == MEMBER_STATUS_ACTIVE
                )
            )
        )
    return or_(*clauses)


def _visible_stmt(db: Session, user: CurrentUser):
    """兼容旧名（内部/同伴代码可能引用）。新代码请直接用 `visible_filter`。"""
    stmt = select(Project)
    clause = visible_filter(db, user)
    return stmt if clause is None else stmt.where(clause)


def get_project(db: Session, project_id: int, user: CurrentUser | None = None) -> Project:
    """取专项；不可见与不存在**同样 404**（防探测存在性，docs/20 §4.5 末条）。"""
    p = db.get(Project, project_id)
    if p is None:
        raise not_found("专项")
    if user is not None:
        clause = visible_filter(db, user)
        if clause is not None:
            hit = db.execute(select(Project.id).where(Project.id == project_id, clause)).scalars().first()
            if hit is None:
                raise not_found("专项")
    return p


# ====================================================================== 组长判定（docs/20 §4.3）
def _managed_org_ids(db: Session, user_id: int) -> set[int]:
    """该用户作为 `sys_organization.leader_id` 直接管理的组织（不含子组织，子组织有自己的组长）。"""
    from app.modules.user.models import SysOrganization

    return set(
        db.execute(select(SysOrganization.id).where(SysOrganization.leader_id == user_id)).scalars().all()
    )


def _is_leader_of_project(db: Session, p: Project, user: CurrentUser) -> bool:
    """"组长"判定口径（docs/20 §4.3，**务必按此实现，不要用角色码**）：

    `data_scope=TEAM` **且** 确实管理着某个组织（`sys_organization.leader_id = user.id`）
    **且** 该专项的负责人 / 任一 active 成员属于其管理的组织（含子组织，用 `team_user_ids` 足迹）。

    为什么看"管着组织"而不只看 `data_scope==TEAM`：自定义角色也可能拿到 TEAM 范围，
    但没管任何组织的人不该获得"监督+归档"这种治理动作。
    """
    if user.is_admin:
        return False  # 管理员另有分支（is_admin 直接全量），这里不重复
    if user.data_scope != SCOPE_TEAM:
        return False
    managed = _managed_org_ids(db, user.id)
    if not managed:
        return False
    scope_ids = set(team_user_ids(db, user) or [user.id]) | {user.id}
    involved = {int(p.owner_id)} if p.owner_id else set()
    rows = db.execute(
        select(ProjectMember.user_id).where(
            ProjectMember.project_id == p.id, ProjectMember.status == MEMBER_STATUS_ACTIVE
        )
    ).scalars().all()
    involved.update(int(u) for u in rows)
    if not involved:
        return False
    # "属于其管理组织（含子组织）"：直接复用 `team_user_ids` 的组织树展开足迹，
    # 不要再自己遍历 `SysOrganization.parent_id`（两份实现必然漂移）。
    # 只有 active 成员算"构成治理关系"——pending 的人还没进专项，不能据他判定组长身份。
    return any(uid in scope_ids for uid in involved)


def _member_row(db: Session, project_id: int, user_id: int) -> ProjectMember | None:
    return db.get(ProjectMember, {"project_id": project_id, "user_id": user_id})


def member_role(db: Session, p: Project, user: CurrentUser) -> str | None:
    """当前用户在该专项的**生效**角色（owner/manager/member/viewer）；非 active 成员返回 None。

    负责人身份以 `Project.owner_id` 为准（成员表可能因历史数据不一致），**只有 active 行才认**。
    """
    if p.owner_id == user.id:
        return MEMBER_ROLE_OWNER
    row = _member_row(db, p.id, user.id)
    if row is None or (row.status or MEMBER_STATUS_ACTIVE) != MEMBER_STATUS_ACTIVE:
        return None
    return row.role or MEMBER_ROLE_MEMBER


def _is_member_admin(db: Session, p: Project, user: CurrentUser) -> bool:
    """专项层面能"管一切"的身份：系统管理员 / 负责人 / 专项管理员。"""
    if user.is_admin:
        return True
    return member_role(db, p, user) in (MEMBER_ROLE_OWNER, MEMBER_ROLE_MANAGER)


def _capability_set(db: Session, p: Project, user: CurrentUser) -> set[str]:
    """能力矩阵实现（docs/20 §4.3 表，逐行对齐）。

    注意**顺序**：先判身份（管理员 → 成员角色 → 组长 → 无），再按身份给能力；
    组长分支单独处理 `leader_policy`，因为它是"监督态/协助态"两档。
    """
    caps: set[str] = set()
    eff = effective_status(p)
    role = member_role(db, p, user)
    is_admin = bool(user.is_admin)
    is_leader = (not is_admin) and _is_leader_of_project(db, p, user)
    leader_policy = p.leader_policy or LEADER_SUPERVISE

    if is_admin or role in (MEMBER_ROLE_OWNER, MEMBER_ROLE_MANAGER):
        # 负责人 / 专项管理员 / 管理员：除"删除专项"（不存在）以外的全部能力
        caps |= {
            CAP_VIEW,
            CAP_UPLOAD,
            CAP_DOWNLOAD,
            CAP_EDIT,
            CAP_DELETE_DOC,
            CAP_PURGE_DOC,
            CAP_MANAGE_MEMBER,
            CAP_INVITE,
            CAP_ARCHIVE,
            CAP_SETTINGS,
            CAP_MANAGE_PHASE,
            CAP_LINK_TASK,
        }
    elif role == MEMBER_ROLE_MEMBER:
        # 普通成员：文档能传能改能删（但只能删自己上传的，见 can_delete_doc），不能管成员/归档/改设置
        caps |= {CAP_VIEW, CAP_UPLOAD, CAP_DOWNLOAD, CAP_EDIT, CAP_DELETE_DOC, CAP_LINK_TASK}
        # 拉人：受专项级开关 member_invite 控制，且拉到的人**进入 pending**（需负责人确认）
        if bool(p.member_invite):
            caps.add(CAP_INVITE)
    elif role == MEMBER_ROLE_VIEWER:
        # 只读成员：能看能下载，其余全无（Q：viewer 可下载文档）
        caps |= {CAP_VIEW, CAP_DOWNLOAD}
    elif is_leader:
        # 组长（监督态）：能看能下载、可归档（必须填原因）；supervise 下不能上传/编辑/删文档
        caps |= {CAP_VIEW, CAP_DOWNLOAD, CAP_ARCHIVE}
        if leader_policy == LEADER_ASSIST:
            caps |= {CAP_UPLOAD, CAP_EDIT, CAP_DELETE_DOC}
    # else：非成员且非组长 → 空集（调用方应在 get_project 就已 404）

    # ---- 只读口径（docs/20 §3.1 / §8.1）：archived / expired 一律只读
    #   保留 archive（restore 用）、settings（续期用：过期后负责人要能续期）、manage_member？不行——
    #   归档后"成员不能拉人"（§8.1），管理动作一并收回；期/文档写能力全部收回。
    if eff in (PROJECT_STATUS_ARCHIVED, PROJECT_STATUS_EXPIRED):
        caps -= {CAP_UPLOAD, CAP_EDIT, CAP_DELETE_DOC, CAP_PURGE_DOC, CAP_MANAGE_MEMBER, CAP_INVITE,
                 CAP_MANAGE_PHASE, CAP_LINK_TASK}
        if eff == PROJECT_STATUS_ARCHIVED:
            # 已归档：续期也没意义（要先恢复），设置一并收回
            caps.discard(CAP_SETTINGS)
    return caps


def _capability(db: Session, project: Project, user: CurrentUser) -> set[str]:
    """专项内能力快照（docs/20 §4.3 **双闸门业务层**的单一入口）。

    接口鉴权（`require_action("proj.doc.upload")`）只回答"这个**角色**能不能上传"，
    本函数回答"**这个人**能不能对这个专项上传"。两者**都要过**。

    语义注意：
    - 返回值是**能力名集合**（`view/upload/download/...`，见 `CAPABILITIES`），不是权限码；
    - **已归档/已到期**的专项会自动砍掉写能力（只读），因此前端按钮与后端闸门天然一致；
    - 不做缓存：每次请求算一次（几次小查询），避免权限变更后快照陈旧。
    """
    return _capability_set(db, project, user)


def member_capabilities(db: Session, p: Project, user: CurrentUser) -> dict[str, Any]:
    """`GET /projects/{id}/member-capabilities` 的响应体（前端渲染按钮的唯一依据）。"""
    row = _member_row(db, p.id, user.id)
    return {
        "project_id": p.id,
        "role": member_role(db, p, user),
        "member_status": (row.status if row is not None else None),
        "is_admin": bool(user.is_admin),
        "is_leader": (not user.is_admin) and _is_leader_of_project(db, p, user),
        "leader_policy": p.leader_policy or LEADER_SUPERVISE,
        "capabilities": sorted(_capability(db, p, user)),
    }


# ====================================================================== 闸门
def _raise_cap(clauses: dict[str, Any], cap: str, msg: str) -> None:
    """能力不足 → 403；403 的 `detail` 带上**为什么不行**（前端直接展示，不猜）。"""
    raise forbidden(msg, {**clauses, "required_capability": cap})


def ensure_capability(db: Session, p: Project, user: CurrentUser, cap: str, *, msg: str | None = None) -> set[str]:
    """要求某项能力，否则 403。返回能力集合（调用方常需要连着判断别的，避免重复算）。"""
    caps = _capability(db, p, user)
    if cap not in caps:
        _raise_cap(_gate_detail(db, p, user), cap, msg or f"当前身份不能执行该操作（缺少能力 {cap}）")
    return caps


def _gate_detail(db: Session, p: Project, user: CurrentUser) -> dict[str, Any]:
    row = _member_row(db, p.id, user.id)
    return {
        "project_id": p.id,
        "role": member_role(db, p, user),
        "member_status": (row.status if row is not None else None),
        "project_status": effective_status(p),
        "leader_policy": p.leader_policy or LEADER_SUPERVISE,
    }


def assert_writable(p: Project, *, action: str = "修改") -> None:
    """归档/到期专项的写操作闸门（docs/20 §8.1/§8.2）：**422**，不是 403。

    为什么用 422 而不是 403：这是**状态**问题（专项已只读），换个人来也一样不行，
    403 会让用户以为是自己权限不够，从而去找管理员要权限。
    """
    eff = effective_status(p)
    if eff == PROJECT_STATUS_ARCHIVED:
        raise AppError("PROJECT_ARCHIVED", "专项已归档，请先恢复", 422, {"project_id": p.id, "status": eff})
    if eff == PROJECT_STATUS_EXPIRED:
        raise AppError(
            "PROJECT_EXPIRED", "专项已到期，请续期或归档", 422, {"project_id": p.id, "status": eff, "end_at": _date_iso(p.end_at)}
        )
    _ = action  # 保留参数：错误文案里将来可区分"上传/编辑/归档"


def can_delete_doc(db: Session, p: Project, user: CurrentUser, *, uploaded_by: int | None) -> bool:
    """文档"移入回收站"的**单项**判定（docs/20 §4.3 / §5.6）。

    - owner / manager / 管理员 / 组长(assist)：可删全部；
    - 普通成员：**只能删自己上传的**（`uploaded_by == 自己`）；
    - viewer / 组长(supervise)：不可删。
    """
    caps = _capability(db, p, user)
    if CAP_DELETE_DOC not in caps:
        return False
    if _is_member_admin(db, p, user):
        return True
    role = member_role(db, p, user)
    if role == MEMBER_ROLE_MEMBER:
        return uploaded_by is not None and int(uploaded_by) == int(user.id)
    # 组长 assist 态：可删全部（§5.6「组长（assist）：✅ 全部」）
    return (not user.is_admin) and _is_leader_of_project(db, p, user)


def ensure_can_delete_doc(db: Session, p: Project, user: CurrentUser, *, uploaded_by: int | None) -> None:
    if not can_delete_doc(db, p, user, uploaded_by=uploaded_by):
        raise forbidden(
            "只能删除自己上传的文档；删除他人文档需要负责人或专项管理员",
            {**_gate_detail(db, p, user), "uploaded_by": uploaded_by, "required_capability": CAP_DELETE_DOC},
        )


# ====================================================================== 列表
def list_projects(
    db: Session,
    user: CurrentUser,
    *,
    keyword: str | None = None,
    status: str | None = None,
    owner_id: int | None = None,
    duration_type: str | None = None,
    mine: bool | None = None,
    role: str | None = None,
    include_archived: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """专项列表。

    状态筛选的特殊处理（**惰性派生**）：`expired` 在 DB 里可能还没被 worker 写，
    所以按状态筛选时把"固定期限且已过期"翻译成 SQL 条件，而不是 `Project.status == 'expired'`
    —— 否则 worker 没跑的那天，筛"已到期"会一条都查不出来。
    """
    stmt = select(Project)
    clause = visible_filter(db, user)
    if clause is not None:
        stmt = stmt.where(clause)

    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(Project.name.like(like), Project.code.like(like), Project.description.like(like)))
    today = today_local()
    if status:
        st = status.strip()
        if st == PROJECT_STATUS_EXPIRED:
            stmt = stmt.where(
                Project.status != PROJECT_STATUS_ARCHIVED,
                Project.duration_type == DURATION_FIXED,
                Project.end_at.is_not(None),
                Project.end_at < today,
            )
        elif st == PROJECT_STATUS_ACTIVE:
            stmt = stmt.where(
                Project.status == PROJECT_STATUS_ACTIVE,
                or_(
                    Project.duration_type != DURATION_FIXED,
                    Project.end_at.is_(None),
                    Project.end_at >= today,
                ),
            )
        elif st == PROJECT_STATUS_ARCHIVED:
            stmt = stmt.where(Project.status == PROJECT_STATUS_ARCHIVED)
        # 其它值静默忽略（老前端可能传 'all' 之类）
    elif not include_archived:
        stmt = stmt.where(Project.status != PROJECT_STATUS_ARCHIVED)
    if owner_id:
        stmt = stmt.where(Project.owner_id == int(owner_id))
    if duration_type in DURATION_TYPES:
        stmt = stmt.where(Project.duration_type == duration_type)
    if mine:
        # "我负责 ∪ 我参与（active 成员）"
        my_member = select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id, ProjectMember.status == MEMBER_STATUS_ACTIVE
        )
        stmt = stmt.where(or_(Project.owner_id == user.id, Project.id.in_(my_member)))
    if role in MEMBER_ROLES:
        rows = select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id,
            ProjectMember.status == MEMBER_STATUS_ACTIVE,
            ProjectMember.role == role,
        )
        stmt = stmt.where(Project.id.in_(rows))

    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    page = max(int(page or 1), 1)
    page_size = max(int(page_size or 20), 1)
    rows = db.execute(stmt.order_by(Project.id.desc()).offset((page - 1) * page_size).limit(page_size)).scalars().all()

    ids = [r.id for r in rows]
    rc, active_cnt, pending_cnt = _counts(db, ids)
    doc_cnt, doc_bytes = _doc_stats(db, ids)
    umap = _user_map(db, {r.owner_id for r in rows})
    # 能力快照按行算（列表也就 20~200 行，每人每行 ≤4 次小查询；不做缓存，避免权限变更后陈旧）
    items = [
        serialize_project(
            db,
            r,
            member_map=umap,
            resource_count=rc.get(r.id, 0),
            member_count=active_cnt.get(r.id, 0),
            pending_member_count=pending_cnt.get(r.id, 0),
            capabilities=_capability(db, r, user),
            doc_count=doc_cnt.get(r.id, 0),
            storage_bytes=doc_bytes.get(r.id, 0),
        )
        for r in rows
    ]
    return items, total


# ====================================================================== 创建/更新
def _normalize_duration(
    db: Session | None, p: Project | None, data: dict[str, Any]
) -> tuple[str, date | None]:
    """校验并归一 `duration_type` 与 `end_at` 的搭配（docs/20 §3.1 语义收紧）。

    规则：
    - `fixed` → `end_at` **必填**；
    - `ongoing` → `end_at` **必须为空**（传了就 422，不静默丢弃，否则用户以为设了期限）；
    - 只传其中一个字段时，另一个取 DB 现值（PATCH 场景）。

    错误码 `DURATION_MISMATCH`（422）。**不能只靠 pydantic**：`PUT` 只带 `end_at` 时
    `duration_type` 要从库里取，跨字段校验必须在有 DB 的这里做。
    """
    duration = data.get("duration_type") or (p.duration_type if p is not None else DURATION_ONGOING)
    if duration not in DURATION_TYPES:
        raise validation_error("duration_type 仅支持 ongoing/fixed", {"duration_type": duration})
    if "end_at" in data:
        end_at = data["end_at"]
    else:
        end_at = p.end_at if p is not None else None
    if duration == DURATION_FIXED and end_at is None:
        raise AppError("DURATION_MISMATCH", "有期限专项必须填结束日期", 422, {"duration_type": duration})
    if duration == DURATION_ONGOING and end_at is not None:
        raise AppError(
            "DURATION_MISMATCH",
            "长期专项不能填结束日期（如需要期限请先改为「有期限」）",
            422,
            {"duration_type": duration, "end_at": _date_iso(end_at)},
        )
    return duration, end_at


def _assert_code(db: Session, code: str, exclude: int | None = None) -> None:
    stmt = select(Project.id).where(Project.code == code)
    if exclude:
        stmt = stmt.where(Project.id != exclude)
    if db.execute(stmt).scalars().first():
        raise conflict("PROJECT_CODE_TAKEN", f"专项编码「{code}」已存在")


def _assert_user_status(p: Project, status: str | None) -> str | None:
    """`status` 只接受人工可选的 active/archived；`expired` 是派生态。"""
    if status is None:
        return None
    if status == PROJECT_STATUS_EXPIRED:
        raise validation_error("已到期状态由结束日期自动派生，不能手动设置", {"status": status})
    if status not in PROJECT_STATUS:
        raise validation_error("status 仅支持 active/archived", {"status": status})
    return status


def create_project(db: Session, data: dict[str, Any], user: CurrentUser) -> Project:
    """新建专项。**建者自动成为 owner（角色 owner）**，`owner_id` 指向他人时他人为 owner、建者为 manager。

    权限：角色级由路由 `require_action("proj.create")` 管；这里**不再**额外要求 `project:write`
    —— 老实现要求写码，导致"只会建专项的人"必须同时被授写码，与 docs/20 §4.2 的"入口开放"相悖。
    """
    code = (data.get("code") or "").strip()
    if not code:
        code = _auto_code(db)
    _assert_code(db, code)
    status = _assert_user_status(None, data.get("status"))
    # 新建时 status 缺省 active；不允许直接建成 archived（要归档请走过去 archive 接口，留痕）
    status = status or PROJECT_STATUS_ACTIVE
    duration, end_at = _normalize_duration(db, None, data)
    owner_id = int(data.get("owner_id") or user.id)
    p = Project(
        code=code,
        name=(data["name"] or "").strip(),
        description=data.get("description"),
        owner_id=owner_id,
        status=status,
        duration_type=duration,
        leader_policy=_norm_leader_policy(data.get("leader_policy")),
        member_invite=1 if data.get("member_invite", True) is not False else 0,
        templates_json=data.get("templates_json"),
        start_at=data.get("start_at"),
        end_at=end_at,
        created_by=user.id,
    )
    if not p.name:
        raise validation_error("专项名称不能为空")
    db.add(p)
    db.flush()
    now = now_utc()
    # 负责人成员行：role 恒为 owner（负责人唯一性由 `Project.owner_id` + 成员表 owner 行共同表达）
    db.add(
        ProjectMember(
            project_id=p.id,
            user_id=owner_id,
            role=MEMBER_ROLE_OWNER,
            joined_at=now,
            status=MEMBER_STATUS_ACTIVE,
            invited_by=None,
        )
    )
    if owner_id != user.id:
        # 代建人留作专项管理员（否则代建完就看不到自己建的专项）
        db.add(
            ProjectMember(
                project_id=p.id,
                user_id=user.id,
                role=MEMBER_ROLE_MANAGER,
                joined_at=now,
                status=MEMBER_STATUS_ACTIVE,
                invited_by=user.id,
            )
        )
    db.flush()
    return p


def _norm_leader_policy(value: Any) -> str:
    if value in LEADER_POLICIES:
        return value  # type: ignore[return-value]
    return LEADER_SUPERVISE


def _auto_code(db: Session) -> str:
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
    """更新专项。

    拆两种权限（docs/20 §9.1）：
    - **基本资料**（名称/说明/负责人转移/纳管）→ `CAP_EDIT`... 实际对应 `proj.write`，映射为能力层的
      "负责人/专项管理员/管理员"（组长不具备）；
    - **设置**（`duration_type/end_at/leader_policy/member_invite`）→ `CAP_SETTINGS`（`proj.settings`）。

    路由层已按"是否只含设置字段"选了鉴权动作，这里只做业务层二次判定。
    """
    p = get_project(db, project_id, user)
    caps = _capability(db, p, user)
    setting_fields = {"duration_type", "end_at", "leader_policy", "member_invite"}
    wants = set(data.keys())
    needs_settings = bool(wants & setting_fields) and CAP_SETTINGS not in caps
    needs_write = bool(wants - setting_fields) and CAP_EDIT not in caps and CAP_SETTINGS not in caps
    if needs_write or needs_settings:
        _raise_cap(
            _gate_detail(db, p, user),
            CAP_SETTINGS if needs_settings else "write",
            "仅专项负责人、专项管理员或管理员可修改该专项设置",
        )
    # 归档后除"恢复"外一律不可写；到期后仍允许改设置（续期）与资料（说明），文档/任务另由各自闸门拦
    if effective_status(p) == PROJECT_STATUS_ARCHIVED:
        assert_writable(p, action="修改")

    if data.get("code"):
        _assert_code(db, data["code"], exclude=project_id)
        p.code = data["code"]
    if "status" in data:
        st = _assert_user_status(p, data["status"])
        if st is not None:
            p.status = st
    if "duration_type" in data or "end_at" in data:
        duration, end_at = _normalize_duration(db, p, data)
        p.duration_type = duration
        p.end_at = end_at
        # 续期（fixed 改 end_at 到未来）→ 回到 active（docs/20 §8.2）
        if effective_status(p) != PROJECT_STATUS_ARCHIVED and p.status == PROJECT_STATUS_EXPIRED:
            if p.derive_status() != PROJECT_STATUS_EXPIRED:
                p.status = PROJECT_STATUS_ACTIVE
    if "leader_policy" in data and data["leader_policy"]:
        p.leader_policy = data["leader_policy"]
    if "member_invite" in data and data["member_invite"] is not None:
        p.member_invite = 1 if data["member_invite"] else 0

    old_owner = p.owner_id
    for k in ("name", "description", "templates_json", "start_at"):
        if k in data and data[k] is not None:
            setattr(p, k, data[k])
    if data.get("owner_id") and int(data["owner_id"]) != old_owner:
        _transfer_owner(db, p, int(data["owner_id"]), user)
    db.flush()
    return p


def _transfer_owner(db: Session, p: Project, new_owner_id: int, user: CurrentUser) -> None:
    """转移负责人：目标必须已是 active 成员（或当场拉进来），原负责人降为 `manager`（不删行）。"""
    from app.modules.user.models import SysUser

    if db.get(SysUser, new_owner_id) is None:
        raise validation_error("负责人不存在", {"owner_id": new_owner_id})
    target = _member_row(db, p.id, new_owner_id)
    now = now_utc()
    if target is None:
        db.add(
            ProjectMember(
                project_id=p.id,
                user_id=new_owner_id,
                role=MEMBER_ROLE_OWNER,
                joined_at=now,
                status=MEMBER_STATUS_ACTIVE,
                invited_by=user.id,
            )
        )
    else:
        target.role = MEMBER_ROLE_OWNER
        target.status = MEMBER_STATUS_ACTIVE
        target.left_at = None
    old = _member_row(db, p.id, p.owner_id)
    if old is not None and old.user_id != new_owner_id:
        old.role = MEMBER_ROLE_MANAGER
    p.owner_id = new_owner_id


# ====================================================================== 归档 / 恢复 / 续期（docs/20 §8）
def archive_project(db: Session, project_id: int, user: CurrentUser, *, note: str | None = None) -> Project:
    """归档（**专项唯一的"下线"方式**，docs/20 §8.1）。

    - 权限：`CAP_ARCHIVE`（负责人/专项管理员/组长/管理员）；**普通成员不行**；
    - 组长归档**必须**填原因（≥5 字）—— 组长是监督者，越界治理必须留痕；
    - 副作用：`status=archived` + `archived_at/by` + `archive_note`；**任务不关闭、文档只读**（靠闸门，
      不批量改别人的数据）；已归档 → 409 `PROJECT_ALREADY_ARCHIVED`（不静默成功）。
    """
    p = get_project(db, project_id, user)
    if CAP_ARCHIVE not in _capability(db, p, user):
        _raise_cap(_gate_detail(db, p, user), CAP_ARCHIVE, "仅专项负责人、专项管理员、组长或管理员可归档")
    if effective_status(p) == PROJECT_STATUS_ARCHIVED or p.status == PROJECT_STATUS_ARCHIVED:
        raise conflict("PROJECT_ALREADY_ARCHIVED", "专项已归档", {"project_id": p.id})
    # 组长归档必须写原因：组长不是专项负责人，归档是"越界治理"，必须留痕（docs/20 §4.3）
    text = (note or "").strip()
    is_leader_only = (not user.is_admin) and not _is_member_admin(db, p, user)
    if is_leader_only and len(text) < LEADER_ARCHIVE_NOTE_MIN:
        raise validation_error(
            f"组长归档需填写原因（至少 {LEADER_ARCHIVE_NOTE_MIN} 个字）", {"min_length": LEADER_ARCHIVE_NOTE_MIN}
        )
    p.status = PROJECT_STATUS_ARCHIVED
    p.archived_at = now_utc()
    p.archived_by = user.id
    p.archive_note = text[:255] or None
    db.flush()
    # 通知负责人（组长归档时最需要知道）；自己归档自己跳过
    if p.owner_id and int(p.owner_id) != int(user.id):
        _notify(
            db,
            [int(p.owner_id)],
            title=f"专项已归档：{p.name}",
            content=f"{user.display_name} 归档了专项「{p.name}」" + (f"，原因：{text}" if text else "") + "。",
            link=f"/project/{p.id}",
            biz_id=p.id,
        )
    return p


def restore_project(db: Session, project_id: int, user: CurrentUser) -> Project:
    """恢复归档：`archived → active`；若 `fixed` 且已过 `end_at` → 直接落 `expired`（docs/20 §8.1）。

    ⚠️ **不能**一律写回 active：否则恢复一个早就到期的有期限专项，会短暂出现"可写"窗口。
    """
    p = get_project(db, project_id, user)
    if CAP_ARCHIVE not in _capability(db, p, user):
        _raise_cap(_gate_detail(db, p, user), CAP_ARCHIVE, "仅专项负责人、专项管理员、组长或管理员可恢复")
    if p.status != PROJECT_STATUS_ARCHIVED:
        raise conflict("PROJECT_NOT_ARCHIVED", "专项未归档，无需恢复", {"project_id": p.id, "status": p.status})
    p.status = PROJECT_STATUS_ACTIVE
    # archived_* 保留最后一次（§8.1），不在这里清空
    der = p.derive_status()
    if der == PROJECT_STATUS_EXPIRED:
        p.status = PROJECT_STATUS_EXPIRED
    db.flush()
    return p


def renew_project(db: Session, project_id: int, user: CurrentUser, end_at: date) -> Project:
    """续期（docs/20 §8.2 / §9.1）：`end_at` 必须 > 今天；成功后 `expired → active`。

    权限：`CAP_SETTINGS`（负责人/专项管理员/管理员）。已归档的专项**不可续期**（先恢复）。
    """
    p = get_project(db, project_id, user)
    if CAP_SETTINGS not in _capability(db, p, user):
        _raise_cap(_gate_detail(db, p, user), CAP_SETTINGS, "仅专项负责人、专项管理员或管理员可续期")
    if effective_status(p) == PROJECT_STATUS_ARCHIVED:
        raise AppError("PROJECT_ARCHIVED", "专项已归档，请先恢复再续期", 422, {"project_id": p.id})
    today = today_local()
    if end_at <= today:
        raise validation_error("续期后的结束日期必须晚于今天", {"end_at": end_at.isoformat(), "today": today.isoformat()})
    p.duration_type = DURATION_FIXED
    p.end_at = end_at
    p.status = PROJECT_STATUS_ACTIVE
    db.flush()
    return p


def archive_only_error(project_id: int | None = None) -> AppError:
    """`DELETE /projects/{id}` 的统一 410（专项只能归档，docs/20 §8.1）。

    **指针仍做可见性校验**（不可见 → 404 防探测），然后一律 410 引导归档。
    """
    return AppError(
        "PROJECT_ARCHIVE_ONLY",
        "专项只能归档，不能删除",
        410,
        {"action": "archive", "project_id": project_id, "hint": "POST /projects/{id}/archive"},
    )


# ====================================================================== 成员（docs/20 §3.10 / §4.4 / §9.2）
def list_members(
    db: Session, project_id: int, user: CurrentUser, *, status: str | None = None
) -> list[dict[str, Any]]:
    """成员列表（含 pending 待确认、left 历史）。默认**不含 left**（已移出的人不占列表）。"""
    p = get_project(db, project_id, user)
    # 待确认成员能看到专项基本信息（便于确认是什么专项），但看不到文档库/任务
    stmt = select(ProjectMember).where(ProjectMember.project_id == p.id)
    if status:
        if status not in MEMBER_STATUSES:
            raise validation_error("status 仅支持 active/pending/left", {"status": status})
        stmt = stmt.where(ProjectMember.status == status)
    else:
        stmt = stmt.where(ProjectMember.status != MEMBER_STATUS_LEFT)
    rows = db.execute(stmt.order_by(ProjectMember.joined_at.asc(), ProjectMember.user_id.asc())).scalars().all()
    umap = _user_map(db, {r.user_id for r in rows} | {r.invited_by for r in rows})
    out = []
    for r in rows:
        u = umap.get(r.user_id) or {}
        inviter = umap.get(r.invited_by or 0) or {}
        out.append(
            {
                "user_id": r.user_id,
                "username": u.get("username"),
                "display_name": u.get("display_name"),
                "role": r.role or MEMBER_ROLE_MEMBER,
                "status": r.status or MEMBER_STATUS_ACTIVE,
                "joined_at": as_iso(r.joined_at),
                "invited_by": r.invited_by,
                "invited_by_name": inviter.get("display_name"),
                "left_at": as_iso(r.left_at),
                "note": r.note,
            }
        )
    return out


def add_members(
    db: Session,
    project_id: int,
    user_ids: list[int],
    user: CurrentUser,
    role: str = MEMBER_ROLE_MEMBER,
    *,
    note: str | None = None,
) -> dict[str, Any]:
    """拉人（docs/20 §4.4）。**谁能拉 / 拉到哪 / 幂等 / 上限**四条规则都在这里。

    | 拉人者 | 结果 |
    |--------|------|
    | owner / manager / 管理员 | 直接 `active`，角色取 `role` |
    | 普通成员（`member_invite=1`） | 进 `pending`，**角色固定 member**（不能自己邀请个人当管理员） |
    | viewer / 组长 / 非成员 | 403 |

    - 重复邀请**幂等**：已有 active 行不动；已有 pending 行只刷新 `invited_by`（不重复建行、
      不重置已有角色）；已有 left 行 → 复员为 active（负责人拉）/ pending（成员邀请）。
    - 上限：成员 100 / pending 20（`MAX_ACTIVE_MEMBERS` / `MAX_PENDING_MEMBERS`）。
    - 已归档/到期 → 422 `PROJECT_ARCHIVED` / `PROJECT_EXPIRED`（§4.4 第 6 条）。
    """
    p = get_project(db, project_id, user)
    # ⚠️ 顺序不能反：先判状态（422 PROJECT_ARCHIVED）再判能力。归档专项会把 invite 能力收回，
    #    先判能力的话用户看到的是 403"没有权限"，会误以为自己被降权，而不是"专项已归档"。
    assert_writable(p, action="拉人")
    caps = _capability(db, p, user)
    if CAP_INVITE not in caps:
        _raise_cap(_gate_detail(db, p, user), CAP_INVITE, "没有邀请成员的权限")
    if role not in MEMBER_ROLES:
        raise validation_error(f"role 仅支持 {'/'.join(MEMBER_ROLES)}", {"role": role})
    if role == MEMBER_ROLE_OWNER:
        # 负责人只能通过"转移"产生（保证唯一），不能直接邀请一个 owner 进来
        raise validation_error("邀请成员不能指定 owner，请使用转移负责人", {"role": role})

    is_admin_of_project = _is_member_admin(db, p, user)
    # 普通成员邀请 → pending；且角色降级为 member（不能自封 manager/viewer）
    to_pending = not is_admin_of_project
    allowed_status = MEMBER_STATUS_ACTIVE
    if to_pending:
        if not bool(p.member_invite):
            raise forbidden("该专项已关闭「成员可邀请」，请联系负责人拉人", {"member_invite": False})
        allowed_status = MEMBER_STATUS_PENDING
        role = MEMBER_ROLE_MEMBER
    elif role == MEMBER_ROLE_MEMBER and role not in MEMBER_ROLES:  # pragma: no cover - 防御
        role = MEMBER_ROLE_MEMBER

    from app.modules.user.models import SysUser

    ids = list(dict.fromkeys(int(u) for u in user_ids))
    if not ids:
        raise validation_error("user_ids 不能为空")
    found = set(db.execute(select(SysUser.id).where(SysUser.id.in_(ids))).scalars().all())
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(f"用户不存在：{missing}", {"missing": missing})

    existing = {
        r.user_id: r
        for r in db.execute(
            select(ProjectMember).where(ProjectMember.project_id == p.id, ProjectMember.user_id.in_(ids))
        ).scalars().all()
    }
    _, active_cnt, pending_cnt = _counts(db, [p.id])
    new_active = sum(1 for uid in ids if (uid not in existing or (existing[uid].status or "") == MEMBER_STATUS_LEFT))
    if allowed_status == MEMBER_STATUS_ACTIVE and active_cnt.get(p.id, 0) + new_active > MAX_ACTIVE_MEMBERS:
        raise conflict(
            "PROJECT_MEMBER_LIMIT",
            f"专项成员已达上限（{MAX_ACTIVE_MEMBERS} 人）",
            {"limit": MAX_ACTIVE_MEMBERS, "current": active_cnt.get(p.id, 0)},
        )
    new_pending = sum(
        1
        for uid in ids
        if uid not in existing or (existing[uid].status or "") in (MEMBER_STATUS_PENDING, MEMBER_STATUS_LEFT)
    )
    if allowed_status == MEMBER_STATUS_PENDING and pending_cnt.get(p.id, 0) + new_pending > MAX_PENDING_MEMBERS:
        raise conflict(
            "PROJECT_PENDING_LIMIT",
            f"待确认成员已达上限（{MAX_PENDING_MEMBERS} 人），请负责人先处理",
            {"limit": MAX_PENDING_MEMBERS, "current": pending_cnt.get(p.id, 0)},
        )

    now = now_utc()
    added: list[int] = []
    refreshed: list[int] = []
    for uid in ids:
        if uid == p.owner_id:
            continue  # 负责人已在成员表，跳过（幂等）
        row = existing.get(uid)
        if row is None:
            db.add(
                ProjectMember(
                    project_id=p.id,
                    user_id=uid,
                    role=role,
                    joined_at=now,
                    status=allowed_status,
                    invited_by=user.id,
                    note=note,
                )
            )
            added.append(uid)
            continue
        st = row.status or MEMBER_STATUS_ACTIVE
        if st == MEMBER_STATUS_ACTIVE:
            continue  # 已是成员：幂等，不重复建行、不改角色（改角色走 PUT /members/{uid}）
        if st == MEMBER_STATUS_PENDING:
            # 负责人确认 → 直接激活（这是"一键确认"路径）；再次被普通成员邀请 → 只刷新邀请人
            row.invited_by = user.id
            if not to_pending:
                row.status = MEMBER_STATUS_ACTIVE
                row.role = role
                row.note = note if note is not None else row.note
                refreshed.append(uid)
            continue
        # left → 复员（保留 joined_at 历史：重置为现在，因为"重新加入"是新的一段）
        row.status = allowed_status
        row.role = role
        row.invited_by = user.id
        row.left_at = None
        row.joined_at = now
        if note is not None:
            row.note = note
        refreshed.append(uid)
    db.flush()

    # 待确认 → 通知负责人/专项管理员"来批"；直接加入 → 通知被加入的人
    if to_pending and (added or refreshed):
        approvers = {int(p.owner_id)}
        rows = db.execute(
            select(ProjectMember.user_id).where(
                ProjectMember.project_id == p.id,
                ProjectMember.status == MEMBER_STATUS_ACTIVE,
                ProjectMember.role == MEMBER_ROLE_MANAGER,
            )
        ).scalars().all()
        approvers.update(int(u) for u in rows)
        _notify(
            db,
            [u for u in approvers if u != user.id],
            title=f"有成员申请加入专项：{p.name}",
            content=f"{user.display_name} 邀请了 {len(added) + len(refreshed)} 人加入，等待确认。",
            link=f"/project/{p.id}?tab=members",
            biz_id=p.id,
        )
    if not to_pending and (added or refreshed):
        _notify(
            db,
            added + refreshed,
            title=f"你已加入专项：{p.name}",
            content=f"{user.display_name} 把你加入了专项「{p.name}」，可在文档库查看共享资料。",
            link=f"/project/{p.id}",
            biz_id=p.id,
        )
    return {
        "added": added,
        "refreshed": refreshed,
        "pending": to_pending,
        "members": list_members(db, project_id, user),
    }


def update_member(
    db: Session, project_id: int, target_user_id: int, data: dict[str, Any], user: CurrentUser
) -> ProjectMember:
    """改角色 / 确认待加入（`pending → active`）/ 拒绝（→ `left`，保留留痕）。

    权限：`CAP_MANAGE_MEMBER`（负责人/专项管理员/管理员）。**组长不行**（docs/20 §4.3）。
    - 不能改负责人行（要转移负责人走 `PUT /projects/{id}`）；
    - 不能把人改成 owner（同上，唯一负责人约束）；
    - `status='left'` 等价"移除"（保留行），与 DELETE 走同一口径。
    """
    p = get_project(db, project_id, user)
    if CAP_MANAGE_MEMBER not in _capability(db, p, user):
        _raise_cap(_gate_detail(db, p, user), CAP_MANAGE_MEMBER, "仅专项负责人、专项管理员或管理员可管理成员")
    row = _member_row(db, project_id, target_user_id)
    if row is None:
        raise not_found("专项成员")
    if int(target_user_id) == int(p.owner_id):
        raise conflict("PROJECT_OWNER_IMMUTABLE", "不能直接修改负责人，请使用转移负责人", {"user_id": target_user_id})
    role = data.get("role")
    if role is not None:
        if role not in MEMBER_ROLES:
            raise validation_error(f"role 仅支持 {'/'.join(MEMBER_ROLES)}", {"role": role})
        if role == MEMBER_ROLE_OWNER:
            raise validation_error("不能把成员设为 owner，请使用转移负责人", {"role": role})
        row.role = role
    status = data.get("status")
    if status is not None:
        if status not in MEMBER_STATUSES:
            raise validation_error("status 仅支持 active/pending/left", {"status": status})
        if status == MEMBER_STATUS_ACTIVE and (row.status or MEMBER_STATUS_ACTIVE) != MEMBER_STATUS_ACTIVE:
            # 确认加入：此时专项必须可写（归档后不能拉人，也不能确认）
            assert_writable(p, action="确认成员")
            _, active_cnt, _ = _counts(db, [p.id])
            if active_cnt.get(p.id, 0) + 1 > MAX_ACTIVE_MEMBERS:
                raise conflict("PROJECT_MEMBER_LIMIT", f"专项成员已达上限（{MAX_ACTIVE_MEMBERS} 人）", {"limit": MAX_ACTIVE_MEMBERS})
            row.joined_at = row.joined_at or now_utc()
        if status == MEMBER_STATUS_LEFT and (row.status or "") != MEMBER_STATUS_LEFT:
            row.left_at = now_utc()
        if status != MEMBER_STATUS_LEFT:
            row.left_at = None
        row.status = status
    if data.get("note") is not None:
        row.note = (data["note"] or None)
    db.flush()
    return row


def remove_member(db: Session, project_id: int, target_user_id: int, user: CurrentUser) -> ProjectMember:
    """软移出（**不删行**）：`status='left'` + `left_at`；该成员上传的文档保留（属专项资产，§4.4 第 4 条）。

    - 负责人不可移出 → 409（先转移）；
    - 自己退出走 `leave_project`（不能用这个接口踢自己，语义不同：移出要通知）。
    """
    p = get_project(db, project_id, user)
    if CAP_MANAGE_MEMBER not in _capability(db, p, user):
        _raise_cap(_gate_detail(db, p, user), CAP_MANAGE_MEMBER, "仅专项负责人、专项管理员或管理员可移出成员")
    if int(target_user_id) == int(p.owner_id):
        raise conflict("PROJECT_OWNER_CANNOT_REMOVE", "不能移出专项负责人，请先转移负责人", {"user_id": target_user_id})
    row = _member_row(db, project_id, target_user_id)
    if row is None:
        raise not_found("专项成员")
    if (row.status or MEMBER_STATUS_ACTIVE) == MEMBER_STATUS_LEFT:
        return row  # 幂等
    row.status = MEMBER_STATUS_LEFT
    row.left_at = now_utc()
    db.flush()
    _notify(
        db,
        [int(target_user_id)],
        title=f"你已从专项「{p.name}」移出",
        content=f"{user.display_name} 把你移出了专项「{p.name}」。已上传的资料仍保留在专项中。",
        link=f"/project/{p.id}",
        biz_id=p.id,
    )
    return row


def leave_project(db: Session, project_id: int, user: CurrentUser) -> ProjectMember:
    """成员主动退出（docs/20 §4.4 第 5 条）：**负责人不可退出**（422 `OWNER_CANNOT_LEAVE`）。"""
    p = get_project(db, project_id, user)
    if int(p.owner_id) == int(user.id):
        raise AppError(
            "OWNER_CANNOT_LEAVE", "负责人不能退出专项，请先转移负责人", 422, {"project_id": p.id}
        )
    row = _member_row(db, project_id, user.id)
    if row is None or (row.status or MEMBER_STATUS_ACTIVE) != MEMBER_STATUS_ACTIVE:
        raise not_found("专项成员关系（你不是该专项成员）")
    row.status = MEMBER_STATUS_LEFT
    row.left_at = now_utc()
    db.flush()
    _notify(
        db,
        [int(p.owner_id)],
        title=f"成员退出了专项：{p.name}",
        content=f"{user.display_name} 退出了专项「{p.name}」。",
        link=f"/project/{p.id}?tab=members",
        biz_id=p.id,
    )
    return row


def confirm_member(db: Session, project_id: int, target_user_id: int, user: CurrentUser) -> ProjectMember:
    """一键确认待加入成员（`pending → active`），是 `update_member(status='active')` 的语义化别名。"""
    return update_member(db, project_id, target_user_id, {"status": MEMBER_STATUS_ACTIVE}, user)


# ====================================================================== 纳管资源
def list_project_resources(db: Session, project_id: int, user: CurrentUser) -> list[dict[str, Any]]:
    p = get_project(db, project_id, user)
    rows = db.execute(select(ProjectResource).where(ProjectResource.project_id == p.id)).scalars().all()
    ids = [r.resource_id for r in rows]
    if not ids:
        return []
    from app.modules.resource.models import Resource
    from app.modules.resource.service import serialize_many

    resources = db.execute(select(Resource).where(Resource.id.in_(ids)).order_by(Resource.id.asc())).scalars().all()
    return serialize_many(db, list(resources))


def add_resources(db: Session, project_id: int, resource_ids: list[int], user: CurrentUser) -> dict[str, Any]:
    """纳管资源：属"专项基本资料"，能力上等同 `proj.write`（负责人/专项管理员/管理员）。"""
    p = get_project(db, project_id, user)
    if CAP_SETTINGS not in _capability(db, p, user) and CAP_EDIT not in _capability(db, p, user):
        _raise_cap(_gate_detail(db, p, user), CAP_EDIT, "仅专项负责人、专项管理员或管理员可变更纳管资源")
    assert_writable(p, action="纳管资源")
    from app.modules.resource.models import Resource

    ids = list(dict.fromkeys(int(r) for r in resource_ids))
    if not ids:
        raise validation_error("resource_ids 不能为空")
    found = set(db.execute(select(Resource.id).where(Resource.id.in_(ids))).scalars().all())
    missing = [i for i in ids if i not in found]
    existing = set(
        db.execute(
            select(ProjectResource.resource_id).where(
                ProjectResource.project_id == p.id, ProjectResource.resource_id.in_(ids)
            )
        )
        .scalars()
        .all()
    )
    added = 0
    for rid in ids:
        if rid in missing or rid in existing:
            continue
        db.add(ProjectResource(project_id=p.id, resource_id=rid))
        added += 1
    db.flush()
    return {"added": added, "skipped": len(missing) + len(existing), "missing": missing}


def remove_resources(db: Session, project_id: int, resource_ids: list[int], user: CurrentUser) -> dict[str, Any]:
    p = get_project(db, project_id, user)
    if CAP_SETTINGS not in _capability(db, p, user) and CAP_EDIT not in _capability(db, p, user):
        _raise_cap(_gate_detail(db, p, user), CAP_EDIT, "仅专项负责人、专项管理员或管理员可变更纳管资源")
    assert_writable(p, action="纳管资源")
    ids = [int(r) for r in resource_ids]
    if not ids:
        raise validation_error("resource_ids 不能为空")
    from sqlalchemy import delete as _delete

    res = db.execute(
        _delete(ProjectResource).where(ProjectResource.project_id == p.id, ProjectResource.resource_id.in_(ids))
    )
    db.flush()
    return {"removed": int(res.rowcount or 0)}


# ====================================================================== 兼容别名（老调用点/同伴模块）
def delete_project(db: Session, project_id: int, user: CurrentUser) -> None:
    """**已下线**：专项不支持删除（docs/20 §8.1）。保留函数名只为让老调用点得到**明确的 410**，
    而不是 AttributeError / 静默成功。"""
    get_project(db, project_id, user)  # 不可见 → 404（防探测），然后再告知"只能归档"
    raise archive_only_error(project_id)


# ====================================================================== 通知（复用 notify.send_inapp，失败只 warn）
def _notify(db: Session, user_ids: Iterable[int | None], *, title: str, content: str, link: str | None = None,
            biz_id: int | None = None) -> None:
    """站内信。**导入名是 `send_inapp`**（历史上写成 `notify_inapp` 被 ImportError 静默吞掉过，
    见 docs/18；这里一律 logger.warning，绝不静默）。"""
    targets = [int(u) for u in user_ids if u]
    if not targets:
        return
    try:
        from app.modules.notify.service import send_inapp

        send_inapp(db, targets, title=title, content=content, link=link, biz_type="notice", biz_id=int(biz_id or 0))
    except Exception as exc:  # noqa: BLE001 - 通知失败不回滚业务
        logger.warning("专项通知发送失败：%s", exc)


__all__ = [
    "CAPABILITIES",
    "CAP_VIEW",
    "CAP_UPLOAD",
    "CAP_DOWNLOAD",
    "CAP_EDIT",
    "CAP_DELETE_DOC",
    "CAP_PURGE_DOC",
    "CAP_MANAGE_MEMBER",
    "CAP_INVITE",
    "CAP_ARCHIVE",
    "CAP_SETTINGS",
    "CAP_MANAGE_PHASE",
    "CAP_LINK_TASK",
    "_capability",
    "member_capabilities",
    "effective_status",
    "visible_filter",
    "get_project",
    "member_role",
    "can_delete_doc",
    "ensure_capability",
    "ensure_can_delete_doc",
    "assert_writable",
    "list_projects",
    "create_project",
    "update_project",
    "archive_project",
    "restore_project",
    "renew_project",
    "archive_only_error",
    "list_members",
    "add_members",
    "update_member",
    "remove_member",
    "leave_project",
    "confirm_member",
    "list_project_resources",
    "add_resources",
    "remove_resources",
    "serialize_project",
]


# ====================================================================== 专项动态（docs/20 §3.9 / §9.1）
#: 动作码 → 中文名（前端 `action_label` 直接用，避免前端再维护一份映射 —— F1 术语自解释）
LOG_ACTION_LABEL: dict[str, str] = {
    "create": "创建专项",
    "archive": "归档专项",
    "restore": "恢复专项",
    "renew": "续期",
    "member_add": "加入成员",
    "member_remove": "移出成员",
    "member_confirm": "确认加入",
    "doc_upload": "上传文档",
    "doc_edit": "编辑文档",
    "doc_trash": "删除文档",
    "doc_restore": "恢复文档",
    "phase_create": "新建期",
    "phase_start": "发起期",
    "phase_achieve": "里程碑达成",
    "phase_close": "关闭期",
}


def list_logs(
    db: Session, project_id: int, user: CurrentUser, *, page: int = 1, page_size: int = 20
) -> tuple[list[dict[str, Any]], int]:
    """专项动态时间线（**由既有数据聚合，不新建表**）。

    为什么不在 `project_log` 建表：`audit_log` 已经记录了文档上传/编辑/删除/归档等全部写入动作，
    `project_document` / `project_phase` / `project_member` 也各自带时间戳 —— 再建一张"动态表"就要
    在每个写路径里双写、还得处理补写/漂移，收益不抵成本（docs/20 §3.9 的 `project_log` **本期不建**）。

    聚合口径（按时间倒序、内存合并后分页）：
    - 专项本身：创建 / 归档 / 恢复 / 续期（取 `created_at` 与 `archived_at`）；
    - 文档：上传（`created_at`，仅 v1）与最后修改（`updated_at`，v>1 视为编辑）；回收站内标记删除；
    - 期：创建 / 达成 / 关闭；
    - 成员：加入（`joined_at`）/ 移出（`left_at`）。

    单项目数据量上限 = 文档数 + 期数 + 成员数（几十~几千行），**一次性取后内存排序**，
    不做跨表 UNION（SQLite/MySQL 方言差异 + 无复合索引，UNION 反而更慢）。
    """
    p = get_project(db, project_id, user)
    entries: list[dict[str, Any]] = []

    def add(action: str, at: Any, *, actor_id: int | None = None, summary: str | None = None,
            target_type: str | None = None, target_id: Any = None, detail: dict[str, Any] | None = None) -> None:
        ts = as_iso(at)
        if not ts:
            return
        entries.append(
            {
                "id": f"{action}:{target_type}:{target_id}:{ts}",
                "project_id": p.id,
                "action": action,
                "action_label": LOG_ACTION_LABEL.get(action, action),
                "actor_id": actor_id,
                "summary": summary,
                "target_type": target_type,
                "target_id": target_id,
                "detail": detail or {},
                "created_at": ts,
                "_ts": at,
            }
        )

    add("create", p.created_at, actor_id=p.created_by, summary=f"创建专项「{p.name}」")
    if p.archived_at:
        add("archive", p.archived_at, actor_id=p.archived_by,
            summary=f"归档专项" + (f"：{p.archive_note}" if p.archive_note else ""))

    # ---- 成员
    try:
        for m in db.execute(select(ProjectMember).where(ProjectMember.project_id == p.id)).scalars().all():
            # `joined_at` 在早期数据/脚本建的行上可能为空 → 用专项创建时间兜底（宁可时间粗略，
            # 也不要"负责人在成员列表里却没有加入动态"这种明显缺失）
            joined = m.joined_at or p.created_at
            if joined:
                add("member_add", joined, actor_id=m.invited_by or m.user_id,
                    summary="加入专项", target_type="member", target_id=m.user_id,
                    detail={"role": m.role, "status": m.status})
            if m.left_at:
                add("member_remove", m.left_at, actor_id=m.user_id, summary="移出专项",
                    target_type="member", target_id=m.user_id)
    except Exception:  # noqa: BLE001 - 老库缺列时忽略该段
        logger.warning("专项动态：成员聚合失败 project=%s", p.id)

    # ---- 文档
    try:
        from app.modules.project.document_models import ProjectDocument

        docs = db.execute(
            select(ProjectDocument).where(ProjectDocument.project_id == p.id).order_by(ProjectDocument.id.desc()).limit(2000)
        ).scalars().all()
        for d in docs:
            add("doc_upload", d.created_at, actor_id=d.uploaded_by, summary=f"上传「{d.name}」",
                target_type="doc", target_id=d.id, detail={"size": d.size, "kind": d.kind})
            if (d.current_version or 1) > 1 or (d.updated_by and d.updated_by != d.uploaded_by):
                add("doc_edit", d.updated_at, actor_id=d.updated_by or d.uploaded_by,
                    summary=f"修改「{d.name}」（v{d.current_version}）",
                    target_type="doc", target_id=d.id, detail={"version": d.current_version})
            if d.deleted_at:
                add("doc_trash", d.deleted_at, actor_id=d.deleted_by, summary=f"删除「{d.name}」",
                    target_type="doc", target_id=d.id)
    except Exception:  # noqa: BLE001 - 文档模块未就绪/未迁移
        logger.warning("专项动态：文档聚合失败 project=%s", p.id)

    # ---- 期
    try:
        from app.modules.project.phase_models import ProjectPhase

        for ph in db.execute(select(ProjectPhase).where(ProjectPhase.project_id == p.id)).scalars().all():
            add("phase_create", ph.created_at, actor_id=ph.created_by, summary=f"新建「{ph.name}」",
                target_type="phase", target_id=ph.id, detail={"kind": ph.kind})
            if ph.achieved_at:
                add("phase_achieve", ph.achieved_at, actor_id=ph.achieved_by,
                    summary=f"里程碑达成：{ph.name}（{ph.task_done}/{ph.task_total}）",
                    target_type="phase", target_id=ph.id, detail={"source": ph.achieved_source})
    except Exception:  # noqa: BLE001
        logger.warning("专项动态：期聚合失败 project=%s", p.id)

    # 名字映射（操作人展示名）
    uids = {e["actor_id"] for e in entries if e.get("actor_id")}
    umap = _user_map(db, uids)
    for e in entries:
        e["actor_name"] = umap.get(e.get("actor_id") or 0, {}).get("display_name")

    entries.sort(key=lambda e: e["_ts"], reverse=True)
    for e in entries:
        e.pop("_ts", None)
    total = len(entries)
    start = (max(page, 1) - 1) * page_size
    return entries[start : start + page_size], total
