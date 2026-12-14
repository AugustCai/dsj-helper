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

**v1.13（docs/31 P0）新增 4 类实测绕过**，本文件同时是它们的"攻击用例库"：
- T1：CTE（`WITH`）合法只读被误杀 → 现放行；`WITH ... DELETE/INSERT` 仍拦；
- T2：写副作用函数（`nextval/setval/pg_terminate_backend/...`）曾整类漏网 → 现补函数黑名单；
- T2'：引号包裹函数名 `"nextval"('s')` / `` `nextval`('s') `` 曾绕过黑名单 → 现两阶段扫描；
- T5：MySQL 可执行注释 `/*!...*/` 曾因"剔完注释 body 为空 → 直接放行"漏网 → 现剔注释前就拒绝。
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
    # ---- CTE（docs/31 D2：用户已拍板支持）----
    "WITH t AS (SELECT 1) SELECT * FROM t",
    "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 10) SELECT n FROM t",
    "WITH a AS (SELECT 1 AS x), b AS (SELECT x FROM a) SELECT * FROM b",
    "WITH a AS (SELECT * FROM (SELECT 1 AS x) y) SELECT * FROM a WHERE x IN (SELECT 1)",
    "with lower_case as (select 1) select * from lower_case",
    # 集合运算：顶层第二个 SELECT 只允许跟在 UNION/INTERSECT/EXCEPT 之后
    "WITH x AS (SELECT 1) SELECT 1 AS v UNION ALL SELECT 2",
    "WITH t AS MATERIALIZED (SELECT 1) SELECT * FROM t",
    # 嵌套两层的 CTE
    "WITH outer_cte AS (WITH inner_cte AS (SELECT 1 AS x) SELECT * FROM inner_cte) SELECT * FROM outer_cte",
    # 业务表里真有叫 search_path / sleep_seconds 的列，不能误拦
    "SELECT * FROM search_path",
    "SELECT sleep_seconds FROM t",
    # 引号标识符里的词不是关键字（PG 双引号 = 标识符）
    'SELECT "delete", "update", "create" FROM t',
    # 字符串字面量里出现函数名不算调用
    "SELECT 1 FROM t WHERE note = 'nextval('",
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
    # ---- CTE 之后挂写语句（T1 不能放过头）----
    "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
    "WITH x AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM x",
    "WITH x AS (SELECT 1) UPDATE t SET a = 1",
    "WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x",
    "WITH x AS (SELECT 1) SELECT 1; DROP TABLE t",
    "WITH x AS (SELECT 1) SELECT 1 SELECT 2",
    "WITH x AS (SELECT 1) SELECT * FROM t FOR UPDATE",
    # ---- T5：MySQL 可执行注释（源库会执行注释里的语句）----
    "/*!50000 UPDATE t SET a = 1*/",
    "/*!40101 SET @a = 1*/",
    "SELECT 1 /*!50000 INTO OUTFILE '/tmp/x'*/",
    "SELECT /*!50000 SLEEP(5)*/ 1",
    # 原文非空但剔完注释为空 → 拒绝（旧实现直接 return，是上面绕过的成因）
    "-- 只是一行注释",
    "/* 没有任何语句 */",
    "  \n -- x\n",
    # ---- T2：写副作用 / 读服务器文件 / 拖死连接的函数 ----
    "SELECT nextval('s')",
    "SELECT setval('s', 100)",
    "SELECT pg_terminate_backend(123)",
    "SELECT pg_cancel_backend(123)",
    "SELECT pg_reload_conf()",
    "SELECT pg_rotate_logfile()",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT pg_read_binary_file('/etc/passwd')",
    "SELECT pg_ls_dir('.')",
    "SELECT pg_sleep(10)",
    "SELECT lo_import('/etc/passwd')",
    "SELECT lo_export(1, '/tmp/x')",
    "SELECT lo_unlink(1)",
    "SELECT * FROM dblink('dbname=x', 'SELECT 1') AS t(a int)",
    "SELECT dblink_exec('dbname=x', 'DROP TABLE t')",
    "SELECT LOAD_FILE('/etc/passwd')",
    "SELECT BENCHMARK(1000000, MD5('x'))",
    "SELECT SLEEP(10)",
    # schema 限定同样要拦
    "SELECT pg_catalog.nextval('s')",
    # ---- T2'：引号包裹函数名 ----
    'SELECT "nextval"(\'s\')',
    "SELECT `nextval`('s')",
    'SELECT pg_catalog."nextval"(\'s\')',
    "SELECT `load_file`('/etc/passwd')",
    'SELECT "pg_terminate_backend"(123)',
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


    @pytest.mark.parametrize(
        "sql",
        [
            # T5：整条都是可执行注释（旧实现剔完注释 body 为空 → 直接放行）
            "/*!50000 UPDATE `s`.`t` SET a = 1*/",
            # T1 不能放过头：CTE 之后挂写语句
            "WITH x AS (DELETE FROM `s`.`t` RETURNING *) SELECT * FROM x",
            # T2'：引号包裹函数名
            'SELECT "nextval"(\'seq\')',
        ],
    )
    def test_dangerous_sql_never_reaches_source(self, sql):
        adapter = _RecordingAdapter()
        adapter.build_queries = lambda req: ([sql], {"result_keys": ["value"]})
        res = adapter.probe(_req())
        assert res.ok is False
        assert res.error_type == "unsupported"
        assert adapter.executed == [], "被拦下的 SQL 绝不能到达源库"


