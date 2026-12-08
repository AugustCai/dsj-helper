"""运维任务业务层：CRUD / 编辑锁 / 自动保存 / 版本 / 编辑记录 / 状态机 / 成员 / 评论 / 活动 / 分享。

设计要点（docs/07 §5）：
- **独占写**：编辑锁 `task_edit_lock`（一任务一把，90s 心跳续期，过期可抢占）；
- **保存版本**：`PUT /tasks/{id}` 需 `lock_token` + `base_version`，写 `task_version` + `task_edit_log(manual)` + `activity` + `audit`；
- **自动保存**：只更新 `task.content_md`（版本号不变），写 `task_edit_log(autosave)` 的 unified diff 与 ±行数；
- **编辑记录**：每次正文变化（自动/手动/AI/恢复）都写一条 `task_edit_log`（操作人/时间/IP/类型/±行数/摘要/diff）。
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, conflict, forbidden, not_found, validation_error
from app.core.ids import next_no
from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, now_utc
from app.core.permissions import SCOPE_ALL, SCOPE_TEAM, CurrentUser, team_user_ids
from app.modules.task import templates as tpl
from app.modules.task.models import (
    ACT_AI_GENERATE,
    ACT_COMMENT,
    ACT_CREATE,
    ACT_EDIT,
    ACT_MEMBER,
    ACT_RESTORE,
    ACT_SAVE_VERSION,
    ACT_SHARE,
    ACT_STATUS,
    MEMBER_ROLE_COLLABORATOR,
    MEMBER_ROLE_OWNER,
    PRIORITIES,
    SAVE_TYPE_AI_GENERATE,
    SAVE_TYPE_AI_POLISH,
    SAVE_TYPE_AUTOSAVE,
    SAVE_TYPE_MANUAL,
    SAVE_TYPE_RESTORE,
    TASK_CATEGORIES,
    TASK_STATUS_CLOSED,
    TASK_STATUS_DRAFT,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_OPEN,
    TASK_STATUS_PENDING,
    TASK_STATUS_RESOLVED,
    TASK_STATUSES,
    Task,
    TaskActivity,
    TaskAlert,
    TaskComment,
    TaskEditLock,
    TaskEditLog,
    TaskMember,
    TaskShare,
    TaskTemplate,
    TaskVersion,
)

logger = get_logger(__name__)

ERR_LOCK_HELD = "LOCK_HELD"
ERR_LOCK_LOST = "LOCK_LOST"
ERR_VERSION_CONFLICT = "VERSION_CONFLICT"

# 状态机（docs/07 §7）：draft→open→in_progress→pending→in_progress→resolved→closed
TRANSITIONS: dict[str, list[str]] = {
    TASK_STATUS_DRAFT: [TASK_STATUS_OPEN],
    TASK_STATUS_OPEN: [TASK_STATUS_IN_PROGRESS, TASK_STATUS_PENDING, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED],
    TASK_STATUS_IN_PROGRESS: [TASK_STATUS_PENDING, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED],
    TASK_STATUS_PENDING: [TASK_STATUS_IN_PROGRESS, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED],
    TASK_STATUS_RESOLVED: [TASK_STATUS_CLOSED, TASK_STATUS_IN_PROGRESS],
    TASK_STATUS_CLOSED: [TASK_STATUS_IN_PROGRESS, TASK_STATUS_RESOLVED],  # 可重新打开（docs/07 §7）
}

STATUS_ACTIVE = [TASK_STATUS_OPEN, TASK_STATUS_IN_PROGRESS, TASK_STATUS_PENDING]


# ====================================================================== 工具
def _audit(db: Session, user: Any, action: str, target_type: str, target_id: Any, after: Any = None, extra: Any = None, ip: str | None = None) -> None:
    """审计双写（任务正文变更只写 hash/长度/摘要）。失败不影响业务。"""
    try:
        from app.modules.audit.service import record as audit_record
    except ImportError:  # pragma: no cover - 审计模块未就绪
        return
    try:
        audit_record(db, user=user, action=action, target_type=target_type, target_id=target_id, after=after, extra=extra, ip=ip)
    except Exception as exc:  # noqa: BLE001
        logger.debug("audit record failed: %s", exc)


def _notify(db: Session, *, user_ids: Iterable[int], title: str, content: str, biz_type: str = "task", biz_id: int | None = None) -> None:
    """站内通知（通知模块由 backend-2 提供；未就绪时静默跳过）。"""
    try:
        from app.modules.notify.service import notify_inapp
    except ImportError:
        return
    except Exception:  # noqa: BLE001 - 模块导入期异常
        return
    try:
        notify_inapp(db, user_ids=list({u for u in user_ids if u}), title=title, content=content, biz_type=biz_type, biz_id=biz_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("notify failed: %s", exc)


def user_name_map(db: Session, user_ids: Iterable[int | None]) -> dict[int, str]:
    ids = {int(u) for u in user_ids if u}
    if not ids:
        return {}
    try:
        from app.modules.user.models import SysUser
    except ImportError:  # pragma: no cover
        return {}
    try:
        rows = db.execute(select(SysUser.id, SysUser.display_name).where(SysUser.id.in_(list(ids)))).all()
    except Exception:  # noqa: BLE001
        return {}
    return {r[0]: r[1] for r in rows}


def _client_ip_ipinfo(request: Any | None) -> str | None:
    if request is None:
        return None
    try:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
        return (request.client.host if request.client else None)
    except Exception:  # noqa: BLE001
        return None


# ====================================================================== 数据范围
def scope_clause(db: Session, user: CurrentUser):
    """任务可见范围：admin/ALL=全部；TEAM=组内成员负责或参与；SELF=自己负责或参与。"""
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return None
    ids = team_user_ids(db, user) or [user.id]
    member_task_ids = select(TaskMember.task_id).where(TaskMember.user_id.in_(ids))
    return or_(
        Task.owner_id.in_(ids),
        Task.id.in_(member_task_ids),
        Task.created_by.in_(ids),
        Task.received_by.in_(ids),
        Task.assignee_id.in_(ids),
    )


def my_tasks_clause(user_id: int):
    """「我的任务」条件（docs/18 §6.4 / R1）：接收人 / 处理人 / 创建人 / 负责人 / 协作者 五者并集。

    **所有「我的待办」口径都必须用它**（工作台 KPI、`/home/overview`、`/tasks?mine=true`），
    否则会出现"卡片说 3 个待办、列表一条都没有"这类前后矛盾。
    """
    member_ids = select(TaskMember.task_id).where(TaskMember.user_id == user_id)
    return or_(
        Task.received_by == user_id,
        Task.assignee_id == user_id,
        Task.created_by == user_id,
        Task.owner_id == user_id,
        Task.reporter_user_id == user_id,
        Task.id.in_(member_ids),
    )


def my_active_tasks_clause(user_id: int):
    """「我的待办」= 我的任务 ∧ 未闭环（`TASK_STATUS_ACTIVE`）。

    工作台 KPI 的 `my_open_tasks` 用它计算；列表页 `/tasks?mine=true&status=<未闭环>` 必须得到同一个数字。
    注意不要用 `owner_id = 我` 单独判断——运维任务普遍没有 `owner_id`（责任人记在 `received_by`），
    过去工作台按 `owner_id` 统计，导致管理员/处理人的待办恒为 0。
    """
    from app.modules.task.models import TASK_STATUS_ACTIVE

    return and_(Task.status.in_(TASK_STATUS_ACTIVE), my_tasks_clause(user_id))


def can_view(row: Task, db: Session, user: CurrentUser, member_ids: set[int] | None = None) -> bool:
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return True
    if user.data_scope == SCOPE_TEAM:
        ids = set(team_user_ids(db, user) or [user.id])
    else:
        ids = {user.id}
    if row.owner_id in ids or row.created_by in ids:
        return True
    if member_ids is None:
        member_ids = set(db.execute(select(TaskMember.user_id).where(TaskMember.task_id == row.id)).scalars().all())
    return bool(member_ids & ids)


def member_ids_of(db: Session, task_id: int) -> set[int]:
    return set(db.execute(select(TaskMember.user_id).where(TaskMember.task_id == task_id)).scalars().all())


def get_task_or_404(db: Session, task_id: int, user: CurrentUser, *, require_view: bool = True) -> Task:
    row = db.get(Task, task_id)
    if row is None:
        raise not_found("任务")
    if require_view and not can_view(row, db, user):
        raise not_found("任务")
    return row


# ====================================================================== 序列化
def serialize_brief(db: Session, row: Task, *, name_map: dict[int, str] | None = None, members: dict[int, list[dict]] | None = None) -> dict[str, Any]:
    names = name_map if name_map is not None else user_name_map(db, [row.owner_id, row.created_by])
    if members is not None:
        member_list = members.get(row.id, [])
    else:
        member_list = _member_list(db, [row.id]).get(row.id, [])
    return {
        "id": row.id,
        "task_no": row.task_no,
        "title": row.title,
        "status": row.status,
        "priority": row.priority,
        "category": row.category,
        "template_code": row.template_code,
        "resource_id": row.resource_id,
        "project_id": row.project_id,
        "source": row.source,
        "owner_id": row.owner_id,
        "owner_name": names.get(row.owner_id) if names else None,
        "created_by": row.created_by,
        "created_by_name": names.get(row.created_by) if names else None,
        "members": member_list,
        "due_at": as_iso(row.due_at),
        "resolved_at": as_iso(row.resolved_at),
        "closed_at": as_iso(row.closed_at),
        "ai_generated": bool(row.ai_generated),
        "updated_at": as_iso(row.updated_at),
        "created_at": as_iso(row.created_at),
    }


def _member_list(db: Session, task_ids: list[int]) -> dict[int, list[dict]]:
    if not task_ids:
        return {}
    rows = db.execute(select(TaskMember.task_id, TaskMember.user_id, TaskMember.role).where(TaskMember.task_id.in_(task_ids))).all()
    names = user_name_map(db, [r[1] for r in rows])
    out: dict[int, list[dict]] = {}
    for task_id, user_id, role in rows:
        out.setdefault(task_id, []).append({"id": user_id, "user_id": user_id, "name": names.get(user_id) or f"#{user_id}", "role": role})
    return out


def _resource_names(db: Session, ids: Iterable[int | None]) -> dict[int, str]:
    rid = {int(i) for i in ids if i}
    if not rid:
        return {}
    try:
        from app.modules.resource.models import Resource
    except ImportError:  # pragma: no cover
        return {}
    try:
        rows = db.execute(
            select(Resource.id, Resource.schema_name, Resource.object_name, Resource.display_name).where(Resource.id.in_(list(rid)))
        ).all()
    except Exception:  # noqa: BLE001
        return {}
    return {r[0]: (r[3] or f"{r[1] + '.' if r[1] else ''}{r[2]}") for r in rows}


def serialize_detail(db: Session, row: Task, user: CurrentUser | None = None) -> dict[str, Any]:
    base = serialize_brief(db, row)
    base.update(
        {
            "content_md": row.content_md or "",
            "content_version": row.content_version,
            "ai_model": row.ai_model,
            "risk_level": row.risk_level,
            "resource_name": _resource_names(db, [row.resource_id]).get(row.resource_id) if row.resource_id else None,
            "alerts": _task_alerts(db, row.id),
            "activity": list_activity(db, row.id, limit=20)["items"],
            "edit_lock": lock_state(db, row.id),
            "comments_count": int(
                db.execute(select(func.count()).select_from(TaskComment).where(TaskComment.task_id == row.id)).scalar() or 0
            ),
            "shares_count": int(
                db.execute(
                    select(func.count()).select_from(TaskShare).where(TaskShare.task_id == row.id, TaskShare.revoked_at.is_(None))
                ).scalar()
                or 0
            ),
        }
    )
    return base


def _task_alerts(db: Session, task_id: int) -> list[dict[str, Any]]:
    pairs = db.execute(select(TaskAlert.alert_id).where(TaskAlert.task_id == task_id)).scalars().all()
    if not pairs:
        return []
    try:
        from app.modules.alert.models import Alert
    except ImportError:  # pragma: no cover
        return [{"id": aid, "alert_no": None, "title": None, "status": None, "severity": None} for aid in pairs]
    try:
        rows = db.execute(select(Alert).where(Alert.id.in_(list(pairs)))).scalars().all()
    except Exception:  # noqa: BLE001 - alert 表不存在
        return [{"id": aid, "alert_no": None, "title": None, "status": None, "severity": None} for aid in pairs]
    return [
        {
            "id": a.id,
            "alert_no": getattr(a, "alert_no", None),
            "title": getattr(a, "title", None),
            "status": getattr(a, "status", None),
            "severity": getattr(a, "severity", None),
            "category": getattr(a, "category", None),
            "resource_id": getattr(a, "resource_id", None),
            "first_fired_at": as_iso(getattr(a, "first_fired_at", None)),
        }
        for a in rows
    ]


# ====================================================================== 列表 / 创建
def list_tasks(
    db: Session,
    user: CurrentUser,
    *,
    params: PageParams,
    status: str | None = None,
    priority: str | None = None,
    owner_id: int | None = None,
    member: bool | None = None,
    mine: bool | None = None,
    project_id: int | None = None,
    resource_id: int | None = None,
    keyword: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    stmt = select(Task)
    clause = scope_clause(db, user)
    if clause is not None:
        stmt = stmt.where(clause)

    statuses = [s.strip() for s in (status or "").split(",") if s.strip()]
    if statuses:
        stmt = stmt.where(Task.status.in_(statuses))
    if priority:
        stmt = stmt.where(Task.priority.in_([p.strip() for p in priority.split(",") if p.strip()]))
    if owner_id:
        stmt = stmt.where(Task.owner_id == owner_id)
    if project_id:
        stmt = stmt.where(Task.project_id == project_id)
    if resource_id:
        stmt = stmt.where(Task.resource_id == resource_id)
    if category:
        stmt = stmt.where(Task.category == category)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(Task.title.like(like), Task.task_no.like(like), Task.content_md.like(like)))
    if mine:
        stmt = stmt.where(my_tasks_clause(user.id))
    elif member:
        stmt = stmt.where(Task.id.in_(select(TaskMember.task_id).where(TaskMember.user_id == user.id)))
    elif member is False:
        stmt = stmt.where(Task.id.notin_(select(TaskMember.task_id).where(TaskMember.user_id == user.id)))

    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    sort = params.sort if params.sort and params.sort != "-created_at" else "-updated_at"
    stmt = apply_sort(stmt, Task, sort, allowed={"id", "created_at", "updated_at", "due_at", "priority", "status", "task_no"})
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())

    names = user_name_map(db, [r.owner_id for r in rows] + [r.created_by for r in rows])
    members = _member_list(db, [r.id for r in rows])
    items = [serialize_brief(db, r, name_map=names, members=members) for r in rows]
    return make_page(items, total, params)


def create_task(
    db: Session,
    user: CurrentUser,
    *,
    title: str,
    priority: str = "P2",
    template_code: str = tpl.DEFAULT_TEMPLATE_CODE,
    resource_id: int | None = None,
    project_id: int | None = None,
    owner_id: int | None = None,
    collaborator_ids: list[int] | None = None,
    due_at: datetime | None = None,
    category: str = "incident",
    source: str = "manual",
    from_alert_id: int | None = None,
    description: str | None = None,
    status: str = TASK_STATUS_OPEN,
    content_md: str | None = None,
    ai_generate: bool = False,
) -> Task:
    priority = priority if priority in PRIORITIES else "P3"
    category = category if category in TASK_CATEGORIES else "incident"
    if status not in TASK_STATUSES:
        raise validation_error(f"非法状态：{status}")
    title = (title or "").strip()
    if not title:
        if from_alert_id:
            alert = _load_alert(db, from_alert_id)
            title = (getattr(alert, "title", None) or f"预警 {from_alert_id} 处置") if alert else f"预警 {from_alert_id} 处置"
        else:
            raise validation_error("标题不能为空")
    title = title[:255]

    template = _load_template(db, template_code) or {"code": tpl.DEFAULT_TEMPLATE_CODE, "content_md": None}
    code = template["code"]

    row = Task(
        task_no=next_no(db, Task, Task.task_no, "TSK"),
        title=title,
        status=status,
        priority=priority,
        category=category,
        template_code=code,
        resource_id=resource_id,
        project_id=project_id,
        source=source if source in ("manual", "alert", "ai") else "manual",
        owner_id=owner_id or user.id,
        due_at=due_at,
        created_by=user.id,
        content_md=content_md or "",
        content_version=0,
    )
    db.add(row)
    db.flush()

    # 协作者 + 主责人
    _insert_members(db, row.id, [row.owner_id], role=MEMBER_ROLE_OWNER)
    if collaborator_ids:
        _insert_members(db, row.id, collaborator_ids, role=MEMBER_ROLE_COLLABORATOR)

    # 关联预警
    if from_alert_id:
        db.add(TaskAlert(task_id=row.id, alert_id=from_alert_id))
        db.flush()
        _mark_alert_tasked(db, from_alert_id, row.id)

    # 初稿：模板渲染（无 AI），AI 生成在调用方异步补全
    if not row.content_md:
        row.content_md = _render_initial(db, row, template, description)
    db.flush()

    add_activity(db, row.id, user.id, ACT_CREATE, {"title": row.title, "status": row.status, "source": row.source})
    if from_alert_id:
        add_activity(db, row.id, user.id, "link_alert", {"alert_id": from_alert_id})
    _audit(
        db,
        user,
        "task.create",
        "task",
        row.id,
        after={"task_no": row.task_no, "title": row.title, "status": row.status, "priority": row.priority},
    )
    db.flush()
    if row.owner_id != user.id or collaborator_ids:
        _notify(
            db,
            user_ids=[row.owner_id, *(collaborator_ids or [])],
            title=f"新任务：{row.title}",
            content=f"{user.display_name} 创建了任务 {row.task_no}，请及时跟进。",
            biz_id=row.id,
        )
    return row


def create_task_from_recognized(
    db: Session,
    user: CurrentUser,
    *,
    title: str,
    info: dict[str, Any],
    file_ids: list[int] | None = None,
    priority: str | None = None,
    template_code: str = "inspect_handling",
    resource_id: int | None = None,
    project_id: int | None = None,
    collaborator_ids: list[int] | None = None,
    due_at: datetime | None = None,
) -> Any:
    """由图片识别结果创建任务（docs/07 新增能力）。

    - 正文优先用 AI 润色后的 `info["content_md"]`，否则用 `image_recognize.build_task_content` 渲染定式；
    - 把上传的图片挂到任务（`file_object.biz_type=task, biz_id=task_id`），并在正文末尾追加图片引用；
    - 记录活动 `create_from_image` 并写审计（只存摘要，不存图片内容）。
    """
    from app.modules.ai.image_recognize import build_task_content

    title = (title or "").strip()[:255]
    if not title:
        raise validation_error("标题不能为空")
    content_md = (info.get("content_md") or "").strip() or build_task_content(info, title=title)

    file_ids = [int(f) for f in (file_ids or [])][:5]
    if file_ids:
        content_md = content_md.rstrip() + "\n\n## 六、问题反馈截图\n" + "\n".join(
            f"![反馈截图 {i + 1}](/api/v1/files/{fid})" for i, fid in enumerate(file_ids)
        ) + "\n"

    row = create_task(
        db,
        user,
        title=title,
        priority=priority or info.get("priority") or "P2",
        template_code=template_code,
        resource_id=resource_id,
        project_id=project_id,
        collaborator_ids=collaborator_ids or [],
        due_at=due_at,
        category="incident",
        source="ai",
        description=info.get("problem"),
        content_md=content_md,
    )

    if file_ids:
        from app.modules.file.models import FileObject

        for fid in file_ids:
            f = db.get(FileObject, fid)
            if f is not None:
                f.biz_type = "task"
                f.biz_id = row.id
        db.flush()

    add_activity(
        db,
        row.id,
        user.id,
        "create_from_image",
        {
            "reporter": info.get("reporter"),
            "reported_at": info.get("reported_at"),
            "kind": info.get("kind"),
            "confidence": info.get("confidence"),
            "file_ids": file_ids,
        },
    )
    db.flush()
    return row


def _load_template(db: Session, code: str | None) -> dict[str, Any] | None:
    if not code:
        return None
    try:
        row = db.execute(select(TaskTemplate).where(TaskTemplate.code == code)).scalars().first()
    except Exception:  # noqa: BLE001
        row = None
    if row is not None:
        return {"code": row.code, "content_md": row.content_md, "name": row.name}
    if code in tpl.TEMPLATE_BY_CODE:
        return {"code": code, "content_md": tpl.TEMPLATE_BY_CODE[code]["content_md"], "name": tpl.TEMPLATE_BY_CODE[code]["name"]}
    return None


def _render_initial(db: Session, row: Task, template: dict[str, Any], description: str | None) -> str:
    from app.modules.ai.service import build_facts, build_variables

    facts = build_facts(db, row)
    variables = build_variables(row, facts, {"description": description or ""})
    content = template.get("content_md") or tpl.TEMPLATE_BY_CODE[tpl.DEFAULT_TEMPLATE_CODE]["content_md"]
    md = tpl.render_template(content, variables)
    if description and description.strip() and "## 一、概述" in md:
        md = md.replace("## 一、概述\n", f"## 一、概述\n\n> {description.strip()}\n", 1)
    return md


def _insert_members(db: Session, task_id: int, user_ids: Iterable[int], *, role: str) -> int:
    existing = member_ids_of(db, task_id)
    added = 0
    for uid in {int(u) for u in user_ids if u}:
        if uid in existing:
            continue
        db.add(TaskMember(task_id=task_id, user_id=uid, role=role))
        added += 1
    db.flush()
    return added


def _load_alert(db: Session, alert_id: int):
    try:
        from app.modules.alert.models import Alert
    except ImportError:  # pragma: no cover
        return None
    try:
        return db.get(Alert, alert_id)
    except Exception:  # noqa: BLE001
        return None


def _mark_alert_tasked(db: Session, alert_id: int, task_id: int) -> None:
    """预警 → 任务联动：调 backend-2 的 service（未就绪则直接发通知跳过）。"""
    try:
        from app.modules.alert import service as alert_service
    except ImportError:
        return
    fn = getattr(alert_service, "mark_task_created", None) or getattr(alert_service, "link_task", None)
    if fn is None:
        return
    try:
        fn(db, alert_id=alert_id, task_id=task_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("mark alert tasked failed: %s", exc)


def get_task(db: Session, user: CurrentUser, task_id: int) -> dict[str, Any]:
    row = get_task_or_404(db, task_id, user)
    return serialize_detail(db, row, user)


def update_task_meta(db: Session, user: CurrentUser, task_id: int, payload: dict[str, Any]) -> Task:
    """元信息更新（标题/优先级/负责人/截止时间/关联资源/专项）。正文走 save_version。"""
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for field in ("title", "priority", "category", "resource_id", "project_id", "risk_level"):
        if field in payload and payload[field] is not None:
            old = getattr(row, field)
            new = payload[field]
            if field == "priority" and new not in PRIORITIES:
                raise validation_error("优先级只能是 P1/P2/P3")
            if field == "category" and new not in TASK_CATEGORIES:
                raise validation_error("非法的任务分类")
            if old != new:
                before[field] = old
                after[field] = new
                setattr(row, field, new)
    if "owner_id" in payload and payload["owner_id"] and payload["owner_id"] != row.owner_id:
        before["owner_id"] = row.owner_id
        after["owner_id"] = payload["owner_id"]
        row.owner_id = int(payload["owner_id"])
        _insert_members(db, row.id, [row.owner_id], role=MEMBER_ROLE_OWNER)
        add_activity(db, row.id, user.id, ACT_MEMBER, {"action": "change_owner", "owner_id": row.owner_id})
    if "due_at" in payload:
        due = payload["due_at"]
        if isinstance(due, str):
            due = _parse_dt(due)
        if row.due_at != due:
            before["due_at"] = as_iso(row.due_at)
            after["due_at"] = as_iso(due)
            row.due_at = due
    if after:
        row.updated_at = now_utc()
        add_activity(db, row.id, user.id, "update", {"fields": list(after.keys())})
        _audit(db, user, "task.update", "task", row.id, after={"fields": after})
    db.flush()
    return row


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        from app.core.timeutil import to_utc

        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return to_utc(dt)
    except ValueError as exc:
        raise validation_error(f"时间格式不正确：{value}") from exc


def _assert_can_edit(db: Session, row: Task, user: CurrentUser) -> None:
    """编辑权限：管理员 / 主责人 / 创建人 / 协作者（组长需先成为协作者才能编辑，docs/07 §5.1）。"""
    if user.is_admin:
        return
    if row.owner_id == user.id or row.created_by == user.id:
        return
    if user.id in member_ids_of(db, row.id):
        return
    raise forbidden("仅任务成员可编辑正文（请先加入协作者）")


# ====================================================================== 编辑锁
def lock_state(db: Session, task_id: int) -> dict[str, Any] | None:
    """当前锁状态（已过期的锁视为无锁，返回 None）。"""
    lock = db.get(TaskEditLock, task_id)
    if lock is None:
        return None
    if lock.expire_at <= now_utc():
        return None
    names = user_name_map(db, [lock.user_id])
    return {
        "user_id": lock.user_id,
        "user_name": names.get(lock.user_id) or f"#{lock.user_id}",
        "acquired_at": as_iso(lock.acquired_at),
        "heartbeat_at": as_iso(lock.heartbeat_at),
        "expire_at": as_iso(lock.expire_at),
    }


def _lock_ttl() -> int:
    return max(int(settings.TASK_LOCK_TTL_SECONDS or 90), 15)


def _held_error(db: Session, lock: TaskEditLock) -> AppError:
    names = user_name_map(db, [lock.user_id])
    holder = {
        "user_id": lock.user_id,
        "user_name": names.get(lock.user_id) or f"#{lock.user_id}",
        "acquired_at": as_iso(lock.acquired_at),
        "expire_at": as_iso(lock.expire_at),
    }
    return AppError(ERR_LOCK_HELD, f"{holder['user_name']} 正在编辑该任务", 409, {"holder": holder})


def acquire_lock(db: Session, user: CurrentUser, task_id: int) -> dict[str, Any]:
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    now = now_utc()
    lock = db.execute(select(TaskEditLock).where(TaskEditLock.task_id == task_id)).scalars().first()
    if lock is not None and lock.user_id == user.id:
        lock.heartbeat_at = now
        lock.expire_at = now + timedelta(seconds=_lock_ttl())
        db.flush()
        return {"lock_token": lock.lock_token, "expire_at": as_iso(lock.expire_at), "user_name": user.display_name}
    if lock is not None and lock.expire_at > now:
        raise _held_error(db, lock)
    token = secrets.token_urlsafe(24)
    if lock is None:
        # 并发首握：两个请求都查到"无锁"、都尝试 INSERT，task_id 是主键 → 后者必触发
        # IntegrityError（2026-12-06 实测 4 并发有 3 个 500）。用 SAVEPOINT 兜住，
        # 回滚到插入前再重新读一次锁，按"已被他人持有"处理，而不是抛 500。
        try:
            with db.begin_nested():
                db.add(
                    TaskEditLock(
                        task_id=task_id,
                        user_id=user.id,
                        lock_token=token,
                        acquired_at=now,
                        heartbeat_at=now,
                        expire_at=now + timedelta(seconds=_lock_ttl()),
                    )
                )
                db.flush()
        except IntegrityError:
            # savepoint 已回滚，会话仍可用；重新读锁判断归属
            again = db.execute(select(TaskEditLock).where(TaskEditLock.task_id == task_id)).scalars().first()
            if again is not None and again.user_id == user.id:
                # 同一个人并发重复获取：复用已写入的令牌，保证幂等
                return {
                    "lock_token": again.lock_token,
                    "expire_at": as_iso(again.expire_at),
                    "user_name": user.display_name,
                }
            if again is not None:
                raise _held_error(db, again)
            raise conflict(ERR_LOCK_HELD, "编辑锁正在被其他人获取，请稍后重试")
    else:  # 抢占过期锁
        lock.user_id = user.id
        lock.lock_token = token
        lock.acquired_at = now
        lock.heartbeat_at = now
        lock.expire_at = now + timedelta(seconds=_lock_ttl())
        db.flush()
    if row.status == TASK_STATUS_DRAFT:
        row.status = TASK_STATUS_DRAFT  # 保持草稿，状态流转仍走显式接口
    return {"lock_token": token, "expire_at": as_iso(now + timedelta(seconds=_lock_ttl())), "user_name": user.display_name}


def heartbeat_lock(db: Session, user: CurrentUser, task_id: int, lock_token: str | None) -> dict[str, Any]:
    lock = db.get(TaskEditLock, task_id)
    if lock is None or not lock_token or lock.lock_token != lock_token:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效，请重新获取")
    if lock.expire_at <= now_utc():
        db.delete(lock)
        db.flush()
        raise conflict(ERR_LOCK_LOST, "编辑锁已过期，请重新获取")
    if lock.user_id != user.id:
        raise conflict(ERR_LOCK_LOST, "编辑锁已被他人持有")
    lock.heartbeat_at = now_utc()
    lock.expire_at = now_utc() + timedelta(seconds=_lock_ttl())
    db.flush()
    return {"expire_at": as_iso(lock.expire_at)}


def release_lock(db: Session, user: CurrentUser, task_id: int, lock_token: str | None = None) -> dict[str, Any]:
    lock = db.get(TaskEditLock, task_id)
    if lock is None:
        return {"ok": True}
    if lock.user_id != user.id and not user.is_admin:
        raise forbidden("不能释放他人的编辑锁")
    if lock_token and lock.lock_token != lock_token and not user.is_admin:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效")
    db.delete(lock)
    db.flush()
    return {"ok": True}


def request_lock(db: Session, user: CurrentUser, task_id: int) -> dict[str, Any]:
    """请求移交编辑权：给持锁人发站内通知。"""
    row = get_task_or_404(db, task_id, user)
    lock = db.get(TaskEditLock, task_id)
    if lock is None or lock.expire_at <= now_utc() or lock.user_id == user.id:
        return {"requested": False, "reason": "当前无人编辑，可直接获取编辑权"}
    add_activity(db, task_id, user.id, "lock_request", {"holder_id": lock.user_id})
    _notify(
        db,
        user_ids=[lock.user_id],
        title=f"编辑权申请：{row.task_no}",
        content=f"{user.display_name} 请求编辑任务「{row.title}」，请保存并释放编辑权。",
        biz_id=row.id,
    )
    db.flush()
    return {"requested": True, "holder": (lock_state(db, task_id) or {}).get("user_name")}


def _verify_lock(db: Session, user: CurrentUser, task_id: int, lock_token: str | None) -> TaskEditLock:
    lock = db.get(TaskEditLock, task_id)
    if lock is None or not lock_token or lock.lock_token != lock_token:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效，请重新获取编辑权")
    if lock.expire_at <= now_utc():
        raise conflict(ERR_LOCK_LOST, "编辑锁已过期，请重新获取编辑权")
    if lock.user_id != user.id:
        raise conflict(ERR_LOCK_LOST, "编辑权已被他人收回")
    return lock


# ====================================================================== 编辑记录
def _write_edit_log(
    db: Session,
    row: Task,
    *,
    user_id: int,
    save_type: str,
    old_md: str,
    new_md: str,
    ip: str | None,
    new_version: int | None = None,
    summary: str | None = None,
) -> TaskEditLog:
    from app.core.security import sha256_text
    from app.core.textdiff import diff_stats, make_summary, unified_diff

    added, removed = diff_stats(old_md, new_md)
    diff_text = unified_diff(old_md, new_md)
    if summary is None:
        summary = make_summary(old_md, new_md)
    log = TaskEditLog(
        task_id=row.id,
        user_id=user_id,
        save_type=save_type,
        new_version=new_version,
        old_sha256=sha256_text(old_md or ""),
        new_sha256=sha256_text(new_md or ""),
        old_len=len(old_md or ""),
        new_len=len(new_md or ""),
        added_lines=added,
        removed_lines=removed,
        summary=(summary or "")[:255],
        diff_text=diff_text,
        ip=(ip or "")[:64] or None,
        created_at=now_utc(),
    )
    db.add(log)
    db.flush()
    return log


def autosave(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    content_md: str,
    lock_token: str | None,
    request: Any | None = None,
) -> dict[str, Any]:
    """自动保存：只更新正文（版本号不变），每次写一条 edit_log（save_type=autosave, diff）。"""
    row = get_task_or_404(db, task_id, user)
    _verify_lock(db, user, task_id, lock_token)
    old_md = row.content_md or ""
    new_md = content_md if content_md is not None else ""
    if old_md == new_md:
        return {"added_lines": 0, "removed_lines": 0, "saved_at": as_iso(row.updated_at), "changed": False}
    row.content_md = new_md
    row.updated_at = now_utc()
    log = _write_edit_log(db, row, user_id=user.id, save_type=SAVE_TYPE_AUTOSAVE, old_md=old_md, new_md=new_md, ip=_client_ip_ipinfo(request))
    _audit(
        db,
        user,
        "task.autosave",
        "task",
        row.id,
        after={"sha256": log.new_sha256, "len": log.new_len, "added": log.added_lines, "removed": log.removed_lines, "summary": log.summary},
        ip=_client_ip_ipinfo(request),
    )
    db.flush()
    return {"added_lines": log.added_lines, "removed_lines": log.removed_lines, "saved_at": as_iso(row.updated_at), "changed": True, "log_id": log.id}


def save_version(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    content_md: str,
    lock_token: str | None,
    base_version: int | None,
    summary: str | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """保存版本：乐观锁（base_version）+ 编辑锁校验 → 写 task_version + edit_log(manual) + activity + audit。"""
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    _verify_lock(db, user, task_id, lock_token)
    if base_version is not None and int(base_version) != int(row.content_version or 0):
        raise AppError(
            ERR_VERSION_CONFLICT,
            "内容已被他人更新，请对比后合并",
            409,
            {"base_version": base_version, "current_version": row.content_version},
        )
    old_md = row.content_md or ""
    new_md = content_md if content_md is not None else ""
    new_version = int(row.content_version or 0) + 1
    if old_md == new_md and not summary:
        # 内容无变化：仍然生成版本（用户显式保存），但 edit_log 的 ±行数为 0
        pass

    from app.core.textdiff import diff_stats, make_summary

    added, removed = diff_stats(old_md, new_md)
    change_summary = summary or make_summary(old_md, new_md)
    db.add(
        TaskVersion(
            task_id=row.id,
            version=new_version,
            content_md=new_md,
            editor_id=user.id,
            summary=(change_summary or "")[:255],
            diff_json={"added": added, "removed": removed, "summary": change_summary},
            created_at=now_utc(),
        )
    )
    row.content_md = new_md
    row.content_version = new_version
    row.updated_at = now_utc()
    log = _write_edit_log(
        db,
        row,
        user_id=user.id,
        save_type=SAVE_TYPE_MANUAL,
        old_md=old_md,
        new_md=new_md,
        ip=_client_ip_ipinfo(request),
        new_version=new_version,
        summary=change_summary,
    )
    add_activity(db, row.id, user.id, ACT_SAVE_VERSION, {"version": new_version, "summary": change_summary, "added": added, "removed": removed})
    _audit(
        db,
        user,
        "task.save_version",
        "task",
        row.id,
        after={"version": new_version, "sha256": log.new_sha256, "len": log.new_len, "added": added, "removed": removed, "summary": change_summary},
        ip=_client_ip_ipinfo(request),
    )
    db.flush()
    # 通知协作者"文档已更新"
    others = [u for u in member_ids_of(db, row.id) if u != user.id]
    if others:
        _notify(
            db,
            user_ids=others,
            title=f"任务文档已更新：{row.task_no}",
            content=f"{user.display_name} 保存了版本 v{new_version}（{change_summary or '内容变更'}）",
            biz_id=row.id,
        )
    return {"id": row.id, "content_version": new_version, "edit_log_id": log.id, "summary": change_summary, "added_lines": added, "removed_lines": removed}


def list_edit_logs(db: Session, user: CurrentUser, task_id: int, params: PageParams, save_type: str | None = None) -> dict[str, Any]:
    get_task_or_404(db, task_id, user)
    stmt = select(TaskEditLog).where(TaskEditLog.task_id == task_id)
    if save_type:
        stmt = stmt.where(TaskEditLog.save_type == save_type)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, TaskEditLog, params.sort or "-created_at", allowed={"id", "created_at"}).offset(params.offset).limit(params.limit)
    rows = list(db.execute(stmt).scalars().all())
    names = user_name_map(db, [r.user_id for r in rows])
    items = [_serialize_log(r, names, with_diff=False) for r in rows]
    return make_page(items, total, params)


def _serialize_log(log: TaskEditLog, names: dict[int, str], *, with_diff: bool) -> dict[str, Any]:
    out = {
        "id": log.id,
        "task_id": log.task_id,
        "user_id": log.user_id,
        "user_name": names.get(log.user_id) or f"#{log.user_id}",
        "save_type": log.save_type,
        "new_version": log.new_version,
        "old_sha256": log.old_sha256,
        "new_sha256": log.new_sha256,
        "old_len": log.old_len,
        "new_len": log.new_len,
        "added_lines": log.added_lines,
        "removed_lines": log.removed_lines,
        "summary": log.summary,
        "ip": _mask_ip(log.ip),
        "created_at": as_iso(log.created_at),
    }
    if with_diff:
        out["diff_text"] = log.diff_text
    return out


def _mask_ip(ip: str | None) -> str | None:
    """IP 脱敏展示：192.168.1.23 → 192.168.*.*"""
    if not ip:
        return None
    parts = ip.split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.*.*"
    return ip[:20] + "…" if len(ip) > 20 else ip


def get_edit_log(db: Session, user: CurrentUser, task_id: int, log_id: int) -> dict[str, Any]:
    get_task_or_404(db, task_id, user)
    log = db.get(TaskEditLog, log_id)
    if log is None or log.task_id != task_id:
        raise not_found("编辑记录")
    names = user_name_map(db, [log.user_id])
    return _serialize_log(log, names, with_diff=True)


# ====================================================================== 版本
def list_versions(db: Session, user: CurrentUser, task_id: int) -> list[dict[str, Any]]:
    row = get_task_or_404(db, task_id, user)
    rows = db.execute(select(TaskVersion).where(TaskVersion.task_id == task_id).order_by(TaskVersion.version.desc())).scalars().all()
    names = user_name_map(db, [r.editor_id for r in rows])
    items = [
        {
            "version": r.version,
            "editor_id": r.editor_id,
            "editor_name": names.get(r.editor_id),
            "summary": r.summary,
            "len": len(r.content_md or ""),
            "diff": r.diff_json,
            "created_at": as_iso(r.created_at),
            "is_current": r.version == row.content_version,
        }
        for r in rows
    ]
    if not items:  # 兼容：未保存版本时把当前正文当 v0 展示
        items.append(
            {
                "version": row.content_version or 0,
                "editor_id": row.created_by,
                "editor_name": None,
                "summary": "当前内容（尚未保存版本）",
                "len": len(row.content_md or ""),
                "diff": None,
                "created_at": as_iso(row.updated_at),
                "is_current": True,
            }
        )
    return items


def create_version(db: Session, user: CurrentUser, task_id: int, summary: str | None, request: Any | None = None) -> dict[str, Any]:
    """显式保存版本：以当前正文快照为新版本（需持有编辑锁时由前端一并调用 PUT /tasks/{id}）。"""
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    new_version = int(row.content_version or 0) + 1
    db.add(
        TaskVersion(
            task_id=row.id,
            version=new_version,
            content_md=row.content_md or "",
            editor_id=user.id,
            summary=(summary or "快照")[:255],
            diff_json={"added": 0, "removed": 0, "summary": summary or "快照"},
            created_at=now_utc(),
        )
    )
    row.content_version = new_version
    row.updated_at = now_utc()
    _write_edit_log(
        db, row, user_id=user.id, save_type=SAVE_TYPE_MANUAL, old_md=row.content_md or "", new_md=row.content_md or "",
        ip=_client_ip_ipinfo(request), new_version=new_version, summary=summary or "保存版本快照",
    )
    add_activity(db, row.id, user.id, ACT_SAVE_VERSION, {"version": new_version, "summary": summary})
    _audit(db, user, "task.save_version", "task", row.id, after={"version": new_version})
    db.flush()
    return {"version": new_version}


def _get_version(db: Session, task_id: int, version: int) -> TaskVersion:
    row = db.execute(select(TaskVersion).where(TaskVersion.task_id == task_id, TaskVersion.version == version)).scalars().first()
    if row is None:
        raise not_found(f"版本 v{version}")
    return row


def diff_versions(db: Session, user: CurrentUser, task_id: int, v1: int, v2: int) -> dict[str, Any]:
    from app.core.textdiff import diff_stats, unified_diff

    get_task_or_404(db, task_id, user)
    left = _get_version(db, task_id, v1)
    right = _get_version(db, task_id, v2)
    added, removed = diff_stats(left.content_md or "", right.content_md or "")
    return {
        "task_id": task_id,
        "from_version": v1,
        "to_version": v2,
        "added_lines": added,
        "removed_lines": removed,
        "diff_text": unified_diff(left.content_md or "", right.content_md or ""),
        "left": {"version": v1, "summary": left.summary, "created_at": as_iso(left.created_at), "len": len(left.content_md or "")},
        "right": {"version": v2, "summary": right.summary, "created_at": as_iso(right.created_at), "len": len(right.content_md or "")},
        "left_content": left.content_md or "",
        "right_content": right.content_md or "",
    }


def log_diff(db: Session, user: CurrentUser, task_id: int, log_id: int) -> dict[str, Any]:
    log = get_edit_log(db, user, task_id, log_id)
    return {"log_id": log_id, "save_type": log["save_type"], "diff_text": log.get("diff_text"), "added_lines": log["added_lines"], "removed_lines": log["removed_lines"]}


def restore_version(db: Session, user: CurrentUser, task_id: int, version: int, *, lock_token: str | None, request: Any | None = None) -> dict[str, Any]:
    """恢复到某版本：生成**新版本**（不删除历史），写 edit_log(save_type=restore)。"""
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    _verify_lock(db, user, task_id, lock_token)
    old = _get_version(db, task_id, version)
    old_md = row.content_md or ""
    new_md = old.content_md or ""
    new_version = int(row.content_version or 0) + 1
    from app.core.textdiff import diff_stats

    added, removed = diff_stats(old_md, new_md)
    summary = f"恢复至 v{version}"
    db.add(
        TaskVersion(
            task_id=row.id,
            version=new_version,
            content_md=new_md,
            editor_id=user.id,
            summary=summary,
            diff_json={"added": added, "removed": removed, "restored_from": version},
            created_at=now_utc(),
        )
    )
    row.content_md = new_md
    row.content_version = new_version
    row.updated_at = now_utc()
    log = _write_edit_log(
        db, row, user_id=user.id, save_type=SAVE_TYPE_RESTORE, old_md=old_md, new_md=new_md,
        ip=_client_ip_ipinfo(request), new_version=new_version, summary=summary,
    )
    add_activity(db, row.id, user.id, ACT_RESTORE, {"from_version": version, "new_version": new_version})
    _audit(db, user, "task.restore_version", "task", row.id, after={"restored_from": version, "new_version": new_version, "sha256": log.new_sha256})
    db.flush()
    return {"content_version": new_version, "restored_from": version, "edit_log_id": log.id, "added_lines": added, "removed_lines": removed}


# ====================================================================== 状态机
def change_status(db: Session, user: CurrentUser, task_id: int, status: str, note: str | None = None, request: Any | None = None) -> dict[str, Any]:
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    if status not in TASK_STATUSES:
        raise validation_error(f"非法状态：{status}")
    if status == row.status:
        return {"status": row.status, "changed": False}
    allowed = TRANSITIONS.get(row.status, [])
    if status not in allowed:
        raise conflict("INVALID_TRANSITION", f"不允许从 {row.status} 流转到 {status}", {"from": row.status, "to": status, "allowed": allowed})

    if status == TASK_STATUS_RESOLVED:
        note = (note or "").strip()
        if not note:
            raise validation_error("标记为已解决必须填写处理结果（note）")
        from app.core.timeutil import to_local

        when = to_local(now_utc()).strftime("%Y-%m-%d %H:%M")
        old_md = row.content_md or ""
        new_md = tpl.append_to_result_section(old_md, note, when=when)
        if new_md != old_md:
            row.content_md = new_md
            _write_edit_log(db, row, user_id=user.id, save_type=SAVE_TYPE_MANUAL, old_md=old_md, new_md=new_md,
                            ip=_client_ip_ipinfo(request), summary="【状态流转】结果章节追加处理结论")

    old_status = row.status
    row.status = status
    row.updated_at = now_utc()
    if status == TASK_STATUS_RESOLVED:
        row.resolved_at = now_utc()
    elif status == TASK_STATUS_CLOSED:
        row.closed_at = now_utc()
    elif status in (TASK_STATUS_OPEN, TASK_STATUS_IN_PROGRESS):
        row.closed_at = None
        if status == TASK_STATUS_IN_PROGRESS:
            row.resolved_at = None

    add_activity(db, row.id, user.id, ACT_STATUS, {"from": old_status, "to": status, "note": note})
    _audit(db, user, "task.status", "task", row.id, after={"from": old_status, "to": status, "note": (note or "")[:200]})
    db.flush()
    targets = {row.owner_id, row.created_by, *member_ids_of(db, row.id)} - {user.id}
    if targets:
        _notify(db, user_ids=list(targets), title=f"任务状态变更：{row.task_no}", content=f"{user.display_name} 将任务状态由 {old_status} 改为 {status}", biz_id=row.id)
    if status == TASK_STATUS_RESOLVED:
        _auto_resolve_alerts(db, row)
    return {"status": row.status, "changed": True, "resolved_at": as_iso(row.resolved_at), "closed_at": as_iso(row.closed_at)}


def _auto_resolve_alerts(db: Session, row: Task) -> None:
    """任务 resolved → 关联预警可选自动 resolved（调用 backend-2 service，缺失则跳过）。"""
    try:
        from app.modules.alert import service as alert_service
    except ImportError:
        return
    fn = getattr(alert_service, "auto_resolve_by_task", None)
    if fn is None:
        return
    try:
        fn(db, task_id=row.id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("auto resolve alert failed: %s", exc)


# ====================================================================== 成员
def list_members(db: Session, user: CurrentUser, task_id: int) -> list[dict[str, Any]]:
    get_task_or_404(db, task_id, user)
    rows = db.execute(select(TaskMember).where(TaskMember.task_id == task_id)).scalars().all()
    names = user_name_map(db, [r.user_id for r in rows])
    return [
        {"id": r.user_id, "user_id": r.user_id, "name": names.get(r.user_id) or f"#{r.user_id}", "role": r.role, "joined_at": as_iso(r.joined_at)}
        for r in rows
    ]


def add_members(db: Session, user: CurrentUser, task_id: int, user_ids: list[int]) -> list[dict[str, Any]]:
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    if not user_ids:
        raise validation_error("user_ids 不能为空")
    added = _insert_members(db, row.id, user_ids, role=MEMBER_ROLE_COLLABORATOR)
    add_activity(db, row.id, user.id, ACT_MEMBER, {"action": "add", "user_ids": list(user_ids)})
    _audit(db, user, "task.member_add", "task", row.id, after={"user_ids": list(user_ids)})
    if added:
        _notify(db, user_ids=user_ids, title=f"你被加入任务：{row.task_no}", content=f"{user.display_name} 邀请你协作任务「{row.title}」", biz_id=row.id)
    db.flush()
    return list_members(db, user, task_id)


def remove_member(db: Session, user: CurrentUser, task_id: int, member_user_id: int) -> list[dict[str, Any]]:
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    if member_user_id == row.owner_id:
        raise conflict("OWNER_REQUIRED", "不能移除主责人，请先变更负责人")
    db.execute(delete(TaskMember).where(TaskMember.task_id == task_id, TaskMember.user_id == member_user_id))
    add_activity(db, row.id, user.id, ACT_MEMBER, {"action": "remove", "user_id": member_user_id})
    _audit(db, user, "task.member_remove", "task", row.id, after={"user_id": member_user_id})
    db.flush()
    return list_members(db, user, task_id)


# ====================================================================== 预警 → 任务（backend-2 调用入口）
def create_task_from_alert(
    db: Session,
    alert: Any,
    user: CurrentUser | None = None,
    *,
    template_code: str | None = None,
    priority: str | None = None,
    collaborator_ids: list[int] | None = None,
    due_at: datetime | None = None,
    title: str | None = None,
    ai_generate: bool = False,
    source: str = "alert",
) -> Task:
    """**预警转任务**：供 backend-2 的 `POST /alerts/{id}/to-task` 调用（docs/10 §7、§11.1）。

    约定（backend-2 只需按这个签名调用，不需要了解任务模块内部）::

        from app.modules.task.service import create_task_from_alert
        task = create_task_from_alert(
            db, alert, current_user,          # alert: alert.models.Alert 实例
            template_code="inspect_handling", # 可选，默认按预警类别推断
            priority="P2",                    # 可选，默认按预警级别映射
            collaborator_ids=[12, 15],        # 可选
            due_at=None,                      # 可选，aware/naive UTC 均可（内部统一转 UTC）
            ai_generate=True,                 # 可选：建单后调用方再补 AI（本函数**不发网络请求**）
        )
        db.commit()                           # 事务边界由调用方控制（本函数只 flush）

    行为：
    - 标题默认取 `alert.title`，主责人默认 `alert.owner_id / assignee_id`（都没有则用 `user.id`）；
    - 正文由**模板渲染**生成（即使 AI 不可用也一定有初稿），`from_alert_id=alert.id`；
    - 同时写 `task_alert` 关联、活动流、审计，并回调 backend-2 的 `mark_task_created`（存在则调用）；
    - 幂等：若该预警已转过任务（`task_alert` 已有记录且任务未关闭），直接返回已有任务。
    - **不**发起 AI 调用；需要 AI 初稿时调用方在事务内 `await ai_service.generate_task_draft(...)`
      并写回 `task.content_md`（参考 `app.modules.task.router.create_task` 的实现）。
    """
    alert_id = int(getattr(alert, "id", 0) or 0)
    if not alert_id:
        raise validation_error("alert.id 不能为空")

    existing = _task_of_alert(db, alert_id)
    if existing is not None and existing.status != TASK_STATUS_CLOSED:
        return existing

    category = _alert_category_of(alert)
    code = template_code or tpl.TEMPLATE_FOR_ALERT_CATEGORY.get(category, tpl.DEFAULT_TEMPLATE_CODE)
    if code not in tpl.TEMPLATE_BY_CODE:
        code = tpl.DEFAULT_TEMPLATE_CODE
    prio = priority or _alert_severity_priority(alert)
    # alert 模型的负责人字段是 assignee_id（docs/04）；这里兼容 owner_id 命名
    owner_id = getattr(alert, "owner_id", None) or getattr(alert, "assignee_id", None) or (user.id if user else None)
    if user is None:
        user = _system_user(owner_id)
        if not owner_id:
            raise validation_error("预警未指定处理人，且调用方未传 current_user，无法确定任务主责人")

    task = create_task(
        db,
        user,
        title=title or getattr(alert, "title", None) or f"预警 {alert_id} 处置",
        priority=prio,
        template_code=code,
        resource_id=getattr(alert, "resource_id", None),
        owner_id=owner_id,
        collaborator_ids=collaborator_ids or [],
        due_at=_parse_dt(due_at) if isinstance(due_at, str) else due_at,
        category="incident",
        source=source,
        from_alert_id=alert_id,
        description=getattr(alert, "message", None),
        status=TASK_STATUS_OPEN,
    )
    add_activity(
        db,
        task.id,
        user.id,
        "from_alert",
        {
            "alert_id": alert_id,
            "alert_no": getattr(alert, "alert_no", None),
            "category": category,
            "severity": getattr(alert, "severity", None),
        },
    )
    db.flush()
    return task


def _task_of_alert(db: Session, alert_id: int) -> Task | None:
    task_id = db.execute(select(TaskAlert.task_id).where(TaskAlert.alert_id == alert_id).order_by(TaskAlert.task_id.desc())).scalars().first()
    if task_id is None:
        return None
    return db.get(Task, task_id)


def _alert_category_of(alert: Any) -> str:
    value = getattr(alert, "category", None) or getattr(alert, "rule_type", None) or ""
    if isinstance(value, str):
        return value.upper()
    return str(value)


def _alert_severity_priority(alert: Any) -> str:
    sev = getattr(alert, "severity", None)
    if isinstance(sev, str) and sev.upper() in PRIORITIES:
        return sev.upper()
    return "P2"


def _system_user(owner_id: int | None) -> CurrentUser:
    """无登录用户时（worker 建单）构造一个"系统"身份；`owner_id` 为空时退化为 0。"""
    return CurrentUser(
        id=int(owner_id or 0),
        username="system",
        display_name="系统",
        org_id=None,
        is_admin=True,
        roles=[],
        permissions={"*"},
        data_scope="ALL",
    )


# ====================================================================== 评论 / 活动
def list_comments(db: Session, user: CurrentUser, task_id: int, params: PageParams) -> dict[str, Any]:
    get_task_or_404(db, task_id, user)
    stmt = select(TaskComment).where(TaskComment.task_id == task_id)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, TaskComment, params.sort or "created_at", allowed={"id", "created_at"}).offset(params.offset).limit(params.limit)
    rows = list(db.execute(stmt).scalars().all())
    names = user_name_map(db, [r.user_id for r in rows])
    return make_page(
        [
            {
                "id": r.id,
                "task_id": r.task_id,
                "user_id": r.user_id,
                "user_name": names.get(r.user_id) or f"#{r.user_id}",
                "content": r.content,
                "parent_id": r.parent_id,
                "created_at": as_iso(r.created_at),
            }
            for r in rows
        ],
        total,
        params,
    )


def add_comment(db: Session, user: CurrentUser, task_id: int, content: str, parent_id: int | None = None) -> dict[str, Any]:
    row = get_task_or_404(db, task_id, user)
    content = (content or "").strip()
    if not content:
        raise validation_error("评论内容不能为空")
    comment = TaskComment(task_id=task_id, user_id=user.id, content=content[:5000], parent_id=parent_id, created_at=now_utc())
    db.add(comment)
    db.flush()
    add_activity(db, row.id, user.id, ACT_COMMENT, {"comment_id": comment.id, "excerpt": content[:60]})
    db.flush()
    # @成员 通知
    mentioned = _parse_mentions(db, content)
    targets = set(mentioned) | (member_ids_of(db, row.id) - {user.id})
    if targets:
        _notify(db, user_ids=list(targets), title=f"任务评论：{row.task_no}", content=f"{user.display_name}：{content[:80]}", biz_id=row.id)
    return {
        "id": comment.id,
        "task_id": task_id,
        "user_id": user.id,
        "user_name": user.display_name,
        "content": comment.content,
        "parent_id": parent_id,
        "created_at": as_iso(comment.created_at),
    }


def delete_comment(db: Session, user: CurrentUser, task_id: int, comment_id: int) -> dict[str, Any]:
    """删除评论（前端「评论」页签的删除按钮）。

    口径：评论作者本人可删；任务管理员 / 主责人 / 创建人可删（协同治理）。
    """
    row = get_task_or_404(db, task_id, user)
    comment = db.get(TaskComment, comment_id)
    if comment is None or comment.task_id != task_id:
        raise not_found("评论")
    may_manage = user.is_admin or row.owner_id == user.id or row.created_by == user.id
    if comment.user_id != user.id and not may_manage:
        raise forbidden("只能删除自己的评论")
    db.delete(comment)
    db.flush()
    add_activity(db, row.id, user.id, ACT_COMMENT, {"deleted_comment_id": comment_id})
    db.flush()
    return {"ok": True, "id": comment_id}


def _parse_mentions(db: Session, content: str) -> set[int]:
    """解析 `@张三 李四` 形式的提及（按显示名匹配）。"""
    import re

    found: set[int] = set()
    try:
        from app.modules.user.models import SysUser
    except ImportError:  # pragma: no cover
        return found
    for m in re.finditer(r"@([\u4e00-\u9fa5A-Za-z0-9_\-]{2,20})", content or ""):
        name = m.group(1)
        uid = db.execute(select(SysUser.id).where(SysUser.display_name == name).limit(1)).scalar()
        if uid:
            found.add(int(uid))
    return found


def add_activity(db: Session, task_id: int, user_id: int | None, action: str, detail: dict | None = None) -> TaskActivity:
    act = TaskActivity(task_id=task_id, user_id=user_id, action=action, detail=detail or {}, created_at=now_utc())
    db.add(act)
    db.flush()
    return act


def list_activity(db: Session, task_id: int, *, params: PageParams | None = None, limit: int = 50) -> dict[str, Any]:
    stmt = select(TaskActivity).where(TaskActivity.task_id == task_id)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    if params is not None:
        stmt = stmt.offset(params.offset).limit(params.limit)
        page_params = params
    else:
        stmt = stmt.limit(limit)
        page_params = PageParams(page=1, page_size=limit, sort="created_at")
    rows = list(db.execute(stmt.order_by(TaskActivity.created_at.desc(), TaskActivity.id.desc())).scalars().all())
    names = user_name_map(db, [r.user_id for r in rows])
    items = [
        {
            "id": r.id,
            "user_id": r.user_id,
            "user_name": names.get(r.user_id) if r.user_id else "系统",
            "action": r.action,
            "detail": r.detail,
            "created_at": as_iso(r.created_at),
        }
        for r in rows
    ]
    return make_page(items, total, page_params)


# ====================================================================== 分享
def create_share(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    expire_hours: int | None = None,
    passcode: str | None = None,
    mask_sensitive: bool = True,
    watermark: bool = True,
    allow_download: bool = False,
    include_comments: bool = False,
    max_views: int | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    from app.core.security import hash_password, new_share_token

    row = get_task_or_404(db, task_id, user)
    if not user.has("task:share") and not user.is_admin:
        raise forbidden("缺少权限：task:share")
    if expire_hours is None:
        expire_hours = int(settings.SHARE_DEFAULT_EXPIRE_HOURS or 168)
    expire_hours = int(expire_hours)
    if expire_hours < 0:
        raise validation_error("有效期不能为负")
    expire_at = (now_utc() + timedelta(hours=expire_hours)) if expire_hours > 0 else None
    token, token_hash = new_share_token()
    share = TaskShare(
        task_id=task_id,
        token_hash=token_hash,
        token_prefix=token[:8],
        passcode_hash=hash_password(passcode) if passcode else None,
        include_comments=bool(include_comments),
        mask_sensitive=bool(mask_sensitive),
        watermark=bool(watermark),
        allow_download=bool(allow_download),
        expire_at=expire_at,
        max_views=max_views,
        view_count=0,
        visit_log=True,
        created_by=user.id,
        created_at=now_utc(),
    )
    db.add(share)
    db.flush()
    add_activity(db, task_id, user.id, ACT_SHARE, {"share_id": share.id, "expire_at": as_iso(expire_at), "passcode": bool(passcode)})
    _audit(db, user, "task.share", "task", task_id, after={"share_id": share.id, "expire_at": as_iso(expire_at), "mask": mask_sensitive})
    db.flush()
    base = (base_url or settings.APP_BASE_URL or "").rstrip("/")
    return {
        "id": share.id,
        "token": token,
        # 前端使用 hash 路由：/s/{token} 对应 `#/s/{token}`（Nginx 无需 try_files 也能直接打开）
        "url": f"{base}/#/s/{token}",
        "token_prefix": share.token_prefix,
        "expire_at": as_iso(share.expire_at),
        "view_count": 0,
        "has_passcode": bool(passcode),
        "mask_sensitive": share.mask_sensitive,
        "watermark": share.watermark,
        "allow_download": share.allow_download,
        "created_at": as_iso(share.created_at),
    }


def list_shares(db: Session, user: CurrentUser, task_id: int) -> list[dict[str, Any]]:
    get_task_or_404(db, task_id, user)
    rows = db.execute(select(TaskShare).where(TaskShare.task_id == task_id).order_by(TaskShare.created_at.desc())).scalars().all()
    names = user_name_map(db, [r.created_by for r in rows])
    now = now_utc()
    return [
        {
            "id": r.id,
            "token_prefix": r.token_prefix,
            "url": None,  # 明文 token 只在创建时返回一次
            "has_passcode": bool(r.passcode_hash),
            "mask_sensitive": bool(r.mask_sensitive),
            "watermark": bool(r.watermark),
            "allow_download": bool(r.allow_download),
            "include_comments": bool(r.include_comments),
            "expire_at": as_iso(r.expire_at),
            "view_count": r.view_count,
            "max_views": r.max_views,
            "created_by": r.created_by,
            "created_by_name": names.get(r.created_by),
            "created_at": as_iso(r.created_at),
            "revoked_at": as_iso(r.revoked_at),
            "status": "revoked"
            if r.revoked_at
            else ("expired" if (r.expire_at and r.expire_at <= now) else "active"),
        }
        for r in rows
    ]


def revoke_share(db: Session, user: CurrentUser, share_id: int) -> dict[str, Any]:
    share = db.get(TaskShare, share_id)
    if share is None:
        raise not_found("分享链接")
    row = db.get(Task, share.task_id)
    if row is None:
        raise not_found("任务")
    if share.created_by != user.id and row.owner_id != user.id and not user.is_admin:
        raise forbidden("只能撤销自己创建或管理范围内的分享链接")
    if share.revoked_at is None:
        share.revoked_at = now_utc()
        db.flush()
        add_activity(db, share.task_id, user.id, ACT_SHARE, {"action": "revoke", "share_id": share_id})
        _audit(db, user, "task.share_revoke", "task", share.task_id, after={"share_id": share_id})
        db.flush()
    return {"ok": True, "id": share_id, "revoked_at": as_iso(share.revoked_at)}


# ------------------------------------------------------------------ 免登录访问
PASSCODE_RATE_LIMIT = 5  # 次 / 分钟（docs/07 §6.2）
PASSCODE_WINDOW_SEC = 60


def _find_share(db: Session, token: str) -> TaskShare:
    from app.core.security import sha256_text

    if not token:
        raise AppError("SHARE_NOT_FOUND", "分享链接不存在", 404)
    share = db.execute(select(TaskShare).where(TaskShare.token_hash == sha256_text(token))).scalars().first()
    if share is None:
        raise AppError("SHARE_NOT_FOUND", "分享链接不存在或已失效", 404)
    return share


def _assert_share_alive(share: TaskShare) -> None:
    now = now_utc()
    if share.revoked_at is not None:
        raise AppError("SHARE_EXPIRED", "分享链接已被撤销", 410, {"reason": "revoked"})
    if share.expire_at is not None and share.expire_at <= now:
        raise AppError("SHARE_EXPIRED", "分享链接已过期", 410, {"reason": "expired", "expire_at": as_iso(share.expire_at)})
    if share.max_views is not None and share.view_count >= share.max_views:
        raise AppError("SHARE_EXPIRED", "分享链接访问次数已达上限", 410, {"reason": "max_views"})


def public_share_view(
    db: Session,
    token: str,
    *,
    passcode: str | None = None,
    increase_view: bool = True,
    visitor_ip: str | None = None,
    verify_only: bool = False,
) -> dict[str, Any]:
    """免登录查看分享内容。口令校验（限速 5 次/分钟）→ 脱敏 → Markdown 渲染。"""
    from app.core.cache import incr_window
    from app.core.security import verify_password
    from app.modules.task.markdown_render import mask_sensitive_text, render_markdown

    share = _find_share(db, token)
    _assert_share_alive(share)
    if share.passcode_hash:
        if not passcode:
            raise AppError("PASSCODE_REQUIRED", "该分享需要访问口令", 401, {"has_passcode": True})
        bucket = f"share:pass:{share.id}:{visitor_ip or '-'}"
        count = incr_window(bucket, PASSCODE_WINDOW_SEC)
        if count > PASSCODE_RATE_LIMIT:
            raise AppError("RATE_LIMITED", "口令尝试过于频繁，请稍后再试", 429, {"retry_after": PASSCODE_WINDOW_SEC})
        if not verify_password(passcode, share.passcode_hash):
            raise AppError("PASSCODE_INVALID", "访问口令不正确", 403, {"remain": max(PASSCODE_RATE_LIMIT - count, 0)})

    task = db.get(Task, share.task_id)
    if task is None:
        raise AppError("SHARE_EXPIRED", "关联任务已不存在", 410)

    if increase_view:
        share.view_count = int(share.view_count or 0) + 1
        db.flush()

    source = task.content_md or ""
    html = render_markdown(source, mask=bool(share.mask_sensitive))
    if share.mask_sensitive:
        # 标题/元信息也脱敏
        title = mask_sensitive_text(task.title)
    else:
        title = task.title

    names = user_name_map(db, [task.owner_id, share.created_by])
    data = {
        "task_no": task.task_no,
        "title": title,
        "status": task.status,
        "priority": task.priority,
        "category": task.category,
        "owner_name": names.get(task.owner_id),
        "created_by_name": names.get(share.created_by),
        "created_at": as_iso(task.created_at),
        "updated_at": as_iso(task.updated_at),
        "expire_at": as_iso(share.expire_at),
        "content_version": task.content_version,
        "content_html": html,
        "watermark": bool(share.watermark),
        "watermark_text": "内部资料 · 请勿外传",
        "mask_sensitive": bool(share.mask_sensitive),
        "allow_download": bool(share.allow_download),
        "include_comments": bool(share.include_comments),
        "view_count": share.view_count,
        "notice": "内网链接，请勿外传",
    }
    if verify_only:
        data["ok"] = True
    if share.include_comments:
        data["comments"] = _public_comments(db, task.id)
    if share.allow_download:
        data["download_md"] = task.content_md or ""
    return data


def _public_comments(db: Session, task_id: int) -> list[dict[str, Any]]:
    rows = db.execute(select(TaskComment).where(TaskComment.task_id == task_id).order_by(TaskComment.created_at.asc()).limit(100)).scalars().all()
    names = user_name_map(db, [r.user_id for r in rows])
    return [
        {"id": r.id, "user_name": names.get(r.user_id), "content": r.content, "created_at": as_iso(r.created_at)}
        for r in rows
    ]


# ====================================================================== 模板 CRUD
def list_templates(db: Session, include_disabled: bool = False) -> list[dict[str, Any]]:
    try:
        rows = db.execute(select(TaskTemplate).order_by(TaskTemplate.sort.asc(), TaskTemplate.id.asc())).scalars().all()
    except Exception:  # noqa: BLE001 - 表不存在时退回内置模板
        rows = []
    if not rows:
        return [
            {
                "code": t["code"],
                "name": t["name"],
                "variables": t["variables_json"],
                "is_system": True,
                "enabled": True,
                "content_md": (None if include_disabled else None),
            }
            for t in tpl.BUILTIN_TEMPLATES
        ]
    items = []
    for r in rows:
        if not include_disabled and not r.enabled:
            continue
        items.append(
            {
                "code": r.code,
                "name": r.name,
                "variables": r.variables_json or [],
                "is_system": bool(r.is_system),
                "enabled": bool(r.enabled),
                "updated_at": as_iso(r.updated_at),
            }
        )
    return items


def get_template(db: Session, code: str, *, with_content: bool = True) -> dict[str, Any]:
    try:
        row = db.execute(select(TaskTemplate).where(TaskTemplate.code == code)).scalars().first()
    except Exception:  # noqa: BLE001
        row = None
    if row is None:
        builtin = tpl.TEMPLATE_BY_CODE.get(code)
        if builtin is None:
            raise not_found("任务模板")
        return {
            "code": builtin["code"],
            "name": builtin["name"],
            "content_md": builtin["content_md"] if with_content else None,
            "variables": builtin["variables_json"],
            "is_system": True,
            "enabled": True,
        }
    return {
        "code": row.code,
        "name": row.name,
        "content_md": row.content_md if with_content else None,
        "variables": row.variables_json or [],
        "is_system": bool(row.is_system),
        "enabled": bool(row.enabled),
        "updated_at": as_iso(row.updated_at),
    }


def upsert_template(db: Session, user: CurrentUser, code: str, *, name: str | None, content_md: str | None, enabled: bool | None) -> dict[str, Any]:
    row = db.execute(select(TaskTemplate).where(TaskTemplate.code == code)).scalars().first()
    if row is None:
        builtin = tpl.TEMPLATE_BY_CODE.get(code)
        if builtin is None:
            raise not_found("任务模板")
        row = TaskTemplate(
            code=code,
            name=name or builtin["name"],
            content_md=content_md if content_md is not None else builtin["content_md"],
            variables_json=builtin["variables_json"],
            is_system=True,
            sort=builtin["sort"],
            enabled=True if enabled is None else enabled,
        )
        db.add(row)
    else:
        if name is not None:
            row.name = name
        if content_md is not None:
            if "{{" not in content_md and "{%" not in content_md:
                logger.info("task template %s updated without jinja variables", code)
            row.content_md = content_md
        if enabled is not None:
            row.enabled = enabled
    db.flush()
    _audit(db, user, "task_template.update", "task_template", code, after={"name": row.name, "enabled": bool(row.enabled)})
    db.flush()
    return get_template(db, code)


__all__ = [
    "TRANSITIONS",
    "acquire_lock",
    "create_task_from_alert",
    "add_comment",
    "add_members",
    "autosave",
    "change_status",
    "create_share",
    "create_task",
    "create_version",
    "diff_versions",
    "get_edit_log",
    "get_task",
    "heartbeat_lock",
    "list_edit_logs",
    "list_tasks",
    "list_versions",
    "public_share_view",
    "release_lock",
    "request_lock",
    "restore_version",
    "revoke_share",
    "save_version",
    "scope_clause",
]
