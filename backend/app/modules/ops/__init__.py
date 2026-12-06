"""运维日历与排班（docs/17）。

子模块：
- `models`             ORM（ops_calendar / ops_holiday_import / ops_leave_request / ops_duty_shift / category_owner）
- `lunar`              农历换算 + 阳历/农历节日（纯 Python，1900–2100）
- `calendar_service`   日历判定（`entry_of` / `is_holiday` / `effective_hours`）、月视图、CRUD、导出
- `seed_holidays`      2026–2027 中国法定节假日与调休补班种子（`seed_calendar`）
- `router_calendar`    日历 HTTP 路由（由 `app/modules/registry.py` 注册）

**公共判定入口给 alert 引擎用**（docs/06 §6）::

    from app.modules.ops import calendar_service as cal
    cal.effective_hours(db, since_utc, now_utc)   # 未更新判定的有效时长
    cal.is_holiday(db, day)                        # 法定节假日
    cal.effect_of(db, day)                         # skip / degrade / none
    cal.threshold_factor_of(db, day)               # 月结日阈值放宽系数
"""
from __future__ import annotations

__all__ = ["lunar", "calendar_service", "seed_holidays", "models"]