# ====================================================================== docs/31 P0 · 闸门加固
class TestT1CteReadonly:
    """D2：`WITH`（CTE）是合法只读语句，**必须放行**——旧实现按首关键字直接误杀。

    边界靠**括号深度**判"顶层查询主干"，不能靠正则数 SELECT（CTE 体里的 SELECT 也是 SELECT）。
    """

    def test_cte_was_false_positive(self):
        assert_readonly_sql("WITH t AS (SELECT 1) SELECT * FROM t")
        assert_readonly_sql("WITH a AS (SELECT 1 AS x), b AS (SELECT x FROM a) SELECT * FROM b")

    def test_top_level_select_count_ignores_cte_body(self):
        from app.adapters.base import _top_level_tokens

        assert _top_level_tokens("WITH a AS (SELECT 1) SELECT * FROM a").count("select") == 1
        # 三层嵌套：内层 SELECT 全在括号里，不计入顶层
        deep = "WITH a AS (SELECT * FROM (SELECT 1 FROM (SELECT 2) x) y) SELECT 1"
        assert _top_level_tokens(deep).count("select") == 1
        # 反例：`WITH ... DELETE` 没有查询主干
        assert "select" not in _top_level_tokens("WITH a AS (SELECT 1) DELETE FROM t")

    def test_unbalanced_parens_rejected(self):
        with pytest.raises(AdapterError):
            assert_readonly_sql("WITH a AS (SELECT 1 SELECT * FROM a")

    @pytest.mark.parametrize(
        "sql",
        [
            "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
            "WITH x AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM x",
            "WITH x AS (SELECT 1) DELETE FROM t",
            "WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x",
            "WITH x AS (SELECT 1) SELECT 1 SELECT 2",  # 拼接第二条主干
        ],
    )
    def test_write_or_second_statement_blocked(self, sql):
        with pytest.raises(AdapterError) as ei:
            assert_readonly_sql(sql)
        assert "只读保护" in ei.value.message


class TestT2UnsafeFunctions:
    """写副作用 / 读服务器文件 / 拖死连接的函数：**函数名**不在关键字清单里，旧实现整类漏网。"""

    @pytest.mark.parametrize(
        "name,call",
        [
            ("nextval（PG 序列自增，事务外持久副作用）", "nextval('s')"),
            ("setval（PG 序列赋值）", "setval('s', 100)"),
            ("pg_terminate_backend（杀会话）", "pg_terminate_backend(123)"),
            ("pg_cancel_backend（取消查询）", "pg_cancel_backend(123)"),
            ("pg_reload_conf（改配置）", "pg_reload_conf()"),
            ("pg_rotate_logfile（转日志）", "pg_rotate_logfile()"),
            ("pg_read_file（读服务器文件）", "pg_read_file('/etc/passwd')"),
            ("pg_ls_dir（列服务器目录）", "pg_ls_dir('.')"),
            ("pg_sleep（拖死连接）", "pg_sleep(10)"),
            ("lo_import（大对象写文件）", "lo_import('/etc/passwd')"),
            ("dblink（外部连接可写别的库）", "dblink('dbname=x', 'SELECT 1')"),
            ("load_file（MySQL 读服务器文件）", "LOAD_FILE('/etc/passwd')"),
            ("benchmark（压测）", "BENCHMARK(1000000, MD5('x'))"),
            ("sleep（拖死连接）", "SLEEP(10)"),
        ],
    )
    def test_blocked(self, name, call):
        with pytest.raises(AdapterError) as ei:
            assert_readonly_sql(f"SELECT {call}")
        assert "只读保护" in ei.value.message, name

    def test_schema_qualified_still_blocked(self):
        with pytest.raises(AdapterError):
            assert_readonly_sql("SELECT pg_catalog.nextval('s')")

    def test_non_call_column_names_not_blocked(self):
        # 列名里含函数名但不构成调用
        assert_readonly_sql("SELECT sleep_seconds, last_benchmark_id FROM t")
        assert_readonly_sql("SELECT 1 FROM t WHERE note = 'nextval('")


