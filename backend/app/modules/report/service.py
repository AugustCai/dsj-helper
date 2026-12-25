"""报告业务层（docs/27 报告中心改版 v1.4）。

## 结构

| 模块 | 职责 |
|------|------|
| `config_service` | 生成设置（星期几/几点/补跑窗口）+ 时间推导 |
| `period_label` | 中文周次「十二月第二周（12-07 ~ 12-13）」 |
| `template_service` | 模板解析/校验/渲染 |
| `item_service` | 「这周做的任务」口径 + 完成工作表 |
| `queue_service` | 批次/排队/认领/进度 |
| `ai_summary` | 「本周工作总结」一段 |
| `render_text` | Markdown → 纯文本（整篇复制） |
| **本文件** | **生成流程编排** + 序列化 + 权限 + 编辑 + 导出 |

## 生成流程（§5.3，worker 调用 `generate_one`）

```
取任务明细 → 算周期标签 → 渲染完成工作表 → 填默认值 → AI 写总结 → 套模板 → 必填校验 → 落库
```

**AI 只写一段**：失败时其余章节仍然完整，不会"整份只剩统计"。

## 与 v1 的口径差异（重要）

- 只有 `weekly` + `user`（月报/团队/专项/全体已归档）；
- **不再同步生成**：`POST /reports` 只入队，返回 202；
- 任务统计口径走 `item_service.collect_my_week_tasks`，**不再用** `_stats_tasks` 的团队口径
  （那份仍保留在 `legacy_stats.py`，只给历史报告与导出的兼容路径用）。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.errors import conflict, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, now_utc, today_local
from app.modules.report import placeholders, template_service
from app.modules.report.item_service import (
    collect_my_week_tasks,
    counts_of,
    period_bounds_utc,
    render_category_table,
    render_done_table,
    to_report_item,
    week_bounds,
)
from app.modules.report.narrative import build_sections
from app.modules.report.models import (
    JOB_TYPE_SINGLE,
    QUEUE_QUEUED,
    QUEUE_SUCCESS,
    REPORT_WEEKLY,
    SCOPE_ALL,  # 本模块是唯一来源（v1 里"先 import 了 core 的同名常量又被覆盖"是潜伏 bug，见 §8 P1）
    SCOPE_PROJECT,
    SCOPE_TEAM,
    SCOPE_USER,
    STATUS_ARCHIVED,
    STATUS_INCOMPLETE,
    STATUS_QUEUED,
    STATUS_SUCCESS,
    TRIGGER_MANUAL,
    Report,
    ReportItem,
    ReportJob,
    ReportVersion,
)
from app.modules.report.period_label import period_label as _period_label
from app.modules.report.period_label import period_range as _period_range
from app.modules.report.queue_service import (
    enqueue_batch,
    enqueue_report,
    get_job_or_404,
    queue_position,
    refresh_job_progress,
)

logger = get_logger(__name__)

SCOPE_LABELS = {SCOPE_USER: "个人", SCOPE_TEAM: "团队", SCOPE_PROJECT: "专项", SCOPE_ALL: "全体"}
STATUS_LABELS = {
    "queued": "排队中",
    "running": "生成中",
    "success": "已生成",
    "incomplete": "待补充",
    "failed": "生成失败",
    "archived": "历史归档",
    "cancelled": "已取消",
    # 旧状态（历史数据兼容）
    "draft": "草稿",
    "open": "待处理",
    "in_progress": "进行中",
    "pending": "等待中",
    "pending_receive": "待接收",
    "received": "已接收",
    "assigned": "已派发",
    "processing": "处理中",
    # 挂起（第 13 轮需求 5）：未闭环，报表统计里必须能认出来
    "suspended": "已挂起",
    "resolved": "待确认",
    "closed": "已关闭",
}


# ====================================================================== 权限
def can_view(db: Session, user: Any, row: Report) -> bool:
    """看：本人 / 管理员 / `report:view:all` / 组长看本组（判定集中在 `access.visible`）。"""
    from app.modules.report.access import visible

    return visible(db, user, row)


def _ensure_visible(db: Session, user: Any, row: Report) -> None:
    from app.modules.report.access import visible

    if not visible(db, user, row):
        raise not_found("报告")


def can_edit(db: Session, user: Any, row: Report) -> bool:
    """编辑正文：**只属于本人**（管理员只看不改，Q3 定案）。"""
    if row.user_id is None:
        return False
    if int(row.user_id) == int(user.id):
        return user.has("report:edit") or user.is_admin
    return False


def can_regenerate(db: Session, user: Any, row: Report) -> bool:
    """重新生成：本人 + `report:regenerate`；或被授了 `report:manage` 的管理动作。"""
    if user.is_admin:
        return True
    if row.user_id is not None and int(row.user_id) == int(user.id):
        return user.has("report:regenerate")
    return user.has("report:manage")


# ====================================================================== 受众
def report_owner_ids(db: Session) -> list[int]:
    """哪些人要自动生周报（§3.2）。

    口径：账号启用 + 有 `operator`/`leader` 内置角色（或持有任务类操作码）；
    **排除纯管理员**（`is_admin` 且没有任务类操作码）；**不看本周有没有任务**
    （有没有任务在生成时决定，见 `generate_one` 与 `empty_report` 开关）。
    """
    try:
        from app.modules.user.models import SysRole, SysUser, SysUserRole
    except Exception:  # noqa: BLE001
        return []
    try:
        rows = db.execute(
            select(SysUser.id, SysUser.is_admin).where(SysUser.status == 1)
        ).all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("周报受众查询失败：%s", exc)
        return []
    if not rows:
        return []

    role_rows = db.execute(select(SysUserRole.user_id, SysRole.code).join(SysRole, SysRole.id == SysUserRole.role_id)).all()
    roles_of: dict[int, set[str]] = {}
    for uid, code in role_rows:
        roles_of.setdefault(int(uid), set()).add(str(code or "").lower())

    out: list[int] = []
    for uid, is_admin in rows:
        codes = roles_of.get(int(uid), set())
        if codes & {"operator", "leader"}:
            out.append(int(uid))
            continue
        if codes & {"admin"}:
            # 内置 admin 角色 = 纯管理员，不产出个人周报
            continue
        if is_admin:
            continue
        # 自定义角色：持有任务类操作码的也算运维人员
        if _has_task_codes(db, int(uid)):
            out.append(int(uid))
    return out


_TASK_CODES = (
    "task:receive",
    "task:submit",
    "task:progress",
    "task:edit",
    "task:create",
    "report:view:team",
    "report:edit",
    "report:regenerate",
)


def _has_task_codes(db: Session, user_id: int) -> bool:
    try:
        from app.modules.user.models import SysPermission, SysRolePermission, SysUserRole

        stmt = (
            select(func.count())
            .select_from(SysUserRole)
            .join(SysRolePermission, SysRolePermission.role_id == SysUserRole.role_id)
            .join(SysPermission, SysPermission.id == SysRolePermission.permission_id)
            .where(SysUserRole.user_id == user_id, SysPermission.code.in_(_TASK_CODES))
        )
        return int(db.execute(stmt).scalar() or 0) > 0
    except Exception:  # noqa: BLE001
        return False


# ====================================================================== 周期
def normalize_week(period_start: date | None = None, ref: date | None = None) -> date:
    """把任意日期规整到所在周的周一（「本周」口径，§5.1.1 v1.4）。"""
    ref = ref or today_local()
    base = period_start or ref
    if isinstance(base, datetime):
        base = base.date()
    return base - timedelta(days=base.weekday())


def latest_week_monday(ref: date | None = None) -> date:
    """最近一个可生成的周次（= 本周，v1.4 用户定案）。"""
    return normalize_week(ref)


def ensure_not_future(period_start: date, ref: date | None = None) -> None:
    """未来周不允许生成（`FUTURE_WEEK`）。「本周」与过去 8 周一律允许。"""
    this_monday = latest_week_monday(ref)
    if period_start > this_monday:
        raise validation_error(
            "不能生成未来周的周报",
            {"code": "FUTURE_WEEK", "latest_week": this_monday.isoformat()},
        )


def default_period(ref: date | None = None) -> tuple[date, date]:
    """默认周期：**本周**（周一 ~ 周日）。"""
    return week_bounds(latest_week_monday(ref))


def resolve_period(period_start: date | None, period_end: date | None = None, ref: date | None = None) -> tuple[date, date]:
    start = normalize_week(period_start, ref)
    end = start + timedelta(days=6)
    if period_end and period_end != end:
        # 只接受"同属一周"的 end（避免生成半周/半月）
        if normalize_week(period_end, ref) != start:
            raise validation_error("统计周期必须是一整周（周一 ~ 周日）", {"code": "INVALID_WEEK"})
    return start, end


# ====================================================================== 生成（worker 调用）
async def generate_one(db: Session, report: Report, *, schedule: Any | None = None) -> Report:
    """生成一份周报（§5.3）。**同步、可被测试直接调用**；异常统一转 `mark_failed`。"""
    from app.modules.report import queue_service
    from app.modules.report.ai_summary import write_summary

    row = report
    started = now_utc()
    # **从库里重新取一次当前行**：`report` 可能来自 `claim_one()` 的另一个事务/另一个会话，
    # 其属性快照与库不一致；后续多次 `commit()` 时 ORM 会把这份旧快照刷回库，
    # 覆盖掉本函数刚算好的 `period_label / title / done_count`（真实踩到）。
    try:
        fresh_row = db.get(Report, int(report.id))
        if fresh_row is not None:
            db.refresh(fresh_row)
            row = fresh_row
    except Exception:  # noqa: BLE001 - 取不到就沿用传入对象
        row = report
    try:
        tpl = template_service.ensure_template(db)
        row.template_id = tpl.id
        row.template_version = tpl.version
        row.stage = "collecting"
        db.commit()

        uid = int(row.user_id or row.scope_id or 0)
        period_start, period_end = row.period_start, row.period_end
        if not uid:
            raise validation_error("周报没有归属人", {"code": "NO_OWNER"})

        # 1) 任务明细（先删后插，同事务：重生成要反映最新数据）
        #
        # ⚠️ **必须用 savepoint 包住"删+插"**：这段之后还有 AI 调用、模板渲染等一堆可能失败的步骤，
        # 而 SQLAlchemy 的 `Session` 一旦进入"flush 失败待回滚"状态，后续任何 commit 都会把
        # **已经执行过的 DML 一起丢掉**（表现为"周报生成成功但明细表空"，真实踩到）。
        # 用 `begin_nested()` 把明细写入隔离成一个 savepoint，失败只丢这一段。
        items = collect_my_week_tasks(db, uid, period_start, period_end)
        try:
            with db.begin_nested():
                db.execute(ReportItem.__table__.delete().where(ReportItem.report_id == int(row.id)))
                for item in items:
                    db.add(to_report_item(int(row.id), item))
                db.flush()
        except Exception as exc:  # noqa: BLE001 - 明细写失败不能让整份周报失败（正文仍可生成）
            logger.warning("周报明细写入失败（已跳过，report=%s）：%s", row.id, exc)

        # 2) 周期标签 + 三段叙述（docs/27 §4.5：规则生成，"讲人话"，不出明细表格）
        label = _period_label(period_start, period_end)
        rng = _period_range(period_start, period_end)
        counts = counts_of(items)
        category_md = render_category_table(items)
        # 规则生成的四段：完成工作 / 下周计划 / 工作总结 / 难题与痛点（2026-12-25 起痛点也自动生成）
        sections = build_sections(items)
        done_summary = sections["done_summary"]
        next_plan = sections["next_plan"]
        weekly_summary = sections["weekly_summary"]
        auto_pain_points = sections.get("pain_points") or placeholders.PAIN_POINTS_DEFAULT
        row.period_label = label.split("（")[0] if label else None
        row.done_count = len([i for i in items if i.get("outcome")])

        from app.modules.task.service import user_name_map

        names = user_name_map(db, [uid])
        user_name = names.get(uid) or f"用户{uid}"
        row.title = f"{user_name}的周报 · {label}"

        alerts: dict[str, Any] = {}
        try:
            alerts = _alerts_brief(db, uid, period_start, period_end)
        except Exception as exc:  # noqa: BLE001 - 预警摘要缺失不影响生成
            logger.debug("周报预警摘要失败：%s", exc)

        # 3) 默认值（用户在正文里可直接改）
        template_row = tpl
        require_star = bool(getattr(schedule, "require_star_sections", False))
        # 本人已人工编辑过（且保存了计划/痛点）时，重生成**保留人工内容**
        if row.content_edited_md and (row.next_plan or "").strip() and row.next_plan != placeholders.NEXT_PLAN:
            next_plan = row.next_plan or next_plan
        # 「难题与痛点」系统自动生成（做了很久的任务 + 最后一条处理记录）；人工改过则保留人工版本
        if row.content_edited_md and (row.pain_points or "").strip():
            pain_points = row.pain_points
        else:
            pain_points = auto_pain_points

        # 4) AI 只做**润色**（三段已由规则生成，AI 不负责产出事实）
        ai_status = "skipped"
        ai_model = None
        ai_degraded = True
        prompt_snapshot = None
        if bool(template_row.ai_enabled):
            row.stage = "ai_generating"
            db.commit()
            ctx_for_ai = {
                "user_name": user_name,
                "period_label": label,
                "period_range": rng,
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
                "report_id": row.id,
                "generated_at": as_iso(now_utc()) or "",
                # 三段草稿：AI 只润色，不产出事实（见 prompt_system）
                "done_summary": done_summary,
                "next_plan": next_plan,
                "weekly_summary": weekly_summary,
            }
            ai = await write_summary(
                db,
                report_id=int(row.id),
                user_id=uid,
                prompt_system=template_row.prompt_system or "",
                prompt_user=template_row.prompt_user or "",
                ctx=ctx_for_ai,
                items=items,
                counts=counts,
                alerts=alerts,
                temperature=float(template_row.ai_temperature) if template_row.ai_temperature is not None else None,
                max_tokens=template_row.ai_max_tokens,
            )
            ai_status = ai["status"]
            ai_model = ai.get("model")
            ai_degraded = bool(ai.get("degraded"))
            prompt_snapshot = {
                "system": template_row.prompt_system,
                "user": template_row.prompt_user,
                "template_version": template_row.version,
            }
            # 润色结果按段回填（AI 返回三段时用 AI 的，否则保留规则文本）
            polished = _split_polished(ai.get("content") or "")
            if polished.get("done_summary"):
                done_summary = polished["done_summary"]
            if polished.get("next_plan"):
                next_plan = polished["next_plan"]
            if polished.get("weekly_summary"):
                weekly_summary = polished["weekly_summary"]

        # 5) 套模板
        row.stage = "rendering"
        db.commit()
        ctx = {
            "user_name": user_name,
            "period_label": label,
            "period_range": rng,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "report_id": row.id,
            "generated_at": as_iso(now_utc()) or "",
            # 三段规则叙述（v1.6 主口径）
            "done_summary": done_summary,
            "next_plan": next_plan,
            "weekly_summary": weekly_summary,
            # 旧变量（自定义模板兼容）
            "done_tasks": done_summary,
            "ai_summary": weekly_summary,
            "pain_points": pain_points,
            "task_total": counts["task_total"],
            "task_done": counts["task_done"],
            "task_carry": counts["task_carry"],
            "category_table": category_md,
            "alert_summary": alerts.get("summary") or "本周无新增预警",
            "facts_json": json.dumps(
                {
                    "user_name": user_name,
                    "period": {"label": label, "range": rng},
                    "counts": counts,
                    "tasks": items,
                },
                ensure_ascii=False,
                default=str,
            )[:12000],
        }
        content_md = template_service.render_body(template_row.body_md or "", ctx)
        missing = template_service.find_missing_sections(template_row.body_md or "", content_md)

        # 6) 必填硬校验（默认关闭；用户 Q6c 定案"难题与痛点不改"，此开关留给需要强制的团队）
        if require_star and missing:
            raise validation_error(
                "必填章节未填写：" + "、".join(missing),
                {"code": "REQUIRED_SECTION_EMPTY", "missing": missing},
            )

        row.next_plan = next_plan
        row.pain_points = pain_points
        # `period_label / done_count / title` 与正文**在同一个事务里**落库（见 `mark_success` 参数说明）：
        # 分两次 commit 时，后一次可能把旧快照刷回去，表现为"正文齐全但 done_count=0 / period_label 为空"。
        queue_service.mark_success(
            db,
            row,
            content_md=content_md,
            missing_sections=missing,
            ai_status=ai_status,
            ai_model=ai_model,
            ai_degraded=ai_degraded,
            template_id=template_row.id,
            template_version=template_row.version,
            prompt_snapshot=prompt_snapshot,
            period_label=(label.split("（")[0] if label else None),
            done_count=len([i for i in items if i.get("outcome")]),
            title=row.title,
        )
        # 生成中又被点了「重新生成」→ 立刻再排一次
        if queue_service.maybe_rerun(db, row):
            db.commit()
        # ⚠️ **用一条显式 UPDATE 保底写回这三个字段**：
        # 本函数内部有多次 `db.commit()`（stage 推进 / mark_success / notify），
        # 一旦 ORM 的脏检查在某次 flush 里用了旧快照，`period_label / title / done_count`
        # 会被刷回 NULL/0（已在真实运行中复现）。ORM 层面无法 100% 保证顺序，
        # 这里用 `update()` 直接落库，**与内容同一次也保证最终值正确**。
        try:
            db.execute(
                update(Report)
                .where(Report.id == int(row.id))
                .values(
                    period_label=(label.split("（")[0] if label else None),
                    done_count=len([i for i in items if i.get("outcome")]),
                    title=row.title,
                )
            )
            db.commit()
        except Exception as exc:  # noqa: BLE001 - 保底写失败不应让整份周报失败
            logger.warning("周报摘要字段回写失败（report=%s）：%s", row.id, exc)
        _notify_owner(db, row, uid, schedule=schedule)
        logger.info("周报生成完成 report=%s user=%s week=%s done=%s ai=%s", row.id, uid, period_start, row.done_count, ai_status)
        return row
    except Exception as exc:  # noqa: BLE001 - 任何异常都落 failed，不能让 worker 循环挂掉
        db.rollback()
        code = getattr(exc, "code", None) or "UNKNOWN"
        msg = getattr(exc, "message", None) or str(exc)
        logger.warning("周报生成失败 report=%s：%s", getattr(report, "id", "?"), msg)
        try:
            fresh = db.get(Report, report.id)
            if fresh is not None:
                queue_service.mark_failed(db, fresh, error_code=str(code), error_msg=str(msg))
                return fresh
        except Exception:  # noqa: BLE001
            db.rollback()
        raise
    finally:
        try:
            if report.started_at is None:
                report.started_at = started
        except Exception:  # noqa: BLE001
            pass


def _split_polished(text: str) -> dict[str, str]:
    """拆 AI 润色结果的三段。

    期望 AI 原样返回带 `【本周完成工作】/【下周工作计划】/【本周工作总结】` 标记的文本；
    找不到标记时**不采用**（返回空 dict）——宁可保留规则生成的准确文本，也不要被 AI 改乱。
    """
    import re

    out: dict[str, str] = {}
    markers = {
        "done_summary": "【本周完成工作】",
        "next_plan": "【下周工作计划】",
        "weekly_summary": "【本周工作总结】",
    }
    positions = []
    for key, marker in markers.items():
        idx = text.find(marker)
        if idx >= 0:
            positions.append((idx, key, marker))
    if len(positions) < 2:
        return {}
    positions.sort()
    for i, (idx, key, marker) in enumerate(positions):
        start = idx + len(marker)
        end = positions[i + 1][0] if i + 1 < len(positions) else len(text)
        chunk = text[start:end].strip()
        chunk = re.sub(r"^[：:\s]+", "", chunk)
        if chunk:
            out[key] = chunk
    return out


def _alerts_brief(db: Session, user_id: int, period_start: date, period_end: date) -> dict[str, Any]:
    """本周预警摘要（`{{alert_summary}}`）：本人负责资源的预警数与闭环数。

    ⚠️ **必须用 savepoint**：本函数在写入 `report_item` 之后调用，任何一步失败
    （缺表 / 缺列 / 缺模型）如果直接 `db.rollback()`，会把**已经 flush 的明细一起回滚**，
    表现为「周报生成了但明细表空」（真实踩到）。用 `db.begin_nested()` 隔离。
    """
    try:
        with db.begin_nested():
            return _alerts_brief_inner(db, user_id, period_start, period_end)
    except Exception as exc:  # noqa: BLE001 - 预警摘要失败不影响生成
        logger.debug("周报预警摘要失败（已忽略）：%s", exc)
        return {}


def _alerts_brief_inner(db: Session, user_id: int, period_start: date, period_end: date) -> dict[str, Any]:
    from app.modules.alert.models import Alert
    from app.modules.dashboard.datasets import has_table
    from app.modules.resource.models import ResourceOwner

    if not has_table(db, "alert") or not has_table(db, "resource_owner"):
        return {}
    start_utc, end_utc = period_bounds_utc(period_start, period_end)
    owned = set(db.execute(select(ResourceOwner.resource_id).where(ResourceOwner.user_id == user_id)).scalars().all())
    if not owned:
        return {"new": 0, "closed": 0, "summary": "本周无新增预警"}
    rows = list(
        db.execute(
            select(Alert.status).where(
                Alert.resource_id.in_(list(owned)),
                Alert.first_fired_at >= start_utc,
                Alert.first_fired_at < end_utc,
            )
        ).scalars().all()
    )
    total = len(rows)
    closed = len([s for s in rows if s in ("resolved", "closed")])
    summary = f"本周新增预警 {total} 条，已闭环 {closed} 条" if total else "本周无新增预警"
    return {"new": total, "closed": closed, "summary": summary}


def _notify_owner(db: Session, row: Report, user_id: int, *, schedule: Any | None = None) -> None:
    """`notify_self` 打开时给本人发站内信（默认关闭，40 人周日同时发会很吵）。"""
    if not getattr(schedule, "notify_self", False):
        return
    try:
        from app.modules.notify.service import BIZ_REPORT, send_inapp

        send_inapp(
            db,
            [user_id],
            title=f"周报已生成：{row.period_label or row.period_start}",
            content="本周周报已自动生成，可查看、补充「下周工作计划」或直接复制全文。",
            link=f"/report?report={row.id}",
            biz_type=BIZ_REPORT,
            biz_id=int(row.id or 0),
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.debug("周报生成通知失败：%s", exc)


# ====================================================================== 入队（API 调用）
def create_my_report(
    db: Session,
    user: Any,
    *,
    period_start: date | None = None,
) -> tuple[Report, ReportJob]:
    """「生成我的周报」：入队并返回 `(报告, 批次)`。"""
    ensure_not_future(normalize_week(period_start), None)
    start, end = resolve_period(period_start)
    job = ReportJob(
        job_type=JOB_TYPE_SINGLE,
        period_start=start,
        period_end=end,
        trigger=TRIGGER_MANUAL,
        total=1,
        status="queued",
        created_by=getattr(user, "id", None),
    )
    db.add(job)
    db.flush()
    row, _created = enqueue_report(
        db,
        user_id=int(user.id),
        period_start=start,
        period_end=end,
        job_id=job.id,
        created_by=getattr(user, "id", None),
    )
    refresh_job_progress(db, job.id)
    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=user, action="report.enqueue", target_type="report", target_id=row.id,
                     after={"week": start.isoformat(), "job_id": job.id})
    except Exception:  # noqa: BLE001
        pass
    return row, job


def regenerate(db: Session, user: Any, report_id: int) -> tuple[Report, ReportJob]:
    row = db.get(Report, report_id)
    if row is None or row.status == STATUS_ARCHIVED:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    if not can_regenerate(db, user, row):
        raise forbidden("只能重新生成自己的周报")
    if row.queue_status == "running":
        row.rerun_requested = True
        db.flush()
        row.regen_count = int(row.regen_count or 0) + 1
        job = db.get(ReportJob, row.job_id) if row.job_id else None
        if job is None:
            job = ReportJob(
                job_type=JOB_TYPE_SINGLE, period_start=row.period_start, period_end=row.period_end,
                trigger=TRIGGER_MANUAL, total=1, status="running", created_by=getattr(user, "id", None),
            )
            db.add(job)
            db.flush()
            row.job_id = job.id
        db.commit()
        return row, job

    job = ReportJob(
        job_type=JOB_TYPE_SINGLE,
        period_start=row.period_start,
        period_end=row.period_end,
        trigger=TRIGGER_MANUAL,
        total=1,
        status="queued",
        created_by=getattr(user, "id", None),
    )
    db.add(job)
    db.flush()
    row, _ = enqueue_report(
        db,
        user_id=int(row.user_id or user.id),
        period_start=row.period_start,
        period_end=row.period_end,
        job_id=job.id,
        created_by=getattr(user, "id", None),
        force_requeue=True,
    )
    row.regen_count = int(row.regen_count or 0) + 1
    refresh_job_progress(db, job.id)
    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=user, action="report.regenerate", target_type="report", target_id=row.id,
                     after={"job_id": job.id, "attempt": row.attempt})
    except Exception:  # noqa: BLE001
        pass
    return row, job


# ====================================================================== 编辑
def get_content(row: Report) -> tuple[str, str]:
    """`(展示用正文, 来源)`；来源 ∈ `edited / system`。"""
    if row.content_edited_md and row.content_edited_md.strip():
        return row.content_edited_md, "edited"
    return row.content_md or "", "system"


def update_content(
    db: Session,
    user: Any,
    report_id: int,
    content_md: str,
    *,
    base_edited_at: str | None = None,
    next_plan: str | None = None,
    pain_points: str | None = None,
    summary: str | None = None,
) -> Report:
    row = db.get(Report, report_id)
    if row is None or row.status == STATUS_ARCHIVED:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    if not can_edit(db, user, row):
        raise forbidden("只能编辑自己的周报")
    if row.queue_status in ("queued", "running"):
        raise conflict("REPORT_NOT_READY", "周报正在生成中，请生成完成后再编辑")
    if not (content_md or "").strip():
        raise validation_error("正文不能为空")
    # 乐观锁
    if base_edited_at and row.edited_at is not None:
        current = as_iso(row.edited_at)
        if current and current != base_edited_at:
            raise conflict("EDIT_CONFLICT", "周报已在别处修改，请刷新后再改")
    row.content_edited_md = content_md
    row.edited_by = getattr(user, "id", None)
    row.edited_at = now_utc()
    row.edit_count = int(row.edit_count or 0) + 1
    if next_plan is not None:
        row.next_plan = next_plan
    if pain_points is not None:
        row.pain_points = pain_points
    # 必填章节重算（编辑后可能补齐了）
    try:
        tpl = template_service.ensure_template(db)
        row.missing_sections = template_service.find_missing_sections(tpl.body_md or "", content_md)
        if row.queue_status == QUEUE_SUCCESS:
            row.status = STATUS_INCOMPLETE if row.missing_sections else STATUS_SUCCESS
    except Exception:  # noqa: BLE001
        pass
    _save_version(db, row, content_md, save_type="manual", summary=summary, user_id=getattr(user, "id", None))
    db.flush()
    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=user, action="report.edit", target_type="report", target_id=row.id,
                     after={"edit_count": row.edit_count, "missing": row.missing_sections})
    except Exception:  # noqa: BLE001
        pass
    return row


def reset_content(db: Session, user: Any, report_id: int) -> Report:
    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    if not can_edit(db, user, row):
        raise forbidden("只能编辑自己的周报")
    row.content_edited_md = None
    row.edited_at = now_utc()
    _save_version(db, row, row.content_md or "", save_type="manual", summary="恢复系统版本", user_id=getattr(user, "id", None))
    db.flush()
    return row


def _save_version(db: Session, row: Report, content_md: str, *, save_type: str, summary: str | None, user_id: int | None) -> ReportVersion:
    no = int(
        db.execute(select(func.max(ReportVersion.version_no)).where(ReportVersion.report_id == row.id)).scalar() or 0
    ) + 1
    ver = ReportVersion(
        report_id=int(row.id),
        version_no=no,
        content_md=content_md,
        save_type=save_type,
        summary=(summary or "")[:255] or None,
        created_by=user_id,
    )
    db.add(ver)
    db.flush()
    return ver


def list_versions(db: Session, user: Any, report_id: int) -> list[dict[str, Any]]:
    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    rows = (
        db.execute(select(ReportVersion).where(ReportVersion.report_id == row.id).order_by(ReportVersion.version_no.desc()))
        .scalars()
        .all()
    )
    return [
        {
            "id": r.id,
            "version_no": r.version_no,
            "save_type": r.save_type,
            "summary": r.summary,
            "created_by": r.created_by,
            "created_at": as_iso(r.created_at),
            "length": len(r.content_md or ""),
        }
        for r in rows
    ]


def get_version(db: Session, user: Any, report_id: int, version_no: int) -> dict[str, Any]:
    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    ver = (
        db.execute(
            select(ReportVersion).where(ReportVersion.report_id == row.id, ReportVersion.version_no == version_no)
        )
        .scalars()
        .first()
    )
    if ver is None:
        raise not_found("版本")
    return {
        "version_no": ver.version_no,
        "content_md": ver.content_md,
        "save_type": ver.save_type,
        "summary": ver.summary,
        "created_at": as_iso(ver.created_at),
    }


def restore_version(db: Session, user: Any, report_id: int, version_no: int) -> Report:
    data = get_version(db, user, report_id, version_no)
    row = db.get(Report, report_id)
    assert row is not None
    if not can_edit(db, user, row):
        raise forbidden("只能编辑自己的周报")
    if row.queue_status in ("queued", "running"):
        raise conflict("REPORT_NOT_READY", "周报正在生成中，请生成完成后再编辑")
    row.content_edited_md = data["content_md"]
    row.edited_by = getattr(user, "id", None)
    row.edited_at = now_utc()
    row.edit_count = int(row.edit_count or 0) + 1
    _save_version(db, row, data["content_md"], save_type="restore", summary=f"恢复第 {version_no} 版", user_id=getattr(user, "id", None))
    db.flush()
    return row


# ====================================================================== 序列化
def serialize(row: Report, *, with_content: bool = True, user_name: str | None = None, queue_position_value: int | None = None) -> dict[str, Any]:
    content, source = get_content(row) if with_content else ("", "system")
    out: dict[str, Any] = {
        "id": row.id,
        "report_type": row.report_type,
        "period_start": row.period_start.isoformat() if row.period_start else None,
        "period_end": row.period_end.isoformat() if row.period_end else None,
        "period_label": row.period_label or (_period_label(row.period_start, row.period_end).split("（")[0] if row.period_start and row.period_end else None),
        "period_range": _period_range(row.period_start, row.period_end) if row.period_start and row.period_end else None,
        "scope_type": row.scope_type,
        "scope_id": row.scope_id,
        "scope_label": SCOPE_LABELS.get(row.scope_type),
        "user_id": row.user_id,
        "user_name": user_name,
        "title": row.title,
        "status": row.status,
        "queue_status": row.queue_status,
        "stage": row.stage,
        "job_id": row.job_id,
        "attempt": row.attempt,
        "regen_count": row.regen_count,
        "rerun_requested": bool(row.rerun_requested),
        "queue_position": queue_position_value,
        "ai_generated": bool(row.ai_generated),
        "ai_status": row.ai_status,
        "ai_model": row.ai_model,
        "ai_degraded": bool(row.ai_degraded),
        "missing_sections": row.missing_sections or [],
        "done_count": int(row.done_count or 0),
        "template_version": row.template_version,
        "error_code": row.error_code,
        "error_msg": row.error_msg,
        "edit_count": int(row.edit_count or 0),
        "edited_by": row.edited_by,
        "edited_at": as_iso(row.edited_at),
        "is_edited": bool(row.content_edited_md and row.content_edited_md.strip()),
        "content_source": source,
        "created_by": row.created_by,
        "created_at": as_iso(row.created_at),
        "queued_at": as_iso(row.queued_at),
        "started_at": as_iso(row.started_at),
        "finished_at": as_iso(row.finished_at),
        "duration_ms": row.duration_ms,
    }
    if with_content:
        out["content_md"] = content
        out["raw_content_md"] = row.content_md
        out["next_plan"] = row.next_plan
        out["pain_points"] = row.pain_points
        out["stats"] = row.stats_json
        out["stats_json"] = row.stats_json  # 修 P3：前端历史上读的是 stats_json，两个键都给
    return out


def serialize_detail(db: Session, user: Any, row: Report) -> dict[str, Any]:
    from app.modules.task.service import user_name_map

    names = user_name_map(db, [row.user_id])
    out = serialize(row, with_content=True, user_name=names.get(row.user_id), queue_position_value=queue_position(db, row))
    out["items"] = list_items(db, int(row.id))
    # 权限快照（前端据此决定按钮显隐；后端接口仍各自校验）
    tpl = None
    try:
        tpl = template_service.ensure_template(db)
    except Exception:  # noqa: BLE001
        tpl = None
    out["permissions"] = {
        "can_edit": can_edit(db, user, row),
        "can_regenerate": can_regenerate(db, user, row),
        "can_view": True,
    }
    if tpl is not None:
        out["sections"] = template_service.extract_sections(tpl.body_md or "")
        out["template"] = {"id": tpl.id, "version": tpl.version, "name": tpl.name}
    return out


def list_items(db: Session, report_id: int) -> list[dict[str, Any]]:
    rows = (
        db.execute(select(ReportItem).where(ReportItem.report_id == report_id).order_by(ReportItem.display_order.asc(), ReportItem.id.asc()))
        .scalars()
        .all()
    )
    return [
        {
            "task_id": r.task_id,
            "task_no": r.task_no,
            "title": r.title,
            "category_id": r.category_id,
            "category_path": r.category_path,
            "status": r.status,
            "priority": r.priority,
            "outcome": r.outcome,
            "closed_this_week": bool(r.closed_this_week),
            "result_at": as_iso(r.result_at),
            "hours": float(r.hours) if r.hours is not None else None,
            "progress_summary": r.progress_summary,
            "display_order": r.display_order,
        }
        for r in rows
    ]


# ====================================================================== 查询
def list_reports(
    db: Session,
    user: Any,
    *,
    params: PageParams,
    scope: str = "mine",
    week: date | None = None,
    status: str | None = None,
    report_type: str | None = None,
) -> dict[str, Any]:
    from app.modules.report.access import visible_filter
    from app.modules.task.service import user_name_map

    stmt = select(Report)
    if scope == "mine":
        stmt = stmt.where(Report.user_id == getattr(user, "id", None))
    else:
        if not (user.is_admin or user.has("report:view:all") or user.has("report:view:team")):
            raise forbidden("无权查看他人周报")
        clause = visible_filter(db, user)
        if clause is not None:
            stmt = stmt.where(clause)
    if week is not None:
        stmt = stmt.where(Report.period_start == normalize_week(week))
    if status:
        stmt = stmt.where(Report.status == status)
    else:
        # 默认不混入历史归档（月报等），要看需显式 status=archived
        stmt = stmt.where(Report.status != STATUS_ARCHIVED)
    if report_type:
        stmt = stmt.where(Report.report_type == report_type)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, Report, params.sort or "-period_start", allowed={"id", "created_at", "period_start", "updated_at"}).offset(params.offset).limit(params.limit)
    rows = list(db.execute(stmt).scalars().all())
    names = user_name_map(db, {r.user_id for r in rows})
    items = []
    for r in rows:
        item = serialize(r, with_content=False, user_name=names.get(r.user_id))
        if r.queue_status == QUEUE_QUEUED:
            item["queue_position"] = queue_position(db, r)
        items.append(item)
    return make_page(items, total, params)


def get_report(db: Session, user: Any, report_id: int) -> dict[str, Any]:
    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    # worker 在**另一个会话**里改过这一行（生成、标记成功、写明细），
    # 当前会话里的对象可能是旧快照（`expire_on_commit=False` 的 flap）→ 强制刷新，
    # 否则详情会显示"已生成"但 done_count=0 / items 为空（真实踩到）。
    try:
        db.refresh(row)
    except Exception:  # noqa: BLE001 - 刷新失败不影响读取
        pass
    return serialize_detail(db, user, row)


def delete_report(db: Session, user: Any, report_id: int) -> dict[str, Any]:
    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    own = row.user_id is not None and int(row.user_id) == int(user.id)
    if not (own or user.has("report:delete") or user.has("report:manage")):
        raise forbidden("只能删除自己生成的报告")
    db.execute(ReportItem.__table__.delete().where(ReportItem.report_id == row.id))
    db.delete(row)
    db.flush()
    return {"ok": True, "id": report_id}


# ====================================================================== 导出 / 复制
def export_report(db: Session, user: Any, report_id: int, fmt: str = "md") -> tuple[str, str, str]:
    from app.modules.task.markdown_render import html_page, render_markdown

    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    content, _src = get_content(row)
    title = row.title or f"周报-{report_id}"
    safe_title = title.replace("/", "-").replace(" ", "_")
    if fmt == "html":
        body = render_markdown(content)
        html = html_page(title, body, watermark_text="内部资料 · 请勿外传")
        return html, "text/html; charset=utf-8", f"{safe_title}.html"
    if fmt == "txt":
        from app.modules.report.render_text import markdown_to_plain

        return markdown_to_plain(content), "text/plain; charset=utf-8", f"{safe_title}.txt"
    return content, "text/markdown; charset=utf-8", f"{safe_title}.md"


def plain_payload(db: Session, user: Any, report_id: int) -> dict[str, Any]:
    """「整篇复制」：纯文本 + 原始 Markdown + 来源标识（§6.4.1）。"""
    from app.modules.report.render_text import markdown_to_plain

    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    _ensure_visible(db, user, row)
    content, source = get_content(row)
    return {"plain_text": markdown_to_plain(content), "plain_md": content, "source": source}


def plain_from_md(content_md: str) -> dict[str, Any]:
    """编辑态"复制当前编辑器内容"：把前端发来的 Markdown 转纯文本，**不落库、不改 edit_count**。"""
    from app.modules.report.render_text import markdown_to_plain

    return {"plain_text": markdown_to_plain(content_md or ""), "source": "draft"}


def preview_stats(db: Session, user: Any, *, period_start: date | None = None) -> dict[str, Any]:
    """生成前的统计预览（不落库）：本周任务明细 + 计数。"""
    start, end = resolve_period(period_start)
    items = collect_my_week_tasks(db, int(user.id), start, end)
    counts = counts_of(items)
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat(), "label": _period_label(start, end)},
        "counts": counts,
        "tasks": items,
        "done_table": render_done_table(items),
    }


__all__ = [
    "can_view",
    "can_edit",
    "can_regenerate",
    "report_owner_ids",
    "normalize_week",
    "latest_week_monday",
    "ensure_not_future",
    "default_period",
    "resolve_period",
    "generate_one",
    "create_my_report",
    "regenerate",
    "serialize",
    "serialize_detail",
    "list_reports",
    "get_report",
    "delete_report",
    "export_report",
    "plain_payload",
    "plain_from_md",
    "preview_stats",
    "get_content",
    "update_content",
    "reset_content",
    "list_versions",
    "get_version",
    "restore_version",
    "list_items",
    "SCOPE_LABELS",
    "STATUS_LABELS",
]
