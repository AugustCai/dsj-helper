"""worker 调度 / 预警评估逻辑（SQLite 内存库，不依赖真实源库）。"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.worker import evaluator


def _make_resource(db, **kw):
    from app.modules.datasource.models import Datasource
    from app.modules.resource.models import Resource

    ds = Datasource(name=f"ds-{kw.get('object_name','t')}", type="mysql", host="127.0.0.1", port=3306, status="ok")
    db.add(ds)
    db.flush()
    r = Resource(
        ds_id=ds.id,
        schema_name="dw",
        object_name=kw.get("object_name", "t1"),
        object_type="TABLE",
        update_mode=kw.get("update_mode", "B"),
        resource_level="important",
        count_strategy="exact",
        inspect_interval_sec=3600,
        timeout_sec=5,
        enabled=True,
        version=0,
    )
    db.add(r)
    db.flush()
    return r


def _add_metric(db, rid, stat_date: date, delta: int, row_count: int = 0):
    from app.modules.inspect.models import ResourceDailyMetric

    db.add(
        ResourceDailyMetric(
            resource_id=rid,
            stat_date=stat_date,
            delta_rows=delta,
            row_count_end=row_count or delta,
            check_count=1,
            changed_count=1 if delta else 0,
        )
    )
    db.flush()


def test_missing_ratio_triggers_volume_alert(db):
    """本日增量相对昨日骤降 → 产生 VOLUME_ABNORMAL 预警。"""
    r = _make_resource(db)
    from app.modules.alert.service import ensure_rule

    ensure_rule(db, r.id)
    today = date(2026, 12, 4)
    for i in range(1, 8):
        _add_metric(db, r.id, today - timedelta(days=i), 1000)
    _add_metric(db, r.id, today, 0)
    db.commit()

    out = evaluator.evaluate_resource(db, r, notify=False, today=today)
    cats = [h["category"] for h in out["hits"]]
    assert "VOLUME_ABNORMAL" in cats
    assert out["created"], "应创建预警"


def test_normal_ratio_no_alert(db):
    r = _make_resource(db, object_name="t2")
    from app.modules.alert.service import ensure_rule

    ensure_rule(db, r.id)
    today = date(2026, 12, 4)
    for i in range(1, 8):
        _add_metric(db, r.id, today - timedelta(days=i), 1000)
    _add_metric(db, r.id, today, 980)
    db.commit()
    out = evaluator.evaluate_resource(db, r, notify=False, today=today)
    assert not [h for h in out["hits"] if h["category"] == "VOLUME_ABNORMAL"]


def test_learning_period_suppresses_volume(db):
    r = _make_resource(db, object_name="t3")
    from app.modules.alert.service import ensure_rule

    rule = ensure_rule(db, r.id)
    rule.rules_json = {"volume": {"baseline": {"learn_days": 7}}}
    today = date(2026, 12, 4)
    _add_metric(db, r.id, today - timedelta(days=2), 1000)
    _add_metric(db, r.id, today - timedelta(days=1), 1000)
    _add_metric(db, r.id, today, 0)
    db.commit()
    out = evaluator.evaluate_resource(db, r, notify=False, today=today)
    assert not [h for h in out["hits"] if h["category"] == "VOLUME_ABNORMAL"]


def test_scheduler_creates_jobs(db, monkeypatch):
    from app.modules.inspect.models import InspectPlan, InspectJob
    from app.worker import scheduler

    r = _make_resource(db, object_name="t4", update_mode="A")
    from app.core.timeutil import now_utc

    plan = InspectPlan(resource_id=r.id, name="p", cron_expr="*/5 * * * *", enabled=True, next_run_at=now_utc())
    db.add(plan)
    db.commit()

    result = scheduler.tick(db, use_lock=False)
    assert result.get("enqueued", 0) >= 1, result
    assert db.query(InspectJob).filter(InspectJob.resource_id == r.id).count() >= 1
    db.refresh(plan)
    assert plan.next_run_at is not None


def test_rule_spec_defaults_yoy():
    from app.modules.alert import rulespec

    spec = rulespec.default_spec("B")
    merged = rulespec.merge_spec(spec, {"volume": {"deviation_factor_low": 0.5}})
    assert merged["volume"]["deviation_factor_low"] == 0.5
    valid, _errs = rulespec.validate_spec(merged)
    assert valid["volume"]["baseline"]["method"] in ("yoy", "rolling", "fixed")
