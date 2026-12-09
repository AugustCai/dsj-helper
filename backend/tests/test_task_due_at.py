"""截止时间必填（docs/18 §18 / D10）。

规则：
- 建任务表单 `due_at` **必填**，默认值 = **当日 23:59**（按 Asia/Shanghai）；
- 编辑任务允许修改，但**不能清空**；
- 后端 schema：`due_at` 改为必填（新任务），历史任务为空时**不报错**，界面显示「未设置」；
- 不给历史任务批量补 `due_at`（那会凭空制造超期告警）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.core.timeutil import now_utc, to_local
from app.modules.task.service import default_due_at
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


def _create(ctx, who="alice", **payload):
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {"task_type": "ops", "title": "截止时间测试", "reporter_name": "张伟", "description": "问题"}
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


# ====================================================================== 默认值
def test_default_due_at_is_today_2359_local():
    due = default_due_at()
    local = to_local(due)
    assert (local.hour, local.minute, local.second) == (23, 59, 0)
    today = to_local(now_utc()).date()
    assert local.date() == today


def test_create_ops_without_due_at_gets_today_2359(b3):
    task = _create(b3)
    assert task["due_at"]
    local = to_local(datetime.fromisoformat(task["due_at"].replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None))
    assert (local.hour, local.minute) == (23, 59)
    assert local.date() == to_local(now_utc()).date()


def test_create_ops_with_explicit_due_at_kept(b3):
    when = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    task = _create(b3, due_at=when.isoformat())
    got = datetime.fromisoformat(task["due_at"].replace("Z", "+00:00")).replace(tzinfo=None)
    assert abs((got - when.replace(tzinfo=None)).total_seconds()) < 60


# ====================================================================== 历史空值
def test_legacy_null_due_at_does_not_break_reads(b3):
    """历史任务 due_at 为空时：详情/列表不报错，界面显示「未设置」。"""
    from app.modules.task.models import Task

    db = b3.fresh()
    try:
        row = Task(
            task_no="LEGACY-NODUE-1",
            title="历史无截止",
            task_type="ops",
            status="processing",
            priority="P2",
            category_id=_ops_other_id(db),
            source="manual",
            content_md="",
            reporter_name="张伟",
            owner_id=b3.users["alice"]["id"],
            created_by=b3.users["alice"]["id"],
            received_by=b3.users["alice"]["id"],
            assignee_id=b3.users["alice"]["id"],
            due_at=None,
        )
        db.add(row)
        db.commit()
        tid = row.id
    finally:
        db.close()

    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["due_at"] is None
    listing = api_ok(b3.client().get(f"{BASE}/tasks", headers=b3.headers("alice")))
    assert any(i["id"] == tid and i["due_at"] is None for i in listing["items"])


# ====================================================================== 编辑
def test_update_meta_allows_changing_due_at(b3):
    task = _create(b3)
    new_due = (datetime.now(timezone.utc) + timedelta(days=7)).replace(microsecond=0)
    body = api_ok(
        b3.client().patch(f"{BASE}/tasks/{task['id']}", json={"due_at": new_due.isoformat()}, headers=b3.headers("alice"))
    )
    got = datetime.fromisoformat(body["due_at"].replace("Z", "+00:00")).replace(tzinfo=None)
    assert abs((got - new_due.replace(tzinfo=None)).total_seconds()) < 60


def test_cannot_clear_due_at(b3):
    """更新任务：不允许把已有截止时间置空（§18.3）。"""
    task = _create(b3)
    resp = b3.client().patch(f"{BASE}/tasks/{task['id']}", json={"due_at": None}, headers=b3.headers("alice"))
    # 要么 422 明确拒绝，要么"不传即不改"（None 被忽略）——都不能真的清空
    if resp.status_code == 200:
        assert resp.json()["due_at"] is not None, "截止时间不能被清空"
    else:
        assert resp.status_code == 422, resp.text


# ====================================================================== 超期标红口径
def test_overdue_flag_uses_due_at(b3):
    past = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0)
    task = _create(b3, due_at=past.isoformat())
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}", headers=b3.headers("alice")))
    process_step = next(s for s in detail["flow"]["steps"] if s["key"] == "process")
    assert process_step["timeout"] is True, "超过 due_at 的处理步应标记超期"
