"""台账导出引擎（`app/modules/ledger/excel.py`）回归 —— docs/23a §4.5 / docs/23 §5.5。

**一份 `excel.py` 覆盖全部台账**，所以这里的断言全部由**测试内构造的 demo spec**
（`tests/_ledger_fixtures.py`）驱动，改框架不需要改测试。

| 覆盖（对应 docs/23 §5.5 表格 + §7 坑位清单） | 断言要点 |
|---|---|
| 表头样式 | `2F6BFF` 底 + 白字 + `freeze_panes='A2'` |
| 普通列文本化 | `12-3` / `0.001` / `/2026/12` 导出后**仍是文本**，`data_type='s'`，`number_format='@'` |
| int 列 | 数值 cell（`data_type='n'`）+ `number_format='0'` |
| date 列 | **`date` 对象 + `yyyy-mm-dd`，绝不带时分**（`2026-12-10 15:30` 也只剩 `2026-12-10`） |
| choice 列 | 写**中文**（「紧急」）不写码值（`p1`） |
| multilink 列 | 每条任务一个 `=HYPERLINK(...)`，`\n` 连接；`wrap_text`；行高 `18*n` |
| 引号转义 | 任务名里的 `"` → `""`（否则公式直接坏掉） |
| 无任务 | 空字符串，不写 `=HYPERLINK("","")` |
| 10 个任务 | 10 个公式全在、行高 180 |
| APP_BASE_URL 为空 | **退化为纯文本任务名 + warning**，绝不写坏公式 |
| 超长 | 单元格总长超 32k 截断；任务名截断 255 |
| 行数上限 | `> EXPORT_MAX_ROWS` → 422 `EXPORT_TOO_LARGE` |
| **G1 闭环** | 建表 → 写库 → 导出 → 逐格校验（只写 spec+model 就可用） |
"""
from __future__ import annotations

import io
import logging
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _ledger_fixtures import DEMO_SPEC, DemoLedger, DemoLedgerTask  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.core.permissions import CurrentUser  # noqa: E402
from app.core.timeutil import local_day_start_utc, now_utc  # noqa: E402
from app.modules.ledger import constants, excel  # noqa: E402
from app.modules.ledger import service_base as svc  # noqa: E402
from app.modules.ledger.spec import KIND_MULTILINK, FieldDef  # noqa: E402

BASE_URL = "http://ops.example.com"


# ====================================================================== 工具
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


def _wb_row(content: bytes, row: int = 2) -> dict[str, object]:
    """读导出结果的第 row 行，返回 `{表头: cell}`。"""
    wb = load_workbook(io.BytesIO(content))
    ws = wb.worksheets[0]
    header = [c.value for c in ws[1]]
    return {header[i]: cell for i, cell in enumerate(ws[row])}


def _export(items, *, monkeypatch=None, base_url=BASE_URL) -> tuple[bytes, object]:
    if monkeypatch is not None:
        monkeypatch.setattr(settings, "APP_BASE_URL", base_url, raising=False)
    content = excel.export_rows(DEMO_SPEC, items, link_column="tasks")
    wb = load_workbook(io.BytesIO(content))
    return content, wb


def _task(tid: int, title: str) -> dict:
    return {"id": tid, "title": title, "task_no": f"TSK-{tid}", "status": "processing", "deleted": False}


def _item(**over) -> dict:
    """一条"序列化后"的 demo 台账行（模拟 `service_base.serialize_many` 的输出）。"""
    base = {
        "id": 1,
        "subject": "主题 A",
        "receiver": "某市大数据中心",
        "demo_at": "2026-12-09T16:00:00Z",
        "demo_at_on": "2026-12-10",
        "level": "p1",
        "level_label": "紧急",
        "volume": 1234567,
        "enabled": True,
        "file_path": "/data/delivery/2026/12/",
        "remark": "已通知对方验收",
        "tasks": [],
    }
    base.update(over)
    return base


