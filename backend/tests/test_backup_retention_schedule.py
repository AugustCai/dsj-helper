"""保留策略与定时策略（docs/29 §4.3 / §4.4）。

重点守三件事：
1. **保留份数不等于 1 份**：只留 1 份会让每次新备份覆盖唯一那次底（误删历史数据就无处可回）；
2. **硬保护**：最新成功备份、升级前那份，永不删；
3. **时间口径**：`next_run_at()` 是唯一定义，跨月/跨年/闰日都必须对。
"""
from __future__ import annotations

import gzip
from datetime import date, datetime, timedelta

import pytest

from app.core.timeutil import local_tz
from app.modules.backup import config_service, service
from app.modules.backup.models import (
    SOURCE_MANUAL,
    SOURCE_SCHEDULED,
    SOURCE_UPGRADE,
    STATUS_FAILED,
    STATUS_SUCCESS,
    SysBackupJob,
)


def _aware(y: int, m: int, d: int, h: int = 2, mi: int = 0) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=local_tz())


@pytest.fixture()
def backup_dir(tmp_path, monkeypatch):
    """备份产物目录指到临时目录，避免污染仓库 data/backups。"""
    from app.core.config import settings

    d = tmp_path / "backups"
    d.mkdir()
    monkeypatch.setattr(settings, "BACKUP_DIR", str(d), raising=False)
    return d


# ====================================================================== 保留策略
class TestRetention:
    def _add(self, db, n: int, *, source: str = SOURCE_MANUAL, status: str = STATUS_SUCCESS, day_offset: int = 0):
        base = datetime(2026, 1, 1, 12, 0, 0)
        for i in range(n):
            db.add(
                SysBackupJob(
                    filename=f"db_{i:02d}.sql.gz",
                    status=status,
                    size_bytes=1000,
                    trigger_source=source,
                    created_at=base + timedelta(days=day_offset + i),
                    updated_at=base + timedelta(days=day_offset + i),
                )
            )
        db.commit()

    def test_keeps_n_latest(self, db, backup_dir):
        self._add(db, 5)
        removed = service.prune(db, keep=3)
        assert removed == 2
        left = {r.filename for r in db.query(SysBackupJob).all()}
        # 最新 3 个保留
        assert left == {"db_02.sql.gz", "db_03.sql.gz", "db_04.sql.gz"}

    def test_latest_success_never_removed_even_with_keep_1(self, db, backup_dir):
        """🔴 keep=1 也不能把唯一那份删了 —— 否则等于没有备份。"""
        self._add(db, 3)
        removed = service.prune(db, keep=1)
        assert removed == 2
        left = [r.filename for r in db.query(SysBackupJob).all()]
        assert left == ["db_02.sql.gz"]

    def test_upgrade_backup_protected(self, db, backup_dir):
        """升级前那份是安全网，必须留在列表里。"""
        # 场景：升级前备份（较早），之后又做了 5 次日常备份
        db.add(
            SysBackupJob(
                filename="db_upgrade.sql.gz",
                status=STATUS_SUCCESS,
                trigger_source=SOURCE_UPGRADE,
                created_at=datetime(2026, 1, 1, 2),
                updated_at=datetime(2026, 1, 1, 2),
            )
        )
        db.commit()
        self._add(db, 5, day_offset=1)
        service.prune(db, keep=2)
        left = {r.filename for r in db.query(SysBackupJob).all()}
        assert "db_upgrade.sql.gz" in left, "升级前备份被误删了"
        assert "db_04.sql.gz" in left, "最新备份被误删了"

    def test_failed_records_do_not_count_against_keep(self, db, backup_dir):
        self._add(db, 3, status=STATUS_SUCCESS)
        self._add(db, 3, status=STATUS_FAILED, day_offset=10)
        service.prune(db, keep=2)
        # 失败记录不参与保留策略（它们没有文件，是故障线索）
        assert db.query(SysBackupJob).filter(SysBackupJob.status == STATUS_FAILED).count() == 3
        assert db.query(SysBackupJob).filter(SysBackupJob.status == STATUS_SUCCESS).count() == 2

    def test_files_removed_from_disk(self, db, backup_dir):
        self._add(db, 3)
        for i in range(3):
            with gzip.open(backup_dir / f"db_{i:02d}.sql.gz", "wb") as fh:
                fh.write(b"x")
        service.prune(db, keep=1)
        assert not (backup_dir / "db_00.sql.gz").exists()
        assert not (backup_dir / "db_01.sql.gz").exists()
        assert (backup_dir / "db_02.sql.gz").exists()


