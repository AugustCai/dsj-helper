"""任务催办（第 18 轮）：手动催办 + 超期自动催办。

规则（用户确认版）：
- 仅任务负责人（`task.received_by`）可手动催办，管理员/组长非负责人也不行；
- 收件人 = 处理人 ∪ 协作人 ∪ 未完成步骤的实施人；同一人多角色只发 1 条；
- 每任务每自然日（Asia/Shanghai）最多 1 次，手动与系统自动共用额度（`task_urge_log` 唯一键）；
- 超期自动催办每天 08:00 后由 worker 执行一次；排除待接收/待确认/已挂起/已关闭；
- 通知文案与审核稿一致（标题/正文/链接/level=warning）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from tests.test_b3_sample import _make_user, api_ok, b3  # noqa: F401 - fixture

BASE = "/api/v1"
# 北京时间 2026-12-17 08:05（UTC 00:05），便于验证 08:00 调度与「超期 N 天」
NOW = datetime(2026, 12, 17, 0, 5)
NEXT_DAY = NOW + timedelta(days=1)


def _create(ctx, who="alice", **payload):
    body = {
        "task_type": "ops",
        "title": "延迟排查任务",
        "reporter_name": "张伟",
        "description": "问题描述",
        "category_id": ctx.categories["ops_other"],
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _post(ctx, task_id, action, who="alice", **payload):
    return ctx.client().post(f"{BASE}/tasks/{task_id}/{action}", json=payload, headers=ctx.headers(who))


def _urge_logs(ctx, task_id):
    from app.modules.alert.models import NotifyLog

    db = ctx.fresh()
    try:
        rows = db.execute(
            select(NotifyLog).where(
                NotifyLog.biz_type == "task",
                NotifyLog.biz_id == task_id,
                NotifyLog.title.like("%催办%"),
            )
        ).scalars().all()
        return list(rows)
    finally:
        db.close()


def _urge_rows(ctx, task_id):
    from app.modules.task.models import TaskUrgeLog

    db = ctx.fresh()
    try:
        return list(
            db.execute(select(TaskUrgeLog).where(TaskUrgeLog.task_id == task_id)).scalars().all()
        )
    finally:
        db.close()


def _set_due(ctx, task_id, due):
    from app.modules.task.models import Task

    row = ctx.db.get(Task, task_id)
    row.due_at = due
    ctx.db.commit()


# ====================================================================== 手动催办
def test_manual_urge_only_responsible_and_dedupes_recipients(b3):
    from app.modules.alert.models import NotifyLog

    alice, bob, admin = b3.users["alice"]["id"], b3.users["bob"]["id"], b3.users["admin"]["id"]

    task = _create(
        b3,
        assignee_id=bob,
        collaborator_ids=[bob, admin],
    )
    tid = task["id"]
    assert task["status"] == "assigned"

    # 未完成步骤：bob + alice（负责人本人应被剔除）+ admin
    api_ok(
        b3.client().post(
            f"{BASE}/tasks/{tid}/subtasks",
            json={"title": "排查同步延迟", "assignee_ids": [bob, alice, admin]},
            headers=b3.headers("alice"),
        ),
        201,
    )
    # 详情状态块：负责人可见可催办；收件人去重后 2 人（bob / admin）
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    urge = detail["urge"]
    assert urge["is_responsible"] is True and urge["allowed"] is True
    assert urge["recipient_count"] == 2 and urge["today"] is None

    # 非负责人（处理人 / 管理员）一律 403
    r_bob = _post(b3, tid, "urge", who="bob")
    assert r_bob.status_code == 403 and r_bob.json()["code"] == "FORBIDDEN", r_bob.text
    r_admin = _post(b3, tid, "urge", who="admin")
    assert r_admin.status_code == 403, f"管理员不是负责人也不能催办：{r_admin.text}"

    # 负责人催办成功
    out = api_ok(_post(b3, tid, "urge", who="alice"))
    assert out["ok"] is True and out["notified_count"] == 2
    assert sorted(out["recipient_ids"]) == sorted([bob, admin])
    assert out["source"] == "manual"

    logs = _urge_logs(b3, tid)
    assert len(logs) == 2, f"同一人多角色/多步骤只能收 1 条，实际 {len(logs)} 条"
    by_uid = {r.recipient_id: r for r in logs}
    assert set(by_uid) == {bob, admin}
    assert alice not in by_uid, "催办人本人不应收到催办通知"

    bob_log = by_uid[bob]
    assert bob_log.title == f"任务催办：{task['task_no']}"
    assert "任务「延迟排查任务」已被 爱丽丝 催办，请尽快跟进处理。" in bob_log.content
    assert "当前状态：已派发；" in bob_log.content
    assert "你的角色：处理人、步骤实施人。" in bob_log.content
    assert bob_log.link == f"/task/{tid}"
    assert bob_log.level == "warning" and bob_log.status == "sent"
    assert "你的角色：协作人、步骤实施人。" in by_uid[admin].content
    assert "截止时间：" in bob_log.content and "你的角色：" in by_uid[admin].content

    # 同日再次催办 → 409，不产生新通知
    r_again = _post(b3, tid, "urge", who="alice")
    assert r_again.status_code == 409, r_again.text
    body = r_again.json()
    assert body["code"] == "TASK_URGED_TODAY"
    assert "今日已催办" in body["message"] and "每天只能催办一次" in body["message"]
    assert len(_urge_logs(b3, tid)) == 2

    # 详情变为已催办，按钮置灰
    detail2 = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    urge2 = detail2["urge"]
    assert urge2["allowed"] is False and urge2["today"]["source"] == "manual"
    assert urge2["today"]["operator_name"] == "爱丽丝"
    assert urge2["today"]["recipient_count"] == 2
    assert "今日已催办" in urge2["reason"]

    # 负责人之外的人看详情：is_responsible=false / allowed=false
    detail_bob = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("bob")))
    assert detail_bob["urge"]["is_responsible"] is False and detail_bob["urge"]["allowed"] is False


def test_manual_urge_no_recipients_does_not_consume_quota(b3):
    bob = b3.users["bob"]["id"]
    disabled = _make_user(b3.db, username="b3_disabled", display_name="停用用户")
    from app.modules.user.models import SysUser

    b3.db.get(SysUser, disabled).status = 0
    b3.db.commit()

    task = _create(b3, collaborator_ids=[disabled])
    tid = task["id"]

    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["urge"]["is_responsible"] is True
    assert detail["urge"]["allowed"] is False
    assert "没有可催办" in detail["urge"]["reason"]

    r = _post(b3, tid, "urge", who="alice")
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR", r.text
    assert _urge_rows(b3, tid) == []
    assert _urge_logs(b3, tid) == []

    # 派发后即可催办（当天未消耗额度）
    api_ok(_post(b3, tid, "assign", who="alice", assignee_id=bob))
    out = api_ok(_post(b3, tid, "urge", who="alice"))
    assert out["notified_count"] == 1 and out["recipient_ids"] == [bob]


def test_manual_urge_blocked_for_resolved_closed_suspended(b3):
    bob = b3.users["bob"]["id"]
    task = _create(b3, assignee_id=bob)
    tid = task["id"]
    api_ok(_post(b3, tid, "start", who="bob"))
    api_ok(_post(b3, tid, "submit", who="bob", summary="已处理"))

    # resolved（待确认）：负责人应去确认/打回，不能催办
    r = _post(b3, tid, "urge", who="alice")
    assert r.status_code == 409 and r.json()["code"] == "TASK_NOT_URGEABLE", r.text
    assert "待确认" in r.json()["message"]

    api_ok(_post(b3, tid, "confirm", who="alice"))
    r = _post(b3, tid, "urge", who="alice")
    assert r.status_code == 409 and r.json()["code"] == "TASK_NOT_URGEABLE"
    assert "已关闭" in r.json()["message"]

    # 挂起：恢复后再催办
    task2 = _create(b3, assignee_id=bob)
    tid2 = task2["id"]
    api_ok(_post(b3, tid2, "start", who="bob"))
    api_ok(_post(b3, tid2, "suspend", who="alice", reason="等待上游窗口"))
    r2 = _post(b3, tid2, "urge", who="alice")
    assert r2.status_code == 409 and r2.json()["code"] == "TASK_NOT_URGEABLE"
    assert "挂起" in r2.json()["message"]


# ====================================================================== 系统超期自动催办
def test_auto_urge_due_tasks_daily_once(b3):
    from app.modules.task import urge as urge_service
    from app.modules.task.models import TaskUrgeLog
    from app.worker import task_urge
    from app.core.permissions import _load_user
    from app.core.errors import AppError

    alice, bob, admin = b3.users["alice"]["id"], b3.users["bob"]["id"], b3.users["admin"]["id"]
    task = _create(b3, assignee_id=bob, collaborator_ids=[admin])
    tid = task["id"]
    _set_due(b3, tid, NOW - timedelta(days=2))

    db = b3.fresh()
    try:
        stats = task_urge.tick(db, now=NOW)
        db.commit()
        assert stats["scanned"] == 1 and stats["urged"] == 1 and stats["notified"] == 2, stats
    finally:
        db.close()

    logs = _urge_logs(b3, tid)
    assert len(logs) == 2
    by_uid = {r.recipient_id: r for r in logs}
    assert set(by_uid) == {bob, admin}
    assert alice not in by_uid
    b_log = by_uid[bob]
    assert b_log.title == f"任务超期催办：{task['task_no']}"
    assert "已超期 2 天" in b_log.content and "系统自动催办" in b_log.content
    assert "当前状态：已派发；你的角色：处理人。" in b_log.content
    assert "你的角色：协作人。" in by_uid[admin].content
    assert b_log.link == f"/task/{tid}" and b_log.level == "warning"

    rows = _urge_rows(b3, tid)
    assert len(rows) == 1 and rows[0].source == "auto" and rows[0].operator_id is None
    assert rows[0].recipient_count == 2

    # 同一天再次 tick：跳过，不重复通知
    db = b3.fresh()
    try:
        again = task_urge.tick(db, now=NOW)
        db.commit()
        assert again["urged"] == 0 and again["skipped_today"] == 1, again
    finally:
        db.close()
    assert len(_urge_logs(b3, tid)) == 2

    # 第二天 08:00 后再催一次（新的一天额度重置）
    db = b3.fresh()
    try:
        next_stats = task_urge.tick(db, now=NEXT_DAY)
        db.commit()
        assert next_stats["urged"] == 1 and next_stats["skipped_today"] == 0, next_stats
        # 手动与系统共用额度：自动已催的当天负责人不能再手动催办
        with pytest.raises(AppError) as ei:
            urge_service.urge_task(db, _load_user(db, alice), tid, now=NEXT_DAY)
        assert ei.value.code == "TASK_URGED_TODAY"
        assert len(db.execute(select(TaskUrgeLog).where(TaskUrgeLog.task_id == tid)).scalars().all()) == 2
    finally:
        db.close()
    day2 = _urge_logs(b3, tid)
    assert len(day2) == 4
    assert any("已超期 3 天" in r.content for r in day2 if r.recipient_id == bob)


def test_auto_urge_skips_tasks_manually_urged_today_and_excluded_statuses(b3):
    from app.modules.task import urge as urge_service
    from app.worker import task_urge
    from app.core.permissions import _load_user

    bob = b3.users["bob"]["id"]
    alice_id = b3.users["alice"]["id"]

    # A：已超期，但当天负责人已手动催办 → 自动任务停止，不重复通知
    task_a = _create(b3, assignee_id=bob)
    tid_a = task_a["id"]
    _set_due(b3, tid_a, NOW - timedelta(days=2))
    db = b3.fresh()
    try:
        out = urge_service.urge_task(db, _load_user(db, alice_id), tid_a, now=NOW)
        db.commit()
        assert out["notified_count"] == 1
    finally:
        db.close()

    # B：已超期但处于待确认/已关闭/挂起 → 不参与自动催办
    task_b = _create(b3, assignee_id=bob)
    tid_b = task_b["id"]
    api_ok(_post(b3, tid_b, "start", who="bob"))
    api_ok(_post(b3, tid_b, "submit", who="bob", summary="done"))
    _set_due(b3, tid_b, NOW - timedelta(days=3))

    task_c = _create(b3, assignee_id=bob)
    tid_c = task_c["id"]
    api_ok(_post(b3, tid_c, "start", who="bob"))
    api_ok(_post(b3, tid_c, "suspend", who="alice", reason="等窗口"))
    _set_due(b3, tid_c, NOW - timedelta(days=3))

    db = b3.fresh()
    try:
        stats = task_urge.tick(db, now=NOW)
        db.commit()
        assert stats["scanned"] == 1, stats  # 只剩 task_a 被扫描
        assert stats["urged"] == 0 and stats["skipped_today"] == 1, stats
    finally:
        db.close()

    assert len(_urge_logs(b3, tid_a)) == 1, "手动催办后系统当天不再重复通知"
    assert _urge_logs(b3, tid_b) == [] and _urge_logs(b3, tid_c) == []

    # 次日：A 未再手动催办 → 系统自动催办接管
    db = b3.fresh()
    try:
        stats2 = task_urge.tick(db, now=NEXT_DAY)
        db.commit()
        assert stats2["urged"] == 1, stats2
    finally:
        db.close()
    auto_logs = _urge_logs(b3, tid_a)
    assert len(auto_logs) == 2  # 手动 1 条 + 次日自动 1 条
    assert any((r.title or "").startswith("任务超期催办：") for r in auto_logs)


def test_auto_urge_worker_schedule_and_heartbeat(b3):
    from app.worker import task_urge

    # 07:59（北京时间）= 前一天 23:59 UTC → 不跑
    before = datetime(2026, 12, 16, 23, 59)
    assert task_urge.should_run(before, {}) is False
    # 08:00（北京时间）→ 跑一次；当天已跑过 → 不再跑；次日恢复
    at8 = datetime(2026, 12, 17, 0, 0)
    state: dict = {}
    assert task_urge.should_run(at8, state) is True
    state["last_date"] = date(2026, 12, 17)
    assert task_urge.should_run(datetime(2026, 12, 17, 3, 0), state) is False
    assert task_urge.should_run(datetime(2026, 12, 18, 0, 0), state) is True

    db = b3.fresh()
    try:
        task_urge.tick(db, now=NOW)
        db.commit()
        from app.modules.alert.models import SysHeartbeat

        beat = db.execute(select(SysHeartbeat).where(SysHeartbeat.name == "task_urge")).scalars().first()
        assert beat is not None, "worker 必须写 task_urge 心跳（便于监控）"
    finally:
        db.close()