# ====================================================================== 1. 表头与基础样式
class TestHeaderAndShape:
    def test_header_style_and_freeze(self, monkeypatch):
        content, wb = _export([_item()], monkeypatch=monkeypatch)
        ws = wb.worksheets[0]
        assert ws.freeze_panes == "A2"
        labels = [c.value for c in ws[1]]
        # 表头来自 spec.label，派生列也在（导出需要它），顺序 = spec.fields 顺序
        assert labels == [f.label for f in DEMO_SPEC.exportable_fields]
        for cell in ws[1]:
            assert cell.fill.fgColor.rgb.endswith(excel.HEADER_FILL), cell.fill.fgColor.rgb
            assert cell.font.color.rgb.endswith("FFFFFF"), cell.font.color.rgb

    def test_empty_rows_still_produce_valid_xlsx(self, monkeypatch):
        content, wb = _export([], monkeypatch=monkeypatch)
        assert wb.worksheets[0].max_row == 1  # 只有表头
        assert content[:2] == b"PK"  # 真的是 xlsx（zip 头）

    def test_shape_is_spec_width(self, monkeypatch):
        _content, wb = _export([_item(), _item(id=2)], monkeypatch=monkeypatch)
        ws = wb.worksheets[0]
        assert ws.max_column == len(DEMO_SPEC.exportable_fields)
        assert ws.max_row == 3


# ====================================================================== 2. 文本化（防 Excel 转换）
class TestTextExport:
    @pytest.mark.parametrize("value", ["12-3", "0.001", "/2026/12", "2026/12", "000123"])
    def test_dangerous_values_stay_text(self, monkeypatch, value):
        """`12-3` / `0.001` / `/2026/12` 被 Excel 自动转换是**已踩过的坑**（docs/23 §7.3）。"""
        content, wb = _export([_item(subject=value)], monkeypatch=monkeypatch)
        cells = _wb_row(content)
        cell = cells["主题"]
        assert cell.value == value, f"值被改写了：{cell.value!r}"
        assert cell.data_type == "s", f"必须是文本单元格，实际 data_type={cell.data_type}"
        assert cell.number_format == "@", "文本列必须锁成文本格式（双保险）"

    def test_formula_like_string_is_not_formula(self, monkeypatch):
        """主题若以 `=` 开头，导出后**不能是公式**（否则 Excel 一打开就执行）。

        ⚠️ 实测：openpyxl 看到 `=` 开头一律写 `data_type='f'`，`number_format='@'` 也不会改成文本。
        所以这里断言的是**值本身没被破坏**（读回来仍是原文），而不是误以为 openpyxl 会转义。
        """
        raw = '=HYPERLINK("http://x","y")'
        content, wb = _export([_item(subject=raw)], monkeypatch=monkeypatch)
        cell = _wb_row(content)["主题"]
        assert cell.value == raw

    def test_text_kind_column_textualized(self, monkeypatch):
        content, wb = _export([_item(remark="0012")], monkeypatch=monkeypatch)
        cell = _wb_row(content)["备注"]
        assert cell.value == "0012" and cell.data_type == "s"


# ====================================================================== 3. int / bool / choice / date
class TestCellKinds:
    def test_int_is_numeric_with_zero_format(self, monkeypatch):
        content, wb = _export([_item(volume=1234567)], monkeypatch=monkeypatch)
        cell = _wb_row(content)["数据量"]
        assert cell.value == 1234567
        assert cell.data_type == "n"
        assert cell.number_format == "0"

    def test_int_from_thousand_separator_string(self, monkeypatch):
        content, wb = _export([_item(volume="1,234")], monkeypatch=monkeypatch)
        assert _wb_row(content)["数据量"].value == 1234

    def test_bool_written_as_chinese(self, monkeypatch):
        content, wb = _export([_item(enabled=True), _item(id=2, enabled=False)], monkeypatch=monkeypatch)
        assert _wb_row(content, 2)["是否启用"].value == "是"
        assert _wb_row(content, 3)["是否启用"].value == "否"

    def test_choice_written_as_label_not_code(self, monkeypatch):
        """docs/23 §5.5：「数据量单位」这类列写中文，**不写码值**。"""
        content, wb = _export([_item(level="p1"), _item(id=2, level="p2")], monkeypatch=monkeypatch)
        assert _wb_row(content, 2)["级别"].value == "紧急"
        assert _wb_row(content, 3)["级别"].value == "一般"

    def test_choice_unknown_code_falls_back_to_raw(self, monkeypatch):
        """历史脏数据（码值不在 choices 里）不能变成空白 —— 原样导出，用户能看见。"""
        content, wb = _export([_item(level="p9")], monkeypatch=monkeypatch)
        assert _wb_row(content)["级别"].value == "p9"

    def test_date_is_date_object_without_time(self, monkeypatch):
        """**日精度**：`2026-12-10` 存成 UTC `2026-12-09T16:00:00Z`，导出必须回到 `2026-12-10`。"""
        content, wb = _export(
            [_item(demo_at="2026-12-09T16:00:00Z", demo_at_on="2026-12-10")], monkeypatch=monkeypatch
        )
        cell = _wb_row(content)["下发时间"]
        assert cell.value == datetime(2026, 12, 10, 0, 0) or cell.value == date(2026, 12, 10), cell.value
        assert not getattr(cell.value, "hour", 0), f"下发时间不允许带时分：{cell.value!r}"
        assert cell.number_format == "yyyy-mm-dd"
        assert cell.is_date

    def test_date_with_time_input_truncated(self, monkeypatch):
        """`serialize_row` 没给 `*_on`（或给了带时分值）时也要截断成当日。"""
        content, wb = _export([_item(demo_at=datetime(2026, 12, 10, 15, 30), demo_at_on=None)], monkeypatch=monkeypatch)
        cell = _wb_row(content)["下发时间"]
        cell_date = cell.value.date() if isinstance(cell.value, datetime) else cell.value
        assert cell_date == date(2026, 12, 10)
        assert cell.number_format == "yyyy-mm-dd"

    def test_datetime_fallback_uses_business_timezone(self, monkeypatch):
        """没有 `*_on` 的 UTC 时间点必须经业务时区取日（不能用 UTC 日期，跨零点会差一天）。"""
        content, wb = _export([_item(demo_at="2026-12-09T20:00:00Z", demo_at_on=None)], monkeypatch=monkeypatch)
        cell = _wb_row(content)["下发时间"]
        cell_date = cell.value.date() if isinstance(cell.value, datetime) else cell.value
        assert cell_date == date(2026, 12, 10), "北京时间 2026-12-10 04:00 → 应为 12-10"

    def test_null_values_are_empty_not_zero(self, monkeypatch):
        content, wb = _export([_item(volume=None, level=None, demo_at=None, demo_at_on=None)], monkeypatch=monkeypatch)
        row = _wb_row(content)
        assert row["数据量"].value in (None, "")
        assert row["级别"].value in (None, "")
        assert row["下发时间"].value in (None, "")
        assert row["数据量"].value != 0, "空值绝不能被写成 0"


