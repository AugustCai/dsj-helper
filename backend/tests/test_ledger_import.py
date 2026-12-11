"""台账导入适配器（`app/modules/ledger/import_adapter.py` + `import_service.py`）回归。

对应 docs/23 §3.3/§3.4/§5.3 与 docs/23a §4.4，全部用 `tests/_ledger_fixtures.py` 的 demo spec。

| 覆盖 | 断言要点 |
|---|---|
| 表头匹配 | 中文 / 英文 key / 带 `*` / 乱序 都能认；`主题*` 与 `主题` 等价 |
| 缺必填列 | **整份 422**（在 `open()` 抛，`missing` 给中文列名） |
| 超链接列 | 「关联任务名称」（`importable=False`）**显式忽略、不报错**（哪怕内容是公式） |
| 日期 | Excel datetime 单元格 / `2026-12-10` / `2026/12/10` / `20261010` / **带时分截断** |
| 数值 | `1,234` / `123.0` / `12.3万` / `5亿` / `1.2GB` |
| choice | 中文「紧急」与码值 `p1` 都接受，落库统一码值 |
| 失败原因 | 明确：「下发时间无法识别：xxx」「数据量无法识别：xxx」「级别只能是…」；**绝不静默当 0/置空** |
| 逐行独立 | 第 2 行坏、第 1/3 行照样入库；`parse_row` **绝不抛异常** |
| 关联保护 | 导入**绝不改关联任务**（docs/23 §7.12） |
| 示例行 | 模板自带示例行自动跳过（用户忘了删也不会落一条脏数据） |
| **G1 闭环** | 模板 → 填数据 → 导入 → 导出，一条 spec 打通 |

⚠️ 导入走 importer 的 `biz_type` 分派，本测试用 `adapter.open/iter_rows/parse_row` 直接驱动
（与 `importer/service._run_claimed` 的调用顺序逐字一致），并另有一条 `importer.run_one` 全链路用例。
"""
from __future__ import annotations

import io
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _ledger_fixtures import DEMO_SPEC, DemoLedger, DemoLedgerTask  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.core.permissions import CurrentUser  # noqa: E402
from app.core.timeutil import local_day_start_utc, now_utc  # noqa: E402
from app.modules.ledger import excel, import_service  # noqa: E402
from app.modules.ledger import service_base as svc  # noqa: E402
from app.modules.ledger.import_adapter import (  # noqa: E402
    SAMPLE_MARK,
    build_import_template,
    build_ledger_adapter,
)

BASE_URL = "http://ops.example.com"

#: 模板表头（可导入列；必填带 `*`）——导入用例的"标准表头"
H_HEADERS = ["主题*", "接收方", "下发时间*", "级别", "数据量", "是否启用", "文件目录", "备注"]


def _admin() -> CurrentUser:
    return CurrentUser(
        id=7,
        username="tester",
        display_name="测试用户",
        org_id=None,
        is_admin=True,
        roles=["admin"],
        permissions=set(),
        data_scope="ALL",
    )


