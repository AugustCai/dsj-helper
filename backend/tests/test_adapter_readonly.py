"""数据源只读契约（**本系统绝不写任何数据源**）。

事故背景：只读校验只看语句的**首关键字**是否 SELECT/SHOW/DESC，但：
- MySQL `SELECT ... INTO OUTFILE '/x'` / `INTO DUMPFILE` 会在**源库服务器上写文件**；
- PG `SELECT ... INTO 新表` 会**建表**，`SELECT ... FOR UPDATE` 会**加锁**；
- 任意 `SELECT 1; DROP TABLE t` 都以 SELECT 开头；
- SQL 模板可被 `dialect_json.templates` 覆盖，覆盖内容同样只过首关键字检查。
因此本测试锁死统一闸门 `base.assert_readonly_sql()`：
1. 合法巡检 SQL / 系统表查询 / SHOW 必须放行（不能误伤）；
2. 一切写数据、改结构、写文件、加锁、多语句必须拒绝；
3. 适配器在真正执行前对每条 SQL 再生效一次（不依赖子类自觉调用）。
"""
from __future__ import annotations

import pytest

from app.adapters.base import AdapterError, BaseAdapter, ProbeRequest, ResourceConf, TableAdapter, DataSourceConf, assert_readonly_sql

# ---------------------------------------------------------------- 读：必须放行
ALLOWED = [
    "SELECT MAX(`update_time`) AS max_value, MIN(`update_time`) AS min_value FROM `ods`.`t_order`",
    "SELECT COUNT(*) AS row_count FROM `ods`.`t_order`",
    "SELECT TABLE_ROWS AS row_count FROM information_schema.TABLES WHERE TABLE_SCHEMA = 'ods' AND TABLE_NAME = 't'",
    "SHOW PARTITIONS FROM `ods`.`t_order`",
    "SHOW TABLES FROM `ods`",
    "SHOW DATABASES",
    "SHOW server_version_num",
    "SELECT @@version_comment",
    "SELECT current_setting('server_version')",
    "SHOW CREATE TABLE `ods`.`t_order`",
    "DESC `ods`.`t_order`",
    'SELECT c.relname, c.reltuples::bigint FROM pg_catalog.pg_class c WHERE n.nspname = \'public\'',
    "SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema = 'public'",
    "SELECT CREATE_TIME AS updated_at FROM information_schema.TABLES",
    # 时间列就叫 update_time / created_at / deleted_at 时不能误判
    "SELECT MAX(`update_time`) FROM t WHERE `deleted_at` IS NULL",
    # 字符串字面量里的关键字不算
    "SELECT 1 FROM t WHERE kind = 'delete'",
    "SELECT 1 FROM t WHERE kind = 'SET' AND op = 'create table'",
    # 注释不算
    "SELECT 1 /* update 一下 */ FROM t",
    # 子查询起步
    "(SELECT MAX(id) FROM t)",
]

# ---------------------------------------------------------------- 写：必须拒绝
BLOCKED = [
    # 写数据
    "INSERT INTO t VALUES (1)",
    "UPDATE t SET a = 1",
    "DELETE FROM t",
    "REPLACE INTO t VALUES (1)",
    "TRUNCATE TABLE t",
    # 改结构
    "CREATE TABLE x (a int)",
    "CREATE OR REPLACE VIEW v AS SELECT 1",
    "ALTER TABLE t ADD COLUMN c int",
    "DROP TABLE t",
    "RENAME TABLE t TO t2",
    "GRANT SELECT ON *.* TO 'x'@'%'",
    # 文件 / 外带
    "SELECT * FROM t INTO OUTFILE '/tmp/x'",
    "SELECT * FROM t INTO DUMPFILE '/tmp/x'",
    "SELECT 1 INTO new_table FROM t",
    "COPY t TO '/tmp/x'",
    "LOAD DATA INFILE '/tmp/x' INTO TABLE t",
    # 锁 / 事务 / 会话
    "SELECT * FROM t FOR UPDATE",
    "SELECT * FROM t LOCK IN SHARE MODE",
    "LOCK TABLES t WRITE",
    "SET SESSION sql_log_bin = 0",
    "START TRANSACTION",
    "CALL p()",
    # 多语句
    "SELECT 1; DROP TABLE t",
    "SELECT 1; INSERT INTO t VALUES (1)",
    # 首关键字不是读
    "WITH x AS (SELECT 1) DELETE FROM t",
    "EXPLAIN ANALYZE DELETE FROM t",
]


