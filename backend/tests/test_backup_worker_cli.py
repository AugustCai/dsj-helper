"""worker 执行链路 / CLI / 迁移一致性（docs/29）。

- `backup_jobs.run_tick` 认领并执行，失败不退出线程；
- `cli backup --wait` 的退出码语义（升级脚本靠它决定是否中止）；
- 迁移 0020 里写死的权限码/动作/页面，必须与 `permission_def` 一致（防两处漂移）。
"""
from __future__ import annotations

import importlib.util
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from app.modules.backup import service
from app.modules.backup.models import STATUS_FAILED, STATUS_QUEUED, STATUS_SUCCESS, SysBackupJob

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0020_sys_backup.py"


@pytest.fixture()
def backup_dir(tmp_path, monkeypatch):
    from app.core.config import settings

    d = tmp_path / "backups"
    d.mkdir()
    monkeypatch.setattr(settings, "BACKUP_DIR", str(d), raising=False)
    return d


def _ok_runner(payload: bytes):
    def _run(args, env, timeout):
        return subprocess.CompletedProcess(args, 0, stdout=payload, stderr=b"")

    return _run


# ====================================================================== worker
class TestWorkerTick:
    def test_run_tick_returns_none_when_idle(self, db, backup_dir):
        from app.worker import backup_jobs

        assert backup_jobs.run_tick(db, None) is None

    def test_run_tick_executes_claimed_job(self, db, backup_dir, monkeypatch):
        from app.worker import backup_jobs

        service.enqueue(db, source="manual", allow_duplicate=True)
        payload = b"-- dump\n" * 200
        monkeypatch.setattr(
            "app.modules.backup.dumper._default_runner", _ok_runner(payload)
        )
        stats = backup_jobs.run_tick(db, None)
        assert stats is not None
        assert stats["status"] == STATUS_SUCCESS
        assert stats["size_bytes"] > 0

    def test_failed_job_does_not_raise(self, db, backup_dir, monkeypatch):
        """单条失败只写 error_msg，不能把 worker 线程搞挂。"""
        from app.worker import backup_jobs

        service.enqueue(db, source="manual", allow_duplicate=True)

        def _fail(args, env, timeout):
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"boom")

        monkeypatch.setattr("app.modules.backup.dumper._default_runner", _fail)
        stats = backup_jobs.run_tick(db, None)
        assert stats["status"] == STATUS_FAILED
        assert "boom" in (stats.get("error") or "")

    def test_only_one_job_per_tick(self, db, backup_dir, monkeypatch):
        """全局并发 1：一次 tick 只跑一条。"""
        from app.worker import backup_jobs

        service.enqueue(db, source="manual", allow_duplicate=True)
        service.enqueue(db, source="manual", allow_duplicate=True)
        monkeypatch.setattr("app.modules.backup.dumper._default_runner", _ok_runner(b"x" * 4096))
        backup_jobs.run_tick(db, None)
        db.expire_all()
        assert db.query(SysBackupJob).filter(SysBackupJob.status == STATUS_QUEUED).count() == 1


