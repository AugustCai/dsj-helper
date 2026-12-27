"""报告中心路由（docs/27 §6）：`/api/v1/reports*` 与 `/api/v1/system/report-template*`。

⚠️ **路由顺序硬约束**（AGENTS.md 路由约定）：
所有静态子路径（`/reports/jobs`、`/reports/schedule`、`/reports/preview/stats`、`/reports/plain`）
**必须定义在 `/reports/{report_id}` 之前**，否则会被当成 id 解析 → 422。
"""
from __future__ import annotations

from datetime import date
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.core.timeutil import as_iso, now_utc
from app.db.session import get_db
from app.modules.report import config_service, dispatch, queue_service, service, template_service

router = APIRouter()

REPORT_PAGE = "report"
TEMPLATE_PAGE = "sys.report_template"


# ====================================================================== 入参模型
class ReportCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_start: date | None = Field(default=None, description="周内任意一天；缺省=本周")


class ReportContentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_md: str = Field(description="完整 Markdown 正文")
    base_edited_at: str | None = Field(default=None, description="乐观锁：上次读到的 edited_at")
    next_plan: str | None = Field(default=None, description="下周工作计划（编辑器按章节回填时带）")
    pain_points: str | None = Field(default=None, description="难题与痛点")
    summary: str | None = Field(default=None, description="本次编辑摘要")


class PlainFromMdin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_md: str = Field(default="")


class ReportQrcodeIn(BaseModel):
    """改内容后再生成二维码：`text` 是要编码的文本（可在原模块内容上修改）。"""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="二维码承载的纯文本（可修改后再生成）")
    title: str | None = Field(default=None, description="模块标题（用于返回/下载文件名）")


class TemplateUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body_md: str
    prompt_system: str = ""
    prompt_user: str = ""
    ai_enabled: bool = True
    ai_temperature: float | None = None
    ai_max_tokens: int | None = None


class TemplatePreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: int | None = None
    period_start: date | None = None


class ScheduleUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dow: int | None = None
    time: str | None = None
    catchup_days: int | None = None
    empty_report: bool | None = None
    notify_self: bool | None = None
    require_star_sections: bool | None = None


class JobCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_start: date | None = None
    user_ids: list[int] | None = None
    force: bool = False