class TestReadonlyGate:
    @pytest.mark.parametrize("sql", ALLOWED)
    def test_allows_readonly(self, sql):
        assert_readonly_sql(sql)  # 不抛异常即可

    @pytest.mark.parametrize("sql", BLOCKED)
    def test_blocks_writes(self, sql):
        with pytest.raises(AdapterError) as ei:
            assert_readonly_sql(sql)
        assert ei.value.error_type == "unsupported"
        assert "只读保护" in ei.value.message


class _RecordingAdapter(TableAdapter):
    """记录真正执行了什么，用于验证"执行前再来一道闸"与模板覆盖。"""

    type = "rec"
    dialect = "rec"

    def __init__(self):
        self.executed: list[str] = []

    def test_connection(self, ds):  # pragma: no cover - 本测试不关心
        from app.adapters.base import TestResult

        return TestResult(ok=True)

    def build_queries(self, req):
        return ["SELECT MAX(`update_time`) AS max_value FROM `s`.`t`"], {"result_keys": ["value"]}

    def _execute(self, ds, sqls, timeout_sec):
        # 故意**不**自己调用 assert_readonly_sql，验证基类在 probe() 里兜底校验
        self.executed.extend(sqls)
        return [([("2026-12-07 10:00:00",)], ["max_value"])]

    def templates(self, ds):
        return dict((ds.dialect_json or {}).get("templates") or {})


def _req(dialect_json: dict | None = None) -> ProbeRequest:
    return ProbeRequest(
        ds=DataSourceConf(id=1, type="rec", host="h", dialect_json=dialect_json),
        resource=ResourceConf(id=1, schema_name="s", object_name="t", time_column="update_time"),
    )


class TestProbeGuardsEvenIfSubclassForgets:
    def test_base_revalidates_before_execute(self):
        adapter = _RecordingAdapter()
        res = adapter.probe(_req())
        assert res.ok is True
        assert adapter.executed

    def test_overridden_template_with_write_is_blocked(self):
        adapter = _RecordingAdapter()
        # 模板覆盖成 SELECT 尾巴挂写操作：首关键字是 SELECT，旧实现会放行
        adapter.build_queries = lambda req: (
            ["SELECT * FROM `s`.`t` INTO OUTFILE '/tmp/pwn'"],
            {"result_keys": ["value"]},
        )
        res = adapter.probe(_req())
        assert res.ok is False
        assert res.error_type == "unsupported"
        assert adapter.executed == [], "被拦下的 SQL 绝不能到达源库"

    def test_template_placeholder_allowlist(self):
        adapter = _RecordingAdapter()
        adapter.templates = lambda ds: {"estimate_sql": "SELECT 1 FROM {evil_field}"}
        with pytest.raises(ValueError):
            adapter._validate(_req({"templates": {"estimate_sql": "SELECT 1 FROM {evil_field}"}}))


class TestAdaptersShareGate:
    @pytest.mark.parametrize("adapter_cls", ["mysql", "pg", "doris", "libra"])
    def test_each_adapter_uses_shared_gate(self, adapter_cls):
        from app.adapters.registry import get_adapter

        adapter = get_adapter(adapter_cls)
        assert hasattr(adapter, "assert_readonly_sql")
        with pytest.raises(AdapterError):
            adapter.assert_readonly_sql("SELECT 1 INTO OUTFILE '/tmp/x'")
        with pytest.raises(AdapterError):
            adapter.assert_readonly_sql("SELECT 1; DROP TABLE t")
        adapter.assert_readonly_sql("SELECT MAX(`a`) FROM `s`.`t`")


