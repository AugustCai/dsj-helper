"""PostgreSQL 适配器（psycopg2；兼容 PostgreSQL 9.2 → 18）。

为什么用 psycopg2（docs/05 §2.2）：Libra 为 **PG 9.2.4 内核**，psycopg3 官方只测试 PG10+。

9.2 兼容要点（方言 `pg_legacy`）：
- 不支持 `FILTER` 聚合 / `LATERAL` / 声明式分区 / `pg_partition_tree()`；
- `statement_timeout` 通过连接参数 `options='-c statement_timeout=...'` 设置；
- 估算用 `pg_class.reltuples`（需 owner 或 pg_read_all_stats）；
- 分区：继承子表（`pg_inherits`），父表 COUNT(*) 会扫全部子表 → 优先对**最新子分区**取 MAX/COUNT。

安全：`base.assert_readonly_sql()` 整条语句校验（禁 `SELECT ... INTO 新表`/`FOR UPDATE`/多语句/DDL）；
会话强制 `default_transaction_read_only=on`，执行时再 `SET TRANSACTION READ ONLY`；
标识符白名单 + 双引号转义；search_path 固定为 `{schema},public` 防注入查错 schema。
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


def _psycopg2() -> Any:
    import psycopg2  # 局部导入

    return psycopg2


def build_pg_options(*, statement_timeout_ms: int, read_only: bool = True, search_path: str | None = None) -> str:
    """构造 libpq `options` 字符串（9.2 支持 -c 参数；值里的空格需转义反斜杠）。"""
    parts = [f"-c statement_timeout={int(statement_timeout_ms)}"]
    if read_only:
        parts.append("-c default_transaction_read_only=on")
    if search_path:
        parts.append(f"-c search_path={search_path}")
    return " ".join(parts)


class PGAdapter(TableAdapter):
    type = "pgsql"
    dialect = "pg"
    default_port = 5432
    identifier_quote = '"'
    supports_partition = True
    capabilities = {"table_scan", "rowid", "estimate", "legacy_partition", "read_timeout"}

    # 低于该版本号（server_version_num）走 pg_legacy 方言
    LEGACY_VERSION_NUM = 100000

    # ---------------------------------------------------------------- 连接
    def _search_path(self, ds: DataSourceConf, schema: str | None) -> str | None:
        parts: list[str] = []
        if schema:
            parts.append(validate_ident(schema, "schema"))
        parts.append("public")
        return ",".join(parts)

    def _connect(self, ds: DataSourceConf, timeout_sec: int, schema: str | None = None):
        pg = _psycopg2()
        opts = ds.conn_options or {}
        connect_timeout = int(opts.get("connect_timeout") or min(max(timeout_sec, 3), 10))
        statement_timeout_ms = int(opts.get("statement_timeout_ms") or max(1, timeout_sec) * 1000)
        kwargs: dict[str, Any] = {
            "host": ds.host,
            "port": int(ds.port or self.default_port),
            "user": ds.username or "",
            "password": ds.password or "",
            "connect_timeout": connect_timeout,
            "options": build_pg_options(
                statement_timeout_ms=statement_timeout_ms,
                # 只读账号（默认）：default_transaction_read_only=on；关闭时由 set_session 决定
                read_only=bool(ds.readonly),
                search_path=self._search_path(ds, schema),
            ),
            "application_name": "dsj-inspect",
        }
        if ds.database_name:
            kwargs["dbname"] = ds.database_name
        sslmode = opts.get("sslmode")
        if sslmode:
            kwargs["sslmode"] = str(sslmode)
        return pg.connect(**kwargs)

    def _execute(self, ds: DataSourceConf, sqls: list[str], timeout_sec: int, schema: str | None = None):
        for sql in sqls:
            self.assert_readonly_sql(sql)
        pg = _psycopg2()
        conn = None
        results: list[tuple[list[tuple], list[str]]] = []
        try:
            conn = self._connect(ds, timeout_sec, schema)
            conn.set_session(readonly=bool(ds.readonly), autocommit=False)
            with conn.cursor() as cur:
                if ds.readonly:
                    with contextlib.suppress(Exception):
                        cur.execute("SET TRANSACTION READ ONLY")
                for sql in sqls:
                    cur.execute(sql)
                    rows = list(cur.fetchall()) if cur.description else []
                    cols = [d[0] for d in (cur.description or [])]
                    results.append((rows, cols))
            conn.rollback()  # 只读会话，直接回滚释放
            return results
        except AdapterError:
            raise
        except pg.Error as exc:  # 驱动异常 → 分类
            raise AdapterError(classify_error(exc), sanitize_error_message(str(exc), ds)) from None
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
            conn = self._connect(ds, int((ds.conn_options or {}).get("timeout_sec") or 5))
            conn.set_session(readonly=bool(ds.readonly), autocommit=True)
            with conn.cursor() as cur:
                cur.execute("SHOW server_version_num")
                row = cur.fetchone()
                version_num = int(row[0]) if row else None
                cur.execute("SELECT version()")
                vrow = cur.fetchone()
                version = str(vrow[0]) if vrow else ""
                # 验证只读会话生效（9.2 支持）
                cur.execute("SHOW transaction_read_only")
                tr = cur.fetchone()
                readonly_ok = bool(tr) and str(tr[0]).lower() in ("on", "true", "1")
            dialect = self.dialect_for_version(version_num, ds)
            caps = set(self.capabilities)
            if version_num is not None and version_num < self.LEGACY_VERSION_NUM:
                caps.discard("declarative_partition")
            else:
                caps.add("declarative_partition")
            return TestResult(
                ok=True,
                latency_ms=int((time.monotonic() - start) * 1000),
                server_version=version,
                version_num=version_num,
                dialect=dialect,
                capabilities=sorted(caps) + ([] if readonly_ok else ["readonly_unavailable"]),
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

    def dialect_for_version(self, version_num: int | None, ds: DataSourceConf | None = None) -> str:
        forced = ((ds.dialect_json if ds else None) or {}).get("dialect")
        if forced:
            return str(forced)
        if version_num is None:
            return self.dialect
        return "pg_legacy" if version_num < self.LEGACY_VERSION_NUM else "pg10"

    # ---------------------------------------------------------------- SQL 组装
    def templates(self, ds: DataSourceConf) -> dict[str, Any]:
        """9.2 兼容模板：不使用 FILTER/LATERAL/pg_partition_tree。"""
        d: dict[str, Any] = {
            "count_expr": "COUNT(*)",
            "estimate_sql": (
                "SELECT c.reltuples::bigint AS row_count FROM pg_catalog.pg_class c "
                "LEFT JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = '{table}' AND n.nspname = '{schema}'"
            ),
            "partition_sql": (
                # 继承子表（9.2 无声明式分区）；reltuples 仅作参考，行数由 COUNT 汇总
                "SELECT c.relname AS name, c.reltuples::bigint AS row_count "
                "FROM pg_catalog.pg_inherits i "
                "JOIN pg_catalog.pg_class c ON c.oid = i.inhrelid "
                "JOIN pg_catalog.pg_class p ON p.oid = i.inhparent "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE p.relname = '{table}' AND n.nspname = '{schema}' "
                "ORDER BY c.relname"
            ),
            "partition_parse": "pg_inherits",
            "partition_sort": "name",
            "supports_partition": True,
            "pg_version": "legacy",
        }
        d.update((ds.dialect_json or {}).get("templates") or {})
        return d

    def build_queries(self, req: ProbeRequest) -> tuple[list[str], dict[str, Any]]:
        ds = req.ds
        r = req.resource
        tpl = self.templates(ds)
        q = self.identifier_quote
        schema = r.schema_name or "public"
        table = f"{quote_ident(schema, q)}.{quote_ident(r.object_name, q)}"
        want_partitions = req.mode in (Mode.PARTITIONS.value, Mode.BOTH.value)
        has_max = bool(r.time_column)
        raw_strategy = (r.count_strategy or "auto").lower()
        # PG 的 COUNT(*) 代价高：auto/estimate → reltuples；partition → 先查分区再按需统计
        if raw_strategy in ("auto", "estimate", "none"):
            strategy = CountStrategy.ESTIMATE if raw_strategy != "none" else CountStrategy.NONE
            if raw_strategy == "auto" and r.update_mode == "A":
                strategy = CountStrategy.NONE
        elif raw_strategy == CountStrategy.EXACT.value and not req.budget.allow_exact_count:
            strategy = CountStrategy.ESTIMATE
        elif raw_strategy in (CountStrategy.EXACT.value, CountStrategy.PARTITION.value):
            strategy = CountStrategy(raw_strategy)
        else:
            strategy = CountStrategy.ESTIMATE

        sqls: list[str] = []
        result_keys: list[str] = []
        value_cols: list[str] = []
        exprs: list[str] = []
        if has_max:
            exprs.append(f"MAX({quote_ident(r.time_column, q)}) AS max_value")
            value_cols.append("max_value")
            exprs.append(f"MIN({quote_ident(r.time_column, q)}) AS min_value")
            value_cols.append("min_value")
        if has_max or strategy == CountStrategy.EXACT:
            sqls.append(f"SELECT {', '.join(exprs)} FROM {table}")
            result_keys.append("value")
        else:
            sqls.append(f"SELECT count(*) AS row_count FROM {table}")  # 无更新列时必须靠行数判变化
            value_cols = ["row_count"]
            result_keys.append("value")

        if strategy == CountStrategy.ESTIMATE and tpl.get("estimate_sql"):
            sqls.append(str(tpl["estimate_sql"]).format(table=r.object_name, schema=schema, table_full=table))
            result_keys.append("estimate")

        if want_partitions and tpl.get("partition_sql"):
            sqls.append(str(tpl["partition_sql"]).format(table=r.object_name, schema=schema, table_full=table))
            result_keys.append("partitions")

        meta = {
            "value_cols": value_cols,
            "result_keys": result_keys,
            "row_count_exact": strategy == CountStrategy.EXACT,
            "strategy": strategy.value,
            "sum_partition_rows": strategy == CountStrategy.PARTITION,
            "partition_parse": tpl.get("partition_parse", "pg_inherits"),
            "partition_sort": tpl.get("partition_sort", "name"),
            "dialect": self.dialect,
        }
        return sqls, meta

    def build_query(self, req: ProbeRequest) -> str:
        try:
            sqls, _ = self.build_queries(req)
            return ";\n".join(sqls)
        except Exception as exc:  # noqa: BLE001
            return f"-- SQL 预览不可用：{type(exc).__name__}"

    # ---------------------------------------------------------------- 结果解析
    def _finalize(self, req: ProbeRequest, probe: ProbeResult, results, meta) -> ProbeResult:
        if probe.row_count is None or meta.get("strategy") == CountStrategy.ESTIMATE.value:
            est_rows, est_cols = results.get("estimate", ([], []))
            if est_rows and est_cols:
                try:
                    val = est_rows[0][est_cols.index("row_count")]
                    if val is not None and int(val) >= 0:
                        probe.row_count = int(val)
                        probe.row_count_exact = False
                except (ValueError, IndexError, TypeError):
                    pass
        if meta.get("strategy") == CountStrategy.PARTITION.value and probe.partition_summary:
            counted, counted_rows = self._count_partitions(req, probe.partition_summary)
            if counted_rows is not None:
                probe.extra["partition_counts"] = counted
                probe.row_count = counted_rows
                probe.row_count_exact = False
        return probe

    def _count_partitions(self, req: ProbeRequest, partitions) -> tuple[dict[str, int], int | None]:
        """按分区统计行数（仅 PARTITION 策略）；失败静默（不因分区统计失败而让整次巡检失败）。"""
        q = self.identifier_quote
        schema = req.resource.schema_name or "public"
        sqls: list[str] = []
        names: list[str] = []
        for p in partitions[-20:]:  # 最多统计最近 20 个分区，避免压力
            try:
                pname = validate_ident(p.name, "分区名")
            except ValueError:
                continue
            sqls.append(f"SELECT count(*) FROM {quote_ident(schema, q)}.{quote_ident(pname, q)}")
            names.append(pname)
        if not sqls:
            return {}, None
        try:
            results = self._execute(req.ds, sqls, max(1, req.budget.timeout_sec))
        except Exception:  # noqa: BLE001
            return {}, None
        counts: dict[str, int] = {}
        for name, (rows, _cols) in zip(names, results):
            try:
                counts[name] = int(rows[0][0])
                for p in partitions:
                    if p.name == name:
                        p.rows = counts[name]
            except (IndexError, TypeError, ValueError):
                continue
        if not counts:
            return {}, None
        return counts, int(sum(counts.values()))

    def _parse_partitions(self, rows, cols, meta):
        infos = super()._parse_partitions(rows, cols, meta)
        if meta.get("partition_parse") == "pg_inherits":
            # reltuples 常为 -1（未 ANALYZE）→ 视为未知
            for info in infos:
                if info.rows is not None and info.rows < 0:
                    info.rows = None
        return infos

    # ---------------------------------------------------------------- 发现对象
    def discover_objects(self, ds: DataSourceConf, schema: str | None = None) -> list[ObjectRef]:
        sch = validate_ident(schema or "public", "schema")
        sql = (
            "SELECT c.relname, c.relkind, c.reltuples::bigint, obj_description(c.oid) "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE n.nspname = '{sch}' AND c.relkind IN ('r','v','m','p') ORDER BY c.relname"
        )
        try:
            result = self._execute(ds, [sql], int((ds.conn_options or {}).get("timeout_sec") or 10))
        except AdapterError:
            return []
        rows = result[0][0] if result else []
        out: list[ObjectRef] = []
        for name, kind, trows, comment in rows:
            out.append(
                ObjectRef(
                    schema=sch,
                    name=str(name),
                    object_type="VIEW" if str(kind) in ("v", "m") else "TABLE",
                    row_estimate=int(trows) if trows is not None and int(trows) >= 0 else None,
                    comment=str(comment) if comment else None,
                )
            )
        return out
