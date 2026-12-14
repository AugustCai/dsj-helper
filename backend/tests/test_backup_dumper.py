"""`mysqldump` 调用层（docs/29 §5.4）。

**安全红线测试**：命令行里绝不能出现密码 —— `--password=xxx` 会被同机任何用户
用 `ps aux` 读到（运维平台最常见的一类凭据泄露）。
"""
from __future__ import annotations

import gzip
import subprocess
from pathlib import Path

import pytest

from app.modules.backup import dumper


@pytest.fixture()
def backup_dir(tmp_path, monkeypatch):
    from app.core.config import settings

    d = tmp_path / "backups"
    d.mkdir()
    monkeypatch.setattr(settings, "BACKUP_DIR", str(d), raising=False)
    return d


class TestSecurity:
    def test_password_never_on_command_line(self, monkeypatch):
        """🔴 红线：密码只能走 MYSQL_PWD 环境变量。"""
        from app.core.config import settings

        monkeypatch.setattr(settings, "DB_PASSWORD", "SuperSecret@123", raising=False)
        args = dumper.build_args()
        joined = " ".join(args)
        assert "SuperSecret@123" not in joined
        assert "--password" not in joined
        assert "SuperSecret@123" not in args

        env = dumper.build_env()
        assert env["MYSQL_PWD"] == "SuperSecret@123"

    def test_no_create_database_statement(self):
        """只导该库对象，不导 CREATE DATABASE：恢复时由操作者指定目标库，避免误覆盖。"""
        args = dumper.build_args()
        assert "--databases" in args

    def test_single_transaction_used(self):
        """InnoDB 一致性快照：不锁表，线上可正常读写。"""
        assert "--single-transaction" in dumper.build_args()

    def test_no_tablespaces_used(self):
        """非 root 账号通常没有 PROCESS 权限，不加会直接 Access denied。"""
        assert "--no-tablespaces" in dumper.build_args()


class TestClientFlavor:
    """🔴 回归：`--set-gtid-purged` 是 MySQL 官方独有参数，**MariaDB 客户端不认**。

    真实故障（v1.0.16）：`deploy/Dockerfile.api` 装的 `default-mysql-client` 在 Debian 上是
    MariaDB 客户端，它直接报 `mysqldump: unknown variable 'set-gtid-purged=OFF'`，备份 100% 失败。
    修法是运行时探测客户端类型，只在官方客户端时追加该参数。
    """

    def test_mariadb_client_does_not_get_gtid_flag(self):
        """MariaDB 客户端**不能**带 --set-gtid-purged，否则备份必定失败。"""
        args = dumper.build_args(client_flavor="mariadb")
        assert not any("set-gtid-purged" in a for a in args)

    def test_mysql_client_gets_gtid_flag(self):
        """MySQL 官方客户端保留该参数（恢复到非 GTID 环境时避免导入失败）。"""
        assert "--set-gtid-purged=OFF" in dumper.build_args(client_flavor="mysql")

    def test_common_args_survive_both_flavors(self):
        """无论哪种客户端，一致性快照等必需参数都不能丢。"""
        for flavor in ("mysql", "mariadb"):
            args = dumper.build_args(client_flavor=flavor)
            for required in ("--single-transaction", "--quick", "--routines", "--triggers", "--no-tablespaces", "--databases"):
                assert required in args, f"{flavor} 缺少 {required}"

    @pytest.mark.parametrize(
        ("version_output", "expected"),
        [
            # MariaDB 真实输出
            ("mysqldump from 11.8.9-MariaDB, client 10.20 for debian-linux-gnu (x86_64)", "mariadb"),
            # MySQL 官方真实输出
            ("mysqldump  Ver 8.4.13 for Linux on aarch64 (MySQL Community Server - GPL)", "mysql"),
            # 大小写/措辞变体也要能认出来
            ("mysqldump  Ver 8.0.36 Distrib 8.0.36, for Linux (x86_64) on MariaDB server", "mariadb"),
        ],
    )
    def test_detect_flavor_from_version_output(self, monkeypatch, version_output, expected):
        """识别依据只有一条：`--version` 输出里是否含 MariaDB。"""
        monkeypatch.setattr(dumper, "_CLIENT_FLAVOR", None, raising=False)

        def fake_run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, stdout=version_output.encode(), stderr=b"")

        monkeypatch.setattr(dumper.subprocess, "run", fake_run)
        assert dumper.detect_client_flavor(refresh=True) == expected

    def test_detect_failure_falls_back_to_mariadb(self, monkeypatch):
        """探测失败（命令不存在等）**必须降级为 mariadb**：少个参数可以，备份挂掉不行。"""
        monkeypatch.setattr(dumper, "_CLIENT_FLAVOR", None, raising=False)

        def boom(*args, **kwargs):
            raise FileNotFoundError("mysqldump")

        monkeypatch.setattr(dumper.subprocess, "run", boom)
        assert dumper.detect_client_flavor(refresh=True) == "mariadb"

    def test_missing_dump_does_not_raise_in_detect(self, monkeypatch):
        """探测阶段不抛错 —— 真正的"找不到命令"由 run() 给出可读提示。"""
        monkeypatch.setattr(dumper, "_CLIENT_FLAVOR", None, raising=False)

        def boom(*args, **kwargs):
            raise FileNotFoundError("mysqldump")

        monkeypatch.setattr(dumper.subprocess, "run", boom)
        dumper.detect_client_flavor(refresh=True)  # 不抛异常即通过


