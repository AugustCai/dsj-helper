"""运维任务路由（docs/10 §8）：`/api/v1/tasks*`、`/shares/{id}`、`/task-templates`、`/public/shares/*`。

router 只做参数校验/鉴权；业务在 `service.py`，AI 在 `app.modules.ai.service`。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, get_current_user, require_action, require_admin, require_page
from app.core.timeutil import to_utc
from app.db.session import get_db
from app.modules.task import flow as flow_service
from app.modules.task import problem_review as review_service
from app.modules.task import subtasks as subtask_service
from app.modules.task import service
from app.modules.task.schemas import (
    AiGenerateIn,
    AiPolishIn,
    AiSummaryIn,
    AutosaveIn,
    BatchFlowIn,
    FlowAssignIn,
    FlowCancelIn,
    FlowContentIn,
    FlowReceiveIn,
    FlowRejectIn,
    FlowReopenIn,
    FlowSubmitIn,
    ImageTaskCreateIn,
    ImageTaskRecognizeIn,
    CommentIn,
    LockHeartbeatIn,
    MembersIn,
    ProblemReviewAnswerIn,
    ProblemReviewApplyIn,
    ProblemReviewStartIn,
    ProblemUpdateIn,
    ProgressIn,
    RestoreIn,
    ShareCreateIn,
    ShareVerifyIn,
    StatusIn,
    SubtaskCreateIn,
    SubtaskBatchAssignIn,
    SubtaskSplitIn,
    SubtaskUpdateIn,
    TaskCreateIn,
    TaskMetaIn,
    TaskPinIn,
    TaskUpdateIn,
    TemplateCreateIn,
    TemplateUpdateIn,
    VersionCreateIn,
)

router = APIRouter()

logger = get_logger(__name__)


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
    task_type: str | None = Query(default=None, description="ops/project/all（默认全部）"),
    reporter_org: str | None = Query(default=None, description="反馈人所属（模糊）"),
    reporter_name: str | None = Query(default=None, description="反馈人姓名（模糊）"),
    assignee_id: int | None = Query(default=None, description="处理人"),
    received_by: int | None = Query(default=None, description="接收人"),
    my_role: str | None = Query(default=None, description="receiver/assignee/creator/reporter"),
    page: int = 1,
    page_size: int = 20,
    sort: str = Query(
        default="priority,due_at",
        description=(
            "排序：逗号分隔，`-` 前缀降序。可选 priority(优先级) / due_at(截止日期) / "
            "updated_at(更新时间) / created_at(创建时间)；默认「优先级 → 截止日期」。"
            "置顶任务恒排最前（按当前用户自己的置顶）"
        ),
    ),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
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
        task_type=task_type,
        reporter_org=reporter_org,
        reporter_name=reporter_name,
        assignee_id=assignee_id,
        received_by=received_by,
        my_role=my_role,
    )


@router.get("/tasks/flow-meta")
def flow_meta(_: CurrentUser = Depends(require_page("task.list"))):
    """运维流程元数据（docs/18 §4.4）：状态/动作的中文名与说明，供前端按钮显隐与术语解释（F1）。"""
    return {
        "actions": [{"code": code, "label": ACTION_LABELS.get(code, code), "transitions": [{"from": f, "to": t} for f, t in rules[0]], "require_text": rules[1]} for code, rules in OPS_ACTIONS.items()],
        "statuses": [
            {"code": "pending_receive", "label": "待接收", "help": "已反馈，等运维接单"},
            {"code": "received", "label": "已接收", "help": "有人认领，待决定谁处理"},
            {"code": "assigned", "label": "已派发", "help": "已指派给处理人"},
            {"code": "processing", "label": "处理中", "help": "处理人正在处理"},
            {"code": "resolved", "label": "待确认", "help": "处理人提交完成，等接收人确认"},
            {"code": "closed", "label": "已关闭", "help": "确认通过，闭环结束"},
        ],
    }



@router.get("/tasks/batch/precheck")
def batch_precheck(
    task_ids: str = Query(description="逗号分隔的任务 id（勾选的那些）"),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """**批量操作预检**（需求 v2.2）：勾选的任务是否同一状态、该状态允许哪些批量动作。

    批量操作要求「勾选的任务处于同一状态，且该状态能执行这个动作」：
    待接收 → 批量接收；已接收 → 批量派发；待确认 → 批量确认/打回。
    前端用本接口在勾选变化时启用/禁用按钮，避免用户提交后才发现整批都做不了。
    """
    ids = [int(x) for x in (task_ids or "").split(",") if x.strip().isdigit()]
    return service.batch_precheck(db, current, task_ids=ids)

@router.post("/tasks", status_code=201)
async def create_task(
    payload: TaskCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("task.list.create")),
):
    row = service.create_task(
        db,
        current,
        title=payload.title or "",
        priority=payload.priority,
        template_code=payload.template_code,
        resource_id=payload.resource_id,
        project_id=payload.project_id,
        phase_id=payload.phase_id,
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
        task_type=payload.task_type,
        reporter_name=payload.reporter_name,
        reporter_org=payload.reporter_org,
        reporter_contact=payload.reporter_contact,
        reporter_user_id=payload.reporter_user_id,
        receive_by_self=payload.receive_by_self,
        assignee_id=payload.assignee_id,
        file_ids=payload.file_ids,
    )

    ai_result: dict[str, Any] | None = None
    if payload.ai_generate and (row.task_type or "ops") == "project":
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
    # 建单时若已归入某一"期"（里程碑），立刻重算该期计数（docs/20 §7.1）。
    # 与任务流转的钩子同一口径：**失败只 warn，不影响建单结果**。
    if getattr(row, "task_phase_id", None):
        try:
            from app.modules.project.phase_service import on_task_phase_changed

            on_task_phase_changed(db, row.id)
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("建单后期进度重算失败（task=%s）：%s", row.id, exc)
    out = service.serialize_detail(db, row, current)
    out["ai"] = ai_result
    return out


# ====================================================================== 图片识别建任务
@router.post("/tasks/recognize-image")
async def recognize_image_task(
    payload: ImageTaskRecognizeIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("task.list.create")),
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
    current: CurrentUser = Depends(require_action("task.list.create")),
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
        task_type=payload.task_type,
        receive_by_self=payload.receive_by_self,
    )
    # 反馈人所属 / 联系方式（§4.6）
    if row.reporter_org is None and payload.reporter_org:
        row.reporter_org = payload.reporter_org
    if row.reporter_contact is None and payload.reporter_contact:
        row.reporter_contact = payload.reporter_contact
    db.commit()
    db.refresh(row)
    out = service.serialize_detail(db, row, current)
    out["ai"] = ai_result
    return out


# ====================================================================== 详情 / 保存
@router.get("/tasks/{task_id}")
def get_task(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    return service.get_task(db, current, task_id)


@router.put("/tasks/{task_id}")
def save_version(
    task_id: int,
    payload: TaskUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
):
    out = service.autosave(db, current, task_id, content_md=payload.content_md, lock_token=payload.lock_token, request=request)
    db.commit()
    return out


# ====================================================================== 编辑锁
@router.post("/tasks/{task_id}/lock")
def acquire_lock(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    out = service.acquire_lock(db, current, task_id)
    db.commit()
    return out


@router.post("/tasks/{task_id}/lock/heartbeat")
def heartbeat_lock(
    task_id: int,
    payload: LockHeartbeatIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    out = service.heartbeat_lock(db, current, task_id, payload.lock_token)
    db.commit()
    return out


@router.delete("/tasks/{task_id}/lock")
def release_lock(
    task_id: int,
    lock_token: str | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    out = service.release_lock(db, current, task_id, lock_token)
    db.commit()
    return out


@router.post("/tasks/{task_id}/lock/request")
def request_lock(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    out = service.request_lock(db, current, task_id)
    db.commit()
    return out


# ====================================================================== 版本
@router.get("/tasks/{task_id}/versions")
def list_versions(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    return service.list_versions(db, current, task_id)


@router.post("/tasks/{task_id}/versions")
def create_version(
    task_id: int,
    request: Request,
    payload: VersionCreateIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    out = service.create_version(db, current, task_id, (payload.summary if payload else None), request=request)
    db.commit()
    return out


@router.get("/tasks/{task_id}/versions/{v1}/diff/{v2}")
def diff_versions(task_id: int, v1: int, v2: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    return service.diff_versions(db, current, task_id, v1, v2)


@router.post("/tasks/{task_id}/versions/{version}/restore")
def restore_version(
    task_id: int,
    version: int,
    request: Request,
    payload: RestoreIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
):
    params = parse_page(page, page_size, sort)
    return service.list_edit_logs(db, current, task_id, params, save_type=save_type)


@router.get("/tasks/{task_id}/edit-logs/{log_id}")
def get_edit_log(task_id: int, log_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    return service.get_edit_log(db, current, task_id, log_id)


@router.get("/tasks/{task_id}/edit-logs/{log_id}/diff")
def edit_log_diff(task_id: int, log_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    return service.log_diff(db, current, task_id, log_id)


# ====================================================================== 置顶 / 批量（需求 v2.1）
# 注意：这两个路由必须在 `/tasks/{task_id}` 系列之前声明吗？—— 不需要：
# `/tasks/pin` 与 `/tasks/batch` 不带 `{task_id}`，而 `/tasks/{task_id}` 只匹配数字
# （`task_id: int`），所以不存在"静态路径被动态路由抢占"的问题。
# 但为了与既有惯例一致，仍放在流程动作区块之前。
@router.post("/tasks/batch")
def batch_flow(
    payload: BatchFlowIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """**批量处理**（需求 2）：批量接收 / 派发 / 确认 / 打回勾选的任务。

    - 逐单独立处理：**单条失败不影响其它条**，响应回传成功/失败明细与失败原因；
    - 每条仍然走完整的双闸门（角色操作权限 ∩ 任务级资格判定），
      例如"处理人不能确认自己提交的单"在批量里同样生效 —— 该条会进 `failed_items`；
    - 单次上限 100 条。
    """
    out = service.batch_flow(
        db,
        current,
        action=payload.action,
        task_ids=payload.task_ids,
        assignee_id=payload.assignee_id,
        reason=payload.reason,
        comment=payload.comment,
        request=request,
    )
    db.commit()
    return out


@router.post("/tasks/{task_id}/pin")
def pin_task(
    task_id: int,
    payload: TaskPinIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """置顶 / 取消置顶（需求 1）。

    **用户维度**：只影响自己的列表顺序，不改任务数据、不发通知。
    置顶的任务在列表里恒排最前，置顶内部按「最近置顶优先」。
    """
    out = service.set_pin(db, current, task_id, pinned=payload.pinned)
    db.commit()
    return out


# ====================================================================== 运维流程动作（docs/18 §6.3）
# 每个动作固定：校验状态（非法 → 409 INVALID_TRANSITION, {from,to,allowed}）/ 权限（403）/
# 写 task_progress / 写 task_activity / 发通知 / 写审计 —— 全部在 service.flow 里。
_TASK_READ = require_page("task.list")


@router.post("/tasks/{task_id}/receive")
def flow_receive(
    task_id: int,
    payload: FlowReceiveIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """接收 / 接收并处理（`pending_receive → received|processing`）。"""
    out = flow_service.flow_receive(
        db, current, task_id, receive_and_start=payload.receive_and_start, content=payload.content, file_ids=payload.file_ids, request=request
    )
    db.commit()
    return out


@router.post("/tasks/{task_id}/assign")
def flow_assign(
    task_id: int,
    payload: FlowAssignIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_TASK_READ),
):
    """派发（`received → assigned`）。"""
    out = flow_service.flow_assign(
        db, current, task_id, assignee_id=payload.assignee_id, due_at=_aware(payload.due_at), content=payload.content, file_ids=payload.file_ids, request=request
    )
    db.commit()
    return out


@router.post("/tasks/{task_id}/start")
def flow_start(
    task_id: int,
    payload: FlowContentIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_TASK_READ),
):
    """开始处理（`received` 自处理 / `assigned` 处理人开始 → `processing`）。"""
    out = flow_service.flow_start(db, current, task_id, content=payload.content, file_ids=payload.file_ids, request=request)
    db.commit()
    return out


@router.post("/tasks/{task_id}/progress")
def flow_progress(
    task_id: int,
    payload: ProgressIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_TASK_READ),
):
    """补记：不改状态，仅追加一条处理记录（docs/18 §13.3.3）。"""
    out = flow_service.flow_add_progress(db, current, task_id, content=payload.content, file_ids=payload.file_ids, request=request)
    db.commit()
    return out


@router.post("/tasks/{task_id}/submit")
def flow_submit(
    task_id: int,
    payload: FlowSubmitIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_TASK_READ),
):
    """提交完成（`processing → resolved`），**处理说明必填**。"""
    out = flow_service.flow_submit(db, current, task_id, summary=payload.summary, file_ids=payload.file_ids, request=request)
    db.commit()
    return out


@router.post("/tasks/{task_id}/confirm")
def flow_confirm(
    task_id: int,
    payload: FlowContentIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_TASK_READ),
):
    """确认完成（`resolved → closed`）：接收人本人 / 组长 / 管理员（D1）。"""
    out = flow_service.flow_confirm(db, current, task_id, comment=payload.content, file_ids=payload.file_ids, request=request)
    db.commit()
    return out


@router.post("/tasks/{task_id}/reject")
def flow_reject(
    task_id: int,
    payload: FlowRejectIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_TASK_READ),
):
    """打回（`resolved → processing`），**理由必填**，`rejected_count + 1`。"""
    out = flow_service.flow_reject(db, current, task_id, reason=payload.reason, file_ids=payload.file_ids, request=request)
    db.commit()
    return out


@router.post("/tasks/{task_id}/reopen")
def flow_reopen(
    task_id: int,
    payload: FlowReopenIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(_TASK_READ),
):
    """重新打开（`closed → processing`），保留原 `rejected_count`。"""
    out = flow_service.flow_reopen(db, current, task_id, reason=payload.reason, file_ids=payload.file_ids, request=request)
    db.commit()
    return out


@router.post("/tasks/{task_id}/cancel")
def flow_cancel(
    task_id: int,
    payload: FlowCancelIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """撤销（`pending_receive → closed`）：**仅创建人**，用于误报。"""
    out = flow_service.flow_cancel(db, current, task_id, reason=payload.reason, request=request)
    db.commit()
    return out


@router.get("/tasks/{task_id}/progress")
def list_progress(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(_TASK_READ)):
    """处理记录时间线（docs/18 §13.3）。"""
    service.get_task_or_404(db, task_id, current)
    return {"items": service.list_progress(db, task_id)}


@router.get("/tasks/{task_id}/flow")
def get_flow(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(_TASK_READ)):
    """流程图数据（docs/18 §5.4）：判定全部由后端计算。"""
    row = service.get_task_or_404(db, task_id, current)
    return service.build_flow(db, row)


# ====================================================================== 问题描述（可编辑 + 附件，docs/19 v1.1）
@router.patch("/tasks/{task_id}/problem")
def update_problem(
    task_id: int,
    payload: ProblemUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """修改「问题描述」并管理附件（追加 / 移除）。"""
    data = payload.model_dump(exclude_unset=True)
    out = service.update_problem(
        db,
        current,
        task_id,
        content=data.get("content"),
        file_ids=data.get("file_ids"),
        files_provided="file_ids" in data,
        remove_file_ids=data.get("remove_file_ids"),
        request=request,
    )
    db.commit()
    return out


# ====================================================================== AI 评审问题描述（docs/19 §3.7.1）
# ⚠️ 路由顺序：`/problem-ai/review/start|answer|apply` 必须写在 `/problem-ai/review/{session_id}` 之前
def _run_coro_in_thread(coro_factory):
    """在线程池里跑一个协程：线程内调用 asyncio.run（该线程没有事件循环）。"""
    import asyncio

    return asyncio.run(coro_factory())


def _review_start_sync(db: Session, current: CurrentUser, task_id: int, force: bool):
    return _run_coro_in_thread(lambda: review_service.start(db, current, task_id, force=force))


def _review_answer_sync(db: Session, current: CurrentUser, task_id: int, session_id: int, answers: list[dict]):
    return _run_coro_in_thread(
        lambda: review_service.answer(db, current, task_id, session_id=session_id, answers=answers)
    )


@router.post("/tasks/{task_id}/problem-ai/review/start")
async def problem_review_start(
    task_id: int,
    payload: ProblemReviewStartIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """开始 AI 评审（幂等）：已有进行中的会话直接恢复，不重复调 AI；AI 不可用 → 503 `AI_UNAVAILABLE`。

    ⚠️ 必须走 `run_in_threadpool`：这里用的是**同步** Session + 最长约 3 分钟的 AI 调用，
    直接在事件循环里 await 会把整个 worker 的其它请求全部卡住（违反「AI 评审不阻塞其他功能」）。
    """
    payload = payload or ProblemReviewStartIn()
    out = await run_in_threadpool(_review_start_sync, db, current, task_id, bool(payload.force))
    db.commit()
    return out


@router.post("/tasks/{task_id}/problem-ai/review/answer")
async def problem_review_answer(
    task_id: int,
    payload: ProblemReviewAnswerIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """提交本轮回答 → 返回下一轮问题或「已清晰」结论（不写问题描述）。

    同 `start`：走线程池，避免同步 Session 与 AI 调用阻塞事件循环；`answer` 内部会先提交一次
    用户回答（AI 失败也不丢答案），失败时此处抛错不再重复 commit。
    """
    out = await run_in_threadpool(
        _review_answer_sync, db, current, task_id, payload.session_id, [a.model_dump() for a in payload.answers]
    )
    db.commit()
    return out


@router.post("/tasks/{task_id}/problem-ai/review/apply")
def problem_review_apply(
    task_id: int,
    payload: ProblemReviewApplyIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """把评审结果并入问题描述（**唯一写入 `content_md` 的路径**）。"""
    out = review_service.apply(db, current, task_id, session_id=payload.session_id, request=request)
    db.commit()
    return out


@router.delete("/tasks/{task_id}/problem-ai/review/{session_id}")
def problem_review_cancel(
    task_id: int,
    session_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """结束/放弃评审（不改问题描述）。"""
    out = review_service.cancel(db, current, task_id, session_id=session_id)
    db.commit()
    return out


# ====================================================================== 子任务 / 实施步骤（docs/19）
@router.get("/tasks/{task_id}/subtasks")
def list_subtasks(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    """实施步骤列表 + 完成度。"""
    service.get_task_or_404(db, task_id, current)
    return subtask_service.subtask_summary(db, task_id)


@router.post("/tasks/{task_id}/subtasks/batch-assign")
def batch_assign_subtasks(
    task_id: int,
    payload: SubtaskBatchAssignIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """**批量指派实施步骤**（需求 v2.3）：把勾选的多个步骤一次性指派给同一批实施人。

    - 逐条独立：单条失败不影响其它条，回传 `succeeded` / `failed_items`；
    - 整批只发**一条**通知给每个实施人（避免一次指派 10 个步骤刷满消息中心）；
    - 已取消的步骤跳过；权限与单条改派同口径（接收人/组长/管理员）。
    """
    out = subtask_service.batch_assign(
        db,
        current,
        task_id,
        subtask_ids=payload.subtask_ids,
        assignee_ids=payload.assignee_ids,
    )
    db.commit()
    return out


@router.post("/tasks/{task_id}/subtasks", status_code=201)
def create_subtask(
    task_id: int,
    payload: SubtaskCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """手工新增一个实施步骤（接收人/组长/管理员）。"""
    out = subtask_service.create_subtask(
        db,
        current,
        task_id,
        title=payload.title,
        detail=payload.detail,
        note=payload.note,
        file_ids=payload.file_ids,
        assignee_id=payload.assignee_id,
        assignee_ids=payload.assignee_ids,
    )
    db.commit()
    return out


@router.post("/tasks/{task_id}/subtasks/ai-split")
async def ai_split_subtasks(
    task_id: int,
    payload: SubtaskSplitIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """AI 把「问题描述」拆成实施步骤并落库（AI 不可用时规则拆分，绝不阻塞）。"""
    out = await subtask_service.split_into_subtasks(
        db, current, task_id, replace=payload.replace, assignee_id=payload.assignee_id, assignee_ids=payload.assignee_ids
    )
    db.commit()
    return out


@router.patch("/tasks/{task_id}/subtasks/{subtask_id}")
def update_subtask(
    task_id: int,
    subtask_id: int,
    payload: SubtaskUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """修改步骤（标题/说明/处理人/状态/排序）。状态可由该步骤处理人自己更新。"""
    data = payload.model_dump(exclude_unset=True)
    out = subtask_service.update_subtask(
        db,
        current,
        task_id,
        subtask_id,
        title=data.get("title"),
        detail=data.get("detail"),
        note=data.get("note"),
        note_provided="note" in data,
        file_ids=data.get("file_ids"),
        files_provided="file_ids" in data,
        assignee_id=data.get("assignee_id"),
        assignee_provided="assignee_id" in data,
        assignee_ids=data.get("assignee_ids"),
        assignees_provided="assignee_ids" in data,
        status=data.get("status"),
        sort=data.get("sort"),
    )
    db.commit()
    return out


@router.delete("/tasks/{task_id}/subtasks/{subtask_id}")
def delete_subtask(
    task_id: int,
    subtask_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    """删除实施步骤（接收人/组长/管理员）。"""
    out = subtask_service.delete_subtask(db, current, task_id, subtask_id)
    db.commit()
    return out


# ====================================================================== 状态
@router.put("/tasks/{task_id}/status")
def change_status(
    task_id: int,
    payload: StatusIn,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    out = service.change_status(db, current, task_id, payload.status, payload.note, request=request, action=payload.action)
    db.commit()
    return out


# ====================================================================== 成员
@router.get("/tasks/{task_id}/members")
def list_members(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_page("task.list"))):
    return service.list_members(db, current, task_id)


@router.post("/tasks/{task_id}/members")
def add_members(
    task_id: int,
    payload: MembersIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    out = service.add_members(db, current, task_id, payload.user_ids)
    db.commit()
    return out


@router.delete("/tasks/{task_id}/members/{user_id}")
def remove_member(
    task_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
):
    params = parse_page(page, page_size, sort)
    return service.list_comments(db, current, task_id, params)


@router.post("/tasks/{task_id}/comments", status_code=201)
def add_comment(
    task_id: int,
    payload: CommentIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
):
    out = service.add_comment(db, current, task_id, payload.content, payload.parent_id)
    db.commit()
    return out


@router.delete("/tasks/{task_id}/comments/{comment_id}")
def delete_comment(
    task_id: int,
    comment_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_page("task.list")),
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
    current: CurrentUser = Depends(require_action("task.detail.share")),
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
def list_shares(task_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("task.detail.share"))):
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
def list_templates(
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(get_current_user),
    include_disabled: bool = Query(default=False, description="任务模板维护页需要看到停用模板"),
    task_type: str | None = Query(default=None, description="ops/project"),
):
    return service.list_templates(db, include_disabled=include_disabled, task_type=task_type)


@router.get("/task-templates/{code}")
def get_template(code: str, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    return service.get_template(db, code)


@router.post("/task-templates", status_code=201)
def create_template(
    payload: TemplateCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_admin),
):
    """新建自定义模板（docs/18 §15.3）。"""
    out = service.create_template(
        db,
        current,
        code=payload.code,
        name=payload.name,
        task_type=payload.task_type,
        content_md=payload.content_md,
        variables_json=payload.variables_json,
        enabled=payload.enabled,
    )
    db.commit()
    return out


@router.put("/task-templates/{code}")
def update_template(
    code: str,
    payload: TemplateUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_admin),
):
    out = service.upsert_template(
        db,
        current,
        code,
        name=payload.name,
        content_md=payload.content_md,
        enabled=payload.enabled,
        task_type=payload.task_type,
        variables_json=payload.variables_json,
    )
    db.commit()
    return out


@router.post("/task-templates/{code}/reset")
def reset_template(code: str, db: Session = Depends(get_db), current: CurrentUser = Depends(require_admin)):
    """恢复默认（内置模板一键还原种子内容）。"""
    out = service.reset_template(db, current, code)
    db.commit()
    return out


@router.delete("/task-templates/{code}")
def delete_template(code: str, db: Session = Depends(get_db), current: CurrentUser = Depends(require_admin)):
    """删除自定义模板；内置模板 → 409。"""
    out = service.delete_template(db, current, code)
    db.commit()
    return out


__all__ = ["router", "AppError"]
