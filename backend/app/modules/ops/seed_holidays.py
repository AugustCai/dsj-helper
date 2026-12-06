"""中国法定节假日种子数据（docs/17 §3.4「首版内置 2026–2027 两年」）。

**数据来源（权威原文，逐条对照录入，未做任何推测）：**

- 2026 年：《国务院办公厅关于 2026 年部分节假日安排的通知》
  国办发明电〔2025〕7 号，2025-11-04 发布。
  https://www.gov.cn/zhengce/zhengceku/202511/content_7047091.htm
- 2027 年：《国务院办公厅关于 2027 年部分节假日安排的通知》
  国办发明电〔2026〕10 号，2026-11-05 发布。
  https://www.gov.cn/zhengce/zhengceku/202611/content_7085102.htm

**核对方式**（防止录入错误）：
1. 通知里写的"周几"与公历星期一一核对；
2. 通知里写的农历定位（如 2026-02-15 为"农历腊月二十八"、2027-02-05 为"农历除夕"）
   与 `ops/lunar.py` 的独立换算结果交叉验证。
   以上均通过（见 `tests/test_ops_calendar.py::TestSeedHolidays`）。

> ⚠️ **超出 2026–2027 的年份不在本文件中，也不做任何推测**。
> 中国法定节假日由国务院**每年 11 月左右发文**确定，含调休，**无法算法推导**（docs/17 §3.4）。
> 2028 年及以后：管理员每年 11~12 月在「运维日历 → 维护节假日」补录，或按年导入；
> `GET /calendar/year-status` 会在每年 10 月 1 日起对"下一年未录入"给出提醒
> （`reminder.need_remind=true`）。**需要管理员核对**后录入，切勿照抄本文件的模式外推。

种子写入规则：
- `kind='holiday'`（放假）与 `kind='workday'`（调休补班，周末上班）两类；
- `source='seed'`，便于日后用 `source` 区分"种子 / 手工 / 导入"；
- **幂等**：按 (kind, start_date, end_date, name) 去重，重复执行不会产生重复条目；
- 幂等执行时**不会覆盖**管理员手工改过的条目（只补缺失项），避免把人工修正冲掉。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.ops import models

# 种子数据来源标记
SOURCE_SEED = "seed"


@dataclass(frozen=True)
class HolidaySeed:
    """一条节假日/调休种子。`end` 缺省等于 `start`（单日条目）。"""

    name: str
    kind: str
    start: date
    end: date | None = None
    remark: str | None = None

    @property
    def start_date(self) -> date:
        return self.start

    @property
    def end_date(self) -> date:
        return self.end or self.start


# ================================================================ 2026 年
# 国办发明电〔2025〕7 号
# 一、元旦：1月1日（周四）至3日（周六）放假调休，共3天。1月4日（周日）上班。
# 二、春节：2月15日（农历腊月二十八、周日）至23日（农历正月初七、周一）放假调休，共9天。
#            2月14日（周六）、2月28日（周六）上班。
# 三、清明节：4月4日（周六）至6日（周一）放假，共3天。
# 四、劳动节：5月1日（周五）至5日（周二）放假调休，共5天。5月9日（周六）上班。
# 五、端午节：6月19日（周五）至21日（周日）放假，共3天。
# 六、中秋节：9月25日（周五）至27日（周日）放假，共3天。
# 七、国庆节：10月1日（周四）至7日（周三）放假调休，共7天。9月20日（周日）、10月10日（周六）上班。
_Y2026: tuple[HolidaySeed, ...] = (
    # ---- 放假
    HolidaySeed("元旦", models.KIND_HOLIDAY, date(2026, 1, 1), date(2026, 1, 3)),
    HolidaySeed("春节", models.KIND_HOLIDAY, date(2026, 2, 15), date(2026, 2, 23)),
    HolidaySeed("清明节", models.KIND_HOLIDAY, date(2026, 4, 4), date(2026, 4, 6)),
    HolidaySeed("劳动节", models.KIND_HOLIDAY, date(2026, 5, 1), date(2026, 5, 5)),
    HolidaySeed("端午节", models.KIND_HOLIDAY, date(2026, 6, 19), date(2026, 6, 21)),
    HolidaySeed("中秋节", models.KIND_HOLIDAY, date(2026, 9, 25), date(2026, 9, 27)),
    HolidaySeed("国庆节", models.KIND_HOLIDAY, date(2026, 10, 1), date(2026, 10, 7)),
    # ---- 调休补班（周末上班）
    HolidaySeed("元旦调休补班", models.KIND_WORKDAY, date(2026, 1, 4), remark="1月4日（周日）上班"),
    HolidaySeed("春节调休补班", models.KIND_WORKDAY, date(2026, 2, 14), remark="2月14日（周六）上班"),
    HolidaySeed("春节调休补班", models.KIND_WORKDAY, date(2026, 2, 28), remark="2月28日（周六）上班"),
    HolidaySeed("劳动节调休补班", models.KIND_WORKDAY, date(2026, 5, 9), remark="5月9日（周六）上班"),
    HolidaySeed("国庆节调休补班", models.KIND_WORKDAY, date(2026, 9, 20), remark="9月20日（周日）上班"),
    HolidaySeed("国庆节调休补班", models.KIND_WORKDAY, date(2026, 10, 10), remark="10月10日（周六）上班"),
)

# ================================================================ 2027 年
# 国办发明电〔2026〕10 号
# 一、元旦：1月1日（周五）至3日（周日）放假，共3天。
# 二、春节：2月5日（农历除夕、周五）至13日（农历正月初八、周六）放假调休，共9天。
#            1月31日（周日）、2月14日（周日）上班。
# 三、清明节：4月3日（周六）至5日（周一）放假，共3天。
# 四、劳动节：5月1日（周六）至5日（周三）放假调休，共5天。5月8日（周六）上班。
# 五、端午节：6月9日（周三）放假，共1天。
# 六、中秋节：9月15日（周三）放假，共1天。
# 七、国庆节：10月1日（周五）至7日（周四）放假调休，共7天。9月26日（周日）、10月9日（周六）上班。
_Y2027: tuple[HolidaySeed, ...] = (
    # ---- 放假
    HolidaySeed("元旦", models.KIND_HOLIDAY, date(2027, 1, 1), date(2027, 1, 3)),
    HolidaySeed("春节", models.KIND_HOLIDAY, date(2027, 2, 5), date(2027, 2, 13), remark="2月5日为除夕"),
    HolidaySeed("清明节", models.KIND_HOLIDAY, date(2027, 4, 3), date(2027, 4, 5)),
    HolidaySeed("劳动节", models.KIND_HOLIDAY, date(2027, 5, 1), date(2027, 5, 5)),
    HolidaySeed("端午节", models.KIND_HOLIDAY, date(2027, 6, 9)),
    HolidaySeed("中秋节", models.KIND_HOLIDAY, date(2027, 9, 15)),
    HolidaySeed("国庆节", models.KIND_HOLIDAY, date(2027, 10, 1), date(2027, 10, 7)),
    # ---- 调休补班（周末上班）
    HolidaySeed("春节调休补班", models.KIND_WORKDAY, date(2027, 1, 31), remark="1月31日（周日）上班"),
    HolidaySeed("春节调休补班", models.KIND_WORKDAY, date(2027, 2, 14), remark="2月14日（周日）上班"),
    HolidaySeed("劳动节调休补班", models.KIND_WORKDAY, date(2027, 5, 8), remark="5月8日（周六）上班"),
    HolidaySeed("国庆节调休补班", models.KIND_WORKDAY, date(2027, 9, 26), remark="9月26日（周日）上班"),
    HolidaySeed("国庆节调休补班", models.KIND_WORKDAY, date(2027, 10, 9), remark="10月9日（周六）上班"),
)

#: 已内置的年份（其余年份**需管理员核对后录入**，不要在此推测）
SEEDED_YEARS: tuple[int, ...] = (2026, 2027)

#: 全部种子（按年份 → 开始日期排序）
SEED_HOLIDAYS: tuple[HolidaySeed, ...] = tuple(
    sorted(_Y2026 + _Y2027, key=lambda s: (s.start.year, s.start, 0 if s.kind == models.KIND_HOLIDAY else 1))
)


def _entry_key(kind: str, start: date, end: date, name: str) -> tuple[str, date, date, str]:
    return (kind, start, end, name)


def seed_calendar(db: Session, *, years: tuple[int, ...] | None = None) -> dict[str, Any]:
    """写入内置法定节假日与调休补班（**幂等**）。

    - 只补缺失条目，不删除、不覆盖已存在条目（含管理员手工修改过的）；
    - 返回 `{created, skipped, years, items:[...]}`，便于 seed 流程打日志。
    """
    wanted_years = set(years) if years is not None else set(SEEDED_YEARS)
    seeds = [s for s in SEED_HOLIDAYS if s.start.year in wanted_years]

    # 一次性取出现有条目，按业务键去重（含已软删的，避免重复插入同一条）
    existing_rows = db.execute(select(models.OpsCalendar)).scalars().all()
    existing: set[tuple[str, date, date, str]] = {
        _entry_key(r.kind, r.start_date, r.end_date, r.name) for r in existing_rows
    }

    created: list[dict[str, Any]] = []
    skipped = 0
    for seed in seeds:
        key = _entry_key(seed.kind, seed.start_date, seed.end_date, seed.name)
        if key in existing:
            skipped += 1
            continue
        row = models.OpsCalendar(
            name=seed.name,
            kind=seed.kind,
            start_date=seed.start_date,
            end_date=seed.end_date,
            year=seed.start_date.year,
            effect="skip" if seed.kind == models.KIND_HOLIDAY else models.EFFECT_NONE,
            remark=seed.remark,
            source=SOURCE_SEED,
            enabled=True,
        )
        db.add(row)
        existing.add(key)
        created.append(
            {
                "name": seed.name,
                "kind": seed.kind,
                "start_date": seed.start_date.isoformat(),
                "end_date": seed.end_date.isoformat(),
            }
        )
    db.flush()

    if created:
        # 条目变了 → 失效日历判定缓存（app.alert.engine 走 effective_hours）
        from app.modules.ops import calendar_service

        calendar_service.invalidate_cache()

    return {
        "created": len(created),
        "skipped": skipped,
        "years": sorted(wanted_years & set(SEEDED_YEARS)),
        "items": created,
    }


def seeded_years() -> tuple[int, ...]:
    """已内置年份（未内置年份需管理员核对后录入）。"""
    return SEEDED_YEARS


__all__ = [
    "HolidaySeed",
    "SEED_HOLIDAYS",
    "SEEDED_YEARS",
    "SOURCE_SEED",
    "seed_calendar",
    "seeded_years",
]
