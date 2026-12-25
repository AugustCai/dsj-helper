"""周报三段叙述的**规则生成器**（docs/27 §4.5 补充，2026-12-12 用户定案）。

## 背景

用户明确：周报要"**讲人话**"、突出成果与重点，**不要罗列任务明细表格**。三段各有口径：

| 章节 | 数据来源 | 写法 |
|------|---------|------|
| 本周完成工作 | **已完成 / 已关闭**的任务 | 按运维/专项分组，统计紧急（P1/P2）与非紧急（P3）数量 |
| 下周工作计划 | **未闭环**的任务状态 + 专项 | 继续推进哪些任务、继续开展哪些专项 |
| 本周工作总结 | 任务**状态** + 任务**角色** + 专项维度 | 进度百分比、主要负责/参与、专项分级述职 |

## 为什么用规则而不是全交给 AI

1. **可复现、可核对**：同一份数据每次生成的句子一致，领导看到"紧急任务 3 个"能在列表里数出来；
2. **AI 只做润色**：`prompt` 里把这三段作为既有文本给它，让它只改写文风、不动数字；
3. AI 不可用（`AI_ENABLED=false`）时，这三段仍然完整可用 —— 周报不会因为 AI 挂掉而变得空泛。

## 口径与边界

- 「紧急」= `priority in (P1, P2)`；「非紧急」= `P3`（任务只有这三档，见 `task.priority`）；
- 进度取 `task.service.progress_of_task()`（**唯一入口**，与列表/导图同源）；
- 「主要负责」= `received_by` 或 `assignee_id` 是我；「主要参与」= 我是协作者/创建人/反馈人但非主要；
- 数量为 0 的分支不输出（避免"完成 0 项"这种没用的句子）。
"""
from __future__ import annotations

from typing import Any

from app.core.logging import get_logger
from app.modules.report import placeholders

logger = get_logger(__name__)

URGENT_PRIORITIES = {"P1", "P2"}

# 列表最多列几个任务标题（"等几项"之前）
MAX_TITLES = 3

# ---- 「难题与痛点」自动生成口径（2026-12-25 用户需求）----
#: 判定「做了很久的任务」：任务历时 ≥ 3 天，或处理记录 ≥ 5 条（满足其一）
LONG_TASK_MIN_DAYS = 3.0
LONG_TASK_MIN_PROGRESS = 5
#: 「难题与痛点」最多列几条任务
MAX_PAIN_ITEMS = 3


def _short(title: str | None, limit: int = 18) -> str:
    """任务标题清洗 + 截短，保证句子可读。

    **去掉标题里的状态前缀**：`[演示]处理中：实时链路堆积` → `实时链路堆积`。
    实测中发现演示/历史数据常把状态写在标题里（`[演示]待确认：xxx`、`（已超期）`），
    直接进句子会变成"完成了「待确认：xxx」"这种读不通的话。
    """
    import re

    t = (title or "").strip()
    # `[演示]` / `【图片反馈】` 这类方括号前缀
    t = re.sub(r"^[\[【][^\]】]*[\]】]\s*", "", t)
    # `处理中：` / `待确认：` / `已关闭：` 这类状态前缀
    t = re.sub(r"^(待接收|已接收|已派发|处理中|待确认|已挂起|已关闭)\s*[：:\-]\s*", "", t)
    # `专项：xxx` 前缀（专项任务标题里常带，句子里已有"专项任务"字样，重复了）
    t = re.sub(r"^专项\s*[：:]\s*", "", t)
    # 结尾的 `（已超期）`
    t = re.sub(r"[（(](已超期|超期)[）)]\s*$", "", t)
    t = t.strip() or (title or "").strip()
    if len(t) <= limit:
        return t
    return t[: limit - 1] + "…"


def _progress_of(item: dict[str, Any]) -> int:
    """取进度百分比（`collect_my_week_tasks` 已带 `progress`，源自 `progress_of_task`）。"""
    try:
        return int(item.get("progress") or 0)
    except (TypeError, ValueError):
        return 0


def _titles_of(items: list[dict[str, Any]]) -> list[str]:
    """取一批任务的**清洗后标题**，并按标题去重（保留首次出现顺序）。

    实测：演示/测试数据里常有多张任务标题相同（`[验证] 处理记录附件留痕` 出现 3 次），
    直接列出来会变成"「A、A、A」"这种一眼就是机器拼的句子；去重后句子里只出现一次。

    ⚠️ **计数不能用本函数的返回长度**（那是去重后的个数）——要真实条数就用 `len(原始列表)`。
    调用方统一这样写：`titles, total = _join(_titles_of(xs), len(xs))`。
    """
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        t = _short(it.get("title"))
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _join(titles: list[str], total: int | None = None) -> tuple[str, int]:
    """返回 `(拼好的标题串, 总数)`。

    `A、B、C`（≤3 个）或 `A、B、C…`（>3 个只列前 3 个）。
    `total` 是**真实条数**（去重前）；不传时退化为 `len(titles)`。
    **不在这里拼"等 N 项"** —— 由调用方按自己的句式写（否则会出现"「A、B、C 等 4 项」等 4 项"的重复）。
    """
    if not titles:
        return "", total or 0
    shown = titles[:MAX_TITLES]
    text = "、".join(shown) + ("…" if len(titles) > MAX_TITLES else "")
    return text, total if total is not None else len(titles)


