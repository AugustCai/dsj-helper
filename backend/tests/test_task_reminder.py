"""超期兜底提醒（docs/18 §4.8 / D6）。

规则：`status='resolved'` 且 `submitted_at < now - N 天` 且 `reminder_sent_at IS NULL`
→ 通知组长 + 管理员，写 `reminder_sent_at`（只发一次），**不改变业务状态**。

覆盖：满 7 天 → 通知；未满 7 天 → 不发；已发过 → 不重复；试运行 → 静默；阈值可配置；
组长解析口径（组织 leader_id）；非 resolved 状态不扫描。
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.core.timeutil import now_utc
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


def _make_resolved(db, *, user_id: int, days_ago: float, title="超期任务"):
    """直接构造一个 resolved 状态、submitted_at 在 N 天前的 ops 任务。"""
    from app.modules.task.models import Task

    now = now_utc()
    row = Task(
        task_no=f"TSK-TEST-{int(now.timestamp())}-{user_id}",
        title=title,
        task_type="ops",
        status="resolved",
        priority="P2",
        category_id=_ops_other_id(db),
        source="manual",
        content_md="问题",
        reporter_name="张伟",
        owner_id=user_id,
        created_by=user_id,
        received_by=user_id,
        assignee_id=user_id,
        received_at=now - timedelta(days=days_ago + 1),
        assigned_at=now - timedelta(days=days_ago + 1),
        submitted_at=now - timedelta(days=days_ago),
        resolved_at=now - timedelta(days=days_ago),
        rejected_count=0,
        due_at=now,
    )
    db.add(row)
    db.flush()
    return row


def _logs(db, task_id):
    from app.modules.alert.models import NotifyLog

    return list(db.execute(select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == task_id)).scalars().all())


# ====================================================================== 基本
def test_remind_when_resolved_over_7_days(b3):
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        task = _make_resolved(db, user_id=b3.users["alice"]["id"], days_ago=8)
        db.commit()
        result = task_reminder.tick(db, now=now_utc())
        db.commit()
        assert result["reminded"] >= 1
        logs = _logs(db, task.id)
        assert logs, "满 7 天必须发兜底提醒"
        assert all("超期" in (r.title or "") for r in logs)
        refreshed = db.get(type(task), task.id)
        assert refreshed.reminder_sent_at is not None
        # 不自动关闭
        assert refreshed.status == "resolved"
    finally:
        db.close()


def test_no_remind_when_within_7_days(b3):
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        task = _make_resolved(db, user_id=b3.users["alice"]["id"], days_ago=3)
        db.commit()
        result = task_reminder.tick(db, now=now_utc())
        db.commit()
        assert result["reminded"] == 0
        assert _logs(db, task.id) == []
    finally:
        db.close()


def test_remind_only_once(b3):
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        task = _make_resolved(db, user_id=b3.users["alice"]["id"], days_ago=10)
        db.commit()
        first = task_reminder.tick(db, now=now_utc())
        db.commit()
        assert first["reminded"] == 1
        second = task_reminder.tick(db, now=now_utc())
        db.commit()
        assert second["reminded"] == 0, "已提醒过不应重复骚扰"
        assert second["scanned"] == 0
    finally:
        db.close()


def test_trial_mode_still_marks_sent_but_silent(b3):
    """试运行：不真发，但仍写 reminder_sent_at（避免试运行结束后集中轰炸）。"""
    from app.modules.audit.router import set_config
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        set_config(db, "trial.enabled", True)
        db.commit()
        task = _make_resolved(db, user_id=b3.users["alice"]["id"], days_ago=9)
        db.commit()
        result = task_reminder.tick(db, now=now_utc())
        db.commit()
        assert result["skipped_trial"] == 1
        assert result["reminded"] == 0
        refreshed = db.get(type(task), task.id)
        assert refreshed.reminder_sent_at is not None
    finally:
        db.close()


def test_configurable_reminder_days(b3):
    from app.modules.audit.router import set_config
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        set_config(db, "task.confirm_reminder_days", 2)
        db.commit()
        assert task_reminder.reminder_days(db) == 2
        task = _make_resolved(db, user_id=b3.users["alice"]["id"], days_ago=3)
        db.commit()
        result = task_reminder.tick(db, now=now_utc())
        db.commit()
        assert result["reminded"] == 1, "阈值改成 2 天后，3 天前提交的应被提醒"
    finally:
        db.close()


def test_non_resolved_tasks_not_scanned(b3):
    from app.modules.task.models import Task
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        now = now_utc()
        row = Task(
            task_no="TSK-PROC-1",
            title="处理中",
            task_type="ops",
            status="processing",
            priority="P2",
            category_id=_ops_other_id(db),
            source="manual",
            content_md="x",
            reporter_name="张伟",
            owner_id=b3.users["alice"]["id"],
            created_by=b3.users["alice"]["id"],
            received_by=b3.users["alice"]["id"],
            assignee_id=b3.users["alice"]["id"],
            submitted_at=now - timedelta(days=30),
            due_at=now,
        )
        db.add(row)
        db.commit()
        result = task_reminder.tick(db, now=now)
        assert result["scanned"] == 0
    finally:
        db.close()


# ====================================================================== 组长解析
def test_notify_includes_org_leader(b3):
    """接收人所属组织的 leader_id 应收到提醒（口径复用 ops.leave_service.org_leader_id）。"""
    from app.modules.task.models import Task
    from app.modules.user.models import SysOrganization
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        org = SysOrganization(name="交易组", leader_id=b3.users["bob"]["id"])
        db.add(org)
        db.flush()
        from app.modules.user.models import SysUser

        alice = db.get(SysUser, b3.users["alice"]["id"])
        alice.org_id = org.id
        db.flush()

        now = now_utc()
        row = Task(
            task_no="TSK-LEADER-1",
            title="组长兜底",
            task_type="ops",
            status="resolved",
            priority="P2",
            category_id=_ops_other_id(db),
            source="manual",
            content_md="x",
            reporter_name="张伟",
            owner_id=alice.id,
            created_by=alice.id,
            received_by=alice.id,
            assignee_id=alice.id,
            submitted_at=now - timedelta(days=10),
            resolved_at=now - timedelta(days=10),
            due_at=now,
        )
        db.add(row)
        db.commit()
        task_reminder.tick(db, now=now)
        db.commit()
        targets = {r.recipient_id for r in _logs(db, row.id)}
        assert b3.users["bob"]["id"] in targets, f"组长应收到兜底提醒，实际收件人 {targets}"
    finally:
        db.close()


def test_heartbeat_written(b3):
    from app.worker import task_reminder

    db = b3.fresh()
    try:
        result = task_reminder.tick(db, now=now_utc())
        db.commit()
        assert "scanned" in result and "reminded" in result
    finally:
        db.close()