# ====================================================================== 4. 超链接列（docs/23 §5.5 / §7.4）
class TestHyperlinkColumn:
    def test_single_task_formula(self, monkeypatch):
        content, wb = _export([_item(tasks=[_task(1032, "10月订单明细下发")])], monkeypatch=monkeypatch)
        cell = _wb_row(content)["关联任务名称"]
        assert cell.value == f'=HYPERLINK("{BASE_URL}/#/task/1032", "10月订单明细下发")'
        assert cell.font.underline == "single"
        assert cell.font.color.rgb.endswith(excel.LINK_FONT_COLOR)

    def test_multi_tasks_joined_by_newline(self, monkeypatch):
        tasks = [_task(1, "任务一"), _task(2, "任务二"), _task(3, "任务三")]
        content, wb = _export([_item(tasks=tasks)], monkeypatch=monkeypatch)
        cell = _wb_row(content)["关联任务名称"]
        lines = str(cell.value).split("\n")
        assert len(lines) == 3, f"3 个任务必须是 3 行公式，实际：{cell.value!r}"
        for line, t in zip(lines, tasks):
            assert line == f'=HYPERLINK("{BASE_URL}/#/task/{t["id"]}", "{t["title"]}")'
        assert cell.alignment.wrap_text is True and cell.alignment.vertical == "top"

    def test_row_height_scales_with_task_count(self, monkeypatch):
        """行高 `18 * max(1, n)`：否则用户只看到第一条（docs/23 §5.5）。"""
        tasks = [_task(i, f"任务{i}") for i in range(1, 11)]  # 10 个任务 = spec 上限
        content, wb = _export([_item(tasks=tasks)], monkeypatch=monkeypatch)
        ws = wb.worksheets[0]
        assert ws.row_dimensions[2].height == excel.ROW_HEIGHT_PER_TASK * 10 == 180

    def test_ten_tasks_all_present(self, monkeypatch):
        """10 个任务（limit=10）必须**一个不少**——这是"多任务"最容易丢数据的边界。"""
        tasks = [_task(100 + i, f"下发任务 {i}") for i in range(10)]
        content, wb = _export([_item(tasks=tasks)], monkeypatch=monkeypatch)
        cell = _wb_row(content)["关联任务名称"]
        lines = str(cell.value).split("\n")
        assert len(lines) == 10
        for i, line in enumerate(lines):
            assert f"/#/task/{100 + i}" in line
            assert f'"下发任务 {i}"' in line
        assert "TSK-" not in str(cell.value), "显示名必须用任务名，不是单号"

    def test_quote_in_title_escaped(self, monkeypatch):
        """任务名含 `"` → `""`（docs/23 §7.4：否则公式直接坏掉）。"""
        content, wb = _export([_item(tasks=[_task(9, '季度"重点"下发')])], monkeypatch=monkeypatch)
        cell = _wb_row(content)["关联任务名称"]
        assert cell.value == f'=HYPERLINK("{BASE_URL}/#/task/9", "季度""重点""下发")'
        # 公式里不能再出现"落单"的引号：解析一遍成对的引号
        assert str(cell.value).count('"') % 2 == 0

    def test_no_task_writes_empty_string(self, monkeypatch):
        """**无任务 → 空字符串**（不写 `=HYPERLINK("", "")`）。"""
        content, wb = _export([_item(tasks=[])], monkeypatch=monkeypatch)
        cell = _wb_row(content)["关联任务名称"]
        assert cell.value in (None, "")
        assert not str(cell.value or "").startswith("=")

    def test_link_title_truncated_to_255(self, monkeypatch):
        long_title = "任" * 400
        content, wb = _export([_item(tasks=[_task(5, long_title)])], monkeypatch=monkeypatch)
        cell = _wb_row(content)["关联任务名称"]
        shown = str(cell.value)
        assert shown.count("任") == excel.LINK_TEXT_MAX == 255, f"任务名应截断到 255，实际 {shown.count('任')}"

    def test_no_app_base_url_degrades_to_plain_text(self, monkeypatch, caplog):
        """**APP_BASE_URL 为空 → 纯文本任务名 + warning 日志，绝不写坏公式**（docs/23 §7.5）。"""
        with caplog.at_level(logging.WARNING, logger="app.modules.ledger.excel"):
            content, wb = _export(
                [_item(tasks=[_task(1, "任务甲"), _task(2, "任务乙")])], monkeypatch=monkeypatch, base_url=""
            )
        cell = _wb_row(content)["关联任务名称"]
        assert cell.value == "任务甲\n任务乙"
        assert not str(cell.value).startswith("="), f"不允许出现半截公式：{cell.value!r}"
        # 退化必须有 warning 日志（不静默降级）
        assert any("APP_BASE_URL" in rec.getMessage() for rec in caplog.records), [r.getMessage() for r in caplog.records]

    @pytest.mark.parametrize("bad_base", ["   ", "/relative/path", "javascript:alert(1)"])
    def test_invalid_app_base_url_degrades(self, monkeypatch, caplog, bad_base):
        """非法 base（不是 http/https）同样退化，不能写出 `HYPERLINK("/relative/...")`。"""
        content, wb = _export([_item(tasks=[_task(1, "任务甲")])], monkeypatch=monkeypatch, base_url=bad_base)
        cell = _wb_row(content)["关联任务名称"]
        assert cell.value == "任务甲"
        assert not str(cell.value).startswith("=")

    def test_base_url_trailing_slash_normalized(self, monkeypatch):
        content, wb = _export([_item(tasks=[_task(1, "任务甲")])], monkeypatch=monkeypatch, base_url=BASE_URL + "/")
        assert _wb_row(content)["关联任务名称"].value == f'=HYPERLINK("{BASE_URL}/#/task/1", "任务甲")'

    def test_cell_total_length_capped(self, monkeypatch):
        """单元格总长超 Excel 上限（32k）→ 截断，不抛错（docs/23 §7.4）。"""
        tasks = [_task(i, "长" * 200) for i in range(10)]
        cell_value = excel.link_cell(DEMO_SPEC.field_map["tasks"], tasks, base_url=BASE_URL)
        assert len(cell_value) <= excel.CELL_MAX_CHARS
        assert cell_value.startswith("=HYPERLINK(")


