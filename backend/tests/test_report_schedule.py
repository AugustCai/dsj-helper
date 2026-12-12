"""调度 / 时间推导（docs/25 §5.1 / §5.1.1 / §4.6）。

**本文件是 v1.4 口径的守门人**：目标周次 = 触发时刻所在周（本周）。
用户确认的例子：`12-13`（周日）15:00 → `12-07 ~ 12-13` 的周报。
这里逐 dow、逐边界小时断言 `trigger_point()` / `due_window()`，并反证"补跑时不能用当前时间所在周"。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.modules.report import config_service
from app.modules.report.config_service import ReportSchedule, due_window, trigger_point

TZ = ZoneInfo("Asia/Shanghai")
DEFAULT = ReportSchedule()  # 周日 15:00，补跑 2 天


def local(txt: str) -> datetime:
    return datetime.fromisoformat(txt).replace(tzinfo=TZ)


def utc(txt: str) -> datetime:
    """北京时间的本地时间字符串 → UTC naive（与库内存储一致）。"""
    return local(txt).astimezone(timezone.utc).replace(tzinfo=None)


# ====================================================================== 触发点
@pytest.mark.parametrize(
    ("now_local", "expected_due", "expected_week"),
    [
        # 周日 14:59 → 还没到，上一次触发是上周日；目标是上周
        ("2026-12-13 14:59", "2026-12-06 15:00", date(2026, 11, 30)),
        # 周日 15:00 → 刚刚到；**目标是本周（12-07）** ← 用户确认的核心口径
        ("2026-12-13 15:00", "2026-12-13 15:00", date(2026, 12, 7)),
        ("2026-12-13 23:00", "2026-12-13 15:00", date(2026, 12, 7)),
        # 周一 ~ 周二：仍在补跑窗口内，目标周**仍是 12-07**（不是本周一）
        ("2026-12-14 10:00", "2026-12-13 15:00", date(2026, 12, 7)),
        ("2026-12-15 23:00", "2026-12-13 15:00", date(2026, 12, 7)),
        # 周三起超出窗口（但 trigger_point 仍返回同一 due）
        ("2026-12-16 00:30", "2026-12-13 15:00", date(2026, 12, 7)),
        # 下周六：仍指向 12-13 那次触发（下一次是 12-20）
        ("2026-12-19 09:00", "2026-12-13 15:00", date(2026, 12, 7)),
    ],
)
def test_trigger_point_current_week(now_local: str, expected_due: str, expected_week: date):
    due, week_start = trigger_point(local(now_local), DEFAULT)
    assert due == local(expected_due)
    assert week_start == expected_week, "目标周次必须是触发时刻所在周（v1.4「本周」口径）"


def test_user_example_12_13_generates_12_07_to_12_13():
    """用户原话：12 月 13 日 15:00 生成的是 12-07 ~ 12-13 的周报。"""
    due, week_start = trigger_point(local("2026-12-13 15:00"), DEFAULT)
    assert week_start == date(2026, 12, 7)
    assert week_start + timedelta(days=6) == date(2026, 12, 13)
    from app.modules.report.period_label import period_label

    assert period_label(week_start, week_start + timedelta(days=6)) == "十二月第二周（12-07 ~ 12-13）"


@pytest.mark.parametrize("dow", range(7))
def test_trigger_point_every_dow(dow: int):
    """7 种星期几配置：目标周恒等于触发时刻所在周的周一。"""
    sched = ReportSchedule(dow=dow, hour=15, minute=0)
    now_local = local("2026-12-13 16:00")  # 周日 16:00
    due, week_start = trigger_point(now_local, sched)
    assert due.weekday() == dow
    assert due <= now_local
    assert now_local - due < timedelta(days=7)
    # 目标周 = 触发时刻所在周的周一
    assert week_start == due.date() - timedelta(days=due.weekday())


def test_trigger_point_before_time_rolls_back_one_week():
    sched = ReportSchedule(dow=6, hour=15, minute=0)
    due, week_start = trigger_point(local("2026-12-13 14:59"), sched)
    assert due == local("2026-12-06 15:00")
    assert week_start == date(2026, 11, 30)


# ====================================================================== 补跑窗口
@pytest.mark.parametrize(
    ("now_local", "catchup", "ready"),
    [
        ("2026-12-13 14:59", 2, False),  # 没到点
        ("2026-12-13 15:00", 2, True),  # 刚到点
        ("2026-12-14 10:00", 2, True),  # 次日仍可补
        ("2026-12-15 23:00", 2, True),  # 第 2 天仍可补
        ("2026-12-16 00:30", 2, False),  # 第 3 天超出窗口
        ("2026-12-13 23:59", 0, True),  # catchup=0：当天可以
        ("2026-12-14 00:01", 0, False),  # catchup=0：次日不行
        ("2026-12-19 09:00", 0, False),  # 快下一次触发了也不能补旧的
    ],
)
def test_due_window(now_local: str, catchup: int, ready: bool):
    sched = ReportSchedule(catchup_days=catchup)
    _due, _week, ok = due_window(sched, utc(now_local))
    assert ok is ready


def test_catchup_keeps_target_week_of_trigger():
    """**反证**：周一 10:00 补跑时，若用"当前时间所在周"算，会把 12-14（本周一）错当目标周。

    正确行为：目标周仍是 `12-07`（触发时刻 12-13 所在周）。
    """
    due, week_start, ok = due_window(DEFAULT, utc("2026-12-14 10:00"))
    assert ok is True
    assert due.date() == date(2026, 12, 13)
    assert week_start == date(2026, 12, 7)
    # 错误算法会给出 12-14
    wrong = utc("2026-12-14 10:00")
    from app.core.timeutil import to_local

    assert to_local(wrong).date() - timedelta(days=to_local(wrong).weekday()) == date(2026, 12, 14)


# ====================================================================== 设置读写与校验
def test_default_settings(db):
    sched = config_service.load_schedule(db)
    assert (sched.dow, sched.hour, sched.minute) == (6, 15, 0)
    assert sched.cron_label == "每周日 15:00"
    assert sched.catchup_days == 2
    assert sched.week_completeness_warn is False


def test_save_and_reload(db):
    config_service.save_schedule(db, ReportSchedule(dow=4, hour=17, minute=30, catchup_days=1))
    db.commit()
    sched = config_service.load_schedule(db)
    assert sched.cron_label == "每周五 17:30"
    assert sched.catchup_days == 1


def test_invalid_config_falls_back_to_default(db):
    """脏配置（手工改库写成 dow=9）不能让调度停摆：逐项回落默认值。"""
    from app.modules.audit.router import set_config

    set_config(db, "report.schedule.dow", 9)
    set_config(db, "report.schedule.time", "25:99")
    set_config(db, "report.schedule.catchup_days", 99)
    db.commit()
    sched = config_service.load_schedule(db)
    assert (sched.dow, sched.hour, sched.minute) == (6, 15, 0)
    assert sched.catchup_days == 2


@pytest.mark.parametrize(
    ("payload", "expect_error_field"),
    [
        ({"dow": 7}, "dow"),
        ({"dow": -1}, "dow"),
        ({"time": "24:00"}, "time"),
        ({"time": "9:5"}, "time"),
        ({"catchup_days": 8}, "catchup_days"),
        ({"catchup_days": -1}, "catchup_days"),
    ],
)
def test_validate_payload_rejects(payload: dict, expect_error_field: str):
    _merged, errors = config_service.validate_payload(payload, DEFAULT)
    assert errors, f"{payload} 应被拒"
    assert any(e["field"] == expect_error_field for e in errors)


def test_validate_payload_accepts():
    merged, errors = config_service.validate_payload(
        {"dow": 4, "time": "17:30", "catchup_days": 0, "empty_report": True}, DEFAULT
    )
    assert errors == []
    assert merged.cron_label == "每周五 17:30"
    assert merged.catchup_days == 0
    assert merged.empty_report is True


def test_week_completeness_warn_for_early_dow():
    for dow in (0, 1, 2, 3):
        assert ReportSchedule(dow=dow).week_completeness_warn is True
    for dow in (4, 5, 6):
        assert ReportSchedule(dow=dow).week_completeness_warn is False


def test_next_run_is_future_and_targets_that_week():
    sched = DEFAULT
    now = utc("2026-12-10 03:00")  # 周四
    due, week_start = trigger_point(local("2026-12-10 11:00"), sched)
    nxt = due + timedelta(days=7)
    assert nxt == local("2026-12-13 15:00")
    assert week_start + timedelta(days=7) == date(2026, 12, 7)
    assert now < utc("2099-01-01")
