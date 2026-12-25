"""周报三段叙述生成（docs/27 §4.5，2026-12-12 用户定案）。

用户要求"**讲人话**"，并给了三条样例句式：

1. 本周完成工作：`本周完成了xx、xx（运维任务）等几项运维工作，紧急任务xx个、非紧急任务XX个`
   / `完成专项任务XX等几个`
2. 下周工作计划：`继续推进xx、xx等几项运维任务，继续开展XX专项工作`
3. 本周工作总结：进度（`正在开展xx，目前进度20%`）、角色（`主要负责/主要参与`）、专项（`xx专项：完成了xx几个任务`）

本文件的断言**不锁定具体措辞**（文案会微调），只锁定：
- 数字正确（几项、紧急几个、进度多少）；
- 分组正确（运维 vs 专项、完成 vs 进行中、主要负责 vs 参与）；
- 不出现"等 N 项…等 N 项"这类重复；
- 空数据给出有意义的一句话，而不是空白或 "0 项"。
"""
from __future__ import annotations

from app.modules.report.narrative import build_done_summary, build_next_plan, build_weekly_summary


def _item(
    title: str,
    *,
    task_type: str = "ops",
    priority: str = "P3",
    outcome: str | None = None,
    progress: int = 0,
    main: bool = True,
    status: str = "processing",
    status_label: str = "处理中",
    project_id: int | None = None,
    project_name: str | None = None,
) -> dict:
    return {
        "title": title,
        "task_type": task_type,
        "priority": priority,
        "outcome": outcome,
        "progress": progress,
        "is_main_owner": main,
        "status": status,
        "status_label": status_label,
        "project_id": project_id,
        "project_name": project_name,
    }


# ====================================================================== 本周完成工作
def test_done_summary_counts_urgent_and_normal():
    items = [
        _item("甲", outcome="done", priority="P1"),
        _item("乙", outcome="done", priority="P2"),
        _item("丙", outcome="done", priority="P3"),
    ]
    text = build_done_summary(items)
    assert "3 项运维工作" in text
    assert "紧急任务 2 个" in text
    assert "非紧急任务 1 个" in text


def test_done_summary_separates_projects():
    items = [
        _item("运维活", outcome="done"),
        _item("专项活A", task_type="project", outcome="done", project_id=1, project_name="P1专项"),
        _item("专项活B", task_type="project", outcome="done", project_id=1, project_name="P1专项"),
    ]
    text = build_done_summary(items)
    assert "1 项运维工作" in text
    assert "2 项专项任务" in text


def test_done_summary_excludes_unfinished():
    items = [_item("做完的", outcome="done"), _item("没做完的", outcome=None)]
    text = build_done_summary(items)
    assert "做完的" in text
    assert "没做完的" not in text
    assert "1 项运维工作" in text


def test_done_summary_mentions_stopped_separately():
    items = [
        _item("正常完成", outcome="done"),
        _item("被停止的", outcome="stopped"),
    ]
    text = build_done_summary(items)
    assert "停止" in text, "被停止/撤销的要单独交代，不能混进'完成'"


def test_done_summary_empty():
    assert build_done_summary([]) == "本周无已完成的工作。"


# ====================================================================== 下周工作计划
def test_next_plan_from_open_tasks():
    items = [
        _item("进行中的A", progress=40),
        _item("进行中的B", progress=20),
        _item("已完成的", outcome="done"),
    ]
    text = build_next_plan(items)
    assert "继续推进" in text
    assert "2 项运维任务" in text
    assert "已完成的" not in text


def test_next_plan_mentions_status_and_projects():
    items = [
        _item("处理中的", status_label="处理中"),
        _item("待确认的", status="resolved", status_label="待确认"),
        _item("专项进行中", task_type="project", project_id=1, project_name="某专项"),
    ]
    text = build_next_plan(items)
    assert "处理中 1 项" in text and "待确认 1 项" in text
    assert "继续开展" in text and "专项" in text


def test_next_plan_empty():
    text = build_next_plan([_item("完成", outcome="done")])
    assert "无结转任务" in text


# ====================================================================== 本周工作总结
def test_summary_shows_progress():
    items = [
        _item("某任务", progress=20),
        _item("另一任务", progress=80),
    ]
    text = build_weekly_summary(items)
    assert "进度 20%" in text
    assert "进度 80%" in text


def test_summary_role_dimension():
    items = [
        _item("我负责的A", main=True),
        _item("我参与的B", main=False),
        _item("我参与的C", main=False),
    ]
    text = build_weekly_summary(items)
    assert "主要负责" in text
    assert "参与" in text


def test_summary_project_section():
    items = [
        _item("专项完成1", task_type="project", outcome="done", project_id=1, project_name="数据治理一期"),
        _item("专项进行中", task_type="project", progress=50, project_id=1, project_name="数据治理一期"),
    ]
    text = build_weekly_summary(items)
    assert "专项任务情况" in text
    assert "数据治理一期" in text
    assert "已完成 1 个任务" in text
    assert "50%" in text


def test_summary_groups_multiple_projects():
    items = [
        _item("A", task_type="project", progress=30, project_id=1, project_name="专项一"),
        _item("B", task_type="project", progress=50, project_id=2, project_name="专项二"),
    ]
    text = build_weekly_summary(items)
    assert "专项一" in text and "专项二" in text


def test_summary_empty():
    assert build_weekly_summary([]) == "本周无任务记录。"


