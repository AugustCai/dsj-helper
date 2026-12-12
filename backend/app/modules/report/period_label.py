"""中文周次标签（docs/25 §4.5.3）——**唯一口径函数**。

用户要求周报日期显示成「十二月第二周（12-07 ~ 12-13）」这种中文写法，
而「第几周」在跨月/跨年时**没有唯一答案**，必须定死规则：

1. **月份 = 本周周内「周四」所在月**（ISO 8601 的周归属惯例）。
   为什么不能用周一或周日：
   - 按周一判：`2026-11-30`（周一）那一周叫「十一月第五周」，`2026-12-07` 那一周叫「十二月第一周」，
     看上去像"十一月有第五周"这种反直觉编号；
   - 按周日判：`2026-11-30 ~ 12-06` 的周日是 `12-06`（十二月）→「十二月第一周」，
     紧接着 `2026-12-07 ~ 12-13` 的周日也是十二月 → 又是「十二月第一周」→ **同一个月出现两个第一周**。
   用周四判：`2026-11-30~12-06` 的周四是 `12-03`（十二月）→「十二月第一周」，
   `12-07~12-13` 的周四是 `12-10` →「十二月第二周」，连续且唯一。✅

2. **周序 = 该月第一整周（含周四的最早一周）算第 1 周**，即
   `((本周四 - 该月第一个周四) / 7) + 1`；该月不足 5 周时最多到第四周，**不会出现"第六周"**。

3. **跨年周（12-28 ~ 01-03）**：周四落在哪年哪月就归哪年哪月。
   - `2026-12-28 ~ 2027-01-03`：周四 `12-31` 仍在十二月 →「十二月第五周」，
     但 `period_range` 会带年份提示「（2026→2027）」；
   - `2025-12-29 ~ 2026-01-04`：周四 `01-01` →「一月第一周」，月份随周四滚动。

**前端、AI 提示词、导出文件名、列表标题全部用它**，任何地方都不要再自己拼"第几周"。
"""
from __future__ import annotations

from datetime import date, timedelta

_CN_MONTH: dict[int, str] = {
    1: "一",
    2: "二",
    3: "三",
    4: "四",
    5: "五",
    6: "六",
    7: "七",
    8: "八",
    9: "九",
    10: "十",
    11: "十一",
    12: "十二",
}
_CN_ORD: dict[int, str] = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五"}


def _thursday_of(day: date) -> date:
    """`day` 所在自然周（周一~周日）的周四。"""
    return day + timedelta(days=3 - day.weekday())


def _first_thursday_of_month(year: int, month: int) -> date:
    """该月第一个周四（当月 1 号起第一个 weekday()==3 的日期）。"""
    d = date(year, month, 1)
    # weekday(): 周一=0 … 周四=3
    offset = (3 - d.weekday()) % 7
    return d + timedelta(days=offset)


def week_of_month(day: date) -> tuple[int, int, int]:
    """返回 `(year, month, ord)`：`day` 所在周（按周四归属）的所属年、月、该月第几周（1~5）。

    这是**唯一**的周归属实现，`period_label` / `period_range` / `month_ord_label` 都从它派生。
    """
    th = _thursday_of(day)
    first_th = _first_thursday_of_month(th.year, th.month)
    ord_ = (th - first_th).days // 7 + 1
    return th.year, th.month, ord_


def month_ord_label(day: date) -> str:
    """「十二月第二周」——不含日期区间（列表标签、下拉标题用）。"""
    _year, month, ord_ = week_of_month(day)
    ord_txt = _CN_ORD.get(ord_, f"第{ord_}")
    # ord_ 最多 5；超出（理论上不会）时退化为数字
    if ord_ in _CN_ORD:
        ord_txt = _CN_ORD[ord_]
    return f"{_CN_MONTH[month]}月第{ord_txt}周"


def period_range(period_start: date, period_end: date) -> str:
    """`'12-07 ~ 12-13'`；**跨年时带年份**：`'12-28 ~ 01-03（2026→2027）'`。

    带年份是为了避免读者把"12-28 ~ 01-03"误判成同一年的两周。
    """
    start_txt = f"{period_start.month:02d}-{period_start.day:02d}"
    end_txt = f"{period_end.month:02d}-{period_end.day:02d}"
    same_year = period_start.year == period_end.year
    if same_year:
        return f"{start_txt} ~ {end_txt}"
    return f"{start_txt} ~ {end_txt}（{period_start.year}→{period_end.year}）"


def period_label(period_start: date, period_end: date | None = None) -> str:
    """`'十二月第二周（12-07 ~ 12-13）'`——周报「工作周报日期」的完整写法。

    `period_end` 省略时按 `period_start + 6 天` 推定（一周固定 7 天）。
    """
    end = period_end or (period_start + timedelta(days=6))
    return f"{month_ord_label(period_start)}（{period_range(period_start, end)}）"


def week_monday(day: date) -> date:
    """`day` 所在自然周的周一。"""
    return day - timedelta(days=day.weekday())


__all__ = ["period_label", "period_range", "month_ord_label", "week_of_month", "week_monday"]