# ====================================================================== CLI
class TestCli:
    def test_backup_command_enqueues(self, db, backup_dir, monkeypatch):
        """`cli backup` 入队（不带 --wait 时立即返回 0）。"""
        from app.cli.__main__ import cmd_backup

        class Args:
            wait = False
            note = "upgrade to test"
            timeout = 0

        # 让 CLI 用测试会话
        import app.db.session as session_mod

        monkeypatch.setattr(session_mod, "SessionLocal", lambda: db)
        rc = cmd_backup(Args())
        assert rc == 0
        row = db.query(SysBackupJob).first()
        assert row is not None
        assert row.trigger_source == "upgrade"  # note 以 upgrade 开头

    def test_backup_wait_returns_zero_on_success(self, db, backup_dir, monkeypatch):
        from app.cli.__main__ import cmd_backup

        class Args:
            wait = True
            note = None
            timeout = 30

        import app.db.session as session_mod

        monkeypatch.setattr(session_mod, "SessionLocal", lambda: db)
        monkeypatch.setattr("app.modules.backup.dumper._default_runner", _ok_runner(b"y" * 4096))
        rc = cmd_backup(Args())
        assert rc == 0
        assert db.query(SysBackupJob).filter(SysBackupJob.status == STATUS_SUCCESS).count() == 1

    def test_backup_wait_returns_nonzero_on_failure(self, db, backup_dir, monkeypatch):
        """🔴 升级脚本依赖这个非 0 退出码来**中止升级**。"""
        from app.cli.__main__ import cmd_backup

        class Args:
            wait = True
            note = None
            timeout = 30

        import app.db.session as session_mod

        monkeypatch.setattr(session_mod, "SessionLocal", lambda: db)

        def _fail(args, env, timeout):
            return subprocess.CompletedProcess(args, 2, stdout=b"", stderr=b"Access denied")

        monkeypatch.setattr("app.modules.backup.dumper._default_runner", _fail)
        rc = cmd_backup(Args())
        assert rc != 0
        row = db.query(SysBackupJob).first()
        assert row.status == STATUS_FAILED


# ====================================================================== 迁移一致性
class TestMigrationConsistency:
    @pytest.fixture(scope="class")
    def mig(self):
        spec = importlib.util.spec_from_file_location("m0020", MIGRATION)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_permission_codes_match_definition(self, mig):
        from app.modules.user import permission_def as pd

        mig_codes = {c for c, _n, _t, _s, _d in mig.NEW_PERMISSION_CODES}
        defined = {a.code for a in pd.ACTIONS if a.page_key == mig.PAGE_KEY}
        assert mig_codes == defined, f"迁移与 permission_def 漂移：{mig_codes ^ defined}"

    def test_actions_match_definition(self, mig):
        from app.modules.user import permission_def as pd

        mig_actions = {k for k, _c, _n, _s in mig.NEW_ACTIONS}
        defined = {a.key for a in pd.ACTIONS if a.page_key == mig.PAGE_KEY}
        assert mig_actions == defined

    def test_page_matches_definition(self, mig):
        from app.modules.user import permission_def as pd

        page = pd.PAGE_BY_KEY[mig.PAGE_KEY]
        assert page.is_tab is True, "sys.backup 必须是 Tab 页，不能单独发页面码"
        assert page.page_code == ""
        assert page.tab_of == "sys.settings"
        assert page.route_path == mig.PAGE_PATH

    def test_backup_codes_are_admin_only(self):
        from app.modules.user import permission_def as pd

        codes = {a.code for a in pd.ACTIONS if a.page_key == "sys.backup"}
        assert codes and codes <= pd.SYS_ONLY_CODES, "backup:* 必须默认只给 admin"

    def test_no_builtin_role_gets_backup_by_default(self):
        """内置角色默认不能拿到备份权限：整库快照含 password_hash，等于交出全站凭据。"""
        from app.modules.user import permission_def as pd

        for role in ("leader", "operator"):
            got = {c for c in pd.ROLE_DEFAULT_CODES.get(role, []) if c.startswith("backup:")}
            assert not got, f"{role} 默认拿到了 {got}"

    def test_migration_does_not_grant_roles(self, mig):
        """迁移不能偷偷补授权（五个码都是 admin-only）。"""
        src = MIGRATION.read_text(encoding="utf-8")
        # 允许读取 sys_role_permission 做清理（downgrade），但不允许在 upgrade 链路里 INSERT 授权
        assert "INTO sys_role_permission" not in src

    def test_downgrade_cleans_grants(self, mig):
        src = MIGRATION.read_text(encoding="utf-8")
        assert "DELETE FROM sys_role_permission" in src, "回滚必须清掉指向这五个码的授权，否则留下悬空码"
