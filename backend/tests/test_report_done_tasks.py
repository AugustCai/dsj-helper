"""「这周做的任务」口径 + 「本周完成工作」表格（docs/27 §3.3 / §4.5.4）。

核心断言：
1. 只收**本人本周真的动过手**的任务（有处理记录 / 本周闭环 / 更新过步骤）；
2. **只评论一句不算**（必须与他是"直接相关人"且有动作）；
3. 「本周完成工作」只列**有结果**的（已完成/已停止/已撤销/已提交待确认），进行中的不进表。
"""
from __future__ import annotations

from datetime import timedelta

from tests.report_fixtures import make_task, this_week_monday

from app.core.timeutil import now_utc


def _week():
    start = this_week_monday()
    return start, start + timedelta(days=6)


def test_collects_my_tasks_this_week(db):
    from app.modules.report.item_service import collect_my_week_tasks

    t = make_task(db, owner_id=7, title="我本周做完的")
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    assert [i["task_id"] for i in items] == [int(t.id)]
    assert items[0]["outcome"] == "done"
    assert items[0]["closed_this_week"] is True
    assert items[0]["hours"] == 0.5  # 1 条处理记录 × 0.5h


def test_excludes_other_people_tasks(db):
    from app.modules.report.item_service import collect_my_week_tasks

    make_task(db, owner_id=7, title="我的")
    make_task(db, owner_id=8, title="别人的")
    db.commit()
    start, end = _week()
    mine = collect_my_week_tasks(db, 7, start, end)
    assert [i["title"] for i in mine] == ["我的"]


def test_excludes_last_week_tasks(db):
    """上周的任务且本周没动作 → 不进本周周报。"""
    from app.modules.report.item_service import collect_my_week_tasks

    make_task(db, owner_id=7, title="上周的活", closed=False, with_progress=False)
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    assert items == []


def test_comment_only_not_counted(db):
    """只评论一句（有处理记录但与我无关、也不是直接责任人）→ 不算我的工作。

    这里构造：任务 owner 是别人，处理记录是本人写的。按口径"有本人处理记录"应当计入
    （他确实动过手），因此反向验证：**没有**本人处理记录、且本人不是直接责任人 → 不计入。
    """
    from app.modules.report.item_service import collect_my_week_tasks

    t = make_task(db, owner_id=9, title="别人闭环的单", actor_id=9)
    # 让本周闭环，但本人(7) 既不是责任人也没有记录
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    assert items == [], "别人闭环的单不应出现在我的周报"


def test_collaborator_with_progress_is_counted(db):
    """协作者本周写过处理记录 → 计入（他确实做了工作）。"""
    from app.modules.report.item_service import collect_my_week_tasks
    from app.modules.task.models import TaskMember

    t = make_task(db, owner_id=9, title="协作处理的单", closed=False, actor_id=7)
    db.add(TaskMember(task_id=int(t.id), user_id=7, role="collaborator"))
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    assert [i["task_id"] for i in items] == [int(t.id)]
    assert items[0]["outcome"] is None  # 未闭环 → 不进完成工作表


def test_done_table_only_has_results(db):
    from app.modules.report.item_service import collect_my_week_tasks, render_done_table

    make_task(db, owner_id=7, title="完成的", closed=True)
    make_task(db, owner_id=7, title="进行中的", closed=False)
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    table = render_done_table(items)
    assert "完成的" in table
    assert "进行中的" not in table
    assert table.startswith("| 任务分类 | 任务 | 结果 | 完成时间 |")


def test_done_table_empty_placeholder():
    from app.modules.report.item_service import render_done_table

    assert render_done_table([]) == "本周无已完成的工作"


def test_outcome_mapping_stop_reason(db):
    """`stop_reason` 区分 已停止 / 已撤销（不能用同一句"已完成"糊过去）。

    ⚠️ `stop_reason` 是 `0016_task_stop_suspend` 引入的列，本分支（0016 未合并）没有该列：
    此时夹具不设 `stop_reason`，`_outcome_of()` 用 `getattr` 软取 → 一律算「已完成」。
    有该列（合并 0016 后）才区分三种结果——**两种库都要能跑**。
    """
    from app.modules.report.item_service import collect_my_week_tasks, render_done_table
    from app.modules.task.models import Task

    has_stop_reason = hasattr(Task, "stop_reason")
    make_task(db, owner_id=7, title="正常完成的", closed=True)
    if has_stop_reason:
        make_task(db, owner_id=7, title="直接停止的", closed=True, stop_reason="stop")
        make_task(db, owner_id=7, title="撤销的", closed=True, stop_reason="cancel")
    db.commit()
    start, end = _week()
    items = {i["title"]: i for i in collect_my_week_tasks(db, 7, start, end)}
    assert items["正常完成的"]["outcome"] == "done"
    table = render_done_table(list(items.values()))
    assert "已完成" in table
    if has_stop_reason:
        assert items["直接停止的"]["outcome"] == "stopped"
        assert items["撤销的"]["outcome"] == "cancelled"
        assert "已停止" in table and "已撤销" in table


def test_counts():
    from app.modules.report.item_service import counts_of

    assert counts_of([]) == {"task_total": 0, "task_done": 0, "task_carry": 0}
    assert counts_of([{"outcome": "done"}, {"outcome": None}]) == {
        "task_total": 2,
        "task_done": 1,
        "task_carry": 1,
    }


def test_progress_summary_from_my_logs(db):
    from app.modules.report.item_service import collect_my_week_tasks

    make_task(db, owner_id=7, title="有记录", closed=True)
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    assert items and items[0]["progress_summary"], "AI 素材应取到本人处理记录"


def test_category_path_present(db):
    from app.modules.report.item_service import collect_my_week_tasks

    make_task(db, owner_id=7, title="分类检查", closed=True)
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    assert items[0]["category_path"]
    assert items[0]["category_path"] != "未分类"


def test_done_table_escapes_pipe():
    from app.modules.report.item_service import render_done_table

    table = render_done_table(
        [
            {
                "outcome": "done",
                "category_path": "分类|带竖线",
                "task_no": "T-1",
                "title": "标题|含竖线",
                "result_at": now_utc(),
            }
        ]
    )
    assert "\\|" in table, "单元格里的 | 必须转义，否则表格会错列"


def test_sorted_by_priority_then_outcome(db):
    from app.modules.report.item_service import collect_my_week_tasks
    from app.modules.task.models import Task

    t1 = make_task(db, owner_id=7, title="P3未完成", closed=False)
    t1.priority = "P3"
    t2 = make_task(db, owner_id=7, title="P1完成", closed=True)
    t2.priority = "P1"
    db.commit()
    start, end = _week()
    items = collect_my_week_tasks(db, 7, start, end)
    assert [i["title"] for i in items] == ["P1完成", "P3未完成"]
