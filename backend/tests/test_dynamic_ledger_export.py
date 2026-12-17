"""动态台账 · 导出（docs/31 P2）：列顺序 / 文本化 / 行数上限 / SQL 单一来源。

**为什么要专门测 `number_format='@'`**：`12-3` 会被 Excel 当日期、`0.001` 变 `0`、
`/2026/12` 直接消失（项目踩过，docs/23 §7.4）。这类问题**只在 Excel 里才看得见**，
所以断言必须落在单元格属性上，而不是"导出没报错"。

**为什么要源码扫描 LIMIT**：列表与导出共用 `query_service._build_final_sql()`；
一旦有人为了"导出快一点"另写一条拼 `LIMIT` 的 SQL，页大小/导出行数上限就形同虚设。
此断言把"只有一个拼 LIMIT 的地方"变成可回归的约束。
"""
from __future__ import annotations

import io
import pathlib
from datetime import date, datetime
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from app.core.errors import AppError
from app.modules.ledger.spec import get_spec
from app.modules.ledger_dynamic import config_service as cfg
from app.modules.ledger_dynamic import export_service as xsvc
from app.modules.ledger_dynamic import query_service as qsvc
from app.modules.ledger_dynamic.models import LedgerDynamicCol

ROOT = pathlib.Path(__file__).resolve().parents[1]
QUERY_SRC = ROOT / "app" / "modules" / "ledger_dynamic" / "query_service.py"


def _col(alias: str, kind: str, *, sort: int = 0, exportable: bool = True, label: str | None = None) -> LedgerDynamicCol:
    return LedgerDynamicCol(
        alias=alias, label=label or alias, kind=kind, sort=sort, exportable=exportable, visible=True, sortable=False,
        filter_mode="none",
    )


def _book(content: bytes):
    return load_workbook(io.BytesIO(content)).active


# ====================================================================== 1) 列
class TestColumns:
    def test_order_follows_sort_not_id(self):
        cols = [_col("c", "str", sort=30), _col("a", "str", sort=10), _col("b", "str", sort=20)]
        assert [c.alias for c in xsvc.export_columns(cols)] == ["a", "b", "c"]

    def test_exportable_false_excluded(self):
        cols = [_col("a", "str", sort=1), _col("hidden", "str", sort=2, exportable=False)]
        assert [c.alias for c in xsvc.export_columns(cols)] == ["a"]

    def test_headers_are_chinese_labels(self):
        cols = [_col("a", "str", label="店铺"), _col("b", "int", label="金额")]
        ws = _book(xsvc.build_workbook("订单日报", cols, [{"a": "华为", "b": 1}]))
        assert [ws.cell(row=1, column=i).value for i in (1, 2)] == ["店铺", "金额"]
        assert ws.freeze_panes == "A2"


# ====================================================================== 2) 文本化 / 类型
class TestCellTypes:
    def test_str_forces_text_format(self):
        """`12-3` 必须保持文本（否则 Excel 会当日期）。"""
        col = _col("a", "str", label="批次")
        ws = _book(xsvc.build_workbook("t", [col], [{"a": "12-3"}]))
        cell = ws.cell(row=2, column=1)
        assert cell.value == "12-3"
        assert cell.number_format == "@"

    def test_bool_written_as_yes_no_text(self):
        col = _col("a", "bool", label="是否完成")
        ws = _book(xsvc.build_workbook("t", [col], [{"a": True}, {"a": "0"}]))
        assert ws.cell(row=2, column=1).value == "是"
        assert ws.cell(row=3, column=1).value == "否"
        assert ws.cell(row=2, column=1).number_format == "@"

    def test_int_is_numeric(self):
        col = _col("a", "int", label="金额")
        ws = _book(xsvc.build_workbook("t", [col], [{"a": 1234}]))
        cell = ws.cell(row=2, column=1)
        assert cell.value == 1234 and cell.number_format == "0"

    def test_decimal_is_numeric(self):
        col = _col("a", "decimal", label="比率")
        ws = _book(xsvc.build_workbook("t", [col], [{"a": Decimal("0.1000")}]))
        cell = ws.cell(row=2, column=1)
        assert abs(float(cell.value) - 0.1) < 1e-9
        assert cell.number_format == "General"

    def test_date_written_as_date_object(self):
        col = _col("a", "date", label="日期")
        ws = _book(xsvc.build_workbook("t", [col], [{"a": date(2026, 12, 14)}]))
        cell = ws.cell(row=2, column=1)
        assert cell.value.date() == date(2026, 12, 14)
        assert cell.number_format == "yyyy-mm-dd"

    def test_datetime_no_timezone_conversion(self):
        """**不做时区换算**（§5.3）：源库给 `23:59:59` 就写 `23:59:59`，不 +8 也不 -8。"""
        col = _col("a", "datetime", label="时间")
        ws = _book(xsvc.build_workbook("t", [col], [{"a": datetime(2026, 12, 14, 23, 59, 59)}]))
        cell = ws.cell(row=2, column=1)
        assert cell.value == datetime(2026, 12, 14, 23, 59, 59)
        assert cell.number_format == "yyyy-mm-dd hh:mm:ss"

    def test_none_becomes_empty(self):
        col = _col("a", "str", label="备注")
        ws = _book(xsvc.build_workbook("t", [col], [{"a": None}]))
        assert ws.cell(row=2, column=1).value in ("", None)

    def test_bad_value_kept_as_text(self):
        """值解析不出来时**留文本**，绝不静默置空（用户一眼看得出）。"""
        assert xsvc.cell_value(_col("a", "date"), "不是日期") == "不是日期"
        assert xsvc.cell_value(_col("a", "int"), "abc") == "abc"