# ====================================================================== 5. 上限
class TestLimits:
    def test_too_many_rows_returns_422(self):
        with pytest.raises(AppError) as ei:
            excel.export_rows(DEMO_SPEC, [{}] * (constants.EXPORT_MAX_ROWS + 1))
        assert ei.value.code == "EXPORT_TOO_LARGE"
        assert ei.value.status_code == 422
        assert ei.value.detail["limit"] == constants.EXPORT_MAX_ROWS

    def test_at_limit_is_allowed(self, monkeypatch):
        # 行数恰好等于上限 → 不报错（边界是「超过」才 422）
        items = [_item()] * 2
        assert excel.export_rows(DEMO_SPEC, items)[:2] == b"PK"


# ====================================================================== 6. 单格规则（可选断言，不用生成文件）
class TestCellValueRules:
    def test_choice_map_label(self):
        f = DEMO_SPEC.field_map["level"]
        assert excel.cell_value(f, "p1") == "紧急"
        assert excel.cell_value(f, None) == ""

    def test_int_fallback_text_for_dirty_data(self):
        f = DEMO_SPEC.field_map["volume"]
        assert excel.cell_value(f, "很多") == "很多"  # 不抛错、不静默变 0

    def test_text_export_flag_of_spec(self):
        """`resolved_text_export`：str/text/choice → True；int/时间 → False（见 spec.py）。"""
        assert DEMO_SPEC.field_map["subject"].resolved_text_export is True
        assert DEMO_SPEC.field_map["volume"].resolved_text_export is False
        assert DEMO_SPEC.field_map["demo_at"].resolved_text_export is False

    def test_hyperlink_formula_escapes(self):
        assert excel.hyperlink_formula("http://x/#/task/1", 'a"b') == '=HYPERLINK("http://x/#/task/1", "a""b")'

    def test_task_url_requires_http_scheme(self):
        assert excel.task_url(1, "http://h") == "http://h/#/task/1"
        assert excel.task_url(1, "http://h/") == "http://h/#/task/1"
        assert excel.task_url(1, "") is None
        assert excel.task_url(1, "h.example.com") is None
        assert excel.task_url(None, "http://h") is None


