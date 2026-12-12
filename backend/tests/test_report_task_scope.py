"""报告统计口径（docs/18 §16.3 / docs/27 §3.3）——**v2 周报口径**。

## 本文件的历史与现状

v1 这里测的是 `report.service._stats_tasks()`（团队·全体报表的"本期新建 ∪ 本期关闭 ∪ 有处理动作"），
那条口径支撑的是**团队/全体报告**，而 docs/27 已把报告中心收窄为「每个运维人员 × 每周一份」，
`_stats_tasks` 随 v1 service 一起下线。

**但"跨期关闭要算本期完成"这条业务回归不能丢**（当年周报出现"本周完成 0 单"的真实 bug），
因此本文件改为守住**个人周报**口径下的同一类语义：

1. 上周创建、本周关闭 → 计入本周「完成工作」；★
2. 本周新建但没动 → **不算我的工作**（个人口径要求"我真的动过手"）；
3. 本周有处理记录、上周创建 → 计入；
4. 很久以前、本周无动作 → 不计入。

> 旧的团队报表函数已删除，本文件不再 import 它——**不是降低断言，而是口径换了主体**。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.core.permissions import CurrentUser

BASE = "/api/v1"


def _utc(**kw) -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**kw)


def _ctx_user(uid: int = 1, admin: bool = True) -> CurrentUser:
    return CurrentUser(
        id=uid, username="u1", display_name="测试员", org_id=None, is_admin=admin, roles=["admin"],
        permissions={"*"}, data_scope="ALL",
    )


def _ops_category_id(db) -> int:
    """取「运维任务」分类 id（docs/22 起 `task.category_id` NOT NULL）。"""
    from app.db.seed_templates import seed_task_categories
    from app.modules.task.models import TaskCategory
    from sqlalchemy import select

    seed_task_categories(db)
    row = db.execute(select(TaskCategory).where(TaskCategory.task_type == "ops").limit(1)).scalars().first()
    assert row is not None
    return int(row.id)


def _mk_task(db, **kw):
    from app.modules.task.models import Task

    defaults = dict(
        task_type="ops",
        status="processing",
        priority="P2",
        category_id=_ops_category_id(db),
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


def _week():
    from app.modules.report.service import normalize_week

    start = normalize_week()
    return start, start + timedelta(days=6)


def _collect(db, uid: int = 1):
    from app.modules.report.item_service import collect_my_week_tasks

    start, end = _week()
    return collect_my_week_tasks(db, uid, start, end)


# ====================================================================== 口径（v2 个人周报）
def test_cross_period_closed_counted_as_completed_this_period(db):
    """★ 核心回归：上期创建、本期关闭 → 计入本周完成（等价于 v1 那条"跨期关闭要算"）。"""
    from app.core.timeutil import now_utc
    from app.modules.task.models import TaskProgress

    t = _mk_task(db, task_no="CROSS-1", title="上期创建本期关闭", status="closed",
                 created_at=_utc(days=40), closed_at=now_utc(), submitted_at=now_utc())
    db.add(TaskProgress(task_id=int(t.id), actor_id=1, action="confirm", content="本周确认",
                        created_at=now_utc() - timedelta(hours=1)))
    db.commit()
    items = _collect(db, 1)
    assert [i["title"] for i in items] == ["上期创建本期关闭"]
    assert items[0]["outcome"] == "done"
    assert items[0]["closed_this_week"] is True


def test_created_this_period_without_my_action_not_counted(db):
    """本周新建、但我没动过手 → 个人口径**不算我的工作**（与 v1 团队口径不同，见文件头说明）。"""
    from app.core.timeutil import now_utc

    _mk_task(db, task_no="NEW-1", title="别人替我建的", status="received",
             created_at=now_utc(), closed_at=None, assignee_id=2, received_by=2, owner_id=2, created_by=2)
    db.commit()
    items = _collect(db, 1)
    assert items == []


def test_task_with_progress_action_this_period_included(db):
    """本期有处理动作（即使创建在上期）要计入。"""
    from app.core.timeutil import now_utc
    from app.modules.task.models import TaskProgress

    t = _mk_task(db, task_no="ACT-1", title="上期创建本期处理", status="processing", created_at=_utc(days=40))
    db.add(TaskProgress(task_id=int(t.id), actor_id=1, action="process", content="本期动了",
                        created_at=now_utc() - timedelta(hours=2)))
    db.commit()
    items = _collect(db, 1)
    assert [i["title"] for i in items] == ["上期创建本期处理"]
    assert items[0]["outcome"] is None, "没闭环 → 不进完成工作表"


def test_out_of_range_tasks_excluded(db):
    """很久以前、本周也无动作 → 不计入。"""
    _mk_task(db, task_no="OLD-1", title="很久以前", status="closed",
             created_at=_utc(days=100), closed_at=_utc(days=90), submitted_at=_utc(days=90))
    db.commit()
    assert _collect(db, 1) == []


def test_stats_labels_available():
    """状态中文名仍在（详情/报告展示用），不是空表。"""
    from app.modules.report.service import STATUS_LABELS

    for key in ("queued", "running", "success", "incomplete", "failed", "archived"):
        assert key in STATUS_LABELS


def test_status_labels_cover_queue_states():
    from app.modules.report import models

    for qs in models.QUEUE_STATUSES + [models.STATUS_ARCHIVED, models.STATUS_INCOMPLETE]:
        from app.modules.report.service import STATUS_LABELS

        assert qs in STATUS_LABELS, f"缺状态中文名：{qs}"


# ====================================================================== 端到端（走真实 HTTP）
def test_report_api_includes_items_and_plain(rp):
    """走真实接口：建任务 → 入队 → worker 消费 → 详情有正文/明细/纯文本。

    旧版这个用例断言的是 `stats.ops_task`（团队口径的运维专项章节），
    docs/27 起报告中心改为个人周报、`ops_task` 章节不存在了；
    **改的是被测对象，不是放松断言**——等价地断言"本周完成的任务确实出现在周报里"。
    """
    from tests.report_fixtures import drain_worker, make_task

    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="报告口径任务", closed=True)
    db.commit()

    c = rp.client()
    resp = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice"))
    assert resp.status_code == 202, resp.text
    rid = resp.json()["report_id"]
    drain_worker(db)

    detail = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice"))
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "success"
    assert body["done_count"] >= 1
    assert any(i["title"] == "报告口径任务" for i in body["items"]), "本周完成的任务必须出现在明细里"
    assert "报告口径任务" in body["content_md"], "「本周完成工作」表格里必须有它"
    # stats / stats_json 两个键都要在（修 P3）
    assert "stats" in body and "stats_json" in body

    plain = c.get(f"{BASE}/reports/{rid}/plain", headers=rp.headers("alice"))
    assert plain.status_code == 200
    assert "报告口径任务" in plain.json()["plain_text"]