# ====================================================================== 只读账号开关
class TestReadonlyAccountSwitch:
    """数据源「只读账号」开关（`ds_datasource.readonly`）必须真正生效。

    事故背景：前端表单早有该开关并提交 `readonly`，但后端模型/接口没有该字段，
    开关保存后即丢失、再打开永远是关的。这里锁死：
    1. 接口返回值带 `readonly`，默认 True；新建可传 False，更新可改；
    2. 巡检装载数据源配置时带上 `readonly`（决定适配器是否用只读会话）。
    """

    def test_schema_has_readonly_default_true(self):
        from app.modules.datasource.schemas import DatasourceCreateIn, DatasourceOut

        body = DatasourceCreateIn(name="x", type="mysql", host="h")
        assert body.readonly is True
        assert DatasourceCreateIn(name="x", type="mysql", host="h", readonly=False).readonly is False
        # 出参缺省也是 True（安全默认）
        out = DatasourceOut(id=1, name="x", type="mysql", host="h", port=3306)
        assert out.readonly is True

    def test_update_schema_optional(self):
        from app.modules.datasource.schemas import DatasourceUpdateIn

        assert DatasourceUpdateIn(readonly=False).readonly is False
        assert DatasourceUpdateIn(name="y").readonly is None  # 不传 = 不改

    def test_serialize_returns_readonly(self):
        from app.modules.datasource.models import STATUS_UNKNOWN, Datasource
        from app.modules.datasource.service import serialize_ds

        ds = Datasource(name="x", type="mysql", host="h", port=3306, status=STATUS_UNKNOWN, readonly=False)
        assert serialize_ds(ds)["readonly"] is False

    def test_datasource_conf_readonly(self):
        from app.adapters.base import DataSourceConf

        assert DataSourceConf().readonly is True
        assert DataSourceConf(readonly=False).readonly is False

    def test_load_datasource_conf_carries_readonly(self):
        """inspect 装载配置时必须把 `readonly` 传给适配器，否则开关到不了连接层。"""
        import inspect as pyinspect

        from app.modules.inspect import service as inspect_service

        src = pyinspect.getsource(inspect_service.load_datasource_conf)
        assert "readonly=" in src


class TestAdapterSessionFollowsSwitch:
    def test_pg_options_toggle(self):
        from app.adapters.pg import build_pg_options

        assert "default_transaction_read_only=on" in build_pg_options(statement_timeout_ms=1000, read_only=True)
        assert "default_transaction_read_only" not in build_pg_options(statement_timeout_ms=1000, read_only=False)

    @pytest.mark.parametrize("readonly,expected", [(True, True), (False, False)])
    def test_mysql_session_statement(self, monkeypatch, readonly, expected):
        """MySQL：readonly=True 才发 `SET SESSION TRANSACTION READ ONLY`。"""
        from app.adapters import mysql as mysql_mod

        executed: list[str] = []

        class FakeCursor:
            description = None

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, *a, **k):
                executed.append(str(sql))

            def fetchall(self):
                return []

        class FakeConn:
            def cursor(self):
                return FakeCursor()

            def close(self):
                pass

        adapter = mysql_mod.MySQLAdapter()
        monkeypatch.setattr(adapter, "_connect", lambda ds, t: FakeConn())
        from app.adapters.base import DataSourceConf

        adapter._execute(DataSourceConf(type="mysql", host="h", readonly=readonly), ["SELECT 1"], 5)
        assert any("TRANSACTION READ ONLY" in s for s in executed) is expected

    def test_readonly_switch_never_bypasses_sql_gate(self):
        """即使关闭只读账号，本系统的 SQL 仍受只读闸门约束（开关只影响会话，不影响语句）。"""
        from app.adapters.registry import get_adapter

        adapter = get_adapter("mysql")
        with pytest.raises(AdapterError):
            adapter.assert_readonly_sql("DELETE FROM t")
