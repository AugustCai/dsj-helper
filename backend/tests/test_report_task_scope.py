"""报告任务统计口径修正（docs/18 §16.3 / §20.4）。

**修正前**：`_stats_tasks()` 只按 `created_at ∈ [start,end)` 过滤 → 上期创建、本期关闭的任务
不计入本期完成数，周报出现"本周完成 0 单"却实际干了 5 单。

**修正后**：取三个维度并集：
1. 新建 `created_at ∈ [start,end)`；
2. 完成 `closed_at ∈ [start,end)`（**跨期任务也算**）；
3. 有处理动作 `id IN (SELECT task_id FROM task_progress WHERE created_at ∈ [start,end))`。

另校验「运维任务专项」章节（§16.4）字段：平均响应/处理时长、打回率、来源分布。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.core.permissions import CurrentUser
from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture


def _ops_other_id(db) -> int:
    """取「运维任务 / 其他工作」分类 id（docs/22 起 `task.category_id` NOT NULL）。

    直接构造 `Task(...)` 的测试夹具必须显式给分类；这里查一次拿 id，
    取不到时**建一条**（极少数不走 `seed_task_categories` 的小库），保证造数不因缺分类失败。
    """
    from app.modules.task.categories import get_default_category
    from app.modules.task.models import TaskCategory

    row = get_default_category(db, "ops")
    if row is not None:
        return int(row.id)
    row = TaskCategory(task_type="ops", code="ops_other", name="其他工作", is_system=True, enabled=True, sort=8)
    db.add(row)
    db.flush()
    return int(row.id)

BASE = "/api/v1"


def _utc(**kw) -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**kw)


def _ctx_user(uid=1, admin=True) -> CurrentUser:
    return CurrentUser(
        id=uid, username="u1", display_name="测试员", org_id=None, is_admin=admin, roles=["admin"],
        permissions={"*"}, data_scope="ALL",
    )


def _mk_task(db, **kw):
    from app.modules.task.models import Task

    defaults = dict(
        task_type="ops",
        status="processing",
        priority="P2",
        category_id=_ops_other_id(db),
        source="manual",
        content_md="",
        reporter_name="张伟",
        owner_id=1,
        created_by=1,
        received_by=1,
        assignee_id=1,
    )
    defaults.update(kw)
    row = Task(**defaults)
    db.add(row)
    db.flush()
    return row


# ====================================================================== 口径
def test_cross_period_closed_counted_as_completed_this_period(db):
    """**核心回归**：上期创建、本期关闭 → 计入本期完成数（修正前是 0）。"""
    from app.modules.report.service import _stats_tasks

    _mk_task(
        db,
        task_no="CROSS-1",
        title="上期创建本期关闭",
        status="closed",
        created_at=_utc(days=40),
        closed_at=_utc(days=1),
        resolved_at=_utc(days=1),
    )
    db.commit()

    start = _utc(days=10)
    end = _utc(days=0)
    stats = _stats_tasks(db, _ctx_user(), "all", None, start, end)
    assert stats["task_created"] == 0, "本期没有新建"
    assert stats["task_done"] == 1, "跨期关闭必须计入本期完成数"
    assert stats["task_total_involved"] == 1


def test_created_this_period_without_action_counted_as_created(db):
    from app.modules.report.service import _stats_tasks

    _mk_task(db, task_no="NEW-1", title="本期新建未动", status="received", created_at=_utc(days=2))
    db.commit()
    stats = _stats_tasks(db, _ctx_user(), "all", None, _utc(days=10), _utc(days=0))
    assert stats["task_created"] == 1
    assert stats["task_done"] == 0


def test_task_with_progress_action_this_period_included(db):
    """本期有处理动作（即使创建在上期）也要进入统计。"""
    from app.modules.report.service import _stats_tasks
    from app.modules.task.models import TaskProgress

    task = _mk_task(db, task_no="ACT-1", title="上期创建本期处理", status="processing", created_at=_utc(days=40))
    db.add(TaskProgress(task_id=task.id, actor_id=1, action="process", content="本期动了", created_at=_utc(days=1)))
    db.commit()

    stats = _stats_tasks(db, _ctx_user(), "all", None, _utc(days=10), _utc(days=0))
    assert stats["task_total_involved"] == 1
    assert stats["task_created"] == 0, "不是本期新建"
    assert stats["task_done"] == 0, "还没关闭"


def test_out_of_range_tasks_excluded(db):
    from app.modules.report.service import _stats_tasks

    _mk_task(db, task_no="OLD-1", title="很久以前", status="closed", created_at=_utc(days=100), closed_at=_utc(days=90))
    db.commit()
    stats = _stats_tasks(db, _ctx_user(), "all", None, _utc(days=10), _utc(days=0))
    assert stats["task_total_involved"] == 0


# ====================================================================== 运维任务专项章节
def test_ops_task_section_metrics(db):
    from app.modules.report.service import _stats_tasks

    base = _utc(days=2)
    t = _mk_task(db, task_no="OPS-1", title="运维任务", status="closed", created_at=base, closed_at=_utc(days=1))
    t.received_at = base + timedelta(hours=1)     # 响应 1 小时
    t.submitted_at = base + timedelta(hours=5)    # 处理 4 小时
    t.reporter_org = "交易组"
    t.rejected_count = 1
    _mk_task(db, task_no="OPS-2", title="未关闭", status="processing", created_at=base, reporter_org="清算组", due_at=_utc(days=1))
    db.commit()

    stats = _stats_tasks(db, _ctx_user(), "all", None, _utc(days=10), _utc(days=0))
    ops = stats["ops_task"]
    assert ops["reported"] == 2
    assert ops["closed"] == 1
    assert ops["open"] == 1
    assert ops["avg_response_hours"] == 1.0
    assert ops["avg_handle_hours"] == 4.0
    assert ops["rejected_total"] == 1
    assert ops["reject_rate"] == 0.5
    orgs = {i["org"] for i in ops["by_reporter_org"]}
    assert orgs == {"交易组", "清算组"}
    assert ops["closed_list"] and ops["closed_list"][0]["task_no"] == "OPS-1"
    assert ops["overdue_list"] and ops["overdue_list"][0]["task_no"] == "OPS-2"


def test_report_markdown_contains_ops_section(db):
    from app.modules.report.service import _stats_tasks, render_stats_md

    t = _mk_task(db, task_no="OPS-MD-1", title="写进报告", status="closed", created_at=_utc(days=2), closed_at=_utc(days=1))
    t.reporter_org = "交易组"
    db.commit()
    stats = _stats_tasks(db, _ctx_user(), "all", None, _utc(days=10), _utc(days=0))
    stats["period"] = {"from": "2026-12-01", "to": "2026-12-07", "days": 7}
    md = render_stats_md(stats, "周报")
    assert "运维任务专项" in md
    assert "本期新提出" in md
    assert "平均响应时长" in md
    assert "打回率" in md
    assert "按反馈来源" in md
    assert "交易组" in md


# ====================================================================== 端到端
def test_report_api_includes_ops_stats(b3):
    """走真实接口：创建 → 关闭 一个 ops 任务，再生成周报，断言 stats_json 带 ops_task。"""
    from app.modules.task import service as task_service

    db = b3.fresh()
    try:
        user = _ctx_user(b3.users["admin"]["id"])
        cat_id = b3.categories["ops_other"]  # docs/22：建单必填任务分类
        task = task_service.create_task(
            db, user, title="报告口径任务", task_type="ops", reporter_name="张伟", description="问题", receive_by_self=False,
            category_id=cat_id,
        )
        from app.modules.task import flow as flow_service

        flow_service.flow_receive(db, user, task.id)
        flow_service.flow_start(db, user, task.id)
        flow_service.flow_submit(db, user, task.id, summary="已修复")
        flow_service.flow_confirm(db, user, task.id)
        db.commit()
    finally:
        db.close()

    # 生成报告：显式给定本周区间，覆盖刚建并关闭的任务。
    # ⚠️ 必须用**业务口径**的日期（`today_local()` 按北京时间算自然日），
    # 不能用 `datetime.now(timezone.utc).date()`：在北京时间 00:00–08:00 之间，
    # UTC 还停在前一天，报告区间会漏掉刚创建的任务（跨零点跑测试必挂，真实踩到过）。
    from app.core.timeutil import today_local

    today = today_local()
    resp = b3.client().post(
        f"{BASE}/reports",
        json={
            "report_type": "weekly",
            "scope_type": "all",
            "period_start": (today - timedelta(days=6)).isoformat(),
            "period_end": today.isoformat(),
        },
        headers=b3.headers("admin"),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    report_id = body.get("id")
    assert report_id, body

    detail = b3.client().get(f"{BASE}/reports/{report_id}", headers=b3.headers("admin"))
    assert detail.status_code == 200, detail.text
    body_detail = detail.json()
    stats = body_detail.get("stats") or body_detail.get("stats_json") or {}
    assert "ops_task" in stats, f"报告 stats_json 应包含运维任务专项：{list(stats)}"
    assert stats["ops_task"]["closed"] >= 1
