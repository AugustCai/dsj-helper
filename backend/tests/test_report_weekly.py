"""周报生成流程与队列（docs/27 §5.2 / §5.3 / §5.4）。

覆盖：
- 一人一周唯一（唯一键）；重复入队复用而非新建；
- 状态机 queued→running→success / failed；`rerun_requested` 排队一次不丢弃；
- AI 降级仍 success（占位句 + 其余章节完整）；
- 人工编辑版不被重生成覆盖；乐观锁 409；
- 批次进度从 report 实算；崩溃回收；FIFO 认领；
- 必填硬校验开关（默认关）。
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.report_fixtures import drain_worker, make_task, run_worker, this_week_monday

from app.core.errors import conflict
from app.core.permissions import CurrentUser


def _week():
    start = this_week_monday()
    return start, start + timedelta(days=6)


def _user(uid: int = 7) -> CurrentUser:
    return CurrentUser(
        id=uid,
        username=f"u{uid}",
        display_name=f"用户{uid}",
        org_id=None,
        is_admin=False,
        roles=["operator"],
        permissions={"menu:report", "report:view:team", "report:edit", "report:regenerate"},
        data_scope="SELF",
    )


# ====================================================================== 入队与唯一性
def test_enqueue_creates_one_report_per_user_week(db):
    from app.modules.report import service
    from app.modules.report.queue_service import find_report

    start, end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    row = find_report(db, user_id=7, period_start=start)
    assert row is not None
    assert row.queue_status == "queued"
    assert row.user_id == 7
    assert row.attempt == 1


def test_duplicate_enqueue_reuses_queued(db):
    from app.modules.report import queue_service, service
    from app.modules.report.models import Report
    from sqlalchemy import func, select

    start, end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    count = db.execute(select(func.count()).select_from(Report).where(Report.user_id == 7)).scalar()
    assert int(count) == 1, "同一人同一周只应有一条周报"
    row = queue_service.find_report(db, user_id=7, period_start=start)
    assert row.queue_status == "queued"
    assert row.attempt == 1, "复用已排队的记录不应增加 attempt（不重复入队）"


def test_rerun_while_running_sets_flag(db):
    from app.modules.report import queue_service, service

    start, end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    row = queue_service.claim_one(db)
    assert row is not None and row.queue_status == "running"
    row2, created = queue_service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    assert created is False
    assert row2.rerun_requested is True, "生成中被点重生成 → 记 rerun_requested，不能静默丢弃"
    assert row2.queue_status == "running"


def test_rerun_after_success_requeues(db):
    from app.modules.report import queue_service, service

    start, end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    row = queue_service.claim_one(db)
    queue_service.mark_success(
        db, row, content_md="# x", missing_sections=[], ai_status="skipped", ai_model=None,
        ai_degraded=True, template_id=None, template_version=None, prompt_snapshot=None,
    )
    db.commit()
    assert row.queue_status == "success"
    row2, created = queue_service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    assert created is False
    assert row2.queue_status == "queued"
    assert row2.attempt == 2


# ====================================================================== 认领 / 并发
def test_claim_is_serial(db):
    """并发 1：已有一条 running 时不再认领第二条。"""
    from app.modules.report import queue_service, service

    start, end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    service.enqueue_report(db, user_id=8, period_start=start, period_end=end)
    db.commit()
    first = queue_service.claim_one(db)
    assert first is not None
    second = queue_service.claim_one(db)
    assert second is None, "全局并发 1：已有一条 running 时不能再认领"


def test_claim_is_fifo(db):
    from app.modules.report import queue_service, service

    start, end = _week()
    service.enqueue_report(db, user_id=8, period_start=start, period_end=end)
    db.commit()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    row = queue_service.claim_one(db)
    assert int(row.user_id) == 8, "先入队的先跑"


def test_requeue_stale(db):
    from app.core.timeutil import now_utc
    from app.modules.report import queue_service, service

    start, end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    row = queue_service.claim_one(db)
    row.started_at = now_utc() - timedelta(minutes=60)
    db.commit()
    n = queue_service.requeue_stale(db, minutes=30)
    assert n == 1
    db.refresh(row)
    assert row.queue_status == "queued"
    assert row.started_at is None


def test_queue_position(db):
    from app.modules.report import queue_service, service

    start, end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=end)
    db.commit()
    service.enqueue_report(db, user_id=8, period_start=start, period_end=end)
    db.commit()
    r7 = queue_service.find_report(db, user_id=7, period_start=start)
    r8 = queue_service.find_report(db, user_id=8, period_start=start)
    assert queue_service.queue_position(db, r7) == 1
    assert queue_service.queue_position(db, r8) == 2


# ====================================================================== 批次进度
def test_job_progress_from_db(db):
    from app.modules.report import queue_service, service

    start, end = _week()
    job, n = service.enqueue_batch(db, user_ids=[7, 8, 9], period_start=start, period_end=end,
                                   trigger="manual", created_by=None)
    db.commit()
    assert n == 3
    assert job.total == 3
    assert job.succeeded == 0
    assert job.status in ("queued", "running")

    row = queue_service.claim_one(db)
    queue_service.mark_success(
        db, row, content_md="# x", missing_sections=[], ai_status="skipped", ai_model=None,
        ai_degraded=True, template_id=None, template_version=None, prompt_snapshot=None,
    )
    db.commit()
    fresh = queue_service.refresh_job_progress(db, job.id)
    db.commit()
    assert fresh.succeeded == 1
    assert fresh.total == 3


def test_job_partial_when_some_fail(db):
    from app.modules.report import queue_service, service

    start, end = _week()
    job, _ = service.enqueue_batch(db, user_ids=[7, 8], period_start=start, period_end=end,
                                   trigger="manual", created_by=None)
    db.commit()
    r1 = queue_service.claim_one(db)
    queue_service.mark_success(
        db, r1, content_md="# x", missing_sections=[], ai_status="skipped", ai_model=None,
        ai_degraded=True, template_id=None, template_version=None, prompt_snapshot=None,
    )
    r2 = queue_service.claim_one(db)
    queue_service.mark_failed(db, r2, error_code="AI_FAILED", error_msg="boom")
    db.commit()
    fresh = queue_service.refresh_job_progress(db, job.id)
    db.commit()
    assert fresh.status == "partial"
    assert fresh.succeeded == 1 and fresh.failed == 1
    assert "失败" in (fresh.message or "")


def test_retry_failed_only_requeues_failed(db):
    from app.modules.report import queue_service, service

    start, end = _week()
    job, _ = service.enqueue_batch(db, user_ids=[7, 8], period_start=start, period_end=end,
                                   trigger="manual", created_by=None)
    db.commit()
    r1 = queue_service.claim_one(db)
    queue_service.mark_success(
        db, r1, content_md="# x", missing_sections=[], ai_status="skipped", ai_model=None,
        ai_degraded=True, template_id=None, template_version=None, prompt_snapshot=None,
    )
    r2 = queue_service.claim_one(db)
    queue_service.mark_failed(db, r2, error_code="AI_FAILED", error_msg="boom")
    db.commit()
    n = queue_service.retry_failed(db, job.id)
    db.commit()
    assert n == 1
    assert r2.queue_status == "queued"


# ====================================================================== 生成（worker）
def test_generate_success_uses_template(db):
    from app.modules.report import service

    make_task(db, owner_id=7, title="本周干完的活", closed=True)
    db.commit()
    start, end = _week()
    row, job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    out = run_worker(db)
    assert out is not None and out["queue_status"] == "success"
    detail = service.get_report(db, _user(), int(row.id))
    assert detail["status"] == "success"
    assert detail["queue_status"] == "success"
    assert detail["done_count"] == 1
    assert detail["missing_sections"] == []
    content = detail["content_md"]
    assert content.startswith("# 周报")
    assert "**工作周报日期：**" in content
    assert "本周完成工作" in content and "本周干完的活" in content
    # v1.6：完成的活要以"讲人话"的叙述出现在「本周完成工作」，而不是表格行列
    assert "1 项运维工作" in content
    assert "| " not in content, "v1.6 起不再输出任务明细表格"
    assert "无" in content  # 难题与痛点默认「无」
    assert "{{" not in content, "渲染后不允许残留变量"
    assert detail["period_label"] == "十二月第二周" or detail["period_label"]


def test_generate_ai_success():
    """AI 成功分支（v1.6）：AI **只润色**三段，不产出事实。

    AI 返回带 `【本周完成工作】…【下周工作计划】…【本周工作总结】…` 标记的润色稿时，
    三段按标记回填；不存在标记时**保留规则生成的原文**（宁可准确，也不要被 AI 改乱）。
    """
    from sqlalchemy.orm import sessionmaker

    from app.modules.ai import provider as ai_provider
    from app.modules.report import service
    from tests.report_fixtures import FakeAI
    from tests.test_b3_sample import make_sqlite_engine

    engine = make_sqlite_engine()
    Session = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    db = Session()
    real = ai_provider.call_ai
    fake = FakeAI(
        "【本周完成工作】\n本周完成了本周的巡检工作，成果稳定。\n"
        "【下周工作计划】\n继续推进剩余巡检任务。\n"
        "【本周工作总结】\n本周巡检工作已闭环，进度 100%%。"
    )
    try:
        ai_provider.call_ai = fake
        make_task(db, owner_id=7, title="巡检", closed=True)
        db.commit()
        start, _end = _week()
        row, _job = service.create_my_report(db, _user(), period_start=start)
        db.commit()
        run_worker(db)
        detail = service.get_report(db, _user(), int(row.id))
        content = detail["content_md"]
        assert "成果稳定" in content, "AI 润色稿应按段回填"
        assert "继续推进剩余巡检任务" in content
        assert detail["ai_status"] == "success"
        assert detail["ai_degraded"] is False
        assert fake.calls, "应调用过 AI"
        # 提示词来自模板（可被管理员改），且要求"只润色、不动数字"
        msgs = fake.calls[0]["messages"]
        assert "润色" in msgs[0]["content"]
        assert "删改数字" in msgs[0]["content"]
    finally:
        ai_provider.call_ai = real
        db.close()
        engine.dispose()


def test_generate_ai_garbage_keeps_rule_text(db, monkeypatch):
    """AI 返回不可解析的内容 → **保留规则生成的三段**（不能因为 AI 胡说就毁掉周报）。"""
    from app.modules.ai import provider as ai_provider
    from app.modules.report import service

    async def _garbage(*args, **kwargs):
        from app.modules.ai.provider import AiResult

        return AiResult(content="随便说点什么，没有段落标记。", model="fake", degraded=False, status="success")

    monkeypatch.setattr(ai_provider, "call_ai", _garbage)
    make_task(db, owner_id=7, title="本周的活", closed=True)
    db.commit()
    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    detail = service.get_report(db, _user(), int(row.id))
    content = detail["content_md"]
    assert "随便说点什么" not in content, "无段落标记的 AI 输出不采用"
    assert "1 项运维工作" in content, "规则生成的完成工作必须保留"


def test_generate_ai_degraded_still_success(db, monkeypatch):
    """AI 失败 → 周报仍 success；**三段规则文本完好**（v1.6 起 AI 挂了也不影响正文）。"""
    from app.modules.ai import provider as ai_provider
    from app.modules.report import service

    async def _boom(*args, **kwargs):
        from app.modules.ai.provider import AiResult

        return AiResult(content="", model=None, degraded=True, error="boom", status="failed")

    monkeypatch.setattr(ai_provider, "call_ai", _boom)
    make_task(db, owner_id=7, title="本周的活", closed=True)
    db.commit()
    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    detail = service.get_report(db, _user(), int(row.id))
    assert detail["status"] == "success", "AI 挂了不能整份失败"
    assert detail["ai_status"] == "failed"
    assert detail["ai_degraded"] is True
    # 三段完整（不再有"AI 生成失败"占位句替换正文）
    assert "本周完成工作" in detail["content_md"]
    assert "本周的活" in detail["content_md"]
    assert "1 项运维工作" in detail["content_md"]


def test_generate_records_items(db):
    from app.modules.report import service

    make_task(db, owner_id=7, title="完成的A", closed=True)
    make_task(db, owner_id=7, title="进行中的B", closed=False)
    db.commit()
    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    drain_worker(db)
    detail = service.get_report(db, _user(), int(row.id))
    titles = {i["title"] for i in detail["items"]}
    assert titles == {"完成的A", "进行中的B"}
    assert detail["done_count"] == 1


def test_generate_empty_week_still_produces_report(db):
    """本周没任务：周报仍生成（内容为「本周无已完成的工作」+ 默认值）。"""
    from app.modules.report import service

    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    detail = service.get_report(db, _user(), int(row.id))
    assert detail["status"] == "success"
    assert detail["done_count"] == 0
    assert "本周无已完成的工作" in detail["content_md"]


def test_generate_failure_marks_failed(db, monkeypatch):
    """模板被改成非法变量时生成失败 → status=failed + error_msg 落库（修 P4）。"""
    from app.modules.report import service, template_service

    def _boom(*args, **kwargs):
        raise RuntimeError("template exploded")

    monkeypatch.setattr(template_service, "render_body", _boom)
    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    out = run_worker(db)
    assert out is not None and out["queue_status"] == "failed"
    detail = service.get_report(db, _user(), int(row.id))
    assert detail["status"] == "failed"
    assert detail["error_msg"], "失败原因必须返回（v1 从来没返回过 error）"


def test_generate_twice_overwrites_same_row(db):
    from app.modules.report import service
    from sqlalchemy import func, select
    from app.modules.report.models import Report

    make_task(db, owner_id=7, title="第一次", closed=True)
    db.commit()
    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    first_id = int(row.id)

    make_task(db, owner_id=7, title="第二次", closed=True)
    db.commit()
    _row2, _job2 = service.regenerate(db, _user(), first_id)
    db.commit()
    drain_worker(db)
    count = db.execute(select(func.count()).select_from(Report).where(Report.user_id == 7)).scalar()
    assert int(count) == 1, "重新生成必须覆盖同一行"
    detail = service.get_report(db, _user(), first_id)
    assert "第二次" in detail["content_md"]


# ====================================================================== 编辑
def test_edit_keeps_manual_version_on_regenerate(db):
    """**Q4 定案**：已人工编辑时，重新生成不覆盖 `content_edited_md`。"""
    from app.modules.report import service

    make_task(db, owner_id=7, title="原本的活", closed=True)
    db.commit()
    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    rid = int(row.id)

    manual = "# 周报\n\n我手写的计划\n"
    service.update_content(db, _user(), rid, manual)
    db.commit()

    service.regenerate(db, _user(), rid)
    db.commit()
    drain_worker(db)

    detail = service.get_report(db, _user(), rid)
    assert detail["content_md"] == manual, "用户的编辑不能被重生成覆盖"
    assert detail["is_edited"] is True
    assert detail["content_source"] == "edited"
    # 系统版仍在
    assert "原本的活" in detail["raw_content_md"]


def test_edit_optimistic_lock(db):
    from app.core.timeutil import as_iso
    from app.modules.report import service

    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    rid = int(row.id)
    service.update_content(db, _user(), rid, "# v1")
    db.commit()
    fresh = db.get(type(row), rid)
    stale = "2000-01-01T00:00:00Z"
    with pytest.raises(Exception) as exc:
        service.update_content(db, _user(), rid, "# v2", base_edited_at=stale)
    assert "EDIT_CONFLICT" in str(getattr(exc.value, "code", "")) or "别处修改" in str(exc.value)


def test_edit_forbidden_for_others(db):
    from app.modules.report import service

    start, _end = _week()
    row, _job = service.create_my_report(db, _user(7), period_start=start)
    db.commit()
    run_worker(db)
    other = _user(8)
    with pytest.raises(Exception) as exc:
        service.update_content(db, other, int(row.id), "# hack")
    assert getattr(exc.value, "status_code", None) in (403, 404)


def test_edit_blocked_while_queued(db):
    from app.modules.report import service

    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    with pytest.raises(Exception) as exc:
        service.update_content(db, _user(), int(row.id), "# x")
    assert "NOT_READY" in str(getattr(exc.value, "code", "")) or "生成中" in str(exc.value)


def test_version_history_and_restore(db):
    from app.modules.report import service

    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    rid = int(row.id)
    service.update_content(db, _user(), rid, "# 第一版")
    db.commit()
    service.update_content(db, _user(), rid, "# 第二版")
    db.commit()
    versions = service.list_versions(db, _user(), rid)
    assert len(versions) == 2
    assert versions[0]["version_no"] == 2
    got = service.get_version(db, _user(), rid, 1)
    assert got["content_md"] == "# 第一版"
    service.restore_version(db, _user(), rid, 1)
    db.commit()
    detail = service.get_report(db, _user(), rid)
    assert detail["content_md"] == "# 第一版"


def test_reset_content(db):
    from app.modules.report import service

    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    run_worker(db)
    rid = int(row.id)
    service.update_content(db, _user(), rid, "# 手写")
    db.commit()
    service.reset_content(db, _user(), rid)
    db.commit()
    detail = service.get_report(db, _user(), rid)
    assert detail["is_edited"] is False
    assert detail["content_md"] == detail["raw_content_md"]


# ====================================================================== 必填硬校验
def test_require_star_sections_switch(db):
    """`require_star_sections=true` 时，必填章节为空 → 生成失败（默认关闭）。"""
    from app.modules.report import config_service, service, template_service

    # 把难题与痛点渲染成**空**：模板里该章节只有空白（不放任何变量），模拟"人把默认值删了"
    template_service.ensure_template(db)
    db.commit()
    template_service.update_template(
        db,
        body_md="# 周报\n\n## 本周完成工作\n\n{{done_summary}}\n\n## *本周工作中遇到的难题与痛点\n\n   \n",
        prompt_system="s",
        prompt_user="u",
        ai_enabled=False,
        ai_temperature=None,
        ai_max_tokens=None,
        user_id=1,
    )
    db.commit()
    config_service.save_schedule(db, config_service.ReportSchedule(require_star_sections=True))
    db.commit()
    start, _end = _week()
    row, _job = service.create_my_report(db, _user(), period_start=start)
    db.commit()
    out = run_worker(db)
    assert out is not None and out["queue_status"] == "failed"
    detail = service.get_report(db, _user(), int(row.id))
    assert "必填" in (detail["error_msg"] or "")


# ====================================================================== 系统设置 / 调度触发
def test_scheduler_enqueues_at_due_time(db):
    from app.modules.audit.router import get_config
    from app.modules.report import dispatch, service

    # 造一个"运维人员"：**自定义角色 + 任务类权限码**（内置 operator 角色在这里没有 seed，
    # 所以走 `_has_task_codes()` 分支——这也正是"自定义角色如何纳入受众"的验证点）
    from app.core.security import hash_password
    from app.modules.user.models import SysPermission, SysRole, SysRolePermission, SysUser, SysUserRole

    role = SysRole(code="ops_custom", name="运维自定义", data_scope="SELF", is_builtin=False, sort=9)
    db.add(role)
    db.flush()
    perm = SysPermission(code="task:receive", name="接收", module="task")
    db.add(perm)
    db.flush()
    db.add(SysRolePermission(role_id=int(role.id), permission_id=int(perm.id)))
    u = SysUser(username="sched_op", display_name="值班员", password_hash=hash_password("x"), is_admin=False, status=1)
    db.add(u)
    db.flush()
    db.add(SysUserRole(user_id=int(u.id), role_id=int(role.id)))
    db.commit()
    assert int(u.id) in service.report_owner_ids(db), "有任务类权限码的启用账号应纳入周报受众"

    # 周日 15:00 —— 用真实"本周周日"
    from datetime import datetime, timezone

    from app.core.timeutil import local_tz

    start, _end = _week()
    sunday = start + timedelta(days=6)
    due_local = datetime(sunday.year, sunday.month, sunday.day, 15, 0, tzinfo=local_tz())
    now_utc = due_local.astimezone(timezone.utc).replace(tzinfo=None)

    result = dispatch.enqueue_weekly(db, now=now_utc)
    assert result is not None, "周日 15:00 应触发派发"
    assert result["week_start"] == start.isoformat(), "目标周次必须是本周（v1.4）"
    assert get_config(db, dispatch.dedup_key(start)) is not None

    # 同一次再次 tick → 不重复派发
    assert dispatch.enqueue_weekly(db, now=now_utc) is None


def test_scheduler_not_before_due(db):
    from datetime import datetime, timezone

    from app.core.timeutil import local_tz
    from app.modules.report import dispatch

    start, _end = _week()
    sunday = start + timedelta(days=6)
    due_local = datetime(sunday.year, sunday.month, sunday.day, 14, 59, tzinfo=local_tz())
    now_utc = due_local.astimezone(timezone.utc).replace(tzinfo=None)
    assert dispatch.enqueue_weekly(db, now=now_utc) is None


def test_scheduler_catchup_next_day(db):
    """周日 15:00 停机、周一 10:00 恢复 → 仍补跑，且目标周次**仍是上周那一周**（本周口径下 = 上周日所在周）。"""
    from datetime import datetime, timezone

    from app.core.timeutil import local_tz
    from app.modules.report import dispatch

    start, _end = _week()
    sunday = start + timedelta(days=6)
    monday_next = sunday + timedelta(days=1)
    now_local = datetime(monday_next.year, monday_next.month, monday_next.day, 10, 0, tzinfo=local_tz())
    now_utc = now_local.astimezone(timezone.utc).replace(tzinfo=None)
    result = dispatch.enqueue_weekly(db, now=now_utc)
    # 周一的"上一次触发"是昨天（上周日，属于 start 那一周）
    assert result is not None
    assert result["week_start"] == start.isoformat()


def test_list_reports_scope_and_archive_hidden(db):
    """列表默认不混入历史归档（月报）；`scope=mine` 只看自己。"""
    from app.modules.report import service
    from app.modules.report.models import STATUS_ARCHIVED, Report
    from app.core.pagination import parse_page

    start, _end = _week()
    service.enqueue_report(db, user_id=7, period_start=start, period_end=start + timedelta(days=6))
    old = Report(
        report_type="monthly", period_start=start - timedelta(days=30), period_end=start - timedelta(days=1),
        scope_type="user", scope_id=0, user_id=None, status=STATUS_ARCHIVED, content_md="# 旧月报",
    )
    db.add(old)
    db.commit()
    page = service.list_reports(db, _user(7), params=parse_page(1, 20))
    assert page["total"] == 1
    assert all(i["status"] != STATUS_ARCHIVED for i in page["items"])


def test_owner_ids_excludes_pure_admin(db):
    from app.modules.report import service

    ids = service.report_owner_ids(db)
    # b3 夹具里 b3_admin 是纯管理员（is_admin + 有 admin 角色）→ 不在受众里
    from app.modules.user.models import SysUser
    from sqlalchemy import select

    admin = db.execute(select(SysUser).where(SysUser.username == "b3_admin")).scalars().first()
    if admin is not None and admin.is_admin:
        assert int(admin.id) not in ids
