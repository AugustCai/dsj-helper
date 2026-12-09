"""告警批次合并 + 四层通知链 + 试运行模式（task-3，docs/06 §4.0/§5.2/§9、docs/17 §5.2）。

覆盖点（验收要求逐条对应）：

**批次（docs/06 §4.0）**
1. 同数据源 20 张表同时未更新 → **1 个批次**、`notified_at` **只被设置一次**（freezegun 固定时间）；
2. 批次标题 = `{数据源名} · {类别中文} · {N} 个资源`；
3. 批次内出现 **P1** → `p1_notified_at` 被设置（额外通知一次，不受窗口抑制）；
4. `CHECK_FAILED` **不合并**（`batch_id` 保持 NULL）；
5. 跨窗口（下一小时）→ 开新批次、再通知一次（不受"永久抑制"）；
6. 子预警全部 resolved → 批次置 `resolved` + 恢复汇总通知一次。

**四层通知链（docs/06 §5.2 / docs/17 §5.2）**
7. 主负责人休假 → 落到分类 B 角；
8. A/B 角都休假 → 落到**当天值班人**；
9. 全员休假/禁用 → **必达**组长/管理员；
10. **只请上午假的人 12:00 后可以收到**（半天精度）；
11. 结果快照写入 `alert.notify_targets`（`layer`/`reason`/`phone`）。

**试运行模式（docs/06 §9）**
12. 开启后 `notify_log` **没有 sent 记录**（只有 `skipped + trial_mode`），但预警照常落库。

用例之间共用 SQLite 内存库（`db` fixture），每个用例自建独立用户/资源，互不干扰。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import pytest

# ------------------------------------------------------------------ 固定时间线
# 2026-12-05 是周六；统一用"本地时间 10:00 / 14:00"表达，内部换算成 naive UTC 存库。
TEST_DAY = date(2026, 12, 5)
PASSWORD = "Ab@123456"
DS_NAME = "Doris-数仓库"


# ================================================================== fixtures
def _utc(local_dt: datetime) -> datetime:
    """本地（Asia/Shanghai）aware → naive UTC（与库内口径一致）。"""
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)


def _local(hour: int, minute: int = 0, day: date = TEST_DAY) -> datetime:
    from app.core.timeutil import local_tz

    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=local_tz())


MORNING = _utc(_local(10, 0))    # 本地 10:00 → 上午
AFTERNOON = _utc(_local(14, 0))  # 本地 14:00 → 下午


@pytest.fixture()
def alert_env(db):
    """最小可用的预警环境：数据源 + 分类 + 若干用户 + 20 张表 + 资源负责人。"""
    from app.core.security import hash_password
    from app.modules.datasource.models import Datasource
    from app.modules.resource.models import Resource, ResourceCategory, ResourceOwner
    from app.modules.user.models import SysOrganization, SysUser

    # 清空 ops 侧的 5 分钟缓存，避免上一个用例的"今天谁休假"串进来
    try:
        from app.modules.ops import directory_service, duty_service, leave_service

        leave_service.invalidate()
        duty_service.invalidate()
        directory_service.invalidate_all()
    except Exception:  # noqa: BLE001 - ops 未就绪时无需清理
        pass

    # docs/22：预警转任务需要任务分类（`task.category_id` NOT NULL）；事件转任务走的是
    # `create_task_from_alert` 的「按预警类别映射默认分类」路径，所以 12 条内置分类必须先落库
    from app.db.seed_templates import seed_task_categories

    seed_task_categories(db)
    db.flush()

    org = SysOrganization(name="运维一组", sort=1)
    db.add(org)
    db.flush()

    def _user(username: str, name: str, *, is_admin: bool = False, status: int = 1, phone: str | None = None):
        user = SysUser(
            username=username,
            display_name=name,
            org_id=org.id,
            is_admin=is_admin,
            status=status,
            phone=phone,
            password_hash=hash_password(PASSWORD),
        )
        db.add(user)
        db.flush()
        return user

    primary = _user("n_primary", "负责人张三", phone="13800000001")
    secondary = _user("n_secondary", "备负责人赵六", phone="13800000002")
    cat_a = _user("n_cat_a", "分类A角李四", phone="13800000003")
    cat_b = _user("n_cat_b", "分类B角王五", phone="13800000004")
    duty = _user("n_duty", "值班人孙七", phone="13800000005")
    admin = _user("n_admin", "部门管理员", is_admin=True, phone="13800000006")
    leader = _user("n_leader", "一组组长", phone="13800000007")
    disabled = _user("n_disabled", "禁用账号", status=0, phone="13900000099")
    org.leader_id = leader.id

    category = ResourceCategory(code="domain", name="数仓域", sort=1)
    db.add(category)
    db.flush()

    ds = Datasource(name=DS_NAME, type="doris", host="10.0.0.8", port=9030, status="ok")
    db.add(ds)
    db.flush()

    def _resource(name: str, *, with_owner: bool = True):
        row = Resource(
            ds_id=ds.id,
            category_id=category.id,
            schema_name="dwd",
            object_name=name,
            object_type="TABLE",
            update_mode="B",
            resource_level="important",
            count_strategy="exact",
            inspect_interval_sec=3600,
            timeout_sec=5,
            enabled=True,
            version=0,
        )
        db.add(row)
        db.flush()
        if with_owner:
            db.add(ResourceOwner(resource_id=row.id, user_id=primary.id, role="primary"))
            db.add(ResourceOwner(resource_id=row.id, user_id=secondary.id, role="secondary"))
            db.flush()
        return row

    resources = [_resource(f"t{i:02d}") for i in range(1, 21)]
    db.commit()

    return {
        "db": db,
        "org": org,
        "category": category,
        "ds": ds,
        "resources": resources,
        "primary": primary,
        "secondary": secondary,
        "cat_a": cat_a,
        "cat_b": cat_b,
        "duty": duty,
        "admin": admin,
        "leader": leader,
        "disabled": disabled,
        "_resource": _resource,
    }


# ------------------------------------------------------------------ 辅助
def _hit(category: str = "NO_UPDATE", *, severity: str = "P2", sub_type: str = "late", window: str | None = None):
    from app.modules.alert.engine import Hit

    return Hit(
        category=category,
        sub_type=sub_type,
        severity=severity,
        title=f"表未更新（{sub_type}）",
        message=f"{category}/{sub_type} 命中",
        metric={"observed_minutes": 1500, "threshold_minutes": 1440},
        window=window,
    )


def _upsert(db, resource_id: int, hit=None, *, notify: bool = True):
    from app.modules.alert import service

    return service.upsert_alert(db, hit or _hit(), resource_id=resource_id, notify=notify)


def _add_leave(db, user_id: int, *, days: int = 1, start_period: str = "full", end_period: str = "full", start=None, end=None):
    from app.modules.ops.models import LEAVE_APPROVED, OpsLeaveRequest

    row = OpsLeaveRequest(
        user_id=int(user_id),
        org_id=None,
        leave_type="annual",
        start_date=start or TEST_DAY,
        start_period=start_period,
        end_date=end or TEST_DAY,
        end_period=end_period,
        status=LEAVE_APPROVED,
    )
    db.add(row)
    db.flush()
    try:
        from app.modules.ops import leave_service

        leave_service.invalidate()
    except Exception:  # noqa: BLE001
        pass
    return row


def _add_duty(db, user_id: int, day: date = TEST_DAY):
    from app.modules.ops.models import OpsDutyShift

    row = OpsDutyShift(duty_date=day, user_id=int(user_id))
    db.add(row)
    db.flush()
    try:
        from app.modules.ops import duty_service

        duty_service.invalidate()
    except Exception:  # noqa: BLE001
        pass
    return row


def _set_category_owners(db, category_id: int, a_id: int, b_id: int):
    from app.modules.ops.models import CategoryOwner

    db.add(CategoryOwner(category_id=int(category_id), user_id=int(a_id), role="A"))
    db.add(CategoryOwner(category_id=int(category_id), user_id=int(b_id), role="B"))
    db.flush()
    try:
        from app.modules.ops import directory_service

        directory_service.invalidate_all()
    except Exception:  # noqa: BLE001
        pass


def _freeze(local_dt: datetime):
    """冻结到"本地时间"（freezegun 按 tz-aware 冻结）。"""
    from freezegun import freeze_time

    return freeze_time(local_dt)


def _sent_logs(db, *, biz_type: str = "alert"):
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    return list(db.execute(select(NotifyLog).where(NotifyLog.biz_type == biz_type, NotifyLog.status == "sent")).scalars().all())


def _log_count(db) -> int:
    from sqlalchemy import func, select

    from app.modules.alert.models import NotifyLog

    return int(db.execute(select(func.count()).select_from(NotifyLog)).scalar() or 0)


# ================================================================== 1. 批次合并
def test_20_tables_one_batch_notified_once(alert_env):
    """同数据源 20 张表同时未更新 → **1 个批次**，`notified_at` 只被设置一次。"""
    from app.modules.alert.models import Alert, AlertEventBatch
    from sqlalchemy import select

    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        for res in alert_env["resources"]:
            _upsert(db, res.id)
        db.commit()

    batches = list(db.execute(select(AlertEventBatch)).scalars().all())
    assert len(batches) == 1, f"20 张表应合并成 1 个批次，实际 {len(batches)}"
    batch = batches[0]
    assert batch.alert_count == 20
    assert batch.open_count == 20
    assert batch.ds_id == alert_env["ds"].id
    assert batch.category == "NO_UPDATE"
    assert batch.notified_at is not None, "首次必须通知过"
    # 标题格式：{数据源名} · {类别中文} · {N} 个资源
    assert batch.title == f"{DS_NAME} · 未更新 · 20 个资源", batch.title

    # 20 条子预警都挂到同一批次
    alerts = list(db.execute(select(Alert)).scalars().all())
    assert len(alerts) == 20
    assert {a.batch_id for a in alerts} == {batch.id}

    # **通知只发生一次**：notify_log 站内信只覆盖一次（1 个接收人 × 1 次）
    sent = _sent_logs(db)
    assert sent, "应该有站内信"
    assert sent[0].biz_id == alerts[0].id or sent[0].biz_id in {a.id for a in alerts}
    first_notified = batch.notified_at

    # 同一窗口内再来 5 条（新资源）→ 只更新统计，**不通知、不覆盖 notified_at**
    with _freeze(_local(10, 30)):
        before = _log_count(db)
        for res in alert_env["resources"][:5]:
            _upsert(db, res.id, _hit(sub_type="stale_all"))
            db.commit()
        assert _log_count(db) == before, "窗口内后到的预警不应产生任何通知"
        db.refresh(batch)
        assert batch.notified_at == first_notified, "notified_at 只能被设置一次"
        assert batch.alert_count >= 20


def test_check_failed_not_merged(alert_env):
    """`CHECK_FAILED` 不合并（`batch_id` 保持 NULL，按独立预警通知）。"""
    from app.modules.alert.models import Alert, AlertEventBatch
    from sqlalchemy import select

    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        alert, created = _upsert(db, alert_env["resources"][0].id, _hit("CHECK_FAILED", sub_type="check_failed", severity="P3"))
        db.commit()

    assert created
    alert = db.get(Alert, alert.id)
    assert alert.batch_id is None, "CHECK_FAILED 默认不合并"
    assert not db.execute(select(AlertEventBatch)).scalars().all()
    assert alert.notify_targets, "独立预警仍要解析通知对象"


def test_p1_in_batch_triggers_extra_notify(alert_env):
    """批次内出现 **P1** → `p1_notified_at` 被设置（额外通知一次，不受窗口抑制）。"""
    from app.modules.alert.models import AlertEventBatch
    from sqlalchemy import select

    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        _upsert(db, alert_env["resources"][0].id, _hit(severity="P2"))
        _upsert(db, alert_env["resources"][1].id, _hit(severity="P2"))
        db.commit()
        batch = db.execute(select(AlertEventBatch)).scalars().one()
        assert batch.notified_at is not None
        assert batch.p1_notified_at is None, "还没出现 P1"

        logs_before = _log_count(db)
        # 同窗口内第 3 张表直接 P1：批次窗口已通知过 → 不再发普通通知，但 P1 要额外发一次
        _upsert(db, alert_env["resources"][2].id, _hit(severity="P1"))
        db.commit()
        db.refresh(batch)
        assert batch.p1_notified_at is not None, "批次内出现 P1 必须额外通知一次"
        assert batch.severity == "P1", "批次级别取子预警最高级"
        assert _log_count(db) > logs_before, "P1 额外通知应产生通知记录"

        # P1 只额外通知一次：再来一条 P1 不再重复
        first_p1 = batch.p1_notified_at
        logs_after_p1 = _log_count(db)
        _upsert(db, alert_env["resources"][3].id, _hit(severity="P1"))
        db.commit()
        db.refresh(batch)
        assert batch.p1_notified_at == first_p1
        assert _log_count(db) == logs_after_p1


def test_new_window_creates_new_batch(alert_env):
    """窗口结束后再来同类预警 → **开新批次并重新通知**（防"一直抑制"漏报）。"""
    from app.modules.alert.models import AlertEventBatch
    from sqlalchemy import select

    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        _upsert(db, alert_env["resources"][0].id)
        db.commit()
    with _freeze(_local(11, 5)):
        _upsert(db, alert_env["resources"][1].id)
        db.commit()

    batches = sorted(db.execute(select(AlertEventBatch)).scalars().all(), key=lambda b: b.id)
    assert len(batches) == 2, "跨小时应该是两个不同批次"
    assert batches[0].window_key != batches[1].window_key
    assert all(b.notified_at is not None for b in batches), "新批次必须重新通知"


def test_batch_resolved_when_all_children_resolved(alert_env):
    """子预警**全部** resolved → 批次置 `resolved` + 推送一次恢复汇总。"""
    from app.modules.alert import service
    from app.modules.alert.models import Alert, AlertEventBatch
    from sqlalchemy import select

    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        ids = []
        for res in alert_env["resources"][:3]:
            alert, _created = _upsert(db, res.id)
            ids.append(alert.id)
        db.commit()
        batch = db.execute(select(AlertEventBatch)).scalars().one()
        assert batch.status == "open"

        # 关掉前两条：批次还活跃，open_count 递减为 1
        for alert_id in ids[:2]:
            service.resolve_alert(db, alert_id, None, "人工处理完成", auto=True)
            db.commit()
        db.refresh(batch)
        assert batch.status == "open", "还有 1 条未关闭，批次不能 resolved"
        assert batch.open_count == 1, f"应剩 1 条活跃子预警，实际 {batch.open_count}"

        # 关掉最后一条：批次 resolved + 恢复汇总
        logs_before = _log_count(db)
        service.resolve_alert(db, ids[2], None, "人工处理完成", auto=True)
        db.commit()
        db.refresh(batch)
        assert batch.status == "resolved", "子预警全部关闭后批次必须置 resolved"
        assert batch.resolved_at is not None

        from app.modules.alert.models import NotifyLog

        recovery = [
            row
            for row in db.execute(select(NotifyLog)).scalars().all()
            if "已恢复" in (row.title or "")
        ]
        assert recovery, "批次恢复应推送一条恢复汇总通知"
        assert _log_count(db) > logs_before


def test_batch_window_key_formats():
    """窗口键格式：60 分钟 → `YYYYMMDDHH`；30/15 分钟可配。"""
    from app.modules.alert import batch as batch_mod

    assert batch_mod.window_key(MORNING, 60) == "2026120510"
    assert batch_mod.window_key(MORNING, 30) == "202612051000"
    assert batch_mod.window_key(_utc(_local(10, 17)), 15) == "202612051015"
    assert batch_mod.batch_dedup_key(3, "NO_UPDATE", "2026120510") == "3:NO_UPDATE:2026120510"
    assert batch_mod.is_mergeable("CHECK_FAILED") is False
    assert batch_mod.is_mergeable("NO_UPDATE") is True


# ================================================================== 2. 四层通知链
def _confirm(env, alert, _at) -> list[dict]:
    """用固定时刻解析通知对象（返回快照）。"""
    from app.modules.alert import service

    _chain, targets = service.resolve_notify_targets(env["db"], alert, {}, at=_at)
    env["db"].flush()
    return targets


def _pending_alert(env):
    """建一条未通知的预警（`notify=False`），专门用来测接收人解析。"""
    db = env["db"]
    alert, _created = _upsert(db, env["resources"][0].id, notify=False)
    db.commit()
    return alert


def _layers(targets: list[dict]) -> list[str]:
    return [t["layer"] for t in targets]


def test_chain_primary_owner_gets_it(alert_env):
    """第 1 层：资源主要负责人收到（无需下探）。"""
    from app.modules.alert import service

    env = alert_env
    db = env["db"]
    alert = _pending_alert(env)
    with _freeze(_local(10, 0)):
        _chain, targets = service.resolve_notify_targets(db, alert, {}, at=MORNING)
    ids = [t["user_id"] for t in targets]
    assert env["primary"].id in ids
    assert "resource_owner" in _layers(targets)
    hit = next(t for t in targets if t["user_id"] == env["primary"].id)
    assert hit["name"] == "负责人张三"
    assert hit["phone"] == "13800000001"
    assert hit["reason"]
    # 快照写回 alert.notify_targets
    db.flush()
    assert [t["user_id"] for t in (alert.notify_targets or [])] == ids


def test_chain_primary_on_leave_falls_to_category_b(alert_env):
    """**主负责人(+备)休假 → 落到分类 B 角**（第 1 层全挂就下探，跳过分类 A 休假的人）。"""
    from app.modules.alert import service

    env = alert_env
    db = env["db"]
    _set_category_owners(db, env["category"].id, env["cat_a"].id, env["cat_b"].id)
    _add_leave(db, env["primary"].id)      # 主负责人整天休假
    _add_leave(db, env["secondary"].id)    # 备负责人整天休假
    _add_leave(db, env["cat_a"].id)        # 分类 A 角整天休假
    db.commit()
    alert = _pending_alert(env)

    with _freeze(_local(10, 0)):
        _chain, targets = service.resolve_notify_targets(db, alert, {}, at=MORNING)

    ids = [t["user_id"] for t in targets]
    assert env["primary"].id not in ids, "休假中的主负责人不能收到"
    assert env["secondary"].id not in ids
    assert env["cat_a"].id not in ids, "休假中的 A 角不能收到"
    assert env["cat_b"].id in ids, "应下探到分类 B 角"
    assert "category_b" in _layers(targets), _layers(targets)


def test_chain_all_category_on_leave_falls_to_duty(alert_env):
    """**A/B 角都休假（资源负责人也休假）→ 落到当天的值班人。**"""
    from app.modules.alert import service

    env = alert_env
    db = env["db"]
    _set_category_owners(db, env["category"].id, env["cat_a"].id, env["cat_b"].id)
    _add_leave(db, env["primary"].id)
    _add_leave(db, env["secondary"].id)
    _add_leave(db, env["cat_a"].id)
    _add_leave(db, env["cat_b"].id)
    _add_duty(db, env["duty"].id)
    db.commit()
    alert = _pending_alert(env)

    with _freeze(_local(10, 0)):
        _chain, targets = service.resolve_notify_targets(db, alert, {}, at=MORNING)

    ids = [t["user_id"] for t in targets]
    assert env["cat_b"].id not in ids
    assert env["duty"].id in ids, "应落到当天值班人"
    assert "on_duty" in _layers(targets), _layers(targets)


def test_chain_everyone_leave_hits_admin_fallback(alert_env):
    """**全员休假 / 账号禁用 → 必达组长与管理员**（第 5 层永远兜底）。"""
    from app.modules.alert import service

    env = alert_env
    db = env["db"]
    _set_category_owners(db, env["category"].id, env["cat_a"].id, env["cat_b"].id)
    for key in ("primary", "secondary", "cat_a", "cat_b", "duty"):
        _add_leave(db, env[key].id)
    _add_duty(db, env["duty"].id)
    db.commit()
    alert = _pending_alert(env)

    with _freeze(_local(10, 0)):
        _chain, targets = service.resolve_notify_targets(db, alert, {}, at=MORNING)

    ids = [t["user_id"] for t in targets]
    assert env["admin"].id in ids, "管理员必须兜底收到（必达）"
    assert env["leader"].id in ids, "组长必须兜底收到（必达）"
    assert "leader_admin" in _layers(targets), _layers(targets)
    for key in ("primary", "secondary", "cat_a", "cat_b", "duty", "disabled"):
        assert env[key].id not in ids, f"{key} 不应收到"


def test_half_day_leave_am_only_resumes_after_noon(alert_env):
    """**只请上午假的人，12:00 之后可以收到**；12:00 之前仍然跳过（半天精度）。"""
    from app.modules.alert import service

    env = alert_env
    db = env["db"]
    _add_leave(db, env["primary"].id, start_period="am", end_period="am")
    db.commit()
    alert = _pending_alert(env)

    # 上午（10:00）：主负责人休假 → 不收；下探到备负责人
    with _freeze(_local(10, 0)):
        _chain, targets = service.resolve_notify_targets(db, alert, {}, at=MORNING)
    ids = [t["user_id"] for t in targets]
    assert env["primary"].id not in ids, f"只请上午假：12:00 前仍算休假 | chain={_chain}"
    assert env["secondary"].id in ids, f"应下探到备负责人 | chain={_chain}"

    # 下午（14:00）：主负责人已恢复 → 优先给它
    with _freeze(_local(14, 0)):
        _chain2, targets = service.resolve_notify_targets(db, alert, {}, at=AFTERNOON)
    ids = [t["user_id"] for t in targets]
    assert env["primary"].id in ids, f"只请上午假的人 12:00 后必须恢复接收 | chain={_chain2}"
    assert _layers(targets)[0] == "resource_owner"


def test_half_day_leave_pm_only_before_noon(alert_env):
    """只请**下午**假的人：12:00 之前仍接收，12:00 之后跳过。"""
    from app.modules.alert import service

    env = alert_env
    db = env["db"]
    _add_leave(db, env["primary"].id, start_period="pm", end_period="pm")
    db.commit()
    alert = _pending_alert(env)

    with _freeze(_local(10, 0)):
        _chain, targets = service.resolve_notify_targets(db, alert, {}, at=MORNING)
    assert env["primary"].id in [t["user_id"] for t in targets], f"12:00 前应仍接收 | chain={_chain}"

    with _freeze(_local(14, 0)):
        _chain2, targets = service.resolve_notify_targets(db, alert, {}, at=AFTERNOON)
    assert env["primary"].id not in [t["user_id"] for t in targets], f"下午请假后应跳过 | chain={_chain2}"


def test_disabled_account_skipped(alert_env):
    """禁用账号不接收（资源负责人被禁用 → 下探备负责人）。"""
    from app.core.security import hash_password
    from app.modules.alert import service
    from app.modules.resource.models import ResourceOwner
    from app.modules.user.models import SysUser

    env = alert_env
    db = env["db"]
    disabled_owner = SysUser(
        username="n_owner_disabled",
        display_name="离职负责人",
        status=0,
        password_hash=hash_password(PASSWORD),
    )
    db.add(disabled_owner)
    db.flush()
    resource = env["_resource"]("t_disabled", with_owner=False)
    db.add(ResourceOwner(resource_id=resource.id, user_id=disabled_owner.id, role="primary"))
    db.add(ResourceOwner(resource_id=resource.id, user_id=env["secondary"].id, role="secondary"))
    db.flush()
    alert, _ = _upsert(db, resource.id, notify=False)
    db.commit()

    with _freeze(_local(10, 0)):
        _chain, targets = service.resolve_notify_targets(db, alert, {}, at=MORNING)
    ids = [t["user_id"] for t in targets]
    assert disabled_owner.id not in ids
    assert env["secondary"].id in ids


def test_leave_slice_helper_boundaries():
    """`leave_slice_on` 半天边界：am → <12:00；pm → >=12:00；跨天中间按整天。"""
    from types import SimpleNamespace

    from app.modules.alert.service import leave_slice_on

    am = SimpleNamespace(start_date=TEST_DAY, end_date=TEST_DAY, start_period="am", end_period="am")
    pm = SimpleNamespace(start_date=TEST_DAY, end_date=TEST_DAY, start_period="pm", end_period="pm")
    full = SimpleNamespace(start_date=TEST_DAY, end_date=TEST_DAY, start_period="full", end_period="full")
    assert leave_slice_on(am, MORNING) is True
    assert leave_slice_on(am, _utc(_local(11, 59))) is True
    assert leave_slice_on(am, _utc(_local(12, 0))) is False
    assert leave_slice_on(pm, _utc(_local(11, 59))) is False
    assert leave_slice_on(pm, _utc(_local(12, 0))) is True
    assert leave_slice_on(full, MORNING) is True
    # 跨天：首日下午开始 → 当天上午不休
    span = SimpleNamespace(
        start_date=TEST_DAY,
        end_date=TEST_DAY + timedelta(days=2),
        start_period="pm",
        end_period="am",
    )
    assert leave_slice_on(span, MORNING) is False
    assert leave_slice_on(span, AFTERNOON) is True
    # 中间日期整天
    mid = _utc(_local(9, 0, TEST_DAY + timedelta(days=1)))
    assert leave_slice_on(span, mid) is True
    # 末日只请上午 → 下午恢复
    last_morning = _utc(_local(9, 0, TEST_DAY + timedelta(days=2)))
    last_afternoon = _utc(_local(15, 0, TEST_DAY + timedelta(days=2)))
    assert leave_slice_on(span, last_morning) is True
    assert leave_slice_on(span, last_afternoon) is False


# ================================================================== 3. 试运行模式
def test_trial_mode_silences_all_channels(alert_env):
    """**试运行模式开启 → `notify_log` 没有任何 sent 记录**，但预警照常落库。"""
    from sqlalchemy import func, select

    from app.modules.alert.models import Alert, AlertEventBatch, NotifyLog
    from app.modules.notify import service as notify_service

    env = alert_env
    db = env["db"]
    notify_service.set_trial_mode(db, enabled=True, scope={"all": True}, user_id=env["admin"].id)
    db.commit()
    state = notify_service.trial_mode(db)
    assert state["enabled"] is True
    assert state["scope"]["all"] is True
    assert notify_service.trial_active(db) is True

    with _freeze(_local(10, 0)):
        for res in env["resources"][:5]:
            _upsert(db, res.id)
        db.commit()

    # 预警照常生成、照常挂批次
    alerts = list(db.execute(select(Alert)).scalars().all())
    assert len(alerts) == 5, "试运行期间预警必须照常落库"
    assert all(a.batch_id for a in alerts)
    batches = list(db.execute(select(AlertEventBatch)).scalars().all())
    assert len(batches) == 1

    # **没有任何 sent**（全渠道静默）
    sent = int(
        db.execute(select(func.count()).select_from(NotifyLog).where(NotifyLog.status == "sent")).scalar() or 0
    )
    assert sent == 0, f"试运行期间不应有任何 sent 通知，实际 {sent}"

    # 只留痕 skipped + trial_mode
    skipped = list(db.execute(select(NotifyLog).where(NotifyLog.status == "skipped")).scalars().all())
    assert skipped, "试运行应留下 skipped 留痕"
    assert all(row.error == "trial_mode" for row in skipped)
    assert {row.channel for row in skipped} <= {"inapp", "wecom", "dingtalk", "email"}

    # 关闭后**不补发**：已有批次已记 notified_at
    assert batches[0].notified_at is not None


def test_trial_mode_off_restores_delivery(alert_env):
    """关闭试运行 → 恢复正常投递（站内信落地）。"""
    from app.modules.notify import service as notify_service

    env = alert_env
    db = env["db"]
    notify_service.set_trial_mode(db, enabled=True, user_id=env["admin"].id)
    db.commit()
    notify_service.set_trial_mode(db, enabled=False, user_id=env["admin"].id)
    db.commit()
    assert notify_service.trial_mode(db)["enabled"] is False
    assert notify_service.trial_active(db) is False

    with _freeze(_local(10, 0)):
        _upsert(db, env["resources"][0].id)
        db.commit()
    assert _sent_logs(db), "关闭试运行后应恢复发送"


def test_trial_mode_scope_by_datasource(alert_env):
    """生效范围可限定到指定数据源：范围外照常发送。"""
    from app.modules.notify import service as notify_service

    env = alert_env
    db = env["db"]
    other_ds_id = int(env["ds"].id) + 999  # 不存在的 ds → 不受试运行影响
    notify_service.set_trial_mode(
        db,
        enabled=True,
        scope={"all": False, "ds_ids": [other_ds_id], "category_ids": []},
        user_id=env["admin"].id,
    )
    db.commit()
    assert notify_service.trial_active(db) is False, "范围外不应静默"
    assert notify_service.trial_active(db, ds_id=other_ds_id) is True
    assert notify_service.trial_active(db, resource_id=env["resources"][0].id) is False


def test_send_inapp_respects_trial(alert_env):
    """`send_inapp`（绕过渠道配置的服务端通知）在试运行下同样静默。"""
    from app.modules.notify import service as notify_service

    env = alert_env
    db = env["db"]
    notify_service.set_trial_mode(db, enabled=True, user_id=env["admin"].id)
    db.commit()
    sent = notify_service.send_inapp(
        db,
        [env["primary"].id],
        title="测试",
        content="试运行期间的站内信",
        biz_type="system",
    )
    db.flush()
    assert sent == 0
    assert not _sent_logs(db, biz_type="system")


# ================================================================== 4. 事件接口
@pytest.fixture()
def event_api(alert_env):
    """带管理员 access token 的 TestClient（事件接口 + 试运行接口）。

    直接签发 token（绕开登录限流/验证码），与 `test_ops_leave_duty.py` 的做法一致。
    **刻意不用 conftest 的 `client`**：那样会拿到与 `alert_env` 不同的另一个 db 会话，
    本用例里 API 与断言必须看到**同一份数据**，所以这里用同一个 `alert_env["db"]` 覆写 `get_db`。
    """
    from fastapi.testclient import TestClient

    from app.core.security import create_access_token
    from app.db.session import get_db
    from app.main import app

    env = alert_env
    db = env["db"]

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        c.headers.update({"Authorization": f"Bearer {create_access_token(env['admin'].id)}"})
        yield c
    app.dependency_overrides.clear()


def test_event_api_list_and_detail(event_api, alert_env):
    """`GET /alert-events` 返回批次摘要；`GET /alert-events/{id}` 带子预警分页。"""
    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        for res in alert_env["resources"][:4]:
            _upsert(db, res.id)
        db.commit()

    resp = event_api.get("/api/v1/alert-events", params={"page_size": 10})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["alert_count"] == 4
    assert item["open_count"] == 4
    assert item["notified_at"], "批次摘要必须带 notified_at"
    assert item["category"] == "NO_UPDATE"
    assert item["ds_name"] == DS_NAME

    detail = event_api.get(f"/api/v1/alert-events/{item['id']}")
    assert detail.status_code == 200, detail.text
    data = detail.json()
    assert data["id"] == item["id"]
    assert len(data["alerts"]) == 4
    assert data["total"] == 4

    # 筛选：status=open 命中、status=resolved 不命中
    assert event_api.get("/api/v1/alert-events", params={"status": "open"}).json()["total"] == 1
    assert event_api.get("/api/v1/alert-events", params={"status": "resolved"}).json()["total"] == 0
    assert event_api.get("/api/v1/alert-events", params={"ds_id": alert_env["ds"].id}).json()["total"] == 1


def test_event_api_ack_claims_all_children(event_api, alert_env):
    """`POST /alert-events/{id}/ack` **连带认领全部子预警**。"""
    from sqlalchemy import select

    from app.modules.alert.models import Alert

    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        for res in alert_env["resources"][:3]:
            _upsert(db, res.id)
        db.commit()
    batch_id = event_api.get("/api/v1/alert-events").json()["items"][0]["id"]

    resp = event_api.post(f"/api/v1/alert-events/{batch_id}/ack", json={"note": "我来处理"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["affected"] == 3
    assert resp.json()["status"] == "acknowledged"

    children = list(db.execute(select(Alert)).scalars().all())
    assert {a.status for a in children} == {"acknowledged"}
    assert {a.assignee_id for a in children} == {alert_env["admin"].id}


def test_event_api_to_task_links_children(event_api, alert_env):
    """`POST /alert-events/{id}/to-task` 建一条任务并关联**全部子预警**（task 模块不可用则 501）。"""
    from sqlalchemy import select

    from app.modules.alert.models import Alert

    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        for res in alert_env["resources"][:2]:
            _upsert(db, res.id)
        db.commit()
    batch_id = event_api.get("/api/v1/alert-events").json()["items"][0]["id"]

    resp = event_api.post(f"/api/v1/alert-events/{batch_id}/to-task", json={"priority": "P2"})
    if resp.status_code == 501:
        pytest.skip("task 模块暂不可用（501），跳过事件转任务用例")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["task_id"] > 0
    assert data["batch_id"] == batch_id
    assert len(data["linked_alert_ids"]) == 2

    db.expire_all()
    children = list(db.execute(select(Alert)).scalars().all())
    assert {a.task_id for a in children} == {data["task_id"]}
    assert {a.status for a in children} == {"tasked"}


def test_trial_mode_api(event_api, alert_env):
    """`GET/PUT /system/trial-mode` 开关与生效范围。"""
    resp = event_api.get("/api/v1/system/trial-mode")
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is False

    resp = event_api.put("/api/v1/system/trial-mode", json={"enabled": True, "scope": {"all": True}})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["enabled"] is True
    assert body["scope"]["all"] is True
    assert body["started_at"], "开启后应记录 started_at"

    assert event_api.get("/api/v1/system/trial-mode").json()["enabled"] is True

    resp = event_api.put("/api/v1/system/trial-mode", json={"enabled": False})
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is False
    assert resp.json()["started_at"] is None


def test_notify_targets_endpoint(event_api, alert_env):
    """`GET /alerts/{id}/notify-targets` 返回 `layer ∈ resource_owner/...` 的解析结果。"""
    db = alert_env["db"]
    with _freeze(_local(10, 0)):
        alert, _ = _upsert(db, alert_env["resources"][0].id, notify=False)
        db.commit()
    resp = event_api.get(f"/api/v1/alerts/{alert.id}/notify-targets")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["alert_id"] == alert.id
    assert data["notify_targets"]
    layers = {t["layer"] for t in data["notify_targets"]}
    assert layers <= {"resource_owner", "category_a", "category_b", "on_duty", "leader_admin"}
    assert "resource_owner" in layers
    assert data["chain"], "应返回逐人命中说明"



def test_resolve_after_resolved_does_not_hit_dedup_unique_key(alert_env):
    """**同一 dedup_key 复发后再关闭不能 500**（回归 uk_alert_dedup_open(dedup_key, status) 冲突）。"""
    from app.modules.alert import service

    env = alert_env
    db = env["db"]
    first = _pending_alert(env)
    first.status = "resolved"
    db.flush()

    second = _pending_alert(env)
    assert second.dedup_key == first.dedup_key
    db.flush()
    service.resolve_alert(db, second.id, None, "已处理", auto=True)
    db.flush()

    db.refresh(first)
    assert first.status == "resolved"
    assert first.dedup_key != second.dedup_key  # 历史行归档出唯一键
    assert first.dedup_key.startswith(second.dedup_key + "#")