# ====================================================================== 定时策略
class TestNextRunAt:
    def test_disabled_returns_none(self):
        assert config_service.next_run_at(config_service.BackupSchedule(enabled=False)) is None

    def test_daily_before_time_is_today(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0)
        out = config_service.next_run_at(cfg, now=_aware(2026, 3, 10, 1, 0))
        assert out == _aware(2026, 3, 10, 2, 0)

    def test_daily_after_time_is_tomorrow(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0)
        out = config_service.next_run_at(cfg, now=_aware(2026, 3, 10, 3, 0))
        assert out == _aware(2026, 3, 11, 2, 0)

    def test_daily_crosses_month_end(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0)
        out = config_service.next_run_at(cfg, now=_aware(2026, 1, 31, 5, 0))
        assert out == _aware(2026, 2, 1, 2, 0)

    def test_daily_crosses_year_end(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0)
        out = config_service.next_run_at(cfg, now=_aware(2026, 12, 31, 5, 0))
        assert out == _aware(2027, 1, 1, 2, 0)

    def test_weekly_same_day_before_time(self):
        # 2026-03-10 是周二(1)
        cfg = config_service.BackupSchedule(enabled=True, freq="weekly", hour=2, minute=0, dow=1)
        out = config_service.next_run_at(cfg, now=_aware(2026, 3, 10, 1, 0))
        assert out == _aware(2026, 3, 10, 2, 0)

    def test_weekly_same_day_after_time_goes_next_week(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="weekly", hour=2, minute=0, dow=1)
        out = config_service.next_run_at(cfg, now=_aware(2026, 3, 10, 3, 0))
        assert out == _aware(2026, 3, 17, 2, 0)

    def test_weekly_next_dow(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="weekly", hour=2, minute=0, dow=4)  # 周五
        out = config_service.next_run_at(cfg, now=_aware(2026, 3, 10, 6, 0))  # 周二
        assert out == _aware(2026, 3, 13, 2, 0)

    def test_monthly_before_dom(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="monthly", hour=2, minute=0, dom=15)
        out = config_service.next_run_at(cfg, now=_aware(2026, 3, 10, 1, 0))
        assert out == _aware(2026, 3, 15, 2, 0)

    def test_monthly_after_dom_goes_next_month(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="monthly", hour=2, minute=0, dom=15)
        out = config_service.next_run_at(cfg, now=_aware(2026, 3, 20, 1, 0))
        assert out == _aware(2026, 4, 15, 2, 0)

    def test_monthly_december_wraps_year(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="monthly", hour=2, minute=0, dom=5)
        out = config_service.next_run_at(cfg, now=_aware(2026, 12, 20, 1, 0))
        assert out == _aware(2027, 1, 5, 2, 0)

    def test_monthly_dom_28_works_in_february(self):
        """dom 上限 28 的原因：29/30/31 在 2 月不存在，会永远不触发。"""
        cfg = config_service.BackupSchedule(enabled=True, freq="monthly", hour=2, minute=0, dom=28)
        out = config_service.next_run_at(cfg, now=_aware(2026, 2, 1, 1, 0))
        assert out == _aware(2026, 2, 28, 2, 0)

    def test_max_dom_is_28(self):
        assert config_service.MAX_DOM == 28


class TestDueWindow:
    def test_disabled_not_ready(self):
        w = config_service.due_window(config_service.BackupSchedule(enabled=False), now=_aware(2026, 3, 10, 3))
        assert w["ready"] is False

    def test_ready_right_after_due(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0, catchup_hours=24)
        w = config_service.due_window(cfg, now=_aware(2026, 3, 10, 2, 5))
        assert w["ready"] is True

    def test_not_ready_before_due(self):
        """本轮时间点还没到，且昨天那次已经跑过 → 不该再跑。"""
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0, catchup_hours=24)
        last = _aware(2026, 3, 9, 2, 1)  # 昨天 02:00 已跑
        w = config_service.due_window(cfg, now=_aware(2026, 3, 10, 1, 0), last_run=last)
        assert w["ready"] is False
        assert w["due_at"] == _aware(2026, 3, 9, 2, 0)

    def test_first_activation_does_not_backfill(self):
        """刚开启定时备份时，不应立刻补跑"昨天"那次（用户的意图是从下一周期开始）。"""
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0, catchup_hours=24)
        w = config_service.due_window(cfg, now=_aware(2026, 3, 10, 14, 0), last_run=None, never_ran=True)
        assert w["ready"] is False
        assert w.get("first_activation") is True

    def test_missed_yesterday_is_caught_up(self):
        """昨天到点但 worker 停机没跑 → 恢复后在补跑窗口内要补一次。

        现在 3-10 01:00（今天 02:00 还没到），最近已过的计划时刻是 3-9 02:00，
        而 last_run 停在前天 → 应判为漏跑并在窗口内补一次。
        """
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0, catchup_hours=24)
        last = _aware(2026, 3, 8, 2, 1)  # 前天跑过，昨天那次漏了
        w = config_service.due_window(cfg, now=_aware(2026, 3, 10, 1, 0), last_run=last)
        assert w["due_at"] == _aware(2026, 3, 9, 2, 0)
        assert w["ready"] is True

    def test_already_done_suppresses_duplicate(self):
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0, catchup_hours=24)
        last = _aware(2026, 3, 10, 2, 1)
        w = config_service.due_window(cfg, now=_aware(2026, 3, 10, 3, 0), last_run=last)
        assert w["already_done"] is True
        assert w["ready"] is False

    def test_catchup_window_expires(self):
        """错过太久就不再补跑（避免停机数日后突然在业务高峰跑备份）。"""
        cfg = config_service.BackupSchedule(enabled=True, freq="daily", hour=2, minute=0, catchup_hours=2)
        w = config_service.due_window(cfg, now=_aware(2026, 3, 10, 8, 0))
        assert w["ready"] is False


