"""生成设置的对外序列化（docs/27 §6.5）——路由与 CLI 共用，**避免各处自己算时间**。

三个接口都要给同样的四个时间字段，如果各自算一遍，迟早出现
「报告中心顶部说 15:00、设置页说 09:00」这种对不上的事故。
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.timeutil import as_iso, now_utc, to_local, to_utc
from app.modules.report import config_service
from app.modules.report.period_label import period_label


def _week_dict(week_start) -> dict[str, Any]:
    week_end = week_start + timedelta(days=6)
    return {
        "start": week_start.isoformat(),
        "end": week_end.isoformat(),
        "label": period_label(week_start, week_end).split("（")[0],
    }


def schedule_payload(sched: config_service.ReportSchedule, *, now=None) -> dict[str, Any]:
    """`{...设置项, next_run_at, next_run_at_local, next_period, current_window}`。"""
    now = now or now_utc()
    local = to_local(now)
    due, week_start, ready = config_service.due_window(sched, now)
    nxt = due + timedelta(days=7)
    nxt_week_start = week_start + timedelta(days=7)

    out: dict[str, Any] = sched.as_dict()
    out.update(
        {
            # 下一次触发的**未来**时刻（展示用）
            "next_run_at": as_iso(to_utc(nxt)),
            "next_run_at_local": nxt.strftime("%Y-%m-%d %H:%M"),
            "next_period": _week_dict(nxt_week_start),
            # 当前是否处于"该跑但还没跑"的窗口（补跑判断）
            "current_window": {
                "due_local": due.strftime("%Y-%m-%d %H:%M"),
                "ready": ready,
                **_week_dict(week_start),
            },
            "set_at": as_iso(now),
        }
    )
    return out


def next_run_preview(sched: config_service.ReportSchedule, *, now=None) -> dict[str, Any]:
    """`config/preview` 用：只要"下次什么时候跑 / 跑哪一周 + 人话影响"。"""
    now = now or now_utc()
    local = to_local(now)
    due, _ws = config_service.trigger_point(local, sched)
    nxt = due + timedelta(days=7)
    nxt_week_start = _ws + timedelta(days=7)
    week = _week_dict(nxt_week_start)

    impact = (
        f"保存后：{sched.cron_label}。将生成「本周」（{week['label']} {week['start'][5:]} ~ {week['end'][5:]}）"
        "的周报；同一周次不会重复生成，今天已派过的批次不受影响。"
    )
    if sched.week_completeness_warn:
        impact += (
            " 周报统计「本周（周一~周日）」，在周"
            + "一二三四五六日"[sched.dow]
            + "生成会漏掉当周剩余天数的工作，建议选周五~周日。"
        )
    return {
        "next_run_at_local": nxt.strftime("%Y-%m-%d %H:%M"),
        "next_period": week,
        "week_completeness_warn": sched.week_completeness_warn,
        "impact": impact,
        "after": sched.as_dict(),
    }


__all__ = ["schedule_payload", "next_run_preview"]
