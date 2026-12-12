"""中文周次推导（docs/25 §4.5.3）——`period_label` 的唯一口径。

用户 2026-12-12 确认的写法与边界：
- `12-07 ~ 12-13` → **十二月第二周**；
- `11-30 ~ 12-06` → 十二月**第一周**（月份按周内**周四**判，不是"十一月第五周"）；
- `12-28 ~ 2027-01-03` → 十二月第五周，区间带「（2026→2027）」；
- `01-04 ~ 01-10` → 一月第一周。

**为什么必须按周四判**（这里逐条反证，防止将来有人"优化"成按周一/周日）：
- 按周一判：`11-30` 那周 = 十一月第五周，`12-07` 那周 = 十二月第一周 → 跨月周出现"十一月第五周"这种反直觉编号；
- 按周日判：`11-30~12-06` 与 `12-07~12-13` 的周日都落在十二月 → 同月出现 TWO 个「十二月第一周」。
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.modules.report.period_label import month_ord_label, period_label, period_range, week_monday, week_of_month


def _week(monday: date) -> tuple[date, date]:
    return monday, monday + timedelta(days=6)


# ====================================================================== 用户给的例子与关键边界
@pytest.mark.parametrize(
    ("monday", "expected_label", "expected_range"),
    [
        # 用户的核心例子：12-07 那一周 = 十二月第二周
        (date(2026, 12, 7), "十二月第二周", "12-07 ~ 12-13"),
        # 跨月周：周四 12-03 把整周拉进十二月 → 第一周
        (date(2026, 11, 30), "十二月第一周", "11-30 ~ 12-06"),
        # 跨年周：周四 12-31 仍在十二月 → 第五周，区间必须带年份提示
        (date(2026, 12, 28), "十二月第五周", "12-28 ~ 01-03（2026→2027）"),
        # 次月第一周
        (date(2027, 1, 4), "一月第一周", "01-04 ~ 01-10"),
        # 跨年周（周四 01-01 落在次年）→ 归次年一月
        (date(2025, 12, 29), "一月第一周", "12-29 ~ 01-04（2025→2026）"),
    ],
)
def test_user_confirmed_labels(monday: date, expected_label: str, expected_range: str):
    start, end = _week(monday)
    assert month_ord_label(start) == expected_label
    assert period_range(start, end) == expected_range
    assert period_label(start, end) == f"{expected_label}（{expected_range}）"


def test_period_label_without_end_defaults_to_six_days():
    """`period_end` 省略时按 +6 天推定（一周固定 7 天）。"""
    assert period_label(date(2026, 12, 7)) == "十二月第二周（12-07 ~ 12-13）"


# ====================================================================== 反证：按周一/周日判会出错
def test_month_by_thursday_not_monday():
    """若按周一判，`2026-11-30` 那周会变成「十一月第五周」——用户不接受这种编号。"""
    start = date(2026, 11, 30)
    assert start.month == 11  # 周一确实在十一月
    # 但正确结果按周四（12-03）判 → 十二月
    assert month_ord_label(start) == "十二月第一周"


def test_month_by_thursday_not_sunday():
    """若按周日判，`11-30~12-06` 与 `12-07~12-13` 的周日都在十二月 → 同月两个「第一周」。"""
    first_sunday = date(2026, 12, 6)
    second_sunday = date(2026, 12, 13)
    assert first_sunday.month == second_sunday.month == 12
    # 按周四判则两周一、二连续，不会重号
    assert month_ord_label(date(2026, 11, 30)) == "十二月第一周"
    assert month_ord_label(date(2026, 12, 7)) == "十二月第二周"


# ====================================================================== 全年不重号、不漏号
def test_all_weeks_of_year_are_sequential_and_unique():
    """连续 4 年的每一周：同一月份内周序严格递增（1,2,3,4[,5]），不重号、不跳号、不超过 5。

    采样从 `2025-12-29`（2026 年一月第一周）到 `2029-12-31` 之后，保证首尾月份至少覆盖 4 周；
    末尾未采全的月份跳过（那是采样切断造成的，不是算法问题）。
    """
    monday = date(2025, 12, 29)
    prev_key = None
    prev_ord = None
    seen: dict[tuple[int, int], list[int]] = {}
    for _ in range(52 * 4):
        start, _end = _week(monday)
        year, month, ord_ = week_of_month(start)
        assert 1 <= ord_ <= 5, f"{start} 周序越界：{ord_}"
        seen.setdefault((year, month), []).append(ord_)
        if prev_key == (year, month):
            assert ord_ == prev_ord + 1, f"{start} 同月内周序不连续：{prev_ord} → {ord_}"
        prev_key, prev_ord = (year, month), ord_
        monday += timedelta(days=7)
    for (year, month), ords in seen.items():
        assert ords[0] == 1, f"{year}-{month} 第一个出现的周不是第 1 周：{ords}"
        if len(ords) < 4:
            continue  # 采样窗口切断的月份
        assert len(ords) in (4, 5), f"{year}-{month} 周数异常：{ords}"


def test_first_week_starts_at_first_thursday_based_monday():
    """某月第 1 周的周一 = 该月第一个周四所在周的周一（可能落在上个月末）。"""
    for month in (1, 2, 6, 11, 12):
        first_label_day = None
        d = date(2026, month, 1) - timedelta(days=7)
        for _ in range(40):
            y, m, o = week_of_month(d)
            if (y, m, o) == (2026, month, 1):
                first_label_day = d
                break
            d += timedelta(days=7)
        assert first_label_day is not None, f"2026-{month} 找不到第 1 周"
        # 该周的周四必须在该月
        assert (first_label_day + timedelta(days=3)).month == month
        # 再往前一周就不属于这个月的第 1 周了
        before = first_label_day - timedelta(days=7)
        assert week_of_month(before)[:2] != (2026, month) or week_of_month(before)[2] != 1


# ====================================================================== 区间格式
def test_range_same_month_padding():
    assert period_range(date(2026, 3, 2), date(2026, 3, 8)) == "03-02 ~ 03-08"


def test_week_monday_helper():
    # 2026-12-13 是周日
    assert week_monday(date(2026, 12, 13)) == date(2026, 12, 7)
    assert week_monday(date(2026, 12, 7)) == date(2026, 12, 7)
    assert week_monday(date(2026, 12, 14)) == date(2026, 12, 14)