class TestSchedulePersistence:
    def test_save_and_load_roundtrip(self, db):
        cfg = config_service.save_schedule(
            db, {"enabled": True, "freq": "weekly", "time": "04:15", "dow": 5, "keep": 7}
        )
        db.commit()
        got = config_service.load_schedule(db)
        assert got.enabled is True
        assert got.freq == "weekly" and got.time_text == "04:15" and got.dow == 5 and got.keep == 7
        assert got.cron_label == "每周六 04:15"

    def test_dirty_values_fall_back_to_defaults(self, db):
        """脏配置不能让定时备份整个失效。"""
        from app.modules.audit.router import set_config

        set_config(db, config_service.KEY_FREQ, "every-full-moon")
        set_config(db, config_service.KEY_TIME, "99:99")
        set_config(db, config_service.KEY_KEEP, "abc")
        db.commit()
        got = config_service.load_schedule(db)
        assert got.freq == config_service.DEFAULT_FREQ
        assert got.time_text == config_service.DEFAULT_TIME_TEXT
        assert got.keep == config_service.DEFAULT_KEEP

    def test_dom_over_28_rejected(self, db):
        with pytest.raises(ValueError):
            config_service.save_schedule(db, {"freq": "monthly", "dom": 31})

    def test_bad_time_rejected(self, db):
        with pytest.raises(ValueError):
            config_service.save_schedule(db, {"time": "24:00"})

    def test_enabled_defaults_to_false(self, db):
        """出厂默认关闭：升级后不凭空开始占磁盘。"""
        assert config_service.load_schedule(db).enabled is False


# ====================================================================== 队列
class TestQueue:
    def test_claim_is_serial(self, db, backup_dir):
        """全局并发 1：已有 running 时 claim 返回 None（绝不能两个 dump 同时跑）。"""
        a = service.enqueue(db, source=SOURCE_MANUAL, allow_duplicate=True)
        b = service.enqueue(db, source=SOURCE_MANUAL, allow_duplicate=True)
        first = service.claim_one(db, worker_id="w1")
        assert first is not None and first.id == a.id
        # 已有 running → 第二条不能被领走
        assert service.claim_one(db, worker_id="w1") is None
        # 完成后才能领第二条
        service.mark_success(db, first, size_bytes=1, duration_ms=1)
        second = service.claim_one(db, worker_id="w1")
        assert second is not None and second.id == b.id

    def test_requeue_stale_marks_failed(self, db, backup_dir):
        """卡死的 running 判 failed（不是重排）：半截 dump 没意义，且要让故障显性。"""
        row = service.enqueue(db, source=SOURCE_MANUAL, allow_duplicate=True)
        claimed = service.claim_one(db, worker_id="w1")
        assert claimed.id == row.id
        old = datetime(2026, 1, 1, 0, 0)
        claimed.started_at = old
        db.commit()
        n = service.requeue_stale(db, minutes=1, now=datetime(2026, 1, 2, 0, 0))
        assert n == 1
        db.expire_all()
        fresh = db.get(SysBackupJob, row.id)
        assert fresh.status == STATUS_FAILED
        assert "超时" in (fresh.error_msg or "")

    def test_release_on_shutdown_returns_to_queued(self, db, backup_dir):
        service.enqueue(db, source=SOURCE_MANUAL, allow_duplicate=True)
        service.claim_one(db, worker_id="w1")
        n = service.release_on_shutdown(db)
        assert n == 1
        assert db.query(SysBackupJob).filter(SysBackupJob.status == "queued").count() == 1