# ====================================================================== 文案质量约束
def test_no_duplicated_count_phrase():
    """**回归**：曾出现「「A、B、C 等 4 项」等 4 项」这种重复（`_join` 与调用方各拼一次）。

    正确句式是「「A、B、C…」等 4 项」——`」等 N 项` 只应出现一次；
    错误句式是 `…等 4 项」等 4 项`（引号内侧又拼了一次 "等 N 项"）。
    """
    import re

    items = [_item(f"任务{i}", progress=10) for i in range(6)]
    texts = [
        build_done_summary(items + [_item("x", outcome="done")]),
        build_next_plan(items),
        build_weekly_summary(items),
    ]
    for text in texts:
        # 引号内侧不应出现 "等 N 项"（那说明 _join 自己拼了）
        assert not re.search(r"等 \d+ 项」", text), f"引号内侧多拼了计数：{text}"
        # 每句话最多一个 "等 N 项"
        for line in text.split("\n"):
            assert len(re.findall(r"等 \d+ 项", line)) <= 1, f"一句话里重复了计数：{line}"


def test_long_titles_are_truncated():
    long_title = "这是一个非常非常非常长的任务标题用来测试截断逻辑是否生效"
    text = build_done_summary([_item(long_title, outcome="done")])
    assert "…" in text, "长标题必须截断，否则句子读不通"


def test_zero_count_branches_omitted():
    """数量为 0 的分支不输出（避免"完成 0 项"这种没用的句子）。"""
    text = build_done_summary([_item("只有运维", outcome="done", task_type="ops")])
    assert "0 项" not in text


# ====================================================================== 标题清洗（真实数据踩到）
def test_title_status_prefix_stripped():
    """**回归**：演示/历史数据把状态写进标题（`[演示]处理中：实时链路堆积（已超期）`），
    直接进句子会变成"完成了「处理中：实时链路堆积」"这种读不通的话。
    """
    text = build_done_summary(
        [
            _item("[演示]处理中：实时链路堆积（已超期）", outcome="done", priority="P1"),
            _item("【图片反馈】未知反馈人 反馈的问题（时间不详）", outcome="done"),
        ]
    )
    assert "实时链路堆积" in text
    assert "[演示]" not in text, "方括号前缀应被清洗"
    assert "处理中：" not in text, "状态前缀应被清洗"
    assert "（已超期）" not in text


def test_duplicate_titles_deduped_but_count_kept():
    """同名任务只列一次，但"等 N 项"用的是**真实条数**。"""
    items = [_item("[验证] 处理记录附件留痕", outcome="done") for _ in range(3)]
    text = build_done_summary(items)
    assert text.count("处理记录附件留痕") == 1, f"同名任务不应重复列出：{text}"
    assert "3 项运维工作" in text, "计数必须用真实条数"


def test_summary_running_section_dedupes():
    items = [_item("[验证] 附件留痕", progress=40) for _ in range(3)] + [_item("其他任务", progress=20)]
    text = build_weekly_summary(items)
    assert text.count("附件留痕」") <= 1, f"进行中列表也应按标题去重：{text}"


# ====================================================================== 难题与痛点（2026-12-25 自动生成）
def _pain_item(
    title: str,
    *,
    days: float = 0,
    count: int = 1,
    last: str | None = None,
    task_id: int = 1,
) -> dict:
    item = _item(title)
    item.update({"task_id": task_id, "duration_days": days, "progress_count": count, "last_progress": last})
    return item


def test_pain_points_default_when_no_long_task():
    """没有「做了很久」的任务 → 退回默认「无」。"""
    from app.modules.report.narrative import build_pain_points

    items = [_pain_item("短任务", days=0.5, count=1, last="已处理")]
    assert build_pain_points(items) == "无"
    assert build_pain_points([]) == "无"


def test_pain_points_uses_last_progress_of_long_task():
    """做了很久的任务（历时 ≥ 3 天）→ 填它最后一条处理记录的内容。"""
    from app.modules.report.narrative import build_pain_points

    items = [_pain_item("交易库巡检表未更新排查", days=5, count=2, last="联系业务方确认后切换备用链路，已恢复同步")]
    text = build_pain_points(items)
    assert "交易库巡检表未更新排查" in text
    assert "历时 5 天" in text
    assert "最后处理记录：联系业务方确认后切换备用链路，已恢复同步" in text


def test_pain_points_by_progress_count():
    """处理记录 ≥ 5 条也算做了很久（即使历时不足 3 天）。"""
    from app.modules.report.narrative import build_pain_points

    items = [_pain_item("反复排查的同步延迟", days=1, count=6, last="定位为源库长事务，已加索引")]
    text = build_pain_points(items)
    assert "反复排查的同步延迟" in text
    assert "处理记录 6 条" in text
    assert "定位为源库长事务" in text


def test_pain_points_skips_items_without_progress_text():
    from app.modules.report.narrative import build_pain_points

    items = [_pain_item("老任务无记录", days=10, count=9, last=None)]
    assert build_pain_points(items) == "无"


def test_pain_points_sorted_and_capped():
    """按历时倒序，最多列 3 条；同名任务去重。"""
    from app.modules.report.narrative import MAX_PAIN_ITEMS, build_pain_points

    items = [
        _pain_item("A任务", days=4, count=2, last="A最后记录", task_id=1),
        _pain_item("B任务", days=9, count=2, last="B最后记录", task_id=2),
        _pain_item("C任务", days=6, count=2, last="C最后记录", task_id=3),
        _pain_item("D任务", days=3, count=2, last="D最后记录", task_id=4),
        _pain_item("B任务", days=8, count=2, last="B重复记录", task_id=5),
    ]
    text = build_pain_points(items)
    lines = [ln for ln in text.splitlines() if ln.startswith("- ")]
    assert len(lines) == MAX_PAIN_ITEMS
    assert lines[0].startswith("- 「B任务」")
    assert "B最后记录" in lines[0] and "B重复记录" not in text
    assert lines[1].startswith("- 「C任务」")
    assert lines[2].startswith("- 「A任务」")
    assert "D任务" not in text
