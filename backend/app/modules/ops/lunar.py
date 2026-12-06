"""农历换算 + 阳历/农历节日表（纯 Python，零依赖，不联网）。

docs/17 §3.2/§3.3：
- 农历数据用经典 `lunarInfo` **压缩十六进制数组**（每年的 12/13 个月大小 + 闰月信息 +
  正月初一相对 1900-01-31 的偏移天数），覆盖 **1900–2100**；
- 节日**只做展示**，绝不参与放假判定（放假以 `ops_calendar` 为准，见 docs/17 §3.1）；
- **只输出阳历节日 + 农历节日，绝不生成节气**（docs/17 §3.3 明确要求）。

数据格式（互联网上广泛使用的传统算法，已被大量日历项目交叉验证）：
- `lunarInfo[y]` 用 20 bit 表示农历年 `1900+y`：
  - bit 16..5  → 正月到十二月（含闰月）各月是否为大月（30 天），bit 置 1 = 大月；
  - bit 4..0   → (闰月月份, 闰月大小) 打包；低 4 位为闰月天数标志，高 1 位为闰月月份（0 = 无闰月）；
- 起始基准日：农历 1900 年正月初一 = 公历 **1900-01-31**；
- `_SOLAR_TERM_FLAGS` 之类的节气数据**故意不收录**（需求明确"绝不显示节气"）。
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from typing import NamedTuple

__all__ = [
    "LUNAR_MIN_YEAR",
    "LUNAR_MAX_YEAR",
    "LunarDate",
    "solar_to_lunar",
    "lunar_to_solar",
    "lunar_day_text",
    "lunar_day_text_by_num",
    "lunar_month_text",
    "lunar_text",
    "is_leap_month",
    "SOLAR_FESTIVALS",
    "LUNAR_FESTIVALS",
    "FESTIVAL_TYPE_SOLAR",
    "FESTIVAL_TYPE_LUNAR",
    "solar_festivals",
    "lunar_festivals",
    "festivals_of",
    "festival_names",
    "chuxi_date",
    "spring_festival_date",
]

LUNAR_MIN_YEAR = 1900
LUNAR_MAX_YEAR = 2100

# 农历数据（1900–2100），经典 lunarInfo 压缩数组，逐项按年份顺序排列。
LUNAR_INFO: tuple[int, ...] = (
    0x04BD8, 0x04AE0, 0x0A570, 0x054D5, 0x0D260, 0x0D950, 0x16554, 0x056A0, 0x09AD0, 0x055D2,  # 1900-1909
    0x04AE0, 0x0A5B6, 0x0A4D0, 0x0D250, 0x1D255, 0x0B540, 0x0D6A0, 0x0ADA2, 0x095B0, 0x14977,  # 1910-1919
    0x04970, 0x0A4B0, 0x0B4B5, 0x06A50, 0x06D40, 0x1AB54, 0x02B60, 0x09570, 0x052F2, 0x04970,  # 1920-1929
    0x06566, 0x0D4A0, 0x0EA50, 0x06E95, 0x05AD0, 0x02B60, 0x186E3, 0x092E0, 0x1C8D7, 0x0C950,  # 1930-1939
    0x0D4A0, 0x1D8A6, 0x0B550, 0x056A0, 0x1A5B4, 0x025D0, 0x092D0, 0x0D2B2, 0x0A950, 0x0B557,  # 1940-1949
    0x06CA0, 0x0B550, 0x15355, 0x04DA0, 0x0A5B0, 0x14573, 0x052B0, 0x0A9A8, 0x0E950, 0x06AA0,  # 1950-1959
    0x0AEA6, 0x0AB50, 0x04B60, 0x0AAE4, 0x0A570, 0x05260, 0x0F263, 0x0D950, 0x05B57, 0x056A0,  # 1960-1969
    0x096D0, 0x04DD5, 0x04AD0, 0x0A4D0, 0x0D4D4, 0x0D250, 0x0D558, 0x0B540, 0x0B6A0, 0x195A6,  # 1970-1979
    0x095B0, 0x049B0, 0x0A974, 0x0A4B0, 0x0B27A, 0x06A50, 0x06D40, 0x0AF46, 0x0AB60, 0x09570,  # 1980-1989
    0x04AF5, 0x04970, 0x064B0, 0x074A3, 0x0EA50, 0x06B58, 0x05AC0, 0x0AB60, 0x096D5, 0x092E0,  # 1990-1999
    0x0C960, 0x0D954, 0x0D4A0, 0x0DA50, 0x07552, 0x056A0, 0x0ABB7, 0x025D0, 0x092D0, 0x0CAB5,  # 2000-2009
    0x0A950, 0x0B4A0, 0x0BAA4, 0x0AD50, 0x055D9, 0x04BA0, 0x0A5B0, 0x15176, 0x052B0, 0x0A930,  # 2010-2019
    0x07954, 0x06AA0, 0x0AD50, 0x05B52, 0x04B60, 0x0A6E6, 0x0A4E0, 0x0D260, 0x0EA65, 0x0D530,  # 2020-2029
    0x05AA0, 0x076A3, 0x096D0, 0x04AFB, 0x04AD0, 0x0A4D0, 0x1D0B6, 0x0D250, 0x0D520, 0x0DD45,  # 2030-2039
    0x0B5A0, 0x056D0, 0x055B2, 0x049B0, 0x0A577, 0x0A4B0, 0x0AA50, 0x1B255, 0x06D20, 0x0ADA0,  # 2040-2049
    0x14B63, 0x09370, 0x049F8, 0x04970, 0x064B0, 0x168A6, 0x0EA50, 0x06B20, 0x1A6C4, 0x0AAE0,  # 2050-2059
    0x092E0, 0x0D2E3, 0x0C960, 0x0D557, 0x0D4A0, 0x0DA50, 0x05D55, 0x056A0, 0x0A6D0, 0x055D4,  # 2060-2069
    0x052D0, 0x0A9B8, 0x0A950, 0x0B4A0, 0x0B6A6, 0x0AD50, 0x055A0, 0x0ABA4, 0x0A5B0, 0x052B0,  # 2070-2079
    0x0B273, 0x06930, 0x07337, 0x06AA0, 0x0AD50, 0x14B55, 0x04B60, 0x0A570, 0x054E4, 0x0D160,  # 2080-2089
    0x0E968, 0x0D520, 0x0DAA0, 0x16AA6, 0x056D0, 0x04AE0, 0x0A9D4, 0x0A2D0, 0x0D150, 0x0F252,  # 2090-2099
    0x0D520,  # 2100
)

# 农历 1900 年正月初一对应的公历日期
_EPOCH = date(1900, 1, 31)

# 农历日序中文（初一…三十；农历月最多 30 天）
_DAY_TEXTS = (
    "初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
    "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十",
)

# 农历月中文（正月…腊月）
_MONTH_TEXTS = ("正", "二", "三", "四", "五", "六", "七", "八", "九", "十", "冬", "腊")

# ---------------------------------------------------------------- 阳历节日（docs/17 §3.2）
# 只固定日期，不参与"是否放假"判断
SOLAR_FESTIVALS: dict[tuple[int, int], str] = {
    (1, 1): "元旦",
    (2, 14): "情人节",
    (3, 8): "妇女节",
    (5, 1): "劳动节",
    (6, 1): "儿童节",
    (7, 1): "建党节",
    (8, 1): "建军节",
    (9, 10): "教师节",
    (10, 1): "国庆节",
    (12, 24): "平安夜",
    (12, 25): "圣诞节",
}

# ---------------------------------------------------------------- 农历节日（docs/17 §3.3）
# key = (农历月, 农历日)，按**非闰月**匹配（闰月不算节日）
LUNAR_FESTIVALS: dict[tuple[int, int], str] = {
    (1, 1): "春节",
    (1, 15): "元宵节",
    (2, 2): "龙抬头",
    (5, 5): "端午节",
    (7, 7): "七夕节",
    (7, 15): "中元节",
    (8, 15): "中秋节",
    (9, 9): "重阳节",
    (12, 8): "腊八节",
}

# 除夕：农历腊月的**最后一天**（可能是廿九，也可能是三十），只能按数据推导
_CHUXI_NAME = "除夕"

FESTIVAL_TYPE_SOLAR = "solar"
FESTIVAL_TYPE_LUNAR = "lunar"


class LunarDate(NamedTuple):
    """农历日期（结构化返回，便于调用方按名取字段）。`is_leap=True` 表示闰月。"""

    year: int
    month: int
    day: int
    is_leap: bool = False

    def day_text(self) -> str:
        return lunar_day_text_by_num(self.day)

    def text(self) -> str:
        """完整文案，如 `正月初一` / `闰四月初五`。"""
        return f"{lunar_month_text(self.month, self.is_leap)}{lunar_day_text_by_num(self.day)}"

    def as_tuple(self) -> tuple[int, int, int, bool]:
        return (self.year, self.month, self.day, self.is_leap)


def _year_info(year: int) -> int:
    if not (LUNAR_MIN_YEAR <= year <= LUNAR_MAX_YEAR):
        raise ValueError(f"农历年份超出内置数据范围（{LUNAR_MIN_YEAR}–{LUNAR_MAX_YEAR}）：{year}")
    return LUNAR_INFO[year - LUNAR_MIN_YEAR]


def _leap_month(year: int) -> int:
    """闰月月份，0 表示无闰月。"""
    return _year_info(year) & 0xF


def _leap_days(year: int) -> int:
    """闰月天数（0 表示无闰月）。"""
    if _leap_month(year) == 0:
        return 0
    return 30 if (_year_info(year) & 0x10000) else 29


def _month_days(year: int, month: int) -> int:
    """农历某平月天数（29/30）。"""
    if not 1 <= month <= 12:
        raise ValueError(f"农历月份非法：{month}")
    return 30 if (_year_info(year) & (0x10000 >> month)) else 29


@lru_cache(maxsize=(LUNAR_MAX_YEAR - LUNAR_MIN_YEAR + 2) * 13)
def _year_days(year: int) -> int:
    """农历某年总天数（含闰月）。"""
    total = sum(_month_days(year, m) for m in range(1, 13))
    return total + _leap_days(year)


def _days_before_year(year: int) -> int:
    """农历 `year` 年正月初一距 `_EPOCH` 的天数。"""
    total = 0
    for y in range(LUNAR_MIN_YEAR, year):
        total += _year_days(y)
    return total


# 内置数据的**真实可换算终点**：农历 2100 年腊月的最后一天。
# 农历 2100 年 12 月的月长由 `LUNAR_INFO` 提供，故 2101 年初到该日之间仍可换算。
LUNAR_LAST_LUNAR_YEAR = LUNAR_MAX_YEAR


@lru_cache(maxsize=1)
def last_supported_solar_date() -> date:
    """内置农历数据可换算的最后一个公历日期（`LUNAR_MAX_YEAR` 年腊月末）。"""
    return _EPOCH + timedelta(days=_days_before_year(LUNAR_MAX_YEAR + 1) - 1)


def _year_months(year: int) -> list[tuple[int, bool, int]]:
    """按时间顺序列出某农历年的月份：`[(月, 是否闰月, 天数)]`。"""
    leap = _leap_month(year)
    out: list[tuple[int, bool, int]] = []
    for m in range(1, 13):
        out.append((m, False, _month_days(year, m)))
        if leap == m:
            out.append((m, True, _leap_days(year)))
    return out


# 注意：`last_supported_solar_date()` 依赖 `_days_before_year`，而 `_days_before_year`
# 依赖 `_year_days`——三者必须在换算函数之前定义完毕（本文件顺序已保证）。


# ---------------------------------------------------------------- 换算
def solar_to_lunar(d: date) -> tuple[int, int, int, bool]:
    """公历 → (农历年, 月, 日, 是否闰月)。

    可换算区间：`1900-01-31` ~ `last_supported_solar_date()`（2100 农历年腊月末）。
    越界抛 `ValueError`。
    """
    offset = (d - _EPOCH).days
    if offset < 0:
        raise ValueError(f"日期早于内置农历数据起点（{_EPOCH}）：{d}")
    if offset > (_days_before_year(LUNAR_MAX_YEAR + 1) - 1):
        raise ValueError(f"日期晚于内置农历数据终点（{last_supported_solar_date()}）：{d}")

    year = LUNAR_MIN_YEAR
    while year <= LUNAR_MAX_YEAR and offset >= _year_days(year):
        offset -= _year_days(year)
        year += 1
    if year > LUNAR_MAX_YEAR:  # pragma: no cover - 上面已做边界判断
        raise ValueError(f"日期晚于内置农历数据终点：{d}")

    for month, is_leap, days in _year_months(year):
        if offset < days:
            return year, month, offset + 1, is_leap
        offset -= days
    raise ValueError(f"无法换算的日期：{d}")  # pragma: no cover - 数据完整时不会到达


def lunar_to_solar(year: int, month: int, day: int, is_leap: bool = False) -> date:
    """农历 → 公历。越界/不存在的农历日（如闰月指定错误、三十但该月只有廿九）抛 `ValueError`。"""
    if not (LUNAR_MIN_YEAR <= year <= LUNAR_MAX_YEAR):
        raise ValueError(f"农历年份超出内置数据范围：{year}")
    if not 1 <= month <= 12:
        raise ValueError(f"农历月份非法：{month}")
    leap = _leap_month(year)
    if is_leap and leap != month:
        raise ValueError(f"农历 {year} 年没有闰{_MONTH_TEXTS[month - 1]}月")

    offset = _days_before_year(year)
    for m, is_leap_month_, days in _year_months(year):
        if m == month and is_leap_month_ == is_leap:
            if not 1 <= day <= days:
                raise ValueError(f"农历 {year} 年 {lunar_month_text(month, is_leap)} 只有 {days} 天，非法日：{day}")
            return _EPOCH + timedelta(days=offset + day - 1)
        offset += days
    raise ValueError(f"农历 {year} 年不存在 {lunar_month_text(month, is_leap)}")


def is_leap_month(d: date) -> bool:
    return solar_to_lunar(d)[3]


def lunar_day_text(d: date) -> str:
    """农历日序中文：初一…三十。"""
    return _DAY_TEXTS[solar_to_lunar(d)[2] - 1]


def lunar_day_text_by_num(day: int) -> str:
    if not 1 <= day <= 30:
        raise ValueError(f"农历日期非法：{day}")
    return _DAY_TEXTS[day - 1]


def lunar_month_text(month: int, is_leap: bool = False) -> str:
    """农历月中文：正月 / 二月 … 腊月；闰月前置"闰"。"""
    if not 1 <= month <= 12:
        raise ValueError(f"农历月份非法：{month}")
    return ("闰" if is_leap else "") + _MONTH_TEXTS[month - 1] + "月"


def lunar_text(d: date) -> str:
    """完整农历文案：如 `正月初一`、`闰四月初五`。"""
    year, month, day, is_leap = solar_to_lunar(d)
    return f"{lunar_month_text(month, is_leap)}{lunar_day_text_by_num(day)}"


# ---------------------------------------------------------------- 节日
def solar_festivals(d: date) -> list[str]:
    """当天命中的阳历节日名（通常 0 或 1 个）。"""
    name = SOLAR_FESTIVALS.get((d.month, d.day))
    return [name] if name else []


def lunar_festivals(d: date) -> list[str]:
    """当天命中的农历节日名（含除夕，**绝不返回节气**）。"""
    year, month, day, is_leap = solar_to_lunar(d)
    names: list[str] = []
    if not is_leap:
        name = LUNAR_FESTIVALS.get((month, day))
        if name:
            names.append(name)
    # 除夕 = 农历十二月最后一天（可能是廿九，也可能是三十，只能按数据推导）
    if month == 12 and not is_leap and day == _month_days(year, 12):
        names.append(_CHUXI_NAME)
    return names


def festivals_of(d: date) -> list[dict[str, str]]:
    """当天全部节日：`[{name, type: 'solar'|'lunar'}]`（阳历在前）。

    超出农历数据范围时**只返回阳历节日**（不抛异常，保证展示层不会因边界日期 500）。
    """
    out: list[dict[str, str]] = [
        {"name": n, "type": FESTIVAL_TYPE_SOLAR} for n in solar_festivals(d)
    ]
    try:
        out.extend({"name": n, "type": FESTIVAL_TYPE_LUNAR} for n in lunar_festivals(d))
    except ValueError:
        pass
    return out


def festival_names(d: date) -> list[str]:
    """当天节日名列表（只名字，便于文案/导出）。"""
    return [f["name"] for f in festivals_of(d)]


def chuxi_date(lunar_year: int) -> date:
    """农历 `lunar_year` 年除夕对应的公历日期（该年腊月最后一天）。"""
    return lunar_to_solar(lunar_year, 12, _month_days(lunar_year, 12))


def spring_festival_date(lunar_year: int) -> date:
    """农历 `lunar_year` 年春节（正月初一）对应的公历日期。"""
    return lunar_to_solar(lunar_year, 1, 1)