# ====================================================================== 一、本周完成工作
def build_done_summary(items: list[dict[str, Any]]) -> str:
    """「本周完成工作」：只统计**已完成/已关闭**的，按运维/专项分组 + 紧急度。

    例：
      本周完成了「交易库巡检表未更新排查」「扩分区维护」等 3 项运维工作，其中紧急任务 2 个、非紧急任务 1 个。
      完成「一期验收材料」等 2 项专项任务。
    """
    done = [i for i in items if i.get("outcome") in ("done", "stopped", "cancelled")]
    if not done:
        return "本周无已完成的工作。"

    ops = [i for i in done if (i.get("task_type") or "ops") != "project"]
    projects = [i for i in done if (i.get("task_type") or "ops") == "project"]

    lines: list[str] = []
    if ops:
        urgent = [i for i in ops if (i.get("priority") or "P3") in URGENT_PRIORITIES]
        normal = [i for i in ops if (i.get("priority") or "P3") not in URGENT_PRIORITIES]
        titles, total = _join(_titles_of(ops), len(ops))
        lines.append(
            f"本周完成了「{titles}」等 {total} 项运维工作，"
            f"其中紧急任务 {len(urgent)} 个、非紧急任务 {len(normal)} 个。"
        )
    if projects:
        titles, total = _join(_titles_of(projects), len(projects))
        lines.append(f"完成「{titles}」等 {total} 项专项任务。")

    # 单独提一下被停止/撤销的（不能算"完成"，但也要交代）
    stopped = [i for i in done if i.get("outcome") in ("stopped", "cancelled")]
    if stopped:
        titles, total = _join(_titles_of(stopped), len(stopped))
        lines.append(f"另有「{titles}」等 {total} 项任务经确认后停止或撤销。")
    return "\n".join(lines)


# ====================================================================== 二、下周工作计划
def build_next_plan(items: list[dict[str, Any]]) -> str:
    """「下周工作计划」：从**未闭环**任务的状态写。

    例：
      继续推进「金融库同步延迟」「报表缺数排查」等 5 项运维任务，其中待确认 1 项、处理中 3 项。
      继续开展「数据治理一期」等 2 项专项工作。
    """
    open_items = [i for i in items if not i.get("outcome")]
    if not open_items:
        return "本周无结转任务，下周按计划开展常规运维工作。"

    ops = [i for i in open_items if (i.get("task_type") or "ops") != "project"]
    projects = [i for i in open_items if (i.get("task_type") or "ops") == "project"]

    lines: list[str] = []
    if ops:
        titles, total = _join(_titles_of(ops), len(ops))
        by_status: dict[str, int] = {}
        for i in ops:
            label = (i.get("status_label") or i.get("status") or "处理中")
            by_status[label] = by_status.get(label, 0) + 1
        detail = "、".join(f"{k} {v} 项" for k, v in sorted(by_status.items(), key=lambda kv: -kv[1]))
        lines.append(f"继续推进「{titles}」等 {total} 项运维任务，其中{detail}。")
    if projects:
        titles, total = _join(_titles_of(projects), len(projects))
        lines.append(f"继续开展「{titles}」等 {total} 项专项工作。")
    return "\n".join(lines)