def _xlsx(rows: list[list], *, headers: list | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(list(headers if headers is not None else H_HEADERS))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _good_row(**over) -> list:
    row = ["主题 A", "某市大数据中心", "2026-12-10", "紧急", 1234567, "是", "/data/a", "备注"]
    index = {h: i for i, h in enumerate(H_HEADERS)}
    for k, v in over.items():
        row[index[k]] = v
    return row


def _run(content: bytes, db=None, user=None, adapter=None) -> tuple[list[dict], dict]:
    """按 importer 的调用顺序驱动 adapter：open → iter_rows → parse_row。"""
    adapter = adapter or build_ledger_adapter(DEMO_SPEC)
    adapter.reset()
    stream = io.BytesIO(content)
    ws, col_index, wb = adapter.open(stream)
    results: list[dict] = []
    try:
        for row_no, raw in adapter.iter_rows(ws, col_index):
            res = adapter.parse_row(db, raw, col_index, user or _admin())
            res["row"] = row_no
            results.append(res)
        if db is not None:
            db.commit()
    finally:
        wb.close()
    return results, adapter.stats


@pytest.fixture()
def demo_db(db):
    from app.db.base import Base

    Base.metadata.create_all(db.get_bind(), tables=[DemoLedger.__table__, DemoLedgerTask.__table__])
    return db


def _all(db):
    from sqlalchemy import select

    return db.execute(select(DemoLedger).order_by(DemoLedger.id)).scalars().all()


# ====================================================================== 1. 表头匹配
class TestHeaderMatching:
    def test_chinese_template_header(self, db):
        results, _stats = _run(_xlsx([_good_row()]), db)
        assert results == [{"row": 2, "ok": True, "error": None}]

    def test_english_key_header(self, db):
        headers = ["subject", "receiver", "demo_at", "level", "volume", "enabled", "file_path", "remark"]
        results, _ = _run(_xlsx([_good_row()], headers=headers), db)
        assert results[0]["ok"], results
        assert _all(db)[0].subject == "主题 A"

    def test_star_optional(self, db):
        """`主题*` 与 `主题` 等价 —— 用户把模板表头里的 `*` 删掉照样能导。"""
        headers = ["主题", "接收方", "下发时间", "级别", "数据量", "是否启用", "文件目录", "备注"]
        results, _ = _run(_xlsx([_good_row()], headers=headers), db)
        assert results[0]["ok"], results

    def test_column_order_irrelevant(self, db):
        """**顺序无关**（docs/23 §5.3）：把列完全打乱后按新顺序填值，落库仍正确。"""
        headers = ["备注", "主题*", "数据量", "下发时间*", "级别", "接收方", "是否启用", "文件目录"]
        values = ["乱序备注", "顺序无关主题", 888, "2026-12-11", "一般", "接收方X", "否", "/data/z"]
        results, _ = _run(_xlsx([values], headers=headers), db)
        assert results[0]["ok"], results
        row = _all(db)[0]
        assert row.subject == "顺序无关主题"
        assert row.receiver == "接收方X"
        assert row.volume == 888
        assert row.level == "p2"
        assert row.remark == "乱序备注"

    def test_missing_required_column_422(self):
        """**缺任一必填列 → 整份 422**（在 open 抛，进不了队列）。"""
        headers = ["主题*", "接收方", "数据量"]  # 缺「下发时间」
        adapter = build_ledger_adapter(DEMO_SPEC)
        with pytest.raises(AppError) as ei:
            adapter.open(io.BytesIO(_xlsx([], headers=headers)))
        assert ei.value.status_code == 422
        assert ei.value.code == "VALIDATION_ERROR"
        assert "下发时间" in ei.value.message
        assert ei.value.detail["missing"] == ["下发时间"]

    def test_missing_all_required_columns(self):
        adapter = build_ledger_adapter(DEMO_SPEC)
        with pytest.raises(AppError) as ei:
            adapter.open(io.BytesIO(_xlsx([], headers=["随便", "乱写"])))
        assert ei.value.status_code == 422
        assert set(ei.value.detail["missing"]) == {"主题", "下发时间"}

    def test_unrecognized_header_with_no_columns(self):
        adapter = build_ledger_adapter(DEMO_SPEC)
        with pytest.raises(AppError) as ei:
            adapter.open(io.BytesIO(_xlsx([], headers=["A", "B", "C"])))
        assert ei.value.status_code == 422
        assert "表头无法识别" in ei.value.message or "缺少必填列" in ei.value.message

    def test_broken_file_gives_readable_422(self):
        adapter = build_ledger_adapter(DEMO_SPEC)
        with pytest.raises(AppError) as ei:
            adapter.open(io.BytesIO(b"not-an-xlsx"))
        assert ei.value.status_code == 422
        assert "导入文件" in ei.value.message

    def test_hyperlink_column_ignored_without_error(self, db):
        """**超链接列显式忽略、不报错**（`importable=False`，docs/23 §7.2）。

        导出过的文件直接再导入也不能报错 —— `data_only=True` 读出来是公式字符串。
        """
        headers = H_HEADERS + ["关联任务名称"]
        row = _good_row() + ['=HYPERLINK("http://x/#/task/1", "任务一")']
        results, _ = _run(_xlsx([row], headers=headers), db)
        assert results[0]["ok"], results
        assert _all(db)[0].subject == "主题 A"

    def test_extra_unknown_columns_ignored(self, db):
        headers = H_HEADERS + ["无关列1", "无关列2"]
        row = _good_row() + ["x", "y"]
        results, _ = _run(_xlsx([row], headers=headers), db)
        assert results[0]["ok"]

    def test_duplicate_column_takes_first(self, db):
        headers = ["主题*", "主题*", "下发时间*"]
        row = ["第一个", "第二个", "2026-12-10"]
        results, _ = _run(_xlsx([row], headers=headers), db)
        assert results[0]["ok"], results
        assert _all(db)[0].subject == "第一个"

    def test_blank_rows_skipped(self, db):
        content = _xlsx([_good_row(), [None] * len(H_HEADERS), _good_row(**{"主题*": "主题 B"}), []])
        results, _ = _run(content, db)
        assert [r["row"] for r in results] == [2, 4]  # 空行不算行号、不算失败
        assert sorted(r.subject for r in _all(db)) == ["主题 A", "主题 B"]

    def test_importable_false_column_not_in_template_or_lookup(self):
        adapter = build_ledger_adapter(DEMO_SPEC)
        assert "关联任务名称" not in adapter.header_titles()
        assert "tasks" not in adapter.column_aliases()
        assert "关联任务名称" not in adapter.column_aliases()


# ====================================================================== 2. 日期（docs/23 §3.4）
class TestDateParsing:
    @pytest.mark.parametrize(
        "raw,expect",
        [
            ("2026-12-10", date(2026, 12, 10)),
            ("2026/12/10", date(2026, 12, 10)),
            ("20261210", date(2026, 12, 10)),
            (datetime(2026, 12, 10, 15, 30), date(2026, 12, 10)),  # Excel 日期单元格带时分
            ("2026-12-10 15:30", date(2026, 12, 10)),  # 文本带时分 → 截断（不报错）
            ("2026-12-10T15:30:00", date(2026, 12, 10)),
            (date(2026, 12, 10), date(2026, 12, 10)),
        ],
    )
    def test_date_formats(self, db, raw, expect):
        results, _ = _run(_xlsx([_good_row(**{"下发时间*": raw})]), db)
        assert results[0]["ok"], results
        row = _all(db)[0]
        # 北京时间的当日 00:00 → 存 UTC 前一天 16:00（唯一时区落点）
        assert row.demo_at == local_day_start_utc(expect), f"{raw!r} → {row.demo_at}"

    def test_date_with_time_does_not_keep_minutes(self, db):
        _run(_xlsx([_good_row(**{"下发时间*": datetime(2026, 12, 10, 15, 30)})]), db)
        assert _all(db)[0].demo_at == local_day_start_utc(date(2026, 12, 10))
        assert _all(db)[0].demo_at.hour == 16  # UTC 16:00 == 北京 00:00

    def test_bad_date_fails_with_clear_reason(self, db):
        results, _ = _run(_xlsx([_good_row(**{"下发时间*": "下周"})]), db)
        assert results[0]["ok"] is False
        assert "下发时间" in results[0]["error"] and "无法识别" in results[0]["error"]
        assert "下周" in results[0]["error"]
        assert _all(db) == [], "失败行绝不能入库"

    def test_empty_required_date_fails(self, db):
        results, _ = _run(_xlsx([_good_row(**{"下发时间*": None})]), db)
        assert results[0]["ok"] is False
        assert "下发时间" in results[0]["error"]


# ====================================================================== 3. 数值（docs/23 §3.3）
class TestVolumeParsing:
    @pytest.mark.parametrize(
        "raw,expect",
        [
            ("1234567", 1234567),
            ("1,234,567", 1234567),
            ("1234567.0", 1234567),
            (1234567, 1234567),
            (1234567.0, 1234567),
            ("12.3万", 123000),
            ("12.3w", 123000),
            ("5 亿", 500000000),
            ("5亿", 500000000),
            ("1.2GB", 1229),  # 1228.8MB → 向上取整到整 MB
            ("1.2 G", 1229),
            ("800MB", 800),
            ("0", 0),
        ],
    )
    def test_volume_formats(self, db, raw, expect):
        results, _ = _run(_xlsx([_good_row(数据量=raw)]), db)
        assert results[0]["ok"], results
        assert _all(db)[0].volume == expect

    def test_volume_unit_hint(self):
        assert import_service.parse_volume_text("12.3万") == (123000, "wan")
        assert import_service.parse_volume_text("5亿") == (500000000, None)
        assert import_service.parse_volume_text("1.2GB") == (1229, "mb")
        assert import_service.parse_volume_text("800MB") == (800, "mb")
        assert import_service.parse_volume_text("1234567") == (1234567, None)

    @pytest.mark.parametrize("bad", ["很多", "abc", "12.3.4", "-5", "x1"])
    def test_bad_volume_fails_explicitly(self, db, bad):
        results, _ = _run(_xlsx([_good_row(数据量=bad)]), db)
        assert results[0]["ok"] is False, bad
        assert "数据量" in results[0]["error"] and "无法识别" in results[0]["error"], results
        assert _all(db) == []

    def test_volume_never_silently_zero(self, db):
        """**空 / 无法解析绝不当 0**：坏值 → 该行失败；空值 → NULL（不是 0）。"""
        results, _ = _run(_xlsx([_good_row(数据量="很多")]), db)
        assert results[0]["ok"] is False
        assert _all(db) == []
        _run(_xlsx([_good_row(数据量=None)]), db)
        assert _all(db)[0].volume is None, "空数据量必须是 NULL，不能是 0"


# ====================================================================== 4. choice / bool / 文本归一
class TestOtherKinds:
    @pytest.mark.parametrize("raw", ["紧急", "p1"])
    def test_choice_accepts_label_and_code(self, db, raw):
        results, _ = _run(_xlsx([_good_row(级别=raw)]), db)
        assert results[0]["ok"], results
        assert _all(db)[0].level == "p1", "落库必须统一成码值"

    def test_bad_choice_fails_with_allowed_values(self, db):
        results, _ = _run(_xlsx([_good_row(级别="特急")]), db)
        assert results[0]["ok"] is False
        assert "级别" in results[0]["error"] and "紧急" in results[0]["error"] and "特急" in results[0]["error"]

    @pytest.mark.parametrize("raw,expect", [("是", True), ("否", False), ("1", True), ("0", False), ("true", True)])
    def test_bool_variants(self, db, raw, expect):
        results, _ = _run(_xlsx([_good_row(是否启用=raw)]), db)
        assert results[0]["ok"], results
        assert bool(_all(db)[0].enabled) is expect

    def test_text_is_stripped(self, db):
        _run(_xlsx([_good_row(**{"主题*": "  有空格  "})]), db)
        assert _all(db)[0].subject == "有空格"

    def test_file_path_normalized(self, db):
        """`normalize='trailing_slash'`：多重斜杠折叠 + 补尾斜杠（与表单入口同一函数）。"""
        _run(_xlsx([_good_row(文件目录="//data//delivery/2026/12")]), db)
        assert _all(db)[0].file_path == "/data/delivery/2026/12/"

    def test_empty_non_required_is_null(self, db):
        _run(_xlsx([_good_row(备注=None, 接收方=None)]), db)
        row = _all(db)[0]
        assert row.remark is None and row.receiver is None

    def test_empty_required_subject_fails(self, db):
        results, _ = _run(_xlsx([_good_row(**{"主题*": "   "})]), db)
        assert results[0]["ok"] is False
        assert "主题" in results[0]["error"]


# ====================================================================== 5. 逐行独立 / 绝不抛异常 / 关联保护
class TestRowIsolation:
    def test_one_bad_row_does_not_block_others(self, db):
        rows = [
            _good_row(**{"主题*": "好 1"}),
            _good_row(**{"主题*": "坏行", "下发时间*": "下周"}),  # 第 3 行失败
            _good_row(**{"主题*": "好 2"}),
        ]
        results, stats = _run(_xlsx(rows), db)
        assert [r["ok"] for r in results] == [True, False, True]
        assert stats["failed"] == 1 and stats["created"] == 2
        assert sorted(r.subject for r in _all(db)) == ["好 1", "好 2"]

    def test_parse_row_never_raises(self, db):
        """**协议硬约束**：`parse_row` 必须返回 `{"ok": False}`，绝不能抛（抛了整份判失败）。"""
        adapter = build_ledger_adapter(DEMO_SPEC)
        ws, col_index, wb = adapter.open(io.BytesIO(_xlsx([_good_row()])))
        try:
            # 行元组比表头短、全是脏数据、甚至 db 为 None —— 一律返回 ok=False
            for row in [(), ("x",), tuple(["坏"] * 8)]:
                res = adapter.parse_row(db, row, col_index, _admin())
                assert set(res) == {"ok", "error"}
                assert res["ok"] is False and res["error"]
        finally:
            wb.close()

    def test_parse_row_with_none_db_returns_error(self):
        adapter = build_ledger_adapter(DEMO_SPEC)
        _ws, col_index, wb = adapter.open(io.BytesIO(_xlsx([_good_row()])))
        try:
            res = adapter.parse_row(None, tuple(_good_row()), col_index, _admin())
            assert res["ok"] is False and res["error"]
        finally:
            wb.close()

    def test_dedup_updates_existing_row(self, db):
        """同一 `(必填列..., 时间列)` → 更新，不重复插入（docs/23 §5.3「去重/更新」）。"""
        content = _xlsx(
            [
                _good_row(数据量=100),
                _good_row(数据量=200, 备注="第二次导入"),  # 同主题+同下发时间
            ]
        )
        results, stats = _run(content, db)
        assert all(r["ok"] for r in results), results
        rows = _all(db)
        assert len(rows) == 1, "同键应更新而不是新增"
        assert rows[0].volume == 200 and rows[0].remark == "第二次导入"
        assert stats == {"created": 1, "updated": 1, "failed": 0}

    def test_import_never_touches_task_links(self, db):
        """**导入绝不改关联任务**（docs/23 §7.12）：重新导一次不能把人工挂好的任务冲掉。"""
        from sqlalchemy import func, select

        # 先手工建一行并挂 2 个任务
        row = svc.create_row(db, DEMO_SPEC, {"subject": "主题 A", "demo_at": "2026-12-10"}, _admin())
        db.commit()
        db.add_all(
            [
                DemoLedgerTask(ledger_id=row.id, task_id=11, created_by=1, created_at=now_utc()),
                DemoLedgerTask(ledger_id=row.id, task_id=12, created_by=1, created_at=now_utc()),
            ]
        )
        db.commit()

        # 导入同一行（更新路径）+ 一条新行
        _run(_xlsx([_good_row(数据量=999), _good_row(**{"主题*": "新主题"})]), db)
        assert db.execute(select(func.count()).select_from(DemoLedgerTask)).scalar() == 2, "关联行被动了"
        updated = db.get(DemoLedger, row.id)
        assert updated.volume == 999  # 业务列更新了
        assert len(_all(db)) == 2

    def test_sample_row_skipped(self, db):
        """模板自带的示例行（`SAMPLE_MARK`）必须跳过，用户忘了删也不会落脏数据。"""
        headers = H_HEADERS
        content = _xlsx([_good_row(备注=f"{SAMPLE_MARK}示例行"), _good_row(**{"主题*": "真实行"})])
        results, _ = _run(content, db)
        assert len(results) == 1 and results[0]["ok"], results
        assert [r.subject for r in _all(db)] == ["真实行"]


# ====================================================================== 6. 模板
class TestTemplate:
    def test_template_headers_match_spec(self):
        wb = load_workbook(io.BytesIO(build_import_template(DEMO_SPEC)))
        ws = wb.worksheets[0]
        assert [c.value for c in ws[1]] == H_HEADERS
        assert "关联任务名称" not in [c.value for c in ws[1]]
        assert ws.freeze_panes == "A2"
        assert "填写说明" in wb.sheetnames

    def test_template_time_column_is_text_format(self):
        wb = load_workbook(io.BytesIO(build_import_template(DEMO_SPEC)))
        ws = wb.worksheets[0]
        time_col = [c.value for c in ws[1]].index("下发时间*") + 1
        from openpyxl.utils import get_column_letter

        assert ws.column_dimensions[get_column_letter(time_col)].number_format == "@"

    def test_sample_row_marked(self):
        wb = load_workbook(io.BytesIO(build_import_template(DEMO_SPEC)))
        ws = wb.worksheets[0]
        values = [c.value for c in ws[2]]
        assert any(isinstance(v, str) and v.startswith(SAMPLE_MARK) for v in values), values

    def test_template_is_importable_after_clearing_sample(self, db):
        """用模板文件本身导入：示例行自动跳过 → 0 行、不报错（用户先点导入再填数据的场景）。"""
        results, _ = _run(build_import_template(DEMO_SPEC), db)
        assert results == []
        assert _all(db) == []


# ====================================================================== 7. importer 全链路（biz_type 分派）
@pytest.fixture()
def registered():
    """把 demo adapter 注册进 importer 的 ADAPTERS，用完还原（不污染其它用例）。

    ⚠️ 三个模块级容器都要还原，且必须**整体替换**而不是 `update`：
    `register_adapter` 会同时改 `ADAPTERS` / `BIZ_ACTION` / `SUPPORTED_BIZ_TYPES`，
    只还原 `ADAPTERS` 会让后面的用例看到凭空多出来的 `ledger_demo`
    （`test_importer_adapters.TestRegistry::test_biz_action_map_matches` 曾因此按文件顺序随机失败）。
    """
    import app.modules.importer.adapters as imp_adapters

    before_adapters = dict(imp_adapters.ADAPTERS)
    before_action = dict(imp_adapters.BIZ_ACTION)
    before_supported = tuple(imp_adapters.SUPPORTED_BIZ_TYPES)
    adapter = build_ledger_adapter(DEMO_SPEC)
    imp_adapters.register_adapter(adapter)
    try:
        yield adapter
    finally:
        imp_adapters.ADAPTERS.clear()
        imp_adapters.ADAPTERS.update(before_adapters)
        imp_adapters.BIZ_ACTION.clear()
        imp_adapters.BIZ_ACTION.update(before_action)
        # SUPPORTED_BIZ_TYPES 是 tuple（不可变），`register_adapter` 用 `global` 重新绑定，
        # 这里必须同样重新绑定，不能原地切片赋值。
        imp_adapters.SUPPORTED_BIZ_TYPES = before_supported


class TestImporterIntegration:
    def test_run_one_full_pipeline(self, demo_db, registered):
        """走 `importer.run_one` 全链路：biz_type 分派 → 逐行解析 → 进度/失败明细。"""
        from app.modules.importer import service as imp

        user = _admin()
        content = _xlsx([_good_row(**{"主题*": "链路 A"}), _good_row(**{"主题*": "坏", "下发时间*": "下周"})])
        imp.create_job(demo_db, user, file_name="demo.xlsx", size=len(content), biz_type=DEMO_SPEC.code)
        demo_db.commit()
        stats = imp.run_one(demo_db, file_stream=io.BytesIO(content))
        assert stats is not None
        assert stats["status"] == "success", stats
        assert stats["success_rows"] == 1 and stats["failed_rows"] == 1
        assert [r.subject for r in _all(demo_db)] == ["链路 A"]

        # 失败明细可下载（importer.build_error_workbook，含 Excel 行号 + 原因）
        job = imp.get_job(demo_db, stats["job_id"], user)
        content_err, filename = imp.read_result_file(demo_db, job.id, user)
        assert job.result_file_key and filename.endswith(".xlsx")
        wb = load_workbook(io.BytesIO(content_err))
        text = " ".join(str(c.value) for row in wb.worksheets[0].iter_rows() for c in row)
        assert "下发时间" in text and "无法识别" in text

    def test_run_one_missing_required_column_fails_job(self, demo_db, registered):
        """缺必填列的文件即使绕过上传前置校验，也会被 `open()` 判整份失败（不会静默导 0 行）。"""
        from app.modules.importer import service as imp

        user = _admin()
        content = _xlsx([["只有主题", "2026-12-10"]], headers=["主题*", "备注"])
        imp.create_job(demo_db, user, file_name="bad.xlsx", size=len(content), biz_type=DEMO_SPEC.code)
        demo_db.commit()
        stats = imp.run_one(demo_db, file_stream=io.BytesIO(content))
        assert stats is not None and stats["status"] == "failed", stats
        job = imp.get_job(demo_db, stats["job_id"], user)
        assert "下发时间" in (job.error_msg or "")

    def test_action_code_is_import_code(self, registered):
        assert registered.action_code == "ledger_demo:import"
        assert registered.biz_type == "ledger_demo"
        from app.modules.importer.adapters import action_code_for

        assert action_code_for("ledger_demo") == "ledger_demo:import"

    def test_reset_clears_stats(self, demo_db, registered):
        _run(_xlsx([_good_row()]), demo_db, adapter=registered)
        assert registered.stats["created"] == 1
        registered.reset()
        assert registered.stats == {"created": 0, "updated": 0, "failed": 0}


# ====================================================================== 8. G1 闭环：模板 → 导入 → 导出
class TestG1Closure:
    def test_template_import_export_roundtrip(self, demo_db, monkeypatch):
        """**G1 闸门**：只写 spec + model 就能跑通「模板 → 填数据 → 导入 → 导出 → 校验单元格」。"""
        monkeypatch.setattr(settings, "APP_BASE_URL", BASE_URL, raising=False)

        # ① 模板（与导出同源的表头）
        wb = load_workbook(io.BytesIO(build_import_template(DEMO_SPEC)))
        ws = wb.active
        ws.delete_rows(2)  # 删示例行
        ws.append(["12-3", "某市大数据中心", datetime(2026, 12, 10, 15, 30), "紧急", "12.3万", "是", "/data/a", "0.001"])
        buf = io.BytesIO()
        wb.save(buf)

        # ② 导入
        results, _ = _run(buf.getvalue(), demo_db)
        assert results[0]["ok"], results
        row = _all(demo_db)[0]
        assert row.subject == "12-3"
        assert row.demo_at == local_day_start_utc(date(2026, 12, 10))
        assert row.volume == 123000
        assert row.level == "p1"

        # ③ 挂一个任务（模拟人工挂接），再导出
        #    ⚠️ `serialize_many` 会 join `task` / `task_category` 取任务名；SQLite 内存库默认建好了全部模型表
        #    （conftest.sqlite_engine 走 import_all_models + create_all），所以这里直接写任务行即可。
        from app.modules.task.models import Task, TaskCategory

        cat = demo_db.execute(select(TaskCategory).where(TaskCategory.code == "ops_demo")).scalars().first()
        if cat is None:
            cat = TaskCategory(code="ops_demo", name="数据下发", task_type="ops")
            demo_db.add(cat)
            demo_db.commit()
        task = Task(
            task_no="TSK-1032",
            title="订单明细下发",
            task_type="ops",
            category_id=cat.id,
            owner_id=1,
            status="processing",
            reporter_name="张三",
        )
        demo_db.add(task)
        demo_db.commit()
        demo_db.add(DemoLedgerTask(ledger_id=row.id, task_id=task.id, created_by=1, created_at=now_utc()))
        demo_db.commit()
        items = svc.serialize_many(demo_db, DEMO_SPEC, _all(demo_db))
        content = excel.export_rows(DEMO_SPEC, items, link_column="tasks")

        # ④ 逐格校验
        wb2 = load_workbook(io.BytesIO(content))
        ws2 = wb2.active
        header = [c.value for c in ws2[1]]
        cells = {header[i]: c for i, c in enumerate(ws2[2])}
        assert cells["主题"].value == "12-3" and cells["主题"].data_type == "s"
        assert cells["数据量"].value == 123000 and cells["数据量"].number_format == "0"
        assert cells["级别"].value == "紧急"
        assert cells["备注"].value == "0.001"
        day_cell = cells["下发时间"]
        assert (day_cell.value.date() if isinstance(day_cell.value, datetime) else day_cell.value) == date(2026, 12, 10)
        assert day_cell.number_format == "yyyy-mm-dd"
        assert cells["关联任务名称"].value == f'=HYPERLINK("{BASE_URL}/#/task/{task.id}", "订单明细下发")'

    def test_exported_file_reimport_is_error_free(self, demo_db, monkeypatch):
        """**导出文件可以直接再导入**（超链接列被忽略、日期是 date 对象、普通列是文本）。"""
        monkeypatch.setattr(settings, "APP_BASE_URL", BASE_URL, raising=False)
        _run(_xlsx([_good_row(**{"主题*": "回环 A"}), _good_row(**{"主题*": "回环 B"})]), demo_db)
        items = svc.serialize_many(demo_db, DEMO_SPEC, _all(demo_db))
        items[0]["tasks"] = [{"id": 1, "title": "任务甲", "task_no": "T1"}]
        exported = excel.export_rows(DEMO_SPEC, items, link_column="tasks")

        # 清库后回读：导出文件表头含「关联任务名称」与不带 `*` 的必填列，全都能认
        from sqlalchemy import delete

        demo_db.execute(delete(DemoLedger))
        demo_db.commit()
        results, _ = _run(exported, demo_db)
        assert all(r["ok"] for r in results), results
        assert sorted(r.subject for r in _all(demo_db)) == ["回环 A", "回环 B"]
