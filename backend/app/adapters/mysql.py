"""MySQL 适配器（5.7 / 8.0 / 8.4；Doris 复用 MySQL 协议，见 doris.py）。

docs/05 §2.1：
- 更新判定：`SELECT MAX(time_col), MIN(time_col), COUNT(*)` 一趟取回（COUNT 按策略）；
- 全量计数：exact=COUNT(*) / estimate=information_schema.TABLES.TABLE_ROWS / partition=分区行数汇总 / none；
- 分区：information_schema.PARTITIONS（Doris 覆盖为 SHOW PARTITIONS）；
- 超时：连接 read_timeout + `SET SESSION MAX_EXECUTION_TIME`（8.0+）+ 上层 future 超时；
- 只读：`base.assert_readonly_sql()`（整条语句校验：仅 SELECT/SHOW/DESC，禁 `;` 与写/锁/文件关键字）
  + `SET SESSION TRANSACTION READ ONLY`。
"""
from __future__ import annotations

import contextlib
import re
import time
from typing import Any

from app.adapters.base import (
    AdapterError,
    CountStrategy,
    DataSourceConf,
    ErrorType,
    Mode,
    ObjectRef,
    ProbeRequest,
    ProbeResult,
    TableAdapter,
    TestResult,
    classify_error,
    quote_ident,
    sanitize_error_message,
    validate_ident,
)
from app.adapters.base import assert_readonly_sql as base_assert_readonly_sql


def _pymysql() -> Any:
    import pymysql  # 局部导入：没有驱动时不影响其它方言

    return pymysql


_READONLY_PREFIX_RE = re.compile(r"^\s*(?:/\*.*?\*/\s*)*", re.S)


