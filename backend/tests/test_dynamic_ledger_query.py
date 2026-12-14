"""动态台账 · 查询引擎（docs/31 P2）：包装 / 参数化 / 分页 / 筛选 / 排序 / 错误映射。

## 为什么用「SQLite 当假源库」而不是纯字符串断言

外部数据源在测试里连不上，但**只断言 SQL 文本**会漏掉语义错误（比较符方向、日期边界、
`ESCAPE` 的字面量写法）。这里 `FakeConn` 把最终 SQL 丢给一个内存 SQLite 执行，
只做 3 处方言适配（`%s`→`?`、MySQL 的 `ESCAPE '\\\\'`→SQLite 的 `ESCAPE '\\'`、
日期对象→ISO 文本），于是"14 23:59:59.500 有没有被漏掉"是**真的查出来的**。

⚠️ 只读闸门仍然生效：`FakeCursor.execute()` 之前，`_execute()` 走的是
`datasource.service._readonly_execute()`（内部 `assert_readonly_sql`）——
所以"直接改库里的 sql_text 成 UPDATE → 422"这条用例测的是**生产路径**，不是假路径。
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime
from decimal import Decimal

import pytest

from app.core.errors import AppError
from app.modules.ledger.spec import get_spec
from app.modules.ledger_dynamic import config_service as cfg
from app.modules.ledger_dynamic import query_service as qsvc
from app.modules.ledger_dynamic.schemas import DynamicDefCreateIn

HOST = "ledger_delivery"


# ====================================================================== 假源库
class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self._conn = conn
        self.description = None
        self._rows: list[tuple] = []

    def execute(self, sql: str, params=None) -> None:
        self._conn.executed.append((sql, list(params or [])))
        if self._conn.raises is not None:
            raise self._conn.raises
        # ---- 方言适配（只为让 SQLite 能跑同一份 SQL，不改被测逻辑）----
        text = sql.replace("%s", "?")
        text = text.replace("ESCAPE '\\\\'", "ESCAPE '\\'")  # MySQL 两字符写法 → SQLite 单字符
        flat = []
        for p in params or []:
            if isinstance(p, datetime):
                flat.append(p.strftime("%Y-%m-%d %H:%M:%S"))
            elif isinstance(p, date):
                flat.append(p.isoformat())
            elif isinstance(p, Decimal):
                flat.append(float(p))
            elif isinstance(p, bool):
                flat.append(1 if p else 0)
            else:
                flat.append(p)
        cur = self._conn.sqlite.cursor()
        cur.execute(text, flat)
        self._rows = list(cur.fetchall())
        self.description = [(d[0],) + (None,) * 6 for d in (cur.description or [])]

    def fetchall(self) -> list[tuple]:
        return self._rows

    def close(self) -> None:  # pragma: no cover - 只是接口兼容
        pass


class FakeConn:
    """最小的连接替身：`cursor()` / `close()` + 记录每一次 `execute(sql, params)`。"""

    def __init__(self) -> None:
        # `check_same_thread=False`：HTTP 用例里 TestClient 在**另一个线程**跑应用，
        # 不加这个参数会得到 "SQLite objects created in a thread can only be used in that same thread"
        self.sqlite = sqlite3.connect(":memory:", check_same_thread=False)
        self.executed: list[tuple[str, list]] = []
        self.raises: BaseException | None = None

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:  # pragma: no cover
        pass


@pytest.fixture()
def fake(monkeypatch):
    """把 `_open()` 换成假连接（`query_service` 里唯一的连接入口，测试点唯一）。"""
    conn = FakeConn()
    conn.sqlite.executescript(
        """
        CREATE TABLE orders (
            stat_date TEXT,
            shop_name TEXT,
            amount INTEGER
        );
        INSERT INTO orders VALUES ('2026-12-13 10:00:00', '华为', 100);
        INSERT INTO orders VALUES ('2026-12-14 00:00:00', '华为', 200);
        INSERT INTO orders VALUES ('2026-12-14 23:59:59.500', '荣耀', 300);
        INSERT INTO orders VALUES ('2026-12-15 00:00:00', '小米', 400);
        """
    )
    monkeypatch.setattr(qsvc, "_open", lambda ds: (conn, "mysql", 30))
    return conn


@pytest.fixture()
def ds(db):
    from app.modules.datasource.models import Datasource

    row = Datasource(name="ds_dyn", type="mysql", host="127.0.0.1", port=3306, enabled=True)
    db.add(row)
    db.flush()
    return row


DEFAULT_COLUMNS = [
    {"alias": "stat_date", "label": "统计时间", "kind": "datetime", "sortable": True, "filter_mode": "exact"},
    {"alias": "shop_name", "label": "店铺", "kind": "str", "sortable": True, "filter_mode": "like"},
    {"alias": "amount", "label": "金额", "kind": "int", "sortable": True, "filter_mode": "exact"},
]


def _create(db, ds, *, sql_text="SELECT stat_date, shop_name, amount FROM orders", code="dl_order_daily", **kw):
    """建一张动态台账定义（`kw` 可覆盖任意字段，含 `columns`）。"""
    payload = {
        "code": code,
        "name": "订单日报",
        "host_ledger_code": HOST,
        "ds_id": ds.id,
        "sql_text": sql_text,
        "columns": DEFAULT_COLUMNS,
    }
    payload.update(kw)
    defn, cols = cfg.create_def(db, DynamicDefCreateIn(**payload), None)
    db.flush()
    return defn, cols


def _query(db, **kw):
    kw.setdefault("host_spec", get_spec(HOST))
    kw.setdefault("code", "dl_order_daily")
    return qsvc.query_rows(db, **kw)


# ====================================================================== 1) 包装
class TestWrap:
    def test_final_sql_shape(self):
        sql, params = qsvc._build_final_sql(
            "SELECT 1 AS a ;  ", dialect="mysql", where=["__dl.`a` = %s"], where_params=[1], limit=10, offset=20
        )
        assert sql.startswith("SELECT * FROM (\nSELECT 1 AS a\n) __dl")  # 尾部空白与那一个分号被去掉
        assert " WHERE __dl.`a` = %s" in sql
        assert sql.endswith("LIMIT %s OFFSET %s")
        assert params == [1, 10, 20], "LIMIT/OFFSET 也走参数化"

    def test_pg_dialect_uses_double_quotes(self):
        sql, _ = qsvc._build_final_sql("SELECT 1", dialect="pgsql", where=['__dl."a" = %s'])
        assert '__dl."a" = %s' in sql
        assert "`" not in sql

    def test_count_sql_has_no_limit_or_order(self):
        sql, params = qsvc._build_final_sql("SELECT 1", dialect="mysql", order_by="__dl.`a` ASC", count=True)
        assert sql.startswith("SELECT COUNT(*) FROM (")
        assert "LIMIT" not in sql and "ORDER BY" not in sql
        assert params == []

    def test_empty_sql_rejected(self):
        with pytest.raises(AppError) as ei:
            qsvc._build_final_sql("   ", dialect="mysql")
        assert ei.value.code == "DYNAMIC_LEDGER_SQL_NOT_READONLY"

    def test_inner_semicolon_is_not_stripped(self):
        """中间的 `;` 是多语句，必须留给闸门拒绝（这里不猜拆分）。"""
        sql, _ = qsvc._build_final_sql("SELECT 1; DROP TABLE t", dialect="mysql")
        assert "DROP TABLE t" in sql


# ====================================================================== 2) 筛选
class TestFilters:
    def _cols(self, db, ds):
        defn, cols = _create(db, ds)
        return {c.alias: c for c in cols}

    def test_unknown_key_ignored_with_warning(self, db, ds):
        colmap = self._cols(db, ds)
        where, params, warnings = qsvc.build_filters('{"nope": {"v": 1}}', colmap, "mysql")
        assert where == [] and params == []
        assert warnings and "nope" in warnings[0]

    def test_filter_mode_none_rejected_silently(self, db, ds):
        defn, _cols = _create(
            db,
            ds,
            code="dl_x_none",
            name="无筛选",
            columns=[{"alias": "amount", "label": "金额", "kind": "int", "filter_mode": "none"}],
        )
        colmap = {c.alias: c for c in cfg.columns_of(db, [defn.id])[defn.id]}
        where, _params, warnings = qsvc.build_filters('{"amount":{"v":1}}', colmap, "mysql")
        assert where == []
        assert any("未配置筛选" in w for w in warnings)

    def test_value_never_in_sql_text(self, db, ds):
        colmap = self._cols(db, ds)
        where, params, _w = qsvc.build_filters('{"shop_name":{"mode":"like","v":"华\' OR 1=1 --"}}', colmap, "mysql")
        joined = " ".join(where)
        assert "OR 1=1" not in joined, "值绝不能进 SQL 文本"
        assert len(params) == 1 and "OR 1=1" in params[0], "值只能出现在参数里"

    def test_like_escaping_is_literal(self, db, ds, fake):
        """含 `%` / `_` 的模糊值按字面匹配（`%` 不当通配符）。"""
        fake.sqlite.executescript(
            "INSERT INTO orders VALUES ('2026-12-14 12:00:00', '50%_off', 500);"
        )
        _create(db, ds)
        res = _query(db, filters='{"shop_name":{"v":"50%_off"}}')
        assert [r["shop_name"] for r in res["items"]] == ["50%_off"]

    def test_like_escape_literal_differs_per_dialect(self):
        mysql_clause = qsvc._like_escape_clause("mysql")
        pg_clause = qsvc._like_escape_clause("pgsql")
        assert mysql_clause == "ESCAPE '\\\\'", "MySQL 字符串字面量里反斜杠要写两个"
        assert pg_clause == "ESCAPE '\\'", "PG 的 standard_conforming_strings=on 下只能写一个"

    def test_date_range_is_half_open(self, db, ds, fake):
        """`to=2026-12-14` 必须命中 `14 23:59:59.500` 且**排除** 15 号（§5.4 末条）。"""
        _create(db, ds)
        res = _query(db, filters='{"stat_date":{"from":"2026-12-14","to":"2026-12-14"}}')
        got = [r["stat_date"] for r in res["items"]]
        assert len(got) == 2, f"实际 {got}（应只命中 14 号两行）"
        assert got[0] == "2026-12-14 00:00:00"
        assert got[1].startswith("2026-12-14 23:59:59"), "半开区间必须兜住 23:59:59.xxx"
        assert "2026-12-15 00:00:00" not in got

    def test_numeric_range_inclusive(self, db, ds, fake):
        _create(db, ds)
        res = _query(db, filters='{"amount":{"from":200,"to":300}}')
        assert sorted(r["amount"] for r in res["items"]) == [200, 300]

    def test_bad_json_422(self, db, ds):
        _create(db, ds)
        with pytest.raises(AppError) as ei:
            _query(db, filters="{not json")
        assert ei.value.code == "DYNAMIC_LEDGER_FILTER_INVALID"
        assert ei.value.status_code == 422

    def test_bad_date_422(self, db, ds):
        _create(db, ds)
        with pytest.raises(AppError) as ei:
            _query(db, filters='{"stat_date":{"from":"2026-12","to":"2026-12-14"}}')
        assert ei.value.code == "DYNAMIC_LEDGER_FILTER_INVALID"

    def test_bool_and_decimal_coercion(self):
        assert qsvc._as_bool("是") is True
        assert qsvc._as_bool("0") is False
        assert qsvc._as_number("1,234", "int") == 1234
        assert qsvc._as_number("12.345", "decimal") == Decimal("12.345")


# ====================================================================== 3) 排序
class TestSort:
    def test_illegal_sort_falls_back_to_default(self, db, ds):
        defn, cols = _create(db, ds, default_sort="-amount")
        colmap = {c.alias: c for c in cols}
        order, effective = qsvc.parse_sort("nope", colmap, defn.default_sort, "mysql")
        assert order == "__dl.`amount` DESC"
        assert effective == "-amount"

    def test_injection_attempt_is_ignored(self, db, ds):
        defn, cols = _create(db, ds, default_sort="-amount")
        colmap = {c.alias: c for c in cols}
        order, effective = qsvc.parse_sort("amount; DROP TABLE orders", colmap, defn.default_sort, "mysql")
        assert "DROP" not in (order or "")
        assert effective == "-amount"

    def test_sortable_false_not_allowed(self, db, ds):
        defn, _cols = _create(
            db,
            ds,
            default_sort=None,
            columns=[
                {"alias": "amount", "label": "金额", "kind": "int", "sortable": False, "filter_mode": "exact"},
            ],
        )
        row = cfg.columns_of(db, [defn.id])[defn.id][0]
        order, effective = qsvc.parse_sort("amount", {row.alias: row}, None, "mysql")
        assert order is None and effective is None

    def test_real_order_applied(self, db, ds, fake):
        _create(db, ds, default_sort="-amount")
        res = _query(db)
        assert [r["amount"] for r in res["items"]] == [400, 300, 200, 100]


# ====================================================================== 4) 分页 / 截断 / 总数
class TestPagination:
    def test_page_size_cap_200(self):
        assert qsvc.validate_page(1, 9999) == (1, 200)
        with pytest.raises(AppError):
            qsvc.validate_page(0, 10)
        with pytest.raises(AppError):
            qsvc.validate_page(1, 0)

    def test_limit_and_offset_are_params(self, db, ds, fake):
        _create(db, ds)
        _query(db, page=2, page_size=2)
        sql, params = fake.executed[0]
        assert sql.endswith("LIMIT %s OFFSET %s")
        assert params[-2:] == [3, 2], "多取 1 行判 has_more；offset = (page-1)*size"

    def test_truncated_when_extra_row(self, db, ds, fake):
        _create(db, ds)
        res = _query(db, page_size=3)
        assert len(res["items"]) == 3
        assert res["truncated"] is True and res["has_more"] is True

    def test_not_truncated_on_last_page(self, db, ds, fake):
        _create(db, ds)
        res = _query(db, page_size=10)
        assert len(res["items"]) == 4
        assert res["truncated"] is False and res["has_more"] is False

    def test_total_is_lazy(self, db, ds, fake):
        _create(db, ds)
        res = _query(db)
        assert res["total"] is None
        assert len(fake.executed) == 1, "不传 with_total 不应发 COUNT"

        fake.executed.clear()
        res2 = _query(db, with_total=True)
        assert res2["total"] == 4
        assert len(fake.executed) == 2
        assert fake.executed[1][0].startswith("SELECT COUNT(*)")

    def test_count_failure_degrades(self, db, ds, fake, monkeypatch):
        _create(db, ds)
        real = fake.raises

        def _boom_after_first():
            # 第一条（分页）正常，第二条（COUNT）抛错 → 只降级，不 500
            if len(fake.executed) == 2:
                return RuntimeError("Query execution was interrupted, maximum statement execution time exceeded")
            return real

        monkeypatch.setattr(FakeCursor, "execute", _make_execute_hook(_boom_after_first))
        res = _query(db, with_total=True)
        assert res["total"] is None and res["count_skipped"] is True
        assert res["items"], "总数失败不影响本页数据"
        assert any("总数统计失败" in w for w in res["warnings"])

    def test_effective_max_rows_caps_page(self, db, ds, fake):
        _create(db, ds, max_rows=100)
        res = _query(db, page_size=200)
        assert res["effective_max_rows"] == 100
        assert fake.executed[0][1][-1] == 101, "LIMIT = min(page_size, cap) + 1（多取一行判续页）"

    def test_offset_beyond_cap_returns_empty_without_query(self, db, ds, fake):
        _create(db, ds, max_rows=100)
        fake.executed.clear()
        res = _query(db, page=5, page_size=50)  # offset=200 > 100
        assert res["items"] == [] and res["total"] is None
        assert fake.executed == [], "越过上限不应再打源库"
        assert any("行数上限" in w for w in res["warnings"])


def _make_execute_hook(factory):
    """把 `FakeCursor.execute` 换成一个"先执行再按需抛错"的版本（模拟 COUNT 超时）。"""
    original = FakeCursor.execute

    def execute(self, sql, params=None):
        original(self, sql, params)
        raise_it = factory()
        if raise_it is not None:
            raise raise_it

    return execute


# ====================================================================== 5) 错误映射
class TestErrorMapping:
    def test_timeout_504(self, db, ds, fake):
        _create(db, ds)
        fake.raises = TimeoutError("read timed out")
        with pytest.raises(AppError) as ei:
            _query(db)
        assert ei.value.code == "DYNAMIC_LEDGER_TIMEOUT"
        assert ei.value.status_code == 504

    def test_conn_failure_502(self, db, ds, fake):
        _create(db, ds)
        fake.raises = ConnectionError("Can't connect to MySQL server on '127.0.0.1' (111)")
        with pytest.raises(AppError) as ei:
            _query(db)
        assert ei.value.code == "DYNAMIC_LEDGER_DS_OFFLINE"
        assert ei.value.status_code == 502

    def test_sql_error_422(self, db, ds, fake):
        _create(db, ds)
        fake.raises = RuntimeError("Unknown column 'nope' in 'field list'")
        with pytest.raises(AppError) as ei:
            _query(db)
        assert ei.value.code == "DYNAMIC_LEDGER_SQL_FAILED"
        assert ei.value.status_code == 422

    def test_execution_path_readonly_gate(self, db, ds, fake):
        """**直接改库里的 sql_text 成 UPDATE** → 执行路径二次校验必须 422（不是靠保存时校验）。"""
        defn, _cols = _create(db, ds)
        defn.sql_text = "UPDATE orders SET amount = 0"
        db.flush()
        with pytest.raises(AppError) as ei:
            _query(db)
        assert ei.value.code == "DYNAMIC_LEDGER_SQL_NOT_READONLY"
        assert ei.value.status_code == 422
        assert fake.executed == [], "危险 SQL 绝不能到达源库"

    def test_missing_column_422(self, db, ds, fake):
        _create(db, ds, code="dl_missing", name="缺列", sql_text="SELECT shop_name FROM orders")
        with pytest.raises(AppError) as ei:
            _query(db, code="dl_missing")
        assert ei.value.code == "DYNAMIC_LEDGER_MISSING_COLUMN"
        assert "stat_date" in ei.value.detail["missing"]

    def test_disabled_datasource_409(self, db, ds, fake):
        _create(db, ds)
        ds.enabled = False
        db.flush()
        with pytest.raises(AppError) as ei:
            _query(db)
        assert ei.value.code == "DYNAMIC_LEDGER_DS_DISABLED"
        assert ei.value.status_code == 409

    def test_disabled_def_404(self, db, ds, fake):
        defn, _cols = _create(db, ds)
        defn.enabled = False
        db.flush()
        with pytest.raises(AppError) as ei:
            _query(db)
        assert ei.value.code == "DYNAMIC_LEDGER_NOT_FOUND"
        assert ei.value.status_code == 404


# ====================================================================== 6) 宿主隔离（D3）
class TestHostIsolation:
    def test_code_from_other_host_404(self, db, ds, fake):
        from app.modules.ledger.spec import REGISTRY, FieldDef, LedgerSpec

        _create(db, ds)  # 挂在 ledger_delivery
        other = LedgerSpec(
            code="ledger_other_tmp",
            title="另一张台账",
            model=object,
            page_key="res.list",
            route_path="/ledger/other-tmp",
            fields=(FieldDef("name", "名称", "str"),),
        )
        REGISTRY[other.code] = other
        try:
            with pytest.raises(AppError) as ei:
                _query(db, host_spec=other, code="dl_order_daily")
            assert ei.value.code == "DYNAMIC_LEDGER_NOT_FOUND"
            assert ei.value.status_code == 404, "从别的宿主访问不暴露存在性"
            assert fake.executed == []
        finally:
            REGISTRY.pop(other.code, None)

    def test_orphan_host_marked_in_config_list(self, db, ds):
        """宿主 spec 下线后库里留下孤儿行：配置列表标 `orphan`，**不 500**（§5.1 注）。

        这种行**建不出来**（`create_def` 会校验宿主在 `REGISTRY` 里），只能直接写库 ——
        这正是"spec 下线后老数据变成孤儿"的真实来路。
        """
        from app.modules.ledger_dynamic.models import LedgerDynamicCol, LedgerDynamicDef

        defn = LedgerDynamicDef(
            code="dl_orphan_tmp",
            name="孤儿台账",
            host_ledger_code="ledger_removed_tmp",
            ds_id=int(ds.id),
            sql_text="SELECT 1 AS amount",
            max_rows=5000,
        )
        db.add(defn)
        db.flush()
        db.add(LedgerDynamicCol(def_id=defn.id, alias="amount", label="金额", kind="int"))
        db.flush()

        from app.modules.ledger_dynamic.router_settings import _grouped

        data = _grouped(db)
        orphan = [g for g in data["groups"] if g["host_ledger_code"] == "ledger_removed_tmp"]
        assert orphan and orphan[0]["orphan"] is True
        assert orphan[0]["host_title"] is None
        assert orphan[0]["items"][0]["code"] == "dl_orphan_tmp"
        assert data["groups"][-1]["orphan"] is True, "孤儿分组排在最后"


# ====================================================================== 7) 行值序列化
class TestValueOut:
    def test_datetime_not_converted(self):
        """源库给什么显示什么（**不做时区换算**，§5.3）。"""
        assert qsvc.value_out("datetime", datetime(2026, 12, 14, 23, 59, 59)) == "2026-12-14 23:59:59"
        assert qsvc.value_out("date", date(2026, 12, 14)) == "2026-12-14"

    def test_decimal_keeps_precision(self):
        assert qsvc.value_out("decimal", Decimal("0.1000")) == "0.1000"

    def test_bool_and_int(self):
        assert qsvc.value_out("bool", 1) is True
        assert qsvc.value_out("bool", "是") is True
        assert qsvc.value_out("int", "42") == 42
        assert qsvc.value_out("int", None) is None