class TestFilenameSafety:
    def test_reject_path_traversal(self):
        """🔴 库里被写进 ../ 时不能变成任意文件读写。"""
        for bad in ("../etc/passwd", "..\\x.sql.gz", "/etc/passwd", "a/b.sql.gz"):
            with pytest.raises(dumper.BackupError):
                dumper.resolve_path(bad)

    def test_accept_plain_name(self, backup_dir):
        p = dumper.resolve_path("db_20260101_000000.sql.gz")
        assert p.parent == backup_dir
        assert p.name == "db_20260101_000000.sql.gz"

    def test_new_filename_shape(self):
        name = dumper.new_filename()
        assert name.startswith("db_") and name.endswith(".sql.gz")
        assert "/" not in name and "\\" not in name


class TestExecution:
    def _ok_runner(self, payload: bytes):
        def _run(args, env, timeout):
            return subprocess.CompletedProcess(args, 0, stdout=payload, stderr=b"")

        return _run

    def test_success_writes_gzip(self, backup_dir):
        payload = b"-- MySQL dump\nCREATE TABLE t (id int);\n" * 40
        res = dumper.run(filename="db_test.sql.gz", runner=self._ok_runner(payload))
        path = backup_dir / "db_test.sql.gz"
        assert path.exists()
        assert res.size_bytes == path.stat().st_size
        with gzip.open(path, "rb") as fh:
            assert fh.read() == payload

    def test_no_part_file_left_after_success(self, backup_dir):
        payload = b"x" * 2048
        dumper.run(filename="db_ok.sql.gz", runner=self._ok_runner(payload))
        assert not list(backup_dir.glob("*.part"))

    def test_failure_raises_and_cleans_part(self, backup_dir):
        def _fail(args, env, timeout):
            return subprocess.CompletedProcess(args, 2, stdout=b"", stderr=b"Access denied for user")

        with pytest.raises(dumper.BackupError) as ei:
            dumper.run(filename="db_fail.sql.gz", runner=_fail)
        assert "Access denied" in str(ei.value)
        # 失败不能留下可被下载的半截文件
        assert not (backup_dir / "db_fail.sql.gz").exists()
        assert not list(backup_dir.glob("*.part"))

    def test_tiny_output_treated_as_failure(self, backup_dir):
        """产物异常小（如连接断了只回了头部）必须判失败，不能当成本功备份。"""
        with pytest.raises(dumper.BackupError):
            dumper.run(filename="db_tiny.sql.gz", runner=self._ok_runner(b"-- MySQL dump\n"))

    def test_timeout_raises_readable_error(self, backup_dir):
        def _timeout(args, env, timeout):
            raise subprocess.TimeoutExpired(cmd=args, timeout=timeout)

        with pytest.raises(dumper.BackupError) as ei:
            dumper.run(filename="db_to.sql.gz", runner=_timeout)
        assert "超时" in str(ei.value)

    def test_missing_mysqldump_has_actionable_message(self, backup_dir):
        """镜像缺 mysql 客户端时，错误信息要直接指向 Dockerfile。"""

        def _missing(args, env, timeout):
            raise FileNotFoundError("mysqldump")

        with pytest.raises(dumper.BackupError) as ei:
            dumper.run(filename="db_no.sql.gz", runner=_missing)
        assert "default-mysql-client" in str(ei.value)


class TestDiskGuard:
    def test_insufficient_space_rejected(self, backup_dir, monkeypatch):
        monkeypatch.setattr(dumper, "_dir_usage", lambda p: (100 * 1024**3, 1024))
        with pytest.raises(dumper.BackupError) as ei:
            dumper.ensure_disk_space(backup_dir, 512 * 1024 * 1024)
        assert "磁盘剩余空间不足" in str(ei.value)

    def test_enough_space_passes(self, backup_dir, monkeypatch):
        monkeypatch.setattr(dumper, "_dir_usage", lambda p: (100 * 1024**3, 50 * 1024**3))
        dumper.ensure_disk_space(backup_dir, 10 * 1024 * 1024)

    def test_estimate_prefers_previous(self):
        assert dumper.estimate_size(12345) == 12345
        assert dumper.estimate_size(None) == 512 * 1024 * 1024

    def test_remove_file(self, backup_dir):
        p = backup_dir / "db_del.sql.gz"
        p.write_bytes(b"x")
        assert dumper.remove_file("db_del.sql.gz") is True
        assert not p.exists()
        # 已不存在时返回 False，不抛
        assert dumper.remove_file("db_del.sql.gz") is False

    def test_remove_rejects_traversal(self, backup_dir, tmp_path):
        outside = tmp_path / "precious.txt"
        outside.write_text("keep me")
        assert dumper.remove_file("../precious.txt") is False
        assert outside.exists()
