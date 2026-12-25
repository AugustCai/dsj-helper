"""个人周报取数口径（docs/27 §3.2 / §3.3 / §4.5.4）。

## 「这周做的任务」= 本人本周**真的留下过动作**的任务

⚠️ **不要复用 `task.service.task_in_period_clause`**：那是**统计口径**
（新建 ∪ 关闭 ∪ 有处理动���），用于团队/全体报表；个人周报要的是**贡献归属口径**：

```
A. 本周他闭环/提交的       closed_at/submitted_at ∈ 本周 且 (closed_by/submitted_by = uid)
B. 本周他写过处理记录       task_progress(actor_id=uid, created_at ∈ 本周)
C. 本周他更新过实施步骤     task_subtask 在本周被 uid 动过
AND 与他的关系（my_tasks_clause：接收/处理/创建/负责/反馈/协作者）
    —— 只"评论一句"不算他的工作，必须 A/B/C 至少一条
```

排序：优先级 P1<P2<P3 → 本周完成的在前 → 截止日期早的在前（空值最后）。

## 「本周完成工作」表格（`render_done_table`）

只列**本周有结果**的（`outcome ∈ done/stopped/cancelled/pending_confirm`）；
本周只做了处理记录却没闭环的，**不进这张表**（否则"完成工作"里全是没完成的），
但会计入统计与 AI 摘要素材。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import local_day_start_utc, now_utc
from app.modules.report import placeholders
from app.modules.report.models import ReportItem

logger = get_logger(__name__)

# 结果列口径
OUTCOME_DONE = "done"
OUTCOME_STOPPED = "stopped"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_PENDING_CONFIRM = "pending_confirm"
OUTCOMES = [OUTCOME_DONE, OUTCOME_STOPPED, OUTCOME_CANCELLED, OUTCOME_PENDING_CONFIRM]
OUTCOME_LABELS = {
    OUTCOME_DONE: "已完成",
    OUTCOME_STOPPED: "已停止",
    OUTCOME_CANCELLED: "已撤销",
    OUTCOME_PENDING_CONFIRM: "已提交待确认",
}

PRIORITY_RANK = {"P1": 0, "P2": 1, "P3": 2}
DEFAULT_CATEGORY_PATH = "未分类"

# 工时估算：处理记录条数 × 系数（用户 Q12：显示但标注"估算"）
HOURS_PER_PROGRESS = 0.5

# 明细表最多列多少行（超出折叠）
DONE_TABLE_LIMIT = 30


# ====================================================================== 周期工具
def week_bounds(week_start: date) -> tuple[date, date]:
    """周次开始（周一）→ `(周一, 周日)`。"""
    return week_start, week_start + timedelta(days=6)


def period_bounds_utc(period_start: date, period_end: date) -> tuple[datetime, datetime]:
    """业务日区间 → `[start_utc, end_utc)`（北京时间自然日）。"""
    return local_day_start_utc(period_start), local_day_start_utc(period_end + timedelta(days=1))


# ====================================================================== 取数
def collect_my_week_tasks(db: Session, user_id: int, period_start: date, period_end: date) -> list[dict[str, Any]]:
    """返回本周与 `user_id` 有关、且他确实动过手的任务（含结果/工时/摘要素材）。"""
    start_utc, end_utc = period_bounds_utc(period_start, period_end)
    try:
        from app.modules.dashboard.datasets import has_table
        from app.modules.task.models import Task, TaskProgress
        from app.modules.task.service import _category_map, my_tasks_clause
    except Exception as exc:  # noqa: BLE001 - 任务模块未就绪
        logger.warning("周报取数：任务模块不可用（%s）", exc)
        return []

    if not has_table(db, "task"):
        return []

    # ---- A/B/C 三路"本周他动过手"的条件 ----
    # ⚠️ `task` 表**没有** closed_by / submitted_by 列（只有 closed_at / submitted_at）；
    #    谁关闭的只能从 `task_progress.actor_id` 反查。所以：
    #    A 路（本周闭环）先取本周 closed_at 命中的任务，再用处理记录判定"是不是他关的"。
    activity_clauses = []

    # B：本周他写过处理记录（最可靠的一路，actor_id 是 NOT NULL）
    progress_rows: list[Any] = []
    mine_task_ids: set[int] = set()
    progress_by_task: dict[int, list[Any]] = {}
    if has_table(db, "task_progress"):
        try:
            progress_rows = list(
                db.execute(
                    select(TaskProgress).where(
                        TaskProgress.created_at >= start_utc,
                        TaskProgress.created_at < end_utc,
                    )
                )
                .scalars()
                .all()
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("周报取数：处理记录读取失败（%s）", exc)
            progress_rows = []
        for r in progress_rows:
            if _is_mine_action(r, user_id):
                tid = int(r.task_id)
                mine_task_ids.add(tid)
                progress_by_task.setdefault(tid, []).append(r)
        if mine_task_ids:
            activity_clauses.append(Task.id.in_(mine_task_ids))

    # A：本周他完成/提交的任务（按 closed_at / submitted_at 落在本周命中，这名用户必须与该任务有关系；
    #    真正"是不是他关的"由 B 路的处理记录或 `assigned/received` 关系兜住，避免把别人关的单算给他）
    submit_clauses = [and_(Task.closed_at.isnot(None), Task.closed_at >= start_utc, Task.closed_at < end_utc)]
    open_clause = and_(Task.submitted_at.isnot(None), Task.submitted_at >= start_utc, Task.submitted_at < end_utc)
    activity_clauses.append(or_(*submit_clauses, open_clause))

    # C：本周他更新过实施步骤
    if has_table(db, "task_subtask"):
        try:
            from app.modules.task.models import TaskSubtask

            sub_ids = _subtask_task_ids_of(db, TaskSubtask, user_id, start_utc, end_utc)
            if sub_ids:
                activity_clauses.append(Task.id.in_(sub_ids))
        except Exception as exc:  # noqa: BLE001
            logger.debug("周报取数：实施步骤读取失败（%s）", exc)

    stmt = select(Task).where(or_(*activity_clauses)).where(my_tasks_clause(user_id))
    try:
        tasks = list(db.execute(stmt).scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.warning("周报取数：任务查询失败（%s）", exc)
        return []

    if not tasks:
        return []

    task_ids = [int(t.id) for t in tasks]
    cat_map = _category_map(db, [getattr(t, "category_id", None) for t in tasks])
    mine_progress = {tid: progress_by_task.get(tid, []) for tid in task_ids}
    project_names = _project_names(db, tasks)
    # 全量处理记录（不只本周、不只本人）：给「难题与痛点」取"做了很久的任务的最后一条处理记录"
    all_logs_by_task: dict[int, list[Any]] = {}
    if has_table(db, "task_progress"):
        try:
            all_rows = (
                db.execute(
                    select(TaskProgress)
                    .where(TaskProgress.task_id.in_(task_ids))
                    .order_by(TaskProgress.created_at.asc(), TaskProgress.id.asc())
                )
                .scalars()
                .all()
            )
            for r in all_rows:
                all_logs_by_task.setdefault(int(r.task_id), []).append(r)
        except Exception as exc:  # noqa: BLE001
            logger.debug("周报取数：任务全量处理记录读取失败（%s）", exc)
    now = now_utc()

    items: list[dict[str, Any]] = []
    for t in tasks:
        tid = int(t.id)
        cat = cat_map.get(getattr(t, "category_id", None)) or {}
        outcome, result_at = _outcome_of(t, start_utc, end_utc)
        # A 路兜底：本周闭环但没有任何 B 路记录（比如老数据没有处理记录）时，
        # 只把"关系最直接"的算进来——本人是处理人/接收人，或该任务没有其他人更新过。
        if outcome and not mine_progress.get(tid):
            if not _is_directly_responsible(t, user_id):
                continue
        logs = sorted(mine_progress.get(tid, []), key=lambda r: getattr(r, "created_at", now_utc()))
        all_logs = all_logs_by_task.get(tid, [])
        project_id = getattr(t, "project_id", None)
        items.append(
            {
                "task_id": tid,
                "task_no": getattr(t, "task_no", None),
                "title": getattr(t, "title", None),
                "category_id": getattr(t, "category_id", None),
                "category_path": cat.get("category_path") or cat.get("category_name") or DEFAULT_CATEGORY_PATH,
                "status": getattr(t, "status", None),
                "status_label": _status_label(getattr(t, "status", None)),
                # 供「本周完成工作 / 下周计划 / 工作总结」三段叙述用（docs/27 §4.5）
                "task_type": getattr(t, "task_type", None) or "ops",
                "project_id": int(project_id) if project_id else None,
                "project_name": project_names.get(int(project_id)) if project_id else None,
                "progress": _progress_of(t),
                "is_main_owner": _is_main_owner(t, user_id),
                "priority": getattr(t, "priority", None),
                "due_at": getattr(t, "due_at", None),
                "closed_this_week": outcome in (OUTCOME_DONE, OUTCOME_STOPPED, OUTCOME_CANCELLED),
                "outcome": outcome,
                "result_at": result_at,
                "hours": round(len(logs) * HOURS_PER_PROGRESS, 1) if logs else None,
                "progress_summary": _summarize(logs),
                # 供「难题与痛点」自动生成：耗时长的任务 + 它最后一条处理记录（2026-12-25）
                "duration_days": _duration_days(t, now=now),
                "progress_count": len(all_logs),
                "last_progress": _last_progress_text(all_logs),
                "_sort": (
                    PRIORITY_RANK.get(getattr(t, "priority", None) or "P3", 9),
                    0 if outcome else 1,
                    getattr(t, "due_at", None) or datetime.max,
                ),
            }
        )
    items.sort(key=lambda x: (x["_sort"][0], x["_sort"][1], x["_sort"][2], -(x["task_id"] or 0)))
    for i, item in enumerate(items):
        item["display_order"] = i
        item.pop("_sort", None)
    return items


STATUS_TEXT = {
    "pending_receive": "待接收",
    "received": "已接收",
    "assigned": "已派发",
    "processing": "处理中",
    "resolved": "待确认",
    "suspended": "已挂起",
    "closed": "已关闭",
}


def _status_label(status: str | None) -> str:
    return STATUS_TEXT.get(status or "", status or "处理中")


def _progress_of(task: Any) -> int:
    """任务进度百分比（**唯一入口** `task.service.progress_of_task`，与列表/导图同源）。"""
    try:
        from app.modules.task.service import progress_of_task

        info = progress_of_task(task)
        return int((info or {}).get("percent") or 0)
    except Exception:  # noqa: BLE001 - 进度算不出来不影响周报
        return 0


def _is_main_owner(task: Any, user_id: int) -> bool:
    """是否'主要负责人'：接收人 / 处理人是本人（区分"主要负责"与"参与"）。"""
    for field in ("received_by", "assignee_id"):
        val = getattr(task, field, None)
        if val is not None:
            try:
                if int(val) == int(user_id):
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _project_names(db: Session, tasks: list[Any]) -> dict[int, str]:
    """批量取专项名称（禁止 N+1）。"""
    ids = {int(getattr(t, "project_id")) for t in tasks if getattr(t, "project_id", None)}
    if not ids:
        return {}
    try:
        from app.modules.project.models import Project

        rows = db.execute(select(Project.id, Project.name).where(Project.id.in_(list(ids)))).all()
        return {int(r[0]): str(r[1]) for r in rows}
    except Exception:  # noqa: BLE001
        return {}


def _is_mine_action(row: Any, user_id: int) -> bool:
    """处理记录是否属于本人（`task_progress.actor_id` 是 NOT NULL，以它为准）。"""
    for field in ("actor_id", "created_by", "operator_id", "user_id"):
        val = getattr(row, field, None)
        if val is not None:
            try:
                return int(val) == int(user_id)
            except (TypeError, ValueError):
                continue
    return False


def _is_directly_responsible(task: Any, user_id: int) -> bool:
    """本周闭环、但没有任何本人处理记录时的兜底：本人是否为处理人/接收人/创建人/负责人。

    事件里 **`task_progress` 有 15 个写入点**，但历史数据（v1 之前迁移过来的任务）可能没有记录，
    这时不能因为"没有处理记录"就把本人本周干的活漏掉；也不能把"别人关的单"算给协作者——
    所以只在**直接责任人**身上放行。
    """
    for field in ("assignee_id", "received_by", "created_by", "owner_id"):
        val = getattr(task, field, None)
        if val is not None:
            try:
                if int(val) == int(user_id):
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _subtask_task_ids_of(db: Session, model: Any, user_id: int, start_utc: datetime, end_utc: datetime) -> set[int]:
    """本周被 `user_id` 动过的实施步骤所属主任务 id。

    实施人是多选（`assignee_ids` JSON / 关联表），这里用 `updated_at` + "我是实施人"近似，
    取不到实施人字段时仅按更新时间判定（宽松一点，宁可多收也不漏掉他的工作）。
    """
    try:
        rows = db.execute(select(model).where(model.updated_at >= start_utc, model.updated_at < end_utc)).scalars().all()
    except Exception:  # noqa: BLE001
        return set()
    out: set[int] = set()
    for r in rows:
        assignees = _assignee_ids(r)
        if assignees and int(user_id) not in assignees:
            continue
        tid = getattr(r, "task_id", None)
        if tid:
            out.add(int(tid))
    return out


def _assignee_ids(row: Any) -> set[int]:
    ids: set[int] = set()
    for field in ("assignee_ids", "assignees"):
        raw = getattr(row, field, None)
        if isinstance(raw, (list, tuple, set)):
            for v in raw:
                try:
                    ids.add(int(v))
                except (TypeError, ValueError):
                    continue
        elif isinstance(raw, (int, str)) and str(raw).isdigit():
            ids.add(int(raw))
    single = getattr(row, "assignee_id", None)
    if single:
        try:
            ids.add(int(single))
        except (TypeError, ValueError):
            pass
    return ids


def _outcome_of(task: Any, start_utc: datetime, end_utc: datetime) -> tuple[str | None, datetime | None]:
    """本周的结果（用于「本周完成工作」表格）。

    `stop_reason`（`confirm`/`stop`/`cancel`）是 `0016_task_stop_suspend` 引入的列，
    **在本分支可能不存在**（0016 未合并）。因此用 `getattr` 软取：
    - 有该列且值为 `stop`/`cancel` → 区分「已停止 / 已撤销」；
    - 没有该列（老库 / 本分支）→ 一律算「已完成」（现状行为，与任务列表"已关闭"一致）。
    """
    closed_at = getattr(task, "closed_at", None)
    if closed_at is not None and start_utc <= closed_at < end_utc:
        reason = getattr(task, "stop_reason", None)
        if reason == "stop":
            return OUTCOME_STOPPED, closed_at
        if reason == "cancel":
            return OUTCOME_CANCELLED, closed_at
        return OUTCOME_DONE, closed_at
    submitted_at = getattr(task, "submitted_at", None)
    if submitted_at is not None and start_utc <= submitted_at < end_utc and getattr(task, "status", None) == "resolved":
        return OUTCOME_PENDING_CONFIRM, submitted_at
    return None, None


def _summarize(logs: list[Any], limit: int = 3) -> str | None:
    """取本人本周最后 N 条处理记录的正文摘要（AI 素材）。"""
    from app.modules.report.render_text import markdown_to_plain

    texts: list[str] = []
    for row in logs[-limit:]:
        raw = getattr(row, "content", None) or getattr(row, "note", None) or getattr(row, "summary", None) or ""
        plain = markdown_to_plain(str(raw)).strip()
        if plain:
            texts.append(plain if len(plain) <= 120 else plain[:120] + "…")
    return "；".join(texts) if texts else None


#: 系统自动产生的记录前缀（不是人工处理内容），取"最后一条处理记录"时跳过：
#: `【自动流转】` = 子任务状态变化触发的自动推进；`【实施步骤】` = 子任务新增/修改/指派等动作
_SYSTEM_PROGRESS_PREFIXES = ("【自动流转】", "【实施步骤】")


def _duration_days(task: Any, *, now: datetime | None = None) -> float:
    """任务历时（天）：创建 → 关闭 / 提交 / 当前。用于判定「做了很久的任务」。"""
    created = getattr(task, "created_at", None)
    if created is None:
        return 0.0
    end = getattr(task, "closed_at", None) or getattr(task, "submitted_at", None) or now or now_utc()
    try:
        return round(max((end - created).total_seconds() / 86400.0, 0.0), 1)
    except Exception:  # noqa: BLE001 - 时间字段异常不影响周报
        return 0.0


def _last_progress_text(logs: list[Any], limit: int = 120) -> str | None:
    """任务**最后一条**处理记录的正文（纯文本、截断）；跳过空内容与系统记录（自动流转 / 实施步骤）。"""
    from app.modules.report.render_text import markdown_to_plain

    for row in reversed(logs):
        raw = getattr(row, "content", None) or getattr(row, "note", None) or getattr(row, "summary", None) or ""
        text = str(raw).strip()
        if not text or text.startswith(_SYSTEM_PROGRESS_PREFIXES):
            continue
        plain = markdown_to_plain(text).strip()
        if plain:
            return plain if len(plain) <= limit else plain[: limit - 1] + "…"
    return None


# ====================================================================== 渲染表格
def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "-"
    try:
        from app.core.timeutil import to_local

        return to_local(value).strftime("%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return value.strftime("%m-%d %H:%M")


def _esc(text: Any) -> str:
    """Markdown 表格单元格转义（`|` 会破坏表格结构）。"""
    return str(text or "").replace("|", "\\|").replace("\n", " ").strip()


def render_done_table(items: list[dict[str, Any]], *, limit: int = DONE_TABLE_LIMIT) -> str:
    """「本周完成工作」Markdown 表格（§4.5.4）。"""
    done = [i for i in items if i.get("outcome")]
    if not done:
        return placeholders.NO_DONE_TASKS

    lines = [
        "| 任务分类 | 任务 | 结果 | 完成时间 |",
        "|----------|------|------|----------|",
    ]
    shown = done[:limit]
    for item in shown:
        task_cell = f"{item.get('task_no') or ''} {item.get('title') or ''}".strip()
        lines.append(
            "| {} | {} | {} | {} |".format(
                _esc(item.get("category_path")),
                _esc(task_cell),
                _esc(OUTCOME_LABELS.get(item.get("outcome") or "", item.get("outcome"))),
                _fmt_dt(item.get("result_at")),
            )
        )
    if len(done) > limit:
        lines.append("")
        lines.append(f"> 其余 {len(done) - limit} 条已完成工作见系统明细")
    return "\n".join(lines)


def render_category_table(items: list[dict[str, Any]]) -> str:
    """按任务分类分布（`{{category_table}}`）。"""
    if not items:
        return "本周无任务"
    buckets: dict[str, int] = {}
    for item in items:
        key = item.get("category_path") or DEFAULT_CATEGORY_PATH
        buckets[key] = buckets.get(key, 0) + 1
    total = sum(buckets.values()) or 1
    lines = ["| 任务分类 | 任务数 | 占比 |", "|----------|-------:|-----:|"]
    for name, count in sorted(buckets.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| {_esc(name)} | {count} | {count / total * 100:.0f}% |")
    return "\n".join(lines)


def counts_of(items: list[dict[str, Any]]) -> dict[str, int]:
    """统计口径：参与 / 完成 / 结转。"""
    total = len(items)
    done = len([i for i in items if i.get("outcome") in (OUTCOME_DONE, OUTCOME_STOPPED, OUTCOME_CANCELLED, OUTCOME_PENDING_CONFIRM)])
    return {"task_total": total, "task_done": done, "task_carry": max(total - done, 0)}


def to_report_item(report_id: int, item: dict[str, Any]) -> ReportItem:
    """`collect_my_week_tasks` 的一项 → `ReportItem` ORM。"""
    return ReportItem(
        report_id=report_id,
        task_id=int(item["task_id"]),
        task_no=item.get("task_no"),
        title=item.get("title"),
        category_id=item.get("category_id"),
        category_path=item.get("category_path"),
        status=item.get("status"),
        priority=item.get("priority"),
        closed_this_week=bool(item.get("closed_this_week")),
        outcome=item.get("outcome"),
        result_at=item.get("result_at"),
        hours=item.get("hours"),
        progress_summary=item.get("progress_summary"),
        display_order=int(item.get("display_order") or 0),
    )


__all__ = [
    "collect_my_week_tasks",
    "render_done_table",
    "render_category_table",
    "counts_of",
    "to_report_item",
    "week_bounds",
    "period_bounds_utc",
    "OUTCOME_LABELS",
    "OUTCOMES",
    "DONE_TABLE_LIMIT",
    "HOURS_PER_PROGRESS",
]
