"""运维任务路由（docs/10 §8）：`/api/v1/tasks*`、`/shares/{id}`、`/task-templates`、`/public/shares/*`。

router 只做参数校验/鉴权；业务在 `service.py`，AI 在 `app.modules.ai.service`。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, get_current_user, require_admin, require_perm
from app.core.timeutil import to_utc
from app.db.session import get_db
from app.modules.task import service
from app.modules.task.schemas import (
    AiGenerateIn,
    AiPolishIn,
    AiSummaryIn,
    AutosaveIn,
    ImageTaskCreateIn,
    ImageTaskRecognizeIn,
    CommentIn,
    LockHeartbeatIn,
    MembersIn,
    RestoreIn,
    ShareCreateIn,
    ShareVerifyIn,
    StatusIn,
    TaskCreateIn,
    TaskMetaIn,
    TaskUpdateIn,
    TemplateUpdateIn,
    VersionCreateIn,
)

router = APIRouter()


def _client_ip(request: Request) -> str | None:
    return service._client_ip_ipinfo(request)  # noqa: SLF001 - 同模块复用


def _aware(dt: datetime | None) -> datetime | None:
    return to_utc(dt) if dt is not None else None


# ====================================================================== 列表 / 创建
@router.get("/tasks")
def list_tasks(
    status: str | None = Query(default=None, description="可逗号分隔：open,in_progress"),
    priority: str | None = None,
    owner_id: int | None = None,
    member: bool | None = Query(default=None, description="我参与的任务"),
    mine: bool | None = Query(default=None, description="我负责或参与的任务"),
    project_id: int | None = None,
    resource_id: int | None = None,
    keyword: str | None = None,
    category: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-updated_at",
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    params = parse_page(page, page_size, sort)
    return service.list_tasks(
        db,
        current,
        params=params,
        status=status,
        priority=priority,
        owner_id=owner_id,
        member=member,
        mine=mine,
        project_id=project_id,
        resource_id=resource_id,
        keyword=keyword,
        category=category,
    )


@router.post("/tasks", status_code=201)
async def create_task(
    payload: TaskCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:create")),
):
    row = service.create_task(
        db,
        current,
        title=payload.title or "",
        priority=payload.priority,
        template_code=payload.template_code,
        resource_id=payload.resource_id,
        project_id=payload.project_id,
        owner_id=payload.owner_id,
        collaborator_ids=payload.collaborator_ids,
        due_at=_aware(payload.due_at),
        category=payload.category,
        source="alert" if payload.from_alert_id else payload.source,
        from_alert_id=payload.from_alert_id,
        description=payload.description,
        status=payload.status,
        content_md=payload.content_md,
        ai_generate=payload.ai_generate,
    )

    ai_result: dict[str, Any] | None = None
    if payload.ai_generate:
        from app.modules.ai import service as ai_service

        ai_result = await ai_service.generate_task_draft(
            db, row, template_code=row.template_code, user_id=current.id
        )
        old_md = row.content_md or ""
        new_md = ai_result["content_md"]
        if new_md and new_md != old_md:
            row.content_md = new_md
            row.ai_generated = not ai_result["degraded"]
            row.ai_model = ai_result.get("model")
            service._write_edit_log(  # noqa: SLF001
                db,
                row,
                user_id=current.id,
                save_type="ai_generate",
                old_md=old_md,
                new_md=new_md,
                ip=_client_ip(None),
                summary="AI 生成初稿" if not ai_result["degraded"] else "AI 不可用，使用模板生成初稿",
            )
            service.add_activity(db, row.id, current.id, "ai_generate", {"degraded": ai_result["degraded"], "model": ai_result.get("model")})
            db.flush()
    db.commit()
    db.refresh(row)
    out = service.serialize_detail(db, row, current)
    out["ai"] = ai_result
    return out


# ====================================================================== 图片识别建任务
@router.post("/tasks/recognize-image")
async def recognize_image_task(
    payload: ImageTaskRecognizeIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:create")),
):
    """识别图片（聊天记录/报错截图/监控截图）→ 结构化任务信息（**不落库**）。"""
    from app.modules.ai import image_recognize

    result = await image_recognize.recognize(
        db, file_ids=payload.file_ids, user_id=current.id, hint=payload.hint
    )
    db.commit()
    return result


@router.post("/tasks/from-image", status_code=201)
async def create_task_from_image(
    payload: ImageTaskCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:create")),
):
    """用识别结果（表单可人工修正）创建任务；图片挂到任务并追加到正文。"""
    info = dict(payload.info or {})
    ai_result: dict[str, Any] | None = None
    if payload.ai_polish:
        from app.modules.ai import service as ai_service

        ai_result = await ai_service.generate_task_from_image(
            db, info=info, title=payload.title, user_id=current.id
        )
        info["content_md"] = ai_result["content_md"]
        if ai_result.get("summary"):
            info.setdefault("detail", info.get("detail") or "")
    row = service.create_task_from_recognized(
        db,
        current,
        title=(ai_result or {}).get("title") or payload.title,
        info=info,
        file_ids=payload.file_ids,
        priority=payload.priority or (ai_result or {}).get("priority"),
        template_code=payload.template_code,
        resource_id=payload.resource_id,
        project_id=payload.project_id,
        collaborator_ids=payload.collaborator_ids,
        due_at=_aware(payload.due_at),
    )
    db.commit()
    db.refresh(row)
    out = service.serialize_detail(db, row, current)
    out["ai"] = ai_result
    return out


# ====================================================================== 详情 / 保存
@router.get("/tasks/{task_id}")
def get_task(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    return service.get_task(db, current, task_id)


@router.put("/tasks/{task_id}")
def save_version(
    task_id: int,
    payload: TaskUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.save_version(
        db,
        current,
        task_id,
        content_md=payload.content_md,
        lock_token=payload.lock_token,
        base_version=payload.base_version,
        summary=payload.summary,
        request=request,
    )
    db.commit()
    return out


@router.patch("/tasks/{task_id}")
def update_task_meta(
    task_id: int,
    payload: TaskMetaIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    row = service.update_task_meta(db, current, task_id, payload.model_dump(exclude_unset=True))
    db.commit()
    db.refresh(row)
    return service.serialize_detail(db, row, current)


@router.put("/tasks/{task_id}/autosave")
def autosave(
    task_id: int,
    payload: AutosaveIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.autosave(db, current, task_id, content_md=payload.content_md, lock_token=payload.lock_token, request=request)
    db.commit()
    return out


# ====================================================================== 编辑锁
@router.post("/tasks/{task_id}/lock")
def acquire_lock(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    out = service.acquire_lock(db, current, task_id)
    db.commit()
    return out


@router.post("/tasks/{task_id}/lock/heartbeat")
def heartbeat_lock(
    task_id: int,
    payload: LockHeartbeatIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.heartbeat_lock(db, current, task_id, payload.lock_token)
    db.commit()
    return out


@router.delete("/tasks/{task_id}/lock")
def release_lock(
    task_id: int,
    lock_token: str | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.release_lock(db, current, task_id, lock_token)
    db.commit()
    return out


@router.post("/tasks/{task_id}/lock/request")
def request_lock(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    out = service.request_lock(db, current, task_id)
    db.commit()
    return out


# ====================================================================== 版本
@router.get("/tasks/{task_id}/versions")
def list_versions(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    return service.list_versions(db, current, task_id)


@router.post("/tasks/{task_id}/versions")
def create_version(
    task_id: int,
    request: Request,
    payload: VersionCreateIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.create_version(db, current, task_id, (payload.summary if payload else None), request=request)
    db.commit()
    return out


@router.get("/tasks/{task_id}/versions/{v1}/diff/{v2}")
def diff_versions(task_id: int, v1: int, v2: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    return service.diff_versions(db, current, task_id, v1, v2)


@router.post("/tasks/{task_id}/versions/{version}/restore")
def restore_version(
    task_id: int,
    version: int,
    request: Request,
    payload: RestoreIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.restore_version(db, current, task_id, version, lock_token=(payload.lock_token if payload else None), request=request)
    db.commit()
    return out


# ====================================================================== 编辑记录
@router.get("/tasks/{task_id}/edit-logs")
def list_edit_logs(
    task_id: int,
    save_type: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-created_at",
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    params = parse_page(page, page_size, sort)
    return service.list_edit_logs(db, current, task_id, params, save_type=save_type)


@router.get("/tasks/{task_id}/edit-logs/{log_id}")
def get_edit_log(task_id: int, log_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    return service.get_edit_log(db, current, task_id, log_id)


@router.get("/tasks/{task_id}/edit-logs/{log_id}/diff")
def edit_log_diff(task_id: int, log_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    return service.log_diff(db, current, task_id, log_id)


# ====================================================================== 状态
@router.put("/tasks/{task_id}/status")
def change_status(
    task_id: int,
    payload: StatusIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create", "task:close")),
):
    out = service.change_status(db, current, task_id, payload.status, payload.note, request=request)
    db.commit()
    return out


# ====================================================================== 成员
@router.get("/tasks/{task_id}/members")
def list_members(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:edit", "task:create"))):
    return service.list_members(db, current, task_id)


@router.post("/tasks/{task_id}/members")
def add_members(
    task_id: int,
    payload: MembersIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.add_members(db, current, task_id, payload.user_ids)
    db.commit()
    return out


@router.delete("/tasks/{task_id}/members/{user_id}")
def remove_member(
    task_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.remove_member(db, current, task_id, user_id)
    db.commit()
    return out


# ====================================================================== 评论 / 活动
@router.get("/tasks/{task_id}/comments")
def list_comments(
    task_id: int,
    page: int = 1,
    page_size: int = 20,
    sort: str = "created_at",
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    params = parse_page(page, page_size, sort)
    return service.list_comments(db, current, task_id, params)


@router.post("/tasks/{task_id}/comments", status_code=201)
def add_comment(
    task_id: int,
    payload: CommentIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    out = service.add_comment(db, current, task_id, payload.content, payload.parent_id)
    db.commit()
    return out


@router.delete("/tasks/{task_id}/comments/{comment_id}")
def delete_comment(
    task_id: int,
    comment_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    """删除评论（作者本人；任务管理员 / 主责人 / 创建人亦可）。"""
    out = service.delete_comment(db, current, task_id, comment_id)
    db.commit()
    return out


@router.get("/tasks/{task_id}/activity")
def list_activity(
    task_id: int,
    page: int = 1,
    page_size: int = 50,
    sort: str = "-created_at",
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    service.get_task_or_404(db, task_id, current)
    params = parse_page(page, page_size, sort)
    return service.list_activity(db, task_id, params=params)


# ====================================================================== AI
@router.post("/tasks/{task_id}/ai/generate")
async def ai_generate(
    task_id: int,
    request: Request,
    payload: AiGenerateIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    from app.modules.ai import service as ai_service
    from app.modules.task.models import Task  # noqa: F401  - 类型提示

    row = service.get_task_or_404(db, task_id, current)
    payload = payload or AiGenerateIn()
    result = await ai_service.generate_task_draft(db, row, template_code=payload.template_code or row.template_code, user_id=current.id)
    if payload.apply:
        old_md = row.content_md or ""
        new_md = result["content_md"]
        if new_md and new_md != old_md:
            row.content_md = new_md
            row.ai_generated = not result["degraded"]
            row.ai_model = result.get("model")
            service._write_edit_log(  # noqa: SLF001
                db, row, user_id=current.id, save_type="ai_generate", old_md=old_md, new_md=new_md,
                ip=_client_ip(request),
                summary="AI 生成初稿" if not result["degraded"] else "AI 不可用，使用模板生成初稿",
            )
            service.add_activity(db, row.id, current.id, "ai_generate", {"degraded": result["degraded"], "model": result.get("model")})
    db.commit()
    return result


@router.post("/tasks/{task_id}/ai/polish")
async def ai_polish(
    task_id: int,
    request: Request,
    payload: AiPolishIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    from app.modules.ai import service as ai_service

    row = service.get_task_or_404(db, task_id, current)
    payload = payload or AiPolishIn()
    source = payload.content_md if payload.content_md is not None else (row.content_md or "")
    result = await ai_service.polish_content(db, row, source, instruction=payload.instruction, user_id=current.id)
    if payload.apply and result["content_md"] and result["content_md"] != (row.content_md or ""):
        row.content_md = result["content_md"]
        row.ai_model = result.get("model")
        service._write_edit_log(  # noqa: SLF001
            db, row, user_id=current.id, save_type="ai_polish", old_md=source, new_md=result["content_md"],
            ip=_client_ip(request), summary="AI 润色正文",
        )
        service.add_activity(db, row.id, current.id, "ai_polish", {"degraded": result["degraded"]})
    db.commit()
    return result


@router.post("/tasks/{task_id}/ai/summary")
async def ai_summary(
    task_id: int,
    payload: AiSummaryIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:edit", "task:create")),
):
    from app.modules.ai import service as ai_service

    row = service.get_task_or_404(db, task_id, current)
    payload = payload or AiSummaryIn()
    source = payload.content_md if payload.content_md is not None else (row.content_md or "")
    result = await ai_service.summarize_task(db, row, source, user_id=current.id)
    db.commit()
    return result


# ====================================================================== 分享
@router.post("/tasks/{task_id}/shares", status_code=201)
def create_share(
    task_id: int,
    payload: ShareCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_perm("task:share", "task:edit", "task:create")),
):
    base = f"{request.base_url}".rstrip("/")
    out = service.create_share(
        db,
        current,
        task_id,
        expire_hours=payload.expire_hours,
        passcode=payload.passcode,
        mask_sensitive=payload.mask_sensitive,
        watermark=payload.watermark,
        allow_download=payload.allow_download,
        include_comments=payload.include_comments,
        max_views=payload.max_views,
        base_url=base,
    )
    db.commit()
    return out


@router.get("/tasks/{task_id}/shares")
def list_shares(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("task:share", "task:edit", "task:create"))):
    return service.list_shares(db, current, task_id)


@router.delete("/shares/{share_id}")
def revoke_share(share_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    out = service.revoke_share(db, current, share_id)
    db.commit()
    return out


# ====================================================================== 免登录分享（public）
def _public_headers(response: Response) -> None:
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Cache-Control"] = "no-store"


@router.get("/public/shares/{token}")
def public_share(token: str, request: Request, response: Response, db: Session = Depends(get_db)):
    _public_headers(response)
    return service.public_share_view(
        db, token, increase_view=True, visitor_ip=_client_ip(request)
    )


@router.post("/public/shares/{token}/verify")
def public_share_verify(token: str, payload: ShareVerifyIn, request: Request, response: Response, db: Session = Depends(get_db)):
    _public_headers(response)
    out = service.public_share_view(
        db, token, passcode=payload.passcode, increase_view=False, visitor_ip=_client_ip(request), verify_only=True
    )
    db.commit()
    return out


# ====================================================================== 模板
@router.get("/task-templates")
def list_templates(db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    return service.list_templates(db)


@router.get("/task-templates/{code}")
def get_template(code: str, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    return service.get_template(db, code)


@router.put("/task-templates/{code}")
def update_template(
    code: str,
    payload: TemplateUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_admin),
):
    out = service.upsert_template(db, current, code, name=payload.name, content_md=payload.content_md, enabled=payload.enabled)
    db.commit()
    return out


__all__ = ["router", "AppError"]