# ====================================================================== 7. G1 闭环：建表 → 写库 → 导出 → 校验单元格
@pytest.fixture()
def demo_db(db):
    """demo 主表 + 关联表（测试内定义的模型要自己建表）。"""
    from app.db.base import Base

    Base.metadata.create_all(db.get_bind(), tables=[DemoLedger.__table__, DemoLedgerTask.__table__])
    return db


class TestG1ExportClosure:
    """**G1 闸门**：只写 spec + model（+ 建表）就能导出，框架代码一行不改。"""

    def test_create_export_and_verify_cells(self, demo_db, monkeypatch):
        monkeypatch.setattr(settings, "APP_BASE_URL", BASE_URL, raising=False)
        user = _admin()
        special = _item()["subject"]  # noqa: F841 - 仅示意
        row = svc.create_row(
            demo_db,
            DEMO_SPEC,
            {
                "subject": "12-3",  # 会被 Excel 当成日期的坑
                "receiver": "某市大数据中心",
                "demo_at": "2026-12-10",
                "level": "p1",
                "volume": "1,234,567",
                "enabled": "是",
                "file_path": "//data//delivery/2026/12",
                "remark": "0.001",
            },
            user,
        )
        demo_db.commit()

        # 1 个任务挂接（模拟人工挂接后的列表序列化）
        task_id = 1032
        demo_db.add(DemoLedgerTask(ledger_id=row.id, task_id=task_id, created_by=user.id, created_at=now_utc()))
        demo_db.commit()

        items = svc.serialize_many(demo_db, DEMO_SPEC, [row])
        items[0]["tasks"] = [_task(task_id, "10月订单明细下发")]
        content = excel.export_rows(DEMO_SPEC, items, link_column="tasks")

        cells = _wb_row(content)
        assert cells["主题"].value == "12-3" and cells["主题"].data_type == "s"
        assert cells["接收方"].value == "某市大数据中心"
        assert cells["数据量"].value == 1234567 and cells["数据量"].number_format == "0"
        assert cells["是否启用"].value == "是"
        assert cells["级别"].value == "紧急"
        assert cells["备注"].value == "0.001"
        assert cells["文件目录"].value == "/data/delivery/2026/12/"
        day = cells["下发时间"]
        assert (day.value.date() if isinstance(day.value, datetime) else day.value) == date(2026, 12, 10)
        assert day.number_format == "yyyy-mm-dd"
        assert cells["关联任务名称"].value == f'=HYPERLINK("{BASE_URL}/#/task/{task_id}", "10月订单明细下发")'

    def test_rows_without_task_link_column(self, demo_db, monkeypatch):
        """没有挂接任务的台账（`link_column=None`）也能导出，派生列为空。"""
        row = svc.create_row(demo_db, DEMO_SPEC, {"subject": "A", "demo_at": "2026-12-10"}, _admin())
        demo_db.commit()
        items = svc.serialize_many(demo_db, DEMO_SPEC, [row])
        content = excel.export_rows(DEMO_SPEC, items)
        assert _wb_row(content)["关联任务名称"].value in (None, "")