# ====================================================================== 三、本周工作总结
def build_weekly_summary(items: list[dict[str, Any]]) -> str:
    """「本周工作总结」：任务**状态** + 任务**角色** + **专项**三个维度，讲人话。

    例：
      本周正在开展「金融库同步延迟」（进度 80%）、「报表缺数排查」（进度 20%）等工作。
      主要承担「交易库巡检表未更新排查」「扩分区维护」等 4 项运维任务，参与「应急预案梳理」等 2 项任务。
      专项任务情况：
      - 数据治理一期：已完成 3 个任务，正在开展「分区治理」等 2 项（进度 50%）。
    """
    if not items:
        return "本周无任务记录。"

    lines: list[str] = []

    # ---- 1) 进行中任务的进度
    running = [i for i in items if not i.get("outcome") and _progress_of(i) > 0]
    running.sort(key=lambda i: -_progress_of(i))
    # 按标题去重后再取前 4 个（演示数据里同名任务很多，不去重会写成「A、A、A」）
    seen_titles: set[str] = set()
    picked: list[dict[str, Any]] = []
    for it in running:
        t = _short(it.get("title"))
        if t and t not in seen_titles:
            seen_titles.add(t)
            picked.append(it)
        if len(picked) >= 4:
            break
    if picked:
        parts = [f"「{_short(i.get('title'))}」（进度 {_progress_of(i)}%）" for i in picked]
        tail = f" 等 {len(running)} 项" if len(running) > len(picked) else ""
        lines.append(f"本周正在开展{'、'.join(parts)}{tail}工作。")

    # ---- 2) 角色维度：主要负责 / 主要参与
    main_items = [i for i in items if i.get("is_main_owner") and (i.get("task_type") or "ops") != "project"]
    part_items = [i for i in items if not i.get("is_main_owner") and (i.get("task_type") or "ops") != "project"]
    if main_items:
        titles, total = _join(_titles_of(main_items), len(main_items))
        lines.append(f"主要负责「{titles}」等 {total} 项运维任务。")
    if part_items:
        titles, total = _join(_titles_of(part_items), len(part_items))
        lines.append(f"参与「{titles}」等 {total} 项任务的推进。")

    # ---- 3) 专项维度（按专项聚合）
    projects = [i for i in items if (i.get("task_type") or "ops") == "project"]
    if projects:
        lines.append("专项任务情况：")
        grouped: dict[Any, dict[str, Any]] = {}
        for it in projects:
            key = it.get("project_id") or 0
            bucket = grouped.setdefault(
                key,
                # 专项名同样要清洗（演示数据里是 `[演示]数据中台迁移`）
                {"name": _short(it.get("project_name"), limit=24) or "未关联专项", "done": [], "doing": []},
            )
            if it.get("outcome"):
                bucket["done"].append(it)
            else:
                bucket["doing"].append(it)
        for bucket in grouped.values():
            segs: list[str] = []
            if bucket["done"]:
                segs.append(f"已完成 {len(bucket['done'])} 个任务")
            if bucket["doing"]:
                titles, total = _join(_titles_of(bucket["doing"]), len(bucket["doing"]))
                avg = round(sum(_progress_of(i) for i in bucket["doing"]) / len(bucket["doing"]))
                segs.append(f"正在开展「{titles}」等 {total} 项（平均进度 {avg}%）")
            if segs:
                lines.append(f"- {bucket['name']}：" + "，".join(segs) + "。")

    if not lines:
        lines.append("本周无任务记录。")
    return "\n".join(lines)


# ====================================================================== 四、本周工作中遇到的难题与痛点
def build_pain_points(items: list[dict[str, Any]]) -> str:
    """「本周工作中遇到的难题与痛点」：**系统自动生成**（2026-12-25 用户需求）。

    口径：挑出「做了很久的任务」（任务历时 ≥ `LONG_TASK_MIN_DAYS` 天，或处理记录 ≥
    `LONG_TASK_MIN_PROGRESS` 条，满足其一），把**该任务最后一条处理记录的内容**填进来；
    按历时 → 处理记录数倒序，最多 `MAX_PAIN_ITEMS` 条；同标题去重。

    没有符合条件的任务（或这些任务都没有处理记录）→ 返回默认值「无」。
    本人仍可在编辑器里改写（重新生成时保留人工版本）。
    """
    candidates: list[tuple[float, int, dict[str, Any], str]] = []
    for it in items:
        last = str(it.get("last_progress") or "").strip()
        if not last:
            continue
        try:
            days = float(it.get("duration_days") or 0)
        except (TypeError, ValueError):
            days = 0.0
        try:
            count = int(it.get("progress_count") or 0)
        except (TypeError, ValueError):
            count = 0
        if days >= LONG_TASK_MIN_DAYS or count >= LONG_TASK_MIN_PROGRESS:
            candidates.append((days, count, it, last))
    if not candidates:
        return placeholders.PAIN_POINTS_DEFAULT

    candidates.sort(key=lambda x: (-x[0], -x[1], -(int(x[2].get("task_id") or 0))))
    lines: list[str] = ["本周耗时较长的任务及最后处理记录："]
    seen: set[str] = set()
    for days, count, it, last in candidates:
        title = _short(it.get("title")) or "未命名任务"
        if title in seen:
            continue
        seen.add(title)
        if days >= LONG_TASK_MIN_DAYS and count >= LONG_TASK_MIN_PROGRESS:
            span = f"历时 {days:g} 天、处理记录 {count} 条"
        elif days >= LONG_TASK_MIN_DAYS:
            span = f"历时 {days:g} 天"
        else:
            span = f"处理记录 {count} 条"
        lines.append(f"- 「{title}」{span}，最后处理记录：{last}")
        if len(seen) >= MAX_PAIN_ITEMS:
            break
    return "\n".join(lines)


# ====================================================================== 统一入口
def build_sections(items: list[dict[str, Any]]) -> dict[str, str]:
    """一次算出四段文本（供 `generate_one` 拼进模板变量）。"""
    return {
        "done_summary": build_done_summary(items),
        "next_plan": build_next_plan(items),
        "weekly_summary": build_weekly_summary(items),
        "pain_points": build_pain_points(items),
    }


__all__ = [
    "build_done_summary",
    "build_next_plan",
    "build_weekly_summary",
    "build_pain_points",
    "build_sections",
    "URGENT_PRIORITIES",
    "LONG_TASK_MIN_DAYS",
    "LONG_TASK_MIN_PROGRESS",
    "MAX_PAIN_ITEMS",
]
