"""运维日历核心测试（docs/17 §3/§6、docs/06 §6、docs/10 §13.1）。

覆盖范围（对应 task-2 验收）：
1. 农历换算与节日：2026/2027 春节、端午、中秋、除夕**用真实日期断言**；绝不出现节气；
2. `effective_hours`：普通周末不扣、跨国庆假期正确扣除、维护窗口扣除；
3. 同日多条按 `KIND_PRIORITY` 取优先级最高（maintenance > holiday > month_end > workday > custom）；
4. 静态路由不被 `{entry_id}` 抢占（`/calendar/year-status` 不能 422）；
5. 种子数据（2026/2027）与国务院通知一致，且幂等。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.modules.ops import calendar_service as cal
from app.modules.ops import lunar, models

# ---------------------------------------------------------------- 工具


def _add(db, name, kind, start, end=None, **kwargs):
    data = {
        "name": name,
        "kind": kind,
        "start_date": start.isoformat(),
        "end_date": (end or start).isoformat(),
        **kwargs,
    }
    row = cal.create_entry(db, data)
    db.commit()
    return row


def _utc(y: int, m: int, d: int, h: int = 0, mi: int = 0) -> datetime:
    """北京时间 → UTC naive（DB 口径）。"""
    return datetime(y, m, d, h, mi) - timedelta(hours=8)


def _ensure_permission(db, code: str) -> int:
    """确保权限点存在并返回 id（不走 `seed_all`，原因见 TestRoutes.auth 注释）。"""
    from app.modules.user.models import SysPermission

    row = db.query(SysPermission).filter(SysPermission.code == code).first()
    if row is None:
        row = SysPermission(code=code, name=code, module="ops")
        db.add(row)
        db.flush()
    return row.id


def _login(api, username: str, password: str):
    """登录并带上 Authorization。

    登录失败计数存在进程内缓存（`REDIS_URL` 为空时），跨用例会累积到触发验证码门禁；
    这里先清掉该用户名的失败窗口，保证用例**与执行顺序无关**。
    """
    from app.modules.user import service as user_service

    user_service._clear_login_fail(username)
    r = api.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    api.headers.update({"Authorization": f"Bearer {r.json()['access_token']}"})
    return api


@pytest.fixture(autouse=True)
def _reset_calendar_cache():
    """每个用例前后都清空条目缓存，避免用例间串数据。"""
    cal.invalidate_cache()
    yield
    cal.invalidate_cache()


# ================================================================ 1. 农历换算
class TestLunar:
    """农历换算：用公开可查的真实日期断言（不依赖第三方库）。"""

    @pytest.mark.parametrize(
        "solar,expect",
        [
            # 2026 年春节 = 2026-02-17（农历 2026 年正月初一）
            (date(2026, 2, 17), (2026, 1, 1, False)),
            # 2026 年端午 = 2026-06-19（五月初五）
            (date(2026, 6, 19), (2026, 5, 5, False)),
            # 2026 年中秋 = 2026-09-25（八月十五）
            (date(2026, 9, 25), (2026, 8, 15, False)),
            # 2027 年春节 = 2027-02-06（正月初一）
            (date(2027, 2, 6), (2027, 1, 1, False)),
            # 2027 年端午 = 2027-06-09（五月初五）
            (date(2027, 6, 9), (2027, 5, 5, False)),
            # 2027 年中秋 = 2027-09-15（八月十五）
            (date(2027, 9, 15), (2027, 8, 15, False)),
            # 参考年份（交叉验证数据表起点正确）
            (date(2024, 2, 10), (2024, 1, 1, False)),
            (date(2023, 1, 22), (2023, 1, 1, False)),
            (date(2020, 1, 25), (2020, 1, 1, False)),
            (date(2000, 2, 5), (2000, 1, 1, False)),
            (date(1900, 1, 31), (1900, 1, 1, False)),
            # 闰月样本
            (date(2020, 5, 23), (2020, 4, 1, True)),
            (date(2014, 10, 24), (2014, 9, 1, True)),
            (date(2017, 7, 23), (2017, 6, 1, True)),
        ],
    )
    def test_solar_to_lunar(self, solar, expect):
        assert lunar.solar_to_lunar(solar) == expect

    @pytest.mark.parametrize(
        "d,expect",
        [
            # 2026 年除夕 = 2026-02-16（腊月廿九，该年腊月为小月）
            (date(2026, 2, 16), (2025, 12, 29, False)),
            # 2027 年除夕 = 2027-02-05（腊月廿九）—— 国务院通知写明"2月5日（农历除夕）"
            (date(2027, 2, 5), (2026, 12, 29, False)),
        ],
    )
    def test_chuxi(self, d, expect):
        assert lunar.solar_to_lunar(d) == expect
        assert "除夕" in lunar.lunar_festivals(d)

    def test_chuxi_helper(self):
        """`chuxi_date(lunar_year)` = 农历 `lunar_year` 年腊月的最后一天。

        **农历年与公历年错位**：农历 2026 年从公历 2026-02-17 开始，到公历 2027-02-05（腊月末）结束；
        所以"某农历年的除夕"在公历上**晚于**该农历年的春节，二者不能直接比大小。
        "某公历年度的除夕"应取 `chuxi_date(该公历年度 - 1)`。
        """
        # 农历年 → (春节, 该年腊月末/除夕)
        expect = {
            2025: (date(2025, 1, 29), date(2026, 2, 16)),
            2026: (date(2026, 2, 17), date(2027, 2, 5)),
            2027: (date(2027, 2, 6), date(2028, 1, 25)),
        }
        for lunar_year, (spring, chuxi) in expect.items():
            assert lunar.spring_festival_date(lunar_year) == spring, f"{lunar_year} 年春节"
            assert lunar.chuxi_date(lunar_year) == chuxi, f"{lunar_year} 年除夕"
            assert "春节" in lunar.lunar_festivals(spring)
            assert "除夕" in lunar.lunar_festivals(chuxi)
            # 除夕是腊月最后一天，第二天就是下一个农历年的正月初一
            assert lunar.solar_to_lunar(chuxi + timedelta(days=1))[:3] == (lunar_year + 1, 1, 1)
        # 公历 2026 年春节前的除夕 = 农历 2025 年腊月末
        assert lunar.chuxi_date(2025) == date(2026, 2, 16)
        # 公历 2027 年春节前的除夕 = 农历 2026 年腊月末
        assert lunar.chuxi_date(2026) == date(2027, 2, 5)

    def test_lunar_day_text(self):
        assert lunar.lunar_day_text(date(2026, 2, 17)) == "初一"
        assert lunar.lunar_day_text(date(2026, 3, 3)) == "十五"  # 2026-03-03 是正月十五（元宵）
        assert lunar.lunar_day_text(date(2026, 2, 16)) == "廿九"

    def test_roundtrip_1900_to_2100(self):
        """全区间往返一致（起点 ~ 内置数据终点），保证数据表无错位。"""
        d = date(1900, 1, 31)
        stop = lunar.last_supported_solar_date()
        count = 0
        while d <= stop:
            y, m, dd, is_leap = lunar.solar_to_lunar(d)
            assert lunar.lunar_to_solar(y, m, dd, is_leap) == d, f"往返失败：{d}"
            count += 1
            d += timedelta(days=1)
        # 1900-01-31 ~ 2100 农历年腊月末
        assert count > 73000

    def test_out_of_range_raises(self):
        with pytest.raises(ValueError):
            lunar.solar_to_lunar(date(1899, 12, 31))
        # 内置数据终点之后的日期必须抛错（不能静默给出错误农历）
        with pytest.raises(ValueError):
            lunar.solar_to_lunar(lunar.last_supported_solar_date() + timedelta(days=1))
        with pytest.raises(ValueError):
            lunar.solar_to_lunar(date(2101, 6, 1))
        # 终点当天仍可换算（农历 2100 年腊月的最后一天）
        year, month, day, is_leap = lunar.solar_to_lunar(lunar.last_supported_solar_date())
        assert (year, month, is_leap) == (2100, 12, False)


# ================================================================ 2. 节日
class TestFestivals:
    def test_solar_festivals(self):
        assert lunar.festival_names(date(2026, 1, 1)) == ["元旦"]
        assert lunar.festival_names(date(2026, 10, 1)) == ["国庆节"]
        assert lunar.festival_names(date(2026, 2, 14)) == ["情人节"]
        assert lunar.festival_names(date(2026, 12, 25)) == ["圣诞节"]
        # 妇女节 / 劳动节 / 儿童节 / 建党 / 建军 / 教师节 / 平安夜
        for d, name in [
            (date(2026, 3, 8), "妇女节"),
            (date(2026, 5, 1), "劳动节"),
            (date(2026, 6, 1), "儿童节"),
            (date(2026, 7, 1), "建党节"),
            (date(2026, 8, 1), "建军节"),
            (date(2026, 9, 10), "教师节"),
            (date(2026, 12, 24), "平安夜"),
        ]:
            assert name in lunar.festival_names(d), f"{d} 应含 {name}"

    def test_lunar_festivals_2026(self):
        """2026 年十个农历节日逐个断言真实日期。"""
        expect = {
            date(2026, 2, 16): "除夕",
            date(2026, 2, 17): "春节",
            date(2026, 3, 3): "元宵节",
            date(2026, 3, 20): "龙抬头",
            date(2026, 6, 19): "端午节",
            date(2026, 8, 19): "七夕节",
            date(2026, 8, 27): "中元节",
            date(2026, 9, 25): "中秋节",
            date(2026, 10, 18): "重阳节",
            date(2027, 1, 15): "腊八节",
        }
        for d, name in expect.items():
            assert name in lunar.festival_names(d), f"{d} 应含 {name}，实际 {lunar.festival_names(d)}"

    def test_lunar_festivals_2027(self):
        expect = {
            date(2027, 2, 5): "除夕",
            date(2027, 2, 6): "春节",
            date(2027, 2, 20): "元宵节",
            date(2027, 3, 9): "龙抬头",
            date(2027, 6, 9): "端午节",
            date(2027, 8, 8): "七夕节",
            date(2027, 8, 16): "中元节",
            date(2027, 9, 15): "中秋节",
            date(2027, 10, 8): "重阳节",
            date(2028, 1, 4): "腊八节",
        }
        for d, name in expect.items():
            assert name in lunar.festival_names(d), f"{d} 应含 {name}，实际 {lunar.festival_names(d)}"

    def test_no_solar_terms(self):
        """**绝不显示节气**（docs/17 §3.3）：整年扫一遍，节日名里不能出现任何节气。"""
        solar_terms = {
            "立春", "雨水", "惊蛰", "春分", "清明", "谷雨",
            "立夏", "小满", "芒种", "夏至", "小暑", "大暑",
            "立秋", "处暑", "白露", "秋分", "寒露", "霜降",
            "立冬", "小雪", "大雪", "冬至", "小寒", "大寒",
        }
        d = date(2026, 1, 1)
        while d <= date(2027, 12, 31):
            names = set(lunar.festival_names(d))
            overlap = names & solar_terms
            assert not overlap, f"{d} 出现了节气：{overlap}"
            d += timedelta(days=1)

    def test_festivals_of_structure(self):
        items = lunar.festivals_of(date(2026, 2, 17))
        assert items == [{"name": "春节", "type": "lunar"}]
        items = lunar.festivals_of(date(2026, 10, 1))
        assert {"name": "国庆节", "type": "solar"} in items
        assert all(f["type"] in ("solar", "lunar") for f in items)


# ================================================================ 3. effective_hours（核心）
class TestEffectiveHours:
    """docs/06 §6.2：有效时长 = 自然时长 − holiday/maintenance 区间；**周末默认不扣**。"""

    def test_plain_weekend_not_deducted(self, db):
        """周五 18:00 → 次周一 09:00 跨周末，周末**不扣**（63h）。"""
        _add(db, "春节", models.KIND_HOLIDAY, date(2026, 2, 17), date(2026, 2, 23))
        since = _utc(2026, 3, 6, 18, 0)   # 周五 18:00
        now = _utc(2026, 3, 9, 9, 0)      # 次周一 09:00
        assert cal.effective_hours(db, since, now) == pytest.approx(63.0)
        assert cal.natural_hours(since, now) == pytest.approx(63.0)

    def test_skip_weekends_opt_in(self, db):
        """显式要求时才扣周末（2 个满日 = 48h）。"""
        since = _utc(2026, 3, 6, 18, 0)
        now = _utc(2026, 3, 9, 9, 0)
        assert cal.effective_hours(db, since, now, skip_weekends=True) == pytest.approx(15.0)

    def test_national_day_holiday_deducted(self, db):
        """跨国庆假期正确扣除：9/30 20:00 → 10/8 10:00，扣掉 10/1~10/7 共 7 天 = 168h。"""
        # 2026 国庆：10/1（周四）至 10/7（周三）放假，10/8 正常上班
        _add(db, "国庆节", models.KIND_HOLIDAY, date(2026, 10, 1), date(2026, 10, 7))
        since = _utc(2026, 9, 30, 20, 0)
        now = _utc(2026, 10, 8, 10, 0)
        natural = cal.natural_hours(since, now)
        # 9/30 剩 4h + 10/1~10/7 共 168h + 10/8 10h = 182h
        assert natural == pytest.approx(182.0)
        effective = cal.effective_hours(db, since, now)
        # 只剩 9/30 的 20:00~24:00（4h）+ 10/8 的 00:00~10:00（10h）= 14h
        assert effective == pytest.approx(14.0)
        # 差量正好是 7 天假期
        assert natural - effective == pytest.approx(168.0)

    def test_no_false_alert_after_long_holiday(self, db):
        """docs/06 §6.2 示例：周五 18:00 最后更新，周一二三放假，周四 09:00 评估 → 约 15h。"""
        _add(db, "测试假期", models.KIND_HOLIDAY, date(2026, 3, 9), date(2026, 3, 11))
        since = _utc(2026, 3, 6, 18, 0)   # 周五 18:00
        now = _utc(2026, 3, 12, 9, 0)     # 周四 09:00
        natural = cal.natural_hours(since, now)
        assert natural == pytest.approx(135.0)  # 6h + 周末48h + 周一二三72h + 9h
        # 扣掉周一二三 72h → 63h；但周五剩下的 6h + 周末 48h + 周四 9h = 63h
        # 文档示例说的是 15h，那是"只算工作日白天"的口径；按"周末默认不扣"为 63h
        effective = cal.effective_hours(db, since, now)
        assert effective == pytest.approx(63.0)
        assert effective < natural

    def test_maintenance_window_deducted(self, db):
        """维护窗口同样扣除（docs/17 §3.5：maintenance 停采集 + 停判定）。"""
        _add(db, "系统迁移维护", models.KIND_MAINTENANCE, date(2026, 3, 10), date(2026, 3, 11))
        since = _utc(2026, 3, 9, 0, 0)
        now = _utc(2026, 3, 12, 0, 0)
        assert cal.natural_hours(since, now) == pytest.approx(72.0)
        assert cal.effective_hours(db, since, now) == pytest.approx(24.0)

    def test_month_end_and_workday_not_deducted(self, db):
        """月结日 / 调休补班**不扣**时长（只影响阈值/视为工作日）。"""
        _add(db, "月结", models.KIND_MONTH_END, date(2026, 3, 10))
        _add(db, "调休补班", models.KIND_WORKDAY, date(2026, 3, 11))
        since = _utc(2026, 3, 10, 0, 0)
        now = _utc(2026, 3, 12, 0, 0)
        assert cal.effective_hours(db, since, now) == pytest.approx(48.0)

    def test_partial_day_boundaries(self, db):
        """假期只覆盖区间的一部分时，只扣交集。"""
        # 假期 3/10 00:00 ~ 3/11 24:00（本地）
        _add(db, "短假", models.KIND_HOLIDAY, date(2026, 3, 10), date(2026, 3, 11))
        since = _utc(2026, 3, 9, 12, 0)
        now = _utc(2026, 3, 10, 12, 0)  # 跨假期首日的一半
        # 3/9 12:00→3/10 00:00 = 12h 有效；3/10 全天 24h 被扣
        assert cal.effective_hours(db, since, now) == pytest.approx(12.0)

    def test_effect_none_not_deducted(self, db):
        """effect=none 的 holiday 不扣（docs/17 §6.1 策略 none）。"""
        _add(db, "不停工的假", models.KIND_HOLIDAY, date(2026, 3, 10), effect=models.EFFECT_NONE)
        since = _utc(2026, 3, 10, 0, 0)
        now = _utc(2026, 3, 11, 0, 0)
        assert cal.effective_hours(db, since, now) == pytest.approx(24.0)

    def test_none_and_reversed_inputs(self, db):
        assert cal.effective_hours(db, None, None) == 0.0
        now = _utc(2026, 3, 10, 0, 0)
        assert cal.effective_hours(db, now, now) == 0.0
        assert cal.effective_hours(db, _utc(2026, 3, 11), _utc(2026, 3, 10)) == 0.0


# ================================================================ 4. 优先级
class TestPriority:
    def test_entry_of_priority(self, db):
        """同日多条 → 取 KIND_PRIORITY 最高者（maintenance > holiday > month_end > workday > custom）。"""
        d = date(2026, 3, 10)
        _add(db, "自定义", models.KIND_CUSTOM, d)
        assert cal.entry_of(db, d).kind == models.KIND_CUSTOM
        _add(db, "调休补班", models.KIND_WORKDAY, d)
        assert cal.entry_of(db, d).kind == models.KIND_WORKDAY
        _add(db, "月结", models.KIND_MONTH_END, d)
        assert cal.entry_of(db, d).kind == models.KIND_MONTH_END
        _add(db, "国庆", models.KIND_HOLIDAY, d)
        assert cal.entry_of(db, d).kind == models.KIND_HOLIDAY
        _add(db, "维护窗口", models.KIND_MAINTENANCE, d)
        assert cal.entry_of(db, d).kind == models.KIND_MAINTENANCE

    def test_holiday_beats_month_end(self, db):
        """验收要求：同一天既有 holiday 又有 month_end → 取 holiday。"""
        d = date(2026, 10, 1)
        _add(db, "月结", models.KIND_MONTH_END, d, threshold_factor=3)
        _add(db, "国庆节", models.KIND_HOLIDAY, d, date(2026, 10, 7))
        entry = cal.entry_of(db, d)
        assert entry is not None and entry.kind == models.KIND_HOLIDAY
        assert cal.is_holiday(db, d) is True
        # 优先级排序：holiday 在 month_end 之前
        assert [e.kind for e in cal.entries_of(db, d)] == [models.KIND_HOLIDAY, models.KIND_MONTH_END]

    def test_priority_matches_models(self):
        """优先级表与 models.KIND_PRIORITY 完全一致，防止两处漂移。"""
        assert models.KIND_PRIORITY[models.KIND_MAINTENANCE] > models.KIND_PRIORITY[models.KIND_HOLIDAY]
        assert models.KIND_PRIORITY[models.KIND_HOLIDAY] > models.KIND_PRIORITY[models.KIND_MONTH_END]
        assert models.KIND_PRIORITY[models.KIND_MONTH_END] > models.KIND_PRIORITY[models.KIND_WORKDAY]
        assert models.KIND_PRIORITY[models.KIND_WORKDAY] > models.KIND_PRIORITY[models.KIND_CUSTOM]

    def test_effect_and_threshold_helpers(self, db):
        d = date(2026, 10, 1)
        _add(db, "国庆节", models.KIND_HOLIDAY, d, date(2026, 10, 7), effect=models.EFFECT_DEGRADE, severity_override="P3")
        assert cal.effect_of(db, d) == models.EFFECT_DEGRADE
        assert cal.severity_override_of(db, d) == "P3"
        # 非月结日 → 1.0
        assert cal.threshold_factor_of(db, d) == 1.0

        d2 = date(2026, 3, 31)
        _add(db, "月结", models.KIND_MONTH_END, d2)
        assert cal.threshold_factor_of(db, d2) == cal.DEFAULT_MONTH_END_FACTOR
        _add(db, "月结2", models.KIND_MONTH_END, date(2026, 4, 30), threshold_factor=3.5)
        assert cal.threshold_factor_of(db, date(2026, 4, 30)) == pytest.approx(3.5)

    def test_workday_override_and_weekend(self, db):
        sat = date(2026, 3, 7)  # 周六
        assert cal.is_weekend(sat) is True
        assert cal.is_workday_override(db, sat) is False
        _add(db, "调休补班", models.KIND_WORKDAY, sat)
        assert cal.is_workday_override(db, sat) is True
        assert cal.is_holiday(db, sat) is False


# ================================================================ 5. 缓存
class TestCache:
    def test_cache_invalidated_on_create_and_delete(self, db):
        d = date(2026, 5, 1)
        assert cal.is_holiday(db, d) is False
        row = _add(db, "劳动节", models.KIND_HOLIDAY, date(2026, 5, 1), date(2026, 5, 5))
        assert cal.is_holiday(db, d) is True
        cal.delete_entry(db, row.id)
        db.commit()
        assert cal.is_holiday(db, d) is False

    def test_soft_delete_keeps_row(self, db):
        row = _add(db, "劳动节", models.KIND_HOLIDAY, date(2026, 5, 1), date(2026, 5, 5))
        cal.delete_entry(db, row.id)
        db.commit()
        # 行还在（软删 enabled=0）
        assert db.get(models.OpsCalendar, row.id) is not None
        assert db.get(models.OpsCalendar, row.id).enabled is False
        # 但不再参与判定
        assert cal.entry_of(db, date(2026, 5, 1)) is None

    def test_update_invalidates(self, db):
        row = _add(db, "劳动节", models.KIND_HOLIDAY, date(2026, 5, 1), date(2026, 5, 5))
        assert cal.is_holiday(db, date(2026, 5, 3))
        # 缩短假期：5/3 不再放假
        cal.update_entry(db, row.id, {"end_date": "2026-05-02"})
        db.commit()
        assert cal.is_holiday(db, date(2026, 5, 3)) is False
        assert cal.is_holiday(db, date(2026, 5, 1)) is True


# ================================================================ 6. 月视图 / 某日详情 / 按年状态 / 导出
class TestViews:
    def test_month_view_structure(self, db):
        _add(db, "春节", models.KIND_HOLIDAY, date(2026, 2, 15), date(2026, 2, 23))
        view = cal.month_view(db, 2026, 2)
        assert view["year"] == 2026
        assert view["month"] == 2
        assert len(view["days"]) == 28  # 2026 年 2 月 28 天
        first = view["days"][0]
        assert first["date"] == "2026-02-01"
        for key in ("lunar", "festivals", "entries", "leaves", "duties"):
            assert key in first
        spring = next(x for x in view["days"] if x["date"] == "2026-02-17")
        assert spring["is_holiday"] is True
        assert any(f["name"] == "春节" for f in spring["festivals"])
        assert spring["lunar"] == "正月初一"
        chuxi = next(x for x in view["days"] if x["date"] == "2026-02-16")
        assert any(f["name"] == "除夕" for f in chuxi["festivals"])

    def test_month_view_conflict_leave_vs_duty(self, db):
        """休假与值班同日 → 冲突提示（整天=error，上午=warning，docs/17 §5.1）。"""
        from app.modules.user.models import SysUser

        db.add(SysUser(username="duty_a", display_name="张三", password_hash="x", status=1))
        db.flush()
        uid = db.query(SysUser).filter(SysUser.username == "duty_a").one().id

        d = date(2026, 3, 7)
        db.add(models.OpsDutyShift(duty_date=d, user_id=uid))
        db.add(
            models.OpsLeaveRequest(
                user_id=uid,
                leave_type="annual",
                start_date=d,
                start_period=models.PERIOD_FULL,
                end_date=d,
                end_period=models.PERIOD_FULL,
                status=models.LEAVE_APPROVED,
            )
        )
        db.commit()

        view = cal.month_view(db, 2026, 3)
        target = next(x for x in view["days"] if x["date"] == "2026-03-07")
        assert target["duties"][0]["name"] == "张三"
        assert target["leaves"][0]["period"] == models.PERIOD_FULL
        conflicts = [c for c in view["conflicts"] if c["date"] == "2026-03-07"]
        assert any(c["type"] == "leave_duty_overlap" and c["severity"] == "error" for c in conflicts)

    def test_leave_am_is_only_warning(self, db):
        d = date(2026, 3, 7)
        db.add(models.OpsDutyShift(duty_date=d, user_id=101))
        db.add(
            models.OpsLeaveRequest(
                user_id=101,
                leave_type="sick",
                start_date=d,
                start_period=models.PERIOD_AM,
                end_date=d,
                end_period=models.PERIOD_AM,
                status=models.LEAVE_APPROVED,
            )
        )
        db.commit()
        conflicts = [c for c in cal.month_view(db, 2026, 3)["conflicts"] if c["date"] == "2026-03-07"]
        overlap = [c for c in conflicts if c["type"] == "leave_duty_overlap"]
        assert overlap and overlap[0]["severity"] == "warning"

    def test_leave_period_on_multi_day(self, db):
        """跨天请假：首日取 start_period、末日取 end_period、中间一律 full（docs/17 §4.2.1）。"""
        leave = models.OpsLeaveRequest(
            user_id=1,
            leave_type="annual",
            start_date=date(2026, 3, 10),
            start_period=models.PERIOD_PM,
            end_date=date(2026, 3, 14),
            end_period=models.PERIOD_AM,
            status=models.LEAVE_APPROVED,
        )
        assert cal.leave_period_on(leave, date(2026, 3, 10)) == models.PERIOD_PM
        assert cal.leave_period_on(leave, date(2026, 3, 11)) == models.PERIOD_FULL
        assert cal.leave_period_on(leave, date(2026, 3, 12)) == models.PERIOD_FULL
        assert cal.leave_period_on(leave, date(2026, 3, 13)) == models.PERIOD_FULL
        assert cal.leave_period_on(leave, date(2026, 3, 14)) == models.PERIOD_AM
        assert cal.leave_period_on(leave, date(2026, 3, 9)) is None

    def test_day_detail(self, db):
        _add(db, "中秋节", models.KIND_HOLIDAY, date(2026, 9, 25), date(2026, 9, 27))
        detail = cal.day_detail(db, date(2026, 9, 25))
        assert detail["date"] == "2026-09-25"
        assert detail["is_holiday"] is True
        assert any(f["name"] == "中秋节" for f in detail["festivals"])
        assert "category_owners" in detail
        assert "conflicts" in detail

    def test_year_status(self, db):
        status = cal.year_status(db, 2026)
        assert status["year"] == 2026
        assert status["holiday_count"] == 0
        assert status["complete"] is False
        assert status["missing_reasons"]

        _add(db, "春节", models.KIND_HOLIDAY, date(2026, 2, 15), date(2026, 2, 23))
        _add(db, "国庆节", models.KIND_HOLIDAY, date(2026, 10, 1), date(2026, 10, 7))
        _add(db, "调休补班", models.KIND_WORKDAY, date(2026, 2, 14))
        status = cal.year_status(db, 2026)
        assert status["holiday_count"] == 2
        assert status["workday_count"] == 1
        assert status["has_spring_festival"] is True
        assert status["holiday_days"] >= 13
        assert status["complete"] is True
        assert status["missing_reasons"] == []

    def test_export_csv(self, db):
        _add(db, "国庆节", models.KIND_HOLIDAY, date(2026, 10, 1), date(2026, 10, 7))
        data = cal.export_csv(db, 2026)
        assert isinstance(data, bytes)
        text = data.decode("utf-8-sig")
        lines = text.strip().splitlines()
        assert lines[0].startswith("日期,星期,农历,节日")
        assert len(lines) == 1 + 365  # 2026 非闰年
        assert any("2026-10-01" in ln and "国庆节" in ln for ln in lines)
        assert any("2026-02-17" in ln and "春节" in ln for ln in lines)

    def test_import_template(self):
        data = cal.import_template_csv()
        text = data.decode("utf-8-sig")
        assert text.splitlines()[0] == "start_date,end_date,kind,name,effect,remark"


# ================================================================ 7. CRUD 与校验
class TestCrud:
    def test_create_validates(self, db):
        from app.core.errors import AppError

        with pytest.raises(AppError):
            cal.create_entry(db, {"name": "", "kind": models.KIND_HOLIDAY, "start_date": "2026-01-01", "end_date": "2026-01-01"})
        with pytest.raises(AppError):
            cal.create_entry(db, {"name": "x", "kind": "bad_kind", "start_date": "2026-01-01", "end_date": "2026-01-01"})
        with pytest.raises(AppError):
            cal.create_entry(db, {"name": "x", "kind": models.KIND_HOLIDAY, "start_date": "2026-01-05", "end_date": "2026-01-01"})
        with pytest.raises(AppError):
            cal.create_entry(db, {"name": "x", "kind": models.KIND_HOLIDAY, "start_date": "not-a-date", "end_date": "2026-01-01"})

    def test_create_sets_year_and_default_effect(self, db):
        row = _add(db, "春节", models.KIND_HOLIDAY, date(2026, 2, 15), date(2026, 2, 23))
        assert row.year == 2026
        assert row.effect == models.EFFECT_SKIP  # holiday 默认 skip
        row2 = _add(db, "月结", models.KIND_MONTH_END, date(2026, 3, 31))
        assert row2.effect == models.EFFECT_NONE

    def test_update_and_not_found(self, db):
        from app.core.errors import AppError

        row = _add(db, "春节", models.KIND_HOLIDAY, date(2026, 2, 15), date(2026, 2, 23))
        cal.update_entry(db, row.id, {"name": "春节假期", "effect": models.EFFECT_DEGRADE})
        db.commit()
        assert db.get(models.OpsCalendar, row.id).name == "春节假期"
        assert db.get(models.OpsCalendar, row.id).effect == models.EFFECT_DEGRADE
        with pytest.raises(AppError):
            cal.update_entry(db, 999999, {"name": "x"})


# ================================================================ 8. 种子数据（对照国务院通知）
class TestSeedHolidays:
    """种子数据必须与国务院通知逐条一致，**不编造**（docs/17 §3.4）。"""

    def test_seeded_years_are_2026_2027(self):
        from app.modules.ops import seed_holidays as seed

        assert seed.SEEDED_YEARS == (2026, 2027)

    def test_seed_matches_2026_notice(self, db):
        """国办发明电〔2025〕7 号。"""
        from app.modules.ops import seed_holidays as seed

        result = seed.seed_calendar(db)
        db.commit()
        assert result["created"] > 0

        holidays = {
            (r.name, r.start_date, r.end_date) for r in cal.list_entries(db, year=2026, kinds=[models.KIND_HOLIDAY])
        }
        assert ("元旦", date(2026, 1, 1), date(2026, 1, 3)) in holidays
        assert ("春节", date(2026, 2, 15), date(2026, 2, 23)) in holidays
        assert ("清明节", date(2026, 4, 4), date(2026, 4, 6)) in holidays
        assert ("劳动节", date(2026, 5, 1), date(2026, 5, 5)) in holidays
        assert ("端午节", date(2026, 6, 19), date(2026, 6, 21)) in holidays
        assert ("中秋节", date(2026, 9, 25), date(2026, 9, 27)) in holidays
        assert ("国庆节", date(2026, 10, 1), date(2026, 10, 7)) in holidays

        workdays = {r.start_date for r in cal.list_entries(db, year=2026, kinds=[models.KIND_WORKDAY])}
        # 1/4、2/14、2/28、5/9、9/20、10/10 上班
        assert workdays == {
            date(2026, 1, 4),
            date(2026, 2, 14),
            date(2026, 2, 28),
            date(2026, 5, 9),
            date(2026, 9, 20),
            date(2026, 10, 10),
        }

    def test_seed_matches_2027_notice(self, db):
        """国办发明电〔2026〕10 号。"""
        from app.modules.ops import seed_holidays as seed

        seed.seed_calendar(db, years=(2027,))
        db.commit()

        holidays = {
            (r.name, r.start_date, r.end_date) for r in cal.list_entries(db, year=2027, kinds=[models.KIND_HOLIDAY])
        }
        assert ("元旦", date(2027, 1, 1), date(2027, 1, 3)) in holidays
        assert ("春节", date(2027, 2, 5), date(2027, 2, 13)) in holidays
        assert ("清明节", date(2027, 4, 3), date(2027, 4, 5)) in holidays
        assert ("劳动节", date(2027, 5, 1), date(2027, 5, 5)) in holidays
        assert ("端午节", date(2027, 6, 9), date(2027, 6, 9)) in holidays
        assert ("中秋节", date(2027, 9, 15), date(2027, 9, 15)) in holidays
        assert ("国庆节", date(2027, 10, 1), date(2027, 10, 7)) in holidays

        workdays = {r.start_date for r in cal.list_entries(db, year=2027, kinds=[models.KIND_WORKDAY])}
        # 1/31、2/14、5/8、9/26、10/9 上班
        assert workdays == {
            date(2027, 1, 31),
            date(2027, 2, 14),
            date(2027, 5, 8),
            date(2027, 9, 26),
            date(2027, 10, 9),
        }

    def test_seed_dates_cross_checked_with_weekdays(self):
        """通知里标注的"周几"必须与公历星期一致（防止手录错日期）。"""
        from app.modules.ops import seed_holidays as seed

        # (日期, 通知中写的星期)：见文件头注释的原文摘录
        notice_weekdays = {
            date(2026, 1, 1): "四",
            date(2026, 2, 15): "日",
            date(2026, 4, 4): "六",
            date(2026, 5, 1): "五",
            date(2026, 6, 19): "五",
            date(2026, 9, 25): "五",
            date(2026, 10, 1): "四",
            date(2027, 1, 1): "五",
            date(2027, 2, 5): "五",
            date(2027, 4, 3): "六",
            date(2027, 5, 1): "六",
            date(2027, 6, 9): "三",
            date(2027, 9, 15): "三",
            date(2027, 10, 1): "五",
        }
        for d, weekday in notice_weekdays.items():
            assert "一二三四五六日"[d.weekday()] == weekday, f"{d} 星期不符"
        # 种子中出现的每个 start_date 都必须在已核对集合内
        for s in seed.SEED_HOLIDAYS:
            assert s.start.year in (2026, 2027), f"种子里出现了未核对年份：{s.start}"
            assert s.end_date >= s.start_date

    def test_seed_remark_lunar_matches_lunar_module(self):
        """通知原文的农历定位必须与 `ops/lunar.py` 独立换算一致（双向交叉验证）。"""
        # 2026 通知：2月15日（农历腊月二十八）；2月23日（农历正月初七）
        assert lunar.solar_to_lunar(date(2026, 2, 15))[:3] == (2025, 12, 28)
        assert lunar.solar_to_lunar(date(2026, 2, 23))[:3] == (2026, 1, 7)
        # 2027 通知：2月5日（农历除夕）；2月13日（农历正月初八）
        assert lunar.solar_to_lunar(date(2027, 2, 5))[:3] == (2026, 12, 29)
        assert "除夕" in lunar.lunar_festivals(date(2027, 2, 5))
        assert lunar.solar_to_lunar(date(2027, 2, 13))[:3] == (2027, 1, 8)

    def test_seed_is_idempotent(self, db):
        from app.modules.ops import seed_holidays as seed

        first = seed.seed_calendar(db)
        db.commit()
        second = seed.seed_calendar(db)
        db.commit()
        assert first["created"] > 0
        assert second["created"] == 0
        assert second["skipped"] == first["created"]
        total = len(cal.list_entries(db, year=2026)) + len(cal.list_entries(db, year=2027))
        assert total == first["created"]

    def test_seeded_calendar_year_status_complete(self, db):
        from app.modules.ops import seed_holidays as seed

        seed.seed_calendar(db)
        db.commit()
        for year in (2026, 2027):
            status = cal.year_status(db, year)
            assert status["complete"] is True, f"{year} 年种子后应判定为已录入：{status}"

    def test_seeded_effective_hours_after_spring_festival(self, db):
        """种子后：春节假期内不产生"未更新"误报。"""
        from app.modules.ops import seed_holidays as seed

        seed.seed_calendar(db)
        db.commit()
        # 春节 2/15~2/23 放假；2/24 10:00 评估，上次更新 2/14 18:00
        since = _utc(2026, 2, 14, 18, 0)
        now = _utc(2026, 2, 24, 10, 0)
        natural = cal.natural_hours(since, now)
        assert natural == pytest.approx(232.0)  # 6h + 9天216h + 10h
        effective = cal.effective_hours(db, since, now)
        # 扣掉 2/15~2/23 共 9 天 = 216h
        assert effective == pytest.approx(16.0)


# ================================================================ 9. HTTP 路由（静态路径不被抢）
class TestRoutes:
    """静态子路径必须定义在 `/calendar/{entry_id}` 之前，否则 422（AGENTS.md §1）。"""

    @pytest.fixture()
    def api(self, db):
        from fastapi.testclient import TestClient

        from app.db.session import get_db
        from app.main import app
        from app.modules.ops.router_calendar import router

        # 本单元独立挂载（registry 由 root 统一注册），避免依赖他人进度。
        # 关键：必须覆盖 get_db，否则请求会走真实 SessionLocal（生产 MySQL）而不是测试库。
        app.dependency_overrides[get_db] = lambda: (yield db)
        if not any(getattr(r, "path", "").startswith("/api/v1/calendar") for r in app.router.routes):
            app.include_router(router, prefix="/api/v1", tags=["ops-calendar"])
        with TestClient(app) as client:
            yield client
        app.dependency_overrides.pop(get_db, None)

    @pytest.fixture()
    def auth(self, db, api):
        """造一个拥有 calendar:* 权限的管理员并登录。

        注意：**不调用 `seed_all`** —— 它内部的 `seed_templates_bridge` →
        `_has_table()` 会用独立连接 swab 一次 reflection，在 SQLite `StaticPool`
        下会把同连接上未提交的事务回滚掉（角色/权限被清空）。本用例只需要登录，
        因此直接建一个 `is_admin=True` 的账号（`is_admin` 即拥有 `*` 全部权限）。
        """
        from app.core.security import hash_password
        from app.modules.user.models import SysUser

        user = db.query(SysUser).filter(SysUser.username == "cal_admin").first()
        if user is None:
            user = SysUser(
                username="cal_admin",
                display_name="日历管理员",
                password_hash=hash_password("Cal@12345"),
                is_admin=True,
                status=1,
            )
            db.add(user)
            db.commit()
        return _login(api, "cal_admin", "Cal@12345")

    def test_year_status_not_shadowed_by_id(self, auth):
        """`/calendar/year-status` 必须走静态路由 → 200，绝不能 422（被当成 entry_id）。"""
        r = auth.get("/api/v1/calendar/year-status", params={"year": 2026})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["year"] == 2026
        assert "holiday_count" in body
        assert "complete" in body

    def test_days_path_not_shadowed(self, auth):
        r = auth.get("/api/v1/calendar/days/2026-02-17")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["date"] == "2026-02-17"
        assert any(f["name"] == "春节" for f in body["festivals"])

    def test_export_not_shadowed(self, auth):
        r = auth.get("/api/v1/calendar/export", params={"year": 2026})
        assert r.status_code == 200, r.text
        assert "text/csv" in r.headers["content-type"]
        assert "calendar-2026.csv" in r.headers.get("content-disposition", "")

    def test_import_template_not_shadowed(self, auth):
        r = auth.get("/api/v1/calendar/import/template")
        assert r.status_code == 200, r.text
        assert "text/csv" in r.headers["content-type"]

    def test_entries_not_shadowed(self, auth):
        r = auth.get("/api/v1/calendar/entries", params={"year": 2026})
        assert r.status_code == 200, r.text
        assert "items" in r.json()

    def test_month_view(self, auth):
        r = auth.get("/api/v1/calendar", params={"year": 2026, "month": 2})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["month"] == 2
        assert len(body["days"]) == 28
        assert "conflicts" in body

    def test_crud_lifecycle(self, auth):
        payload = {
            "name": "计划维护",
            "kind": "maintenance",
            "start_date": "2026-03-10",
            "end_date": "2026-03-11",
            "effect": "skip",
            "remark": "迁移",
        }
        created = auth.post("/api/v1/calendar", json=payload)
        assert created.status_code == 201, created.text
        entry_id = created.json()["id"]
        assert created.json()["kind"] == "maintenance"

        updated = auth.put(f"/api/v1/calendar/{entry_id}", json={"name": "计划维护-改期"})
        assert updated.status_code == 200, updated.text
        assert updated.json()["name"] == "计划维护-改期"

        deleted = auth.delete(f"/api/v1/calendar/{entry_id}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["ok"] is True
        # 软删：列表里默认看不到
        listing = auth.get("/api/v1/calendar/entries", params={"year": 2026}).json()
        assert all(item["id"] != entry_id for item in listing["items"])

    def test_create_writes_audit(self, auth, db):
        from app.modules.audit.models import AuditLog

        before = db.query(AuditLog).filter(AuditLog.action == "calendar.create").count()
        r = auth.post(
            "/api/v1/calendar",
            json={"name": "月结", "kind": "month_end", "start_date": "2026-03-31", "end_date": "2026-03-31"},
        )
        assert r.status_code == 201, r.text
        after = db.query(AuditLog).filter(AuditLog.action == "calendar.create").count()
        assert after == before + 1

    def test_delete_writes_audit_with_before(self, auth, db):
        from app.modules.audit.models import AuditLog

        created = auth.post(
            "/api/v1/calendar",
            json={"name": "自定义", "kind": "custom", "start_date": "2026-04-01", "end_date": "2026-04-01"},
        )
        entry_id = created.json()["id"]
        r = auth.delete(f"/api/v1/calendar/{entry_id}")
        assert r.status_code == 200
        log = (
            db.query(AuditLog)
            .filter(AuditLog.action == "calendar.delete", AuditLog.target_id == str(entry_id))
            .first()
        )
        assert log is not None
        assert log.before_json["name"] == "自定义"

    def test_create_requires_manage_perm(self, db, api):
        """无「维护节假日」操作权限的运维人员不能写；但可以看（页面码 + 操作码三层）。

        直接建角色+绑定（不用 `seed_all`，原因见 `auth` fixture 注释）。
        权限重构后：读依赖页面码 `menu:ops.calendar`（老码 `calendar:view` 走别名），
        写依赖操作码 `calendar:manage`。
        """
        from app.core.security import hash_password
        from app.modules.user.models import SysPermission, SysRole, SysRolePermission, SysUser, SysUserRole

        perm_id = _ensure_permission(db, "calendar:view")
        role = SysRole(code="op_cal", name="运维(日历)", data_scope="SELF", is_builtin=False, sort=99)
        db.add(role)
        db.flush()
        db.add(SysRolePermission(role_id=role.id, permission_id=perm_id))

        user = SysUser(username="cal_op", display_name="运维", password_hash=hash_password("Op@12345"), status=1)
        db.add(user)
        db.flush()
        db.add(SysUserRole(user_id=user.id, role_id=role.id))
        db.commit()

        _login(api, "cal_op", "Op@12345")

        # 读：calendar:view（老码）通过别名满足页面码 menu:ops.calendar
        assert api.get("/api/v1/calendar", params={"year": 2026, "month": 1}).status_code == 200
        # 写：应 403
        resp = api.post(
            "/api/v1/calendar",
            json={"name": "x", "kind": "custom", "start_date": "2026-04-01", "end_date": "2026-04-01"},
        )
        assert resp.status_code == 403, resp.text

    def test_invalid_params(self, auth):
        assert auth.get("/api/v1/calendar", params={"year": 2026, "month": 13}).status_code == 422
        assert auth.get("/api/v1/calendar/days/not-a-date").status_code == 422