# ====================================================================== 静态子路径（必须在 {report_id} 之前）
@router.get("/reports/schedule")
def get_report_schedule(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """任意登录用户可读的调度信息（报告中心顶部灰字用，**前端不自己算时间**）。"""
    from app.modules.report.schedule_view import schedule_payload

    sched = config_service.load_schedule(db)
    payload = schedule_payload(sched)
    return {
        "cron_label": payload["cron_label"],
        "time": payload["time"],
        "dow": payload["dow"],
        "week_rule": "current",
        "week_completeness_warn": payload["week_completeness_warn"],
        "next_run_at": payload["next_run_at"],
        "next_run_at_local": payload["next_run_at_local"],
        "next_period": payload["next_period"],
    }


@router.get("/reports/jobs")
def list_jobs(
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """批次列表（含进度）。`status=active` 只返回进行中的。"""
    return queue_service.list_jobs(db, status=status, page=page, page_size=page_size)


@router.post("/reports/jobs", status_code=202)
def create_job(
    payload: JobCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report.manage")),
) -> dict[str, Any]:
    """管理员补派某周（只对缺周报的人生效；`force=true` 全部重生成）。"""
    target = service.normalize_week(payload.period_start)
    result = dispatch.enqueue_week(
        db,
        target,
        user_ids=payload.user_ids,
        trigger="manual",
        created_by=getattr(current, "id", None),
        force=payload.force,
    )
    db.commit()
    return result


@router.get("/reports/jobs/{job_id}")
def get_job(
    job_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    job = queue_service.refresh_job_progress(db, job_id)
    db.commit()
    if job is None:
        from app.core.errors import not_found

        raise not_found("生成批次")
    return queue_service.serialize_job(job, with_items=True, db=db)


@router.post("/reports/jobs/{job_id}/retry-failed")
def retry_job_failed(
    job_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report.manage")),
) -> dict[str, Any]:
    n = queue_service.retry_failed(db, job_id)
    db.commit()
    return {"ok": True, "requeued": n}


@router.get("/reports/preview/stats")
def preview_stats(
    period_start: date | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """生成前的统计预览（不落库）：本周任务明细 + 计数 + 完成工作表。"""
    return service.preview_stats(db, current, period_start=period_start)


@router.post("/reports/plain")
def plain_from_md(
    payload: PlainFromMdin,
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """编辑态「复制全文」：把当前编辑器里的 Markdown 转纯文本，**不落库**。"""
    return service.plain_from_md(payload.content_md)


# ====================================================================== 报告本体
@router.get("/reports")
def list_reports(
    scope: str = Query(default="mine", pattern="^(mine|all)$"),
    week: date | None = None,
    status: str | None = None,
    report_type: str | None = None,
    page: int = 1,
    page_size: int = 20,
    sort: str = "-period_start",
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    params = parse_page(page, page_size, sort)
    return service.list_reports(
        db,
        current,
        params=params,
        scope=scope,
        week=week,
        status=status,
        report_type=report_type,
    )


@router.post("/reports", status_code=202)
def create_report(
    payload: ReportCreateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """生成我的周报 → **只入队**，由 worker 生成（202）。"""
    row, job = service.create_my_report(db, current, period_start=payload.period_start)
    db.commit()
    out = service.serialize(row, with_content=False)
    out["report_id"] = row.id
    out["job_id"] = job.id
    out["queue_status"] = row.queue_status
    return out


@router.get("/reports/{report_id}")
def get_report(
    report_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    return service.get_report(db, current, report_id)


@router.post("/reports/{report_id}/regenerate", status_code=202)
def regenerate_report(
    report_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """重新生成 → 再次入队（§5.4：queued 复用、running 置 rerun_requested）。"""
    row, job = service.regenerate(db, current, report_id)
    db.commit()
    out = service.serialize(row, with_content=False)
    out["report_id"] = row.id
    out["job_id"] = job.id
    out["queue_status"] = row.queue_status
    return out


@router.delete("/reports/{report_id}")
def delete_report(
    report_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    out = service.delete_report(db, current, report_id)
    db.commit()
    return out


@router.get("/reports/{report_id}/export")
def export_report(
    report_id: int,
    format: str = Query(default="md", pattern="^(md|html|txt)$"),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> Response:
    content, media_type, filename = service.export_report(db, current, report_id, format)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content=content, media_type=media_type, headers=headers)


@router.get("/reports/{report_id}/plain")
def report_plain(
    report_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """「整篇复制」：纯文本（不含页脚/水印）。"""
    return service.plain_payload(db, current, report_id)


@router.get("/reports/{report_id}/qrcode")
def report_qrcode(
    report_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """「生成二维码」：按周报**模块（章节）**各生成一个二维码，返回 `{report_id, title, capacity, sections[]}`。"""
    from app.modules.report import share

    return share.qrcode_payload(db, current, report_id)


@router.post("/reports/{report_id}/qrcode")
def report_qrcode_for_text(
    report_id: int,
    payload: ReportQrcodeIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    """「改内容后再生成」：对编辑后的模块文本重新生成二维码（纯文本，扫码直接看内容）。"""
    from app.modules.report import share

    return share.qrcode_for_text(db, current, report_id, payload.text, title=payload.title)


@router.put("/reports/{report_id}/content")
def update_report_content(
    report_id: int,
    payload: ReportContentIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report.edit")),
) -> dict[str, Any]:
    row = service.update_content(
        db,
        current,
        report_id,
        payload.content_md,
        base_edited_at=payload.base_edited_at,
        next_plan=payload.next_plan,
        pain_points=payload.pain_points,
        summary=payload.summary,
    )
    db.commit()
    return service.get_report(db, current, row.id)


@router.post("/reports/{report_id}/reset-content")
def reset_report_content(
    report_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report.edit")),
) -> dict[str, Any]:
    row = service.reset_content(db, current, report_id)
    db.commit()
    return service.get_report(db, current, row.id)


@router.get("/reports/{report_id}/versions")
def list_report_versions(
    report_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    return {"items": service.list_versions(db, current, report_id)}


@router.get("/reports/{report_id}/versions/{version_no}")
def get_report_version(
    report_id: int,
    version_no: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page(REPORT_PAGE)),
) -> dict[str, Any]:
    return service.get_version(db, current, report_id, version_no)


@router.post("/reports/{report_id}/versions/{version_no}/restore")
def restore_report_version(
    report_id: int,
    version_no: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report.edit")),
) -> dict[str, Any]:
    row = service.restore_version(db, current, report_id, version_no)
    db.commit()
    return service.get_report(db, current, row.id)


# ====================================================================== 周报模板（系统管理）
@router.get("/system/report-template")
def get_template(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.read")),
) -> dict[str, Any]:
    row = template_service.ensure_template(db)
    db.commit()
    return template_service.serialize_template(row)


@router.put("/system/report-template")
def update_template(
    payload: TemplateUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.write")),
) -> dict[str, Any]:
    result = template_service.validate_body(
        payload.body_md,
        prompt_system=payload.prompt_system,
        prompt_user=payload.prompt_user,
        ai_enabled=payload.ai_enabled,
    )
    if not result["ok"]:
        raise validation_error(
            "模板校验未通过",
            {"code": "TEMPLATE_INVALID", "errors": result["errors"], "warnings": result["warnings"]},
        )
    if payload.ai_temperature is not None and not (0 <= float(payload.ai_temperature) <= 2):
        raise validation_error("温度必须在 0~2 之间", {"code": "TEMPLATE_INVALID", "field": "ai_temperature"})
    before = template_service.serialize_template(template_service.ensure_template(db))
    row = template_service.update_template(
        db,
        body_md=payload.body_md,
        prompt_system=payload.prompt_system,
        prompt_user=payload.prompt_user,
        ai_enabled=payload.ai_enabled,
        ai_temperature=payload.ai_temperature,
        ai_max_tokens=payload.ai_max_tokens,
        user_id=getattr(current, "id", None),
    )
    db.flush()
    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=current, action="report_template.update", target_type="report_template",
                     target_id=row.id, before={"version": before.get("version"), "body_md": before.get("body_md")},
                     after={"version": row.version, "body_md": row.body_md})
    except Exception:  # noqa: BLE001
        pass
    db.commit()
    out = template_service.serialize_template(row)
    out["warnings"] = result["warnings"]
    return out


@router.post("/system/report-template/preview")
def preview_template(
    payload: TemplatePreviewIn | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.read")),
) -> dict[str, Any]:
    """试渲染：用真实数据渲染**当前生效模板**，AI 段用占位文本（不真的调 AI、不花钱）。"""
    from datetime import timedelta

    from app.modules.report import placeholders
    from app.modules.report.item_service import collect_my_week_tasks, counts_of, render_category_table
    from app.modules.report.narrative import build_sections
    from app.modules.task.service import user_name_map

    tpl = template_service.ensure_template(db)
    target_uid = int((payload.user_id if payload else None) or current.id)
    start = service.normalize_week(payload.period_start if payload else None)
    end = start + timedelta(days=6)

    items = collect_my_week_tasks(db, target_uid, start, end)
    counts = counts_of(items)
    label = service._period_label(start, end)
    rng = service._period_range(start, end)
    user_name = user_name_map(db, [target_uid]).get(target_uid) or f"用户{target_uid}"
    # 试渲染用**规则生成的三段真实文本**（不是占位）——管理员才能看到改模板后的实际效果
    sections = build_sections(items)
    ctx = {
        "user_name": user_name,
        "period_label": label,
        "period_range": rng,
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "report_id": 0,
        "generated_at": as_iso(now_utc()) or "",
        "done_summary": sections["done_summary"],
        "next_plan": sections["next_plan"],
        "weekly_summary": sections["weekly_summary"],
        # 旧变量兼容
        "done_tasks": sections["done_summary"],
        "ai_summary": sections["weekly_summary"],
        "pain_points": sections.get("pain_points") or placeholders.PAIN_POINTS_DEFAULT,
        "task_total": counts["task_total"],
        "task_done": counts["task_done"],
        "task_carry": counts["task_carry"],
        "category_table": render_category_table(items),
        "alert_summary": "本周无新增预警",
        "facts_json": "{}",
    }
    rendered = template_service.render_body(tpl.body_md or "", ctx)
    unknown = [v["name"] for v in template_service.extract_variables(rendered) if not v["known"]]
    return {
        "rendered_md": rendered,
        "unknown_variables": unknown,
        "sections": template_service.extract_sections(tpl.body_md or ""),
        "period": {"start": start.isoformat(), "end": end.isoformat(), "label": label},
    }


@router.post("/system/report-template/reset")
def reset_template(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.write")),
) -> dict[str, Any]:
    row = template_service.reset_to_default(db, user_id=getattr(current, "id", None))
    db.commit()
    return template_service.serialize_template(row)


@router.get("/system/report-template/history")
def template_history(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.read")),
) -> dict[str, Any]:
    """最近 20 次修改（来自审计日志）。"""
    from sqlalchemy import select

    from app.modules.audit.models import AuditLog

    rows = (
        db.execute(
            select(AuditLog)
            .where(AuditLog.action.in_(["report_template.update", "report.schedule.update"]))
            .order_by(AuditLog.id.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "action": r.action,
                "username": r.username,
                "before": r.before_json,
                "after": r.after_json,
                "created_at": as_iso(r.created_at),
            }
            for r in rows
        ]
    }


@router.get("/system/report-template/config")
def get_schedule(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.read")),
) -> dict[str, Any]:
    """生成设置（§4.6）：时间 + 开关 + **下次触发时刻与目标周次** + 当前补跑窗口。"""
    from app.modules.report.schedule_view import schedule_payload

    return schedule_payload(config_service.load_schedule(db))


@router.post("/system/report-template/config/preview")
def preview_schedule(
    payload: ScheduleUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.read")),
) -> dict[str, Any]:
    """**只算不存**：给候选设置，返回下次触发时刻 / 目标周次 / 影响提示。"""
    from app.modules.report.schedule_view import next_run_preview

    base = config_service.load_schedule(db)
    merged, errors = config_service.validate_payload(payload.model_dump(exclude_none=True), base)
    if errors:
        raise validation_error("生成设置不合法", {"code": "SCHEDULE_INVALID", "errors": errors})
    out = next_run_preview(merged)
    out["before"] = base.as_dict()
    return out


@router.put("/system/report-template/config")
def update_schedule(
    payload: ScheduleUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("report_template.write")),
) -> dict[str, Any]:
    """保存生成设置（**下一次 tick 生效**，无需重启 worker）。"""
    from app.modules.report.schedule_view import schedule_payload

    base = config_service.load_schedule(db)
    merged, errors = config_service.validate_payload(payload.model_dump(exclude_none=True), base)
    if errors:
        raise validation_error("生成设置不合法", {"code": "SCHEDULE_INVALID", "errors": errors})
    config_service.save_schedule(db, merged, user_id=getattr(current, "id", None))
    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=current, action="report.schedule.update", target_type="report_schedule",
                     before=base.as_dict(), after=merged.as_dict())
    except Exception:  # noqa: BLE001
        pass
    db.commit()
    return schedule_payload(merged)


__all__ = ["router"]