class TestT2QuotedFunctionName:
    """T2'：`"nextval"('s')` / `` `nextval`('s') `` ——旧实现一处被当字符串剔除、一处被反引号隔断黑名单。"""

    @pytest.mark.parametrize(
        "sql",
        [
            'SELECT "nextval"(\'s\')',
            "SELECT `nextval`('s')",
            'SELECT pg_catalog."nextval"(\'s\')',
            'SELECT "pg_terminate_backend"(123)',
            "SELECT `load_file`('/etc/passwd')",
        ],
    )
    def test_blocked(self, sql):
        with pytest.raises(AdapterError):
            assert_readonly_sql(sql)

    def test_quoted_identifier_that_is_keyword_word_allowed(self):
        """反向用例：双引号里是**列名**时不能一律当危险（`SELECT "delete" FROM t` 必须放行）。"""
        assert_readonly_sql('SELECT "delete" FROM t')
        assert_readonly_sql('SELECT "update", "create" FROM t')


class TestT5ExecutableComment:
    """T5：MySQL 可执行注释 `/*!...*/` —— 源库会执行注释里的语句。"""

    @pytest.mark.parametrize(
        "sql",
        [
            "/*!50000 UPDATE t SET a = 1*/",
            "/*!40101 SET @a = 1*/",
            "SELECT 1 /*!50000 INTO OUTFILE '/tmp/x'*/",
            "SELECT /*!50000 SLEEP(5)*/ 1",
        ],
    )
    def test_executable_comment_blocked(self, sql):
        with pytest.raises(AdapterError) as ei:
            assert_readonly_sql(sql)
        assert "/*!" in ei.value.message

    @pytest.mark.parametrize("sql", ["-- 只是一行注释", "/* 没有任何语句 */", "  \n -- x\n"])
    def test_comment_only_statement_blocked(self, sql):
        """原文非空、剔完注释为空 → 拒绝（旧实现 `if not body: return` 是绕过的成因）。"""
        with pytest.raises(AdapterError) as ei:
            assert_readonly_sql(sql)
        assert "只读保护" in ei.value.message

    def test_blank_sql_still_allowed(self):
        """真空语句（不会发给源库）保持静默放行，不要误伤。"""
        assert_readonly_sql("")
        assert_readonly_sql("   \n\t ")

    def test_comment_containing_exec_marker_in_string_is_fine(self):
        assert_readonly_sql("SELECT 1 FROM t WHERE note = '/*!'")


class TestDocs31AcceptanceBypasses:
    """docs/31 §4.2 实测的绕过样本（A4 验收）——一条都不能回退。"""

    @pytest.mark.parametrize(
        "label,sql,allowed",
        [
            ("T1 合法 CTE 曾被误杀（D2）", "WITH t AS (SELECT 1) SELECT * FROM t", True),
            ("T2 PG 序列自增", "SELECT nextval('s')", False),
            ("T2 PG 序列赋值", "SELECT setval('s', 100)", False),
            ("T2 杀会话", "SELECT pg_terminate_backend(123)", False),
            ("T5 整条可执行注释", "/*!50000 UPDATE t SET a=1*/", False),
            ("T5 尾部可执行注释写文件", "SELECT 1 /*!50000 INTO OUTFILE '/tmp/x'*/", False),
            ("T2' 双引号包裹函数", 'SELECT "nextval"(\'s\')', False),
            ("T2' 反引号包裹函数", "SELECT `nextval`('s')", False),
        ],
    )
    def test_docs_31_sample(self, label, sql, allowed):
        if allowed:
            assert_readonly_sql(sql)
            return
        with pytest.raises(AdapterError) as ei:
            assert_readonly_sql(sql)
        assert "只读保护" in ei.value.message, label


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