# ====================================================================== 3) 文件名
class TestFilename:
    def test_stamp_and_sanitize(self):
        """`now` 按 **UTC** 解读（与 `filename_of` 默认 `now_utc()` 同口径），文件名用北京时间。"""
        name = xsvc.filename_of("订单/日报", now=datetime(2026, 12, 14, 5, 5))  # UTC 05:05 = 北京 13:05
        assert name == "订单日报_20261214_1305.xlsx"

    def test_empty_name_fallback(self):
        assert xsvc.filename_of("///").startswith("动态台账_")


# ====================================================================== 4) 行数上限
class TestRowLimit:
    @pytest.fixture()
    def fake_rows(self, monkeypatch):
        from tests.test_dynamic_ledger_query import FakeConn

        conn = FakeConn()
        conn.sqlite.executescript(
            "CREATE TABLE big (amount INTEGER);"
            + "".join(f"INSERT INTO big VALUES ({i});" for i in range(101))
        )
        monkeypatch.setattr(qsvc, "_open", lambda ds: (conn, "mysql", 30))
        return conn

    @pytest.fixture()
    def ds(self, db):
        from app.modules.datasource.models import Datasource

        row = Datasource(name="ds_exp", type="mysql", host="127.0.0.1", port=3306, enabled=True)
        db.add(row)
        db.flush()
        return row

    def _create(self, db, ds, max_rows: int):
        from app.modules.ledger_dynamic.schemas import DynamicDefCreateIn

        defn, cols = cfg.create_def(
            db,
            DynamicDefCreateIn(
                code="dl_big",
                name="大台账",
                host_ledger_code="ledger_delivery",
                ds_id=ds.id,
                sql_text="SELECT amount FROM big",
                max_rows=max_rows,
                columns=[{"alias": "amount", "label": "金额", "kind": "int", "sortable": True, "filter_mode": "exact"}],
            ),
            None,
        )
        db.flush()
        return defn, cols

    def test_export_capped_by_def_max_rows(self, db, ds, fake_rows):
        """`max_rows=100` 的台账导出最多 100 行（**不是** 10000）→ 超了 422，不静默截断。"""
        self._create(db, ds, max_rows=100)
        with pytest.raises(AppError) as ei:
            qsvc.export_data(db, host_spec=get_spec("ledger_delivery"), code="dl_big")
        assert ei.value.code == "DYNAMIC_LEDGER_EXPORT_TOO_LARGE"
        assert ei.value.status_code == 422
        assert ei.value.detail["limit"] == 100

    def test_export_uses_cap_plus_one(self, db, ds, fake_rows):
        """取数时多查 1 行，用来判断"是否超限"（与列表判续页同一手法）。"""
        self._create(db, ds, max_rows=50000)  # 生效上限 = min(50000, 10000) = 10000
        _defn, _cols, items, meta = qsvc.export_data(db, host_spec=get_spec("ledger_delivery"), code="dl_big")
        assert len(items) == 101
        assert meta["limit"] == 10000
        assert fake_rows.executed[0][1][-1] == 10001

    def test_export_respects_filters(self, db, ds, fake_rows):
        self._create(db, ds, max_rows=50000)
        _defn, _cols, items, _meta = qsvc.export_data(
            db, host_spec=get_spec("ledger_delivery"), code="dl_big", filters='{"amount":{"from":90}}'
        )
        assert [i["amount"] for i in items] == list(range(90, 101))

    # ------------------------------------------------------------ 导出选中（picked）
    def test_export_picked_only_selected_rows(self, db, ds, fake_rows):
        """导出选中：只返回 `picked` 指定的全局行号（0 起），按行号升序。"""
        self._create(db, ds, max_rows=50000)
        _defn, _cols, items, meta = qsvc.export_data(
            db, host_spec=get_spec("ledger_delivery"), code="dl_big", sort="amount", picked=[5, 0, 3]
        )
        assert [i["amount"] for i in items] == [0, 3, 5]
        assert meta["picked"] == [0, 3, 5]
        # LIMIT 收到 max(picked)+1（不是整表上限），否则大表上一次选 3 行也要扫 1 万行
        assert fake_rows.executed[0][1][-1] == 6

    def test_export_picked_respects_filters_and_sort(self, db, ds, fake_rows):
        """行号是「当前筛选 + 排序」结果里的序号，不是源表行号。"""
        self._create(db, ds, max_rows=50000)
        _defn, _cols, items, _meta = qsvc.export_data(
            db,
            host_spec=get_spec("ledger_delivery"),
            code="dl_big",
            sort="-amount",
            filters='{"amount":{"from":90}}',
            picked=[1, 3],
        )
        # 筛选后升序为 90..100，降序为 100..90 → 下标 1/3 = 99/97
        assert [i["amount"] for i in items] == [99, 97]

    def test_export_picked_stale_selection_422(self, db, ds, fake_rows):
        """选中的行号已不存在（数据变少）→ 422 明确报错，不静默导出残缺文件。"""
        self._create(db, ds, max_rows=50000)
        with pytest.raises(AppError) as ei:
            qsvc.export_data(
                db, host_spec=get_spec("ledger_delivery"), code="dl_big", sort="amount", picked=[0, 999]
            )
        assert ei.value.code == "DYNAMIC_LEDGER_SELECTION_STALE"
        assert ei.value.status_code == 422

    def test_export_picked_beyond_cap_422(self, db, ds, fake_rows):
        """行号超过导出上限 → 422（与整表导出超限同一个错误码）。"""
        self._create(db, ds, max_rows=100)
        with pytest.raises(AppError) as ei:
            qsvc.export_data(
                db, host_spec=get_spec("ledger_delivery"), code="dl_big", sort="amount", picked=[100]
            )
        assert ei.value.code == "DYNAMIC_LEDGER_EXPORT_TOO_LARGE"

    def test_parse_picked(self):
        assert qsvc.parse_picked(None) is None
        assert qsvc.parse_picked("") is None
        assert qsvc.parse_picked("3, 1,3") == [1, 3]
        with pytest.raises(AppError) as ei:
            qsvc.parse_picked("1,abc")
        assert ei.value.status_code == 422


# ====================================================================== 5) SQL 单一来源
class TestSingleSqlSource:
    def test_only_one_limit_in_query_service(self):
        """**代码里**只允许 `_build_final_sql()` 拼一次 LIMIT（文档示例不算，故锚 `sql +=`）。"""
        src = QUERY_SRC.read_text(encoding="utf-8")
        assert src.count('sql += " LIMIT %s"') == 1, "全模块只允许在 `_build_final_sql()` 里拼一次 LIMIT"
        assert src.count('sql += " OFFSET %s"') == 1

    def test_export_and_list_share_builder(self):
        """导出/列表/COUNT/试跑四条路径都必须走 `_build_final_sql`（源码层面锚住）。"""
        src = QUERY_SRC.read_text(encoding="utf-8")
        calls = src.count("= _build_final_sql(")
        assert calls == 4, (
            f"调用点数量变了（{calls}）：列表 / COUNT / 导出 / 试跑各 1 处；"
            "新增路径请复用，不要自己拼 SQL"
        )