class MySQLAdapter(TableAdapter):
    type = "mysql"
    dialect = "mysql"
    default_port = 3306
    identifier_quote = "`"
    supports_partition = True
    capabilities = {"table_scan", "partition", "rowid", "estimate", "exact_count", "read_timeout"}

    # ---------------------------------------------------------------- 连接
    def _connect(self, ds: DataSourceConf, timeout_sec: int):
        pymysql = _pymysql()
        opts = ds.conn_options or {}
        connect_timeout = int(opts.get("connect_timeout") or min(max(timeout_sec, 3), 10))
        read_timeout = int(opts.get("read_timeout") or max(timeout_sec + 2, 5))
        kwargs: dict[str, Any] = {
            "host": ds.host,
            "port": int(ds.port or self.default_port),
            "user": ds.username or "",
            "password": ds.password or "",
            "connect_timeout": connect_timeout,
            "read_timeout": read_timeout,
            "write_timeout": read_timeout,
            "charset": "utf8mb4",
            "autocommit": True,
            "cursorclass": pymysql.cursors.Cursor,
        }
        if ds.database_name:
            kwargs["database"] = validate_ident(ds.database_name, "库名")
        ssl = opts.get("ssl")
        if ssl is True:
            kwargs["ssl"] = {}
        elif isinstance(ssl, dict):
            kwargs["ssl"] = ssl
        return pymysql.connect(**kwargs)

    def _execute(
        self,
        ds: DataSourceConf,
        sqls: list[str],
        timeout_sec: int,
        *,
        readonly_session: bool = True,
    ) -> list[tuple[list[tuple], list[str]]]:
        """执行一组只读 SQL；每个 SQL 独立 cursor，失败即分类抛出 AdapterError。

        只读会话由数据源的 `readonly` 开关决定：
        - `readonly=True`（默认）：`SET SESSION TRANSACTION READ ONLY`，源库侧拒绝任何写；
        - `readonly=False`：跳过该语句（运维明确声明该账号可写时才会这样配）。
        `readonly_session=False` 仅供 `test_connection` 使用（Doris 老版本不认该语句，而连接测试必须先能查版本）；
        SQL 本身始终过只读校验，与开关无关。
        """
        force_readonly = readonly_session and bool(ds.readonly)
        for sql in sqls:
            self.assert_readonly_sql(sql)
        conn = None
        results: list[tuple[list[tuple], list[str]]] = []
        try:
            conn = self._connect(ds, timeout_sec)
            with conn.cursor() as cur:
                if force_readonly:
                    with contextlib.suppress(Exception):
                        cur.execute("SET SESSION TRANSACTION READ ONLY")
                with contextlib.suppress(Exception):
                    cur.execute(f"SET SESSION MAX_EXECUTION_TIME={max(1, timeout_sec) * 1000}")
                for sql in sqls:
                    cur.execute(sql)
                    rows = list(cur.fetchall()) if cur.description else []
                    cols = [d[0] for d in (cur.description or [])]
                    results.append((rows, cols))
            return results
        except AdapterError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AdapterError(classify_error(exc), sanitize_error_message(str(exc), ds)) from None
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()

    @staticmethod
    def assert_readonly_sql(sql: str) -> None:
        """只读校验统一走 `base.assert_readonly_sql`（整条语句 + 禁止写/锁/DDL/多语句）。"""
        base_assert_readonly_sql(sql)

    # ---------------------------------------------------------------- 连接测试
    def test_connection(self, ds: DataSourceConf) -> TestResult:
        start = time.monotonic()
        conn = None
        try:
            result = self._execute(
                ds,
                ["SELECT VERSION() AS version", "SELECT 1 AS ok"],
                int((ds.conn_options or {}).get("timeout_sec") or 5),
                readonly_session=False,
            )
            rows = result[0][0] if result else []
            version = str(rows[0][0]) if rows else ""
            return TestResult(
                ok=True,
                latency_ms=int((time.monotonic() - start) * 1000),
                server_version=version,
                version_num=self._parse_version_num(version),
                dialect=self.dialect,
                capabilities=sorted(self.capabilities),
            )
        except Exception as exc:  # noqa: BLE001
            return TestResult(
                ok=False,
                latency_ms=int((time.monotonic() - start) * 1000),
                error_type=classify_error(exc),
                error_msg=sanitize_error_message(str(exc), ds),
            )
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()

    @staticmethod
    def _parse_version_num(version: str) -> int | None:
        m = re.match(r"(\d+)\.(\d+)\.(\d+)", version or "")
        if not m:
            return None
        major, minor, patch = (int(x) for x in m.groups())
        return major * 10000 + minor * 100 + patch

    # ---------------------------------------------------------------- SQL 组装
    def templates(self, ds: DataSourceConf) -> dict[str, Any]:
        d: dict[str, Any] = {
            "count_expr": "COUNT(*)",
            "estimate_sql": (
                "SELECT TABLE_ROWS AS row_count FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = '{schema}' AND TABLE_NAME = '{table}'"
            ),
            "partition_sql": (
                "SELECT PARTITION_NAME AS name, TABLE_ROWS AS row_count, "
                "PARTITION_DESCRIPTION AS bounds, UPDATE_TIME AS updated_at "
                "FROM information_schema.PARTITIONS "
                "WHERE TABLE_SCHEMA = '{schema}' AND TABLE_NAME = '{table}' AND PARTITION_NAME IS NOT NULL "
                "ORDER BY PARTITION_ORDINAL_POSITION"
            ),
            "partition_parse": "information_schema",
            "partition_sort": "name",
            "supports_partition": True,
        }
        d.update((ds.dialect_json or {}).get("templates") or {})
        return d

    def build_queries(self, req: ProbeRequest) -> tuple[list[str], dict[str, Any]]:
        ds = req.ds
        r = req.resource
        tpl = self.templates(ds)
        q = self.identifier_quote
        table = self._qualified(req)
        want_partitions = req.mode in (Mode.PARTITIONS.value, Mode.BOTH.value)
        strategy = self.resolve_count_strategy(req)
        has_max = bool(r.time_column)

        sqls: list[str] = []
        result_keys: list[str] = []
        value_cols: list[str] = []
        exprs: list[str] = []
        if has_max:
            exprs.append(f"MAX({quote_ident(r.time_column, q)}) AS max_value")
            value_cols.append("max_value")
            exprs.append(f"MIN({quote_ident(r.time_column, q)}) AS min_value")
            value_cols.append("min_value")
        if strategy != CountStrategy.NONE or not has_max:
            exprs.append(str(tpl["count_expr"]).format(**self._fmt_ctx(table, r)) + " AS row_count")
            value_cols.append("row_count")
        sql = f"SELECT {', '.join(exprs)} FROM {table}"
        if tpl.get("value_suffix"):
            sql += " " + str(tpl["value_suffix"])
        sqls.append(sql)
        result_keys.append("value")

        estimate_sql = strategy == CountStrategy.ESTIMATE and r.update_mode in ("B", "C") and tpl.get("estimate_sql")
        if estimate_sql:
            schema = r.schema_name or ds.database_name or ""
            sqls.append(str(tpl["estimate_sql"]).format(**{**self._fmt_ctx(table, r), "schema": schema}))
            result_keys.append("estimate")

        if want_partitions and tpl.get("partition_sql"):
            schema = r.schema_name or ds.database_name or ""
            sqls.append(str(tpl["partition_sql"]).format(**{**self._fmt_ctx(table, r), "schema": schema}))
            result_keys.append("partitions")

        meta = {
            "value_cols": value_cols,
            "result_keys": result_keys,
            "row_count_exact": strategy == CountStrategy.EXACT or not has_max,
            "strategy": strategy.value,
            "estimate": bool(estimate_sql),
            "sum_partition_rows": strategy == CountStrategy.PARTITION,
            "partition_parse": tpl.get("partition_parse", "information_schema"),
            "partition_sort": tpl.get("partition_sort", "name"),
        }
        return sqls, meta

    def _fmt_ctx(self, table: str, r) -> dict[str, str]:
        return {
            "table_full": table,
            "table": r.object_name,
            "schema": r.schema_name or "",
            "col": quote_ident(r.time_column, self.identifier_quote) if r.time_column else "",
            "raw_col": r.time_column or "",
        }

    def build_query(self, req: ProbeRequest) -> str:
        try:
            sqls, _ = self.build_queries(req)
            return ";\n".join(sqls)
        except Exception as exc:  # noqa: BLE001
            return f"-- SQL 预览不可用：{type(exc).__name__}"

    # ---------------------------------------------------------------- 结果解析
    def _finalize(self, req: ProbeRequest, probe: ProbeResult, results, meta) -> ProbeResult:
        strategy = meta.get("strategy")
        if strategy in (CountStrategy.ESTIMATE.value, CountStrategy.PARTITION.value) and probe.row_count is None:
            est_rows, est_cols = results.get("estimate", ([], []))
            if est_rows and est_cols:
                try:
                    probe.row_count = int(est_rows[0][est_cols.index("row_count")])
                    probe.row_count_exact = False
                except (ValueError, IndexError, TypeError):
                    probe.row_count = None
        if strategy == CountStrategy.ESTIMATE.value:
            # information_schema.TABLE_ROWS 是估值（InnoDB），即使拿到也标记不精确
            probe.row_count_exact = False
        if probe.row_count is not None and meta.get("sum_partition_rows") and probe.partition_summary:
            probe.extra["count_source"] = "partition_sum"
        return probe

    # ---------------------------------------------------------------- 发现对象
    def discover_objects(self, ds: DataSourceConf, schema: str | None = None) -> list[ObjectRef]:
        sch = validate_ident(schema or ds.database_name or "", "schema")
        sql = (
            "SELECT TABLE_NAME, TABLE_TYPE, TABLE_ROWS, TABLE_COMMENT FROM information_schema.TABLES "
            f"WHERE TABLE_SCHEMA = '{sch}' ORDER BY TABLE_NAME"
        )
        try:
            result = self._execute(ds, [sql], int((ds.conn_options or {}).get("timeout_sec") or 10))
        except AdapterError:
            return []
        rows = result[0][0] if result else []
        out: list[ObjectRef] = []
        for name, ttype, trows, tcomment in rows:
            out.append(
                ObjectRef(
                    schema=sch,
                    name=str(name),
                    object_type="VIEW" if str(ttype).upper().startswith("VIEW") else "TABLE",
                    row_estimate=int(trows) if trows is not None else None,
                    comment=str(tcomment) if tcomment else None,
                )
            )
        return out
