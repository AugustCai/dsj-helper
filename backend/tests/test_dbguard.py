"""数据库白名单守卫（app/core/dbguard.py）回归测试。

事故背景：2026-12-05 曾把 `dsj_ops`（另一系统的库）误判为空库并执行迁移，
导致本系统 52 张表建进他人库。本测试确保守卫常驻，防止重演。
"""
from __future__ import annotations

import pytest

from app.core.dbguard import (
    FORBIDDEN_DBS,
    PROD_DB,
    TEST_DB_PREFIX,
    ForbiddenDatabaseError,
    assert_owned_database,
    is_owned_database,
)


class TestIsOwned:
    def test_prod_db_is_owned(self):
        assert is_owned_database(PROD_DB) is True
        assert PROD_DB == "dsj_helper", "本系统生产/开发库名必须是 dsj_helper"

    @pytest.mark.parametrize("name", ["dsj_t_it", "dsj_t_b1", "dsj_t_b2", "dsj_t_b3", "dsj_t_whatever"])
    def test_test_dbs_are_owned(self, name):
        assert is_owned_database(name) is True
        assert name.startswith(TEST_DB_PREFIX)

    @pytest.mark.parametrize("name", ["dsj_ops", "restaurantdb", "mysql", "sys", "information_schema", "performance_schema"])
    def test_foreign_dbs_rejected(self, name):
        """核心回归：他系统的库一个都不能放行。"""
        assert is_owned_database(name) is False

    def test_dsj_ops_is_explicitly_forbidden(self):
        """dsj_ops 名字含 ops，最容易被误认为"运维支撑平台"——必须显式禁止。"""
        assert "dsj_ops" in FORBIDDEN_DBS
        assert is_owned_database("dsj_ops") is False

    @pytest.mark.parametrize("name", ["", "  ", "dsj-helper", "dsj_helper;DROP", "../dsj", "DSJ_HELPER"])
    def test_invalid_or_lookalike_names_rejected(self, name):
        assert is_owned_database(name) is False


class TestAssert:
    def test_owned_passes_silently(self):
        assert_owned_database("dsj_helper")
        assert_owned_database("dsj_t_it")

    def test_foreign_raises(self):
        with pytest.raises(ForbiddenDatabaseError) as exc:
            assert_owned_database("dsj_ops", operation="alembic 迁移")
        msg = str(exc.value)
        assert "dsj_ops" in msg
        assert "alembic 迁移" in msg
        assert PROD_DB in msg, "报错信息必须告诉用户正确的库名"

    def test_allow_temp_permits_but_warns(self, capsys):
        # 明确知情时放行（会打印 WARN）
        assert_owned_database("some_temp_verify_db", operation="验证", allow_temp=True)
        out = capsys.readouterr().out
        assert "WARN" in out
        assert "some_temp_verify_db" in out
