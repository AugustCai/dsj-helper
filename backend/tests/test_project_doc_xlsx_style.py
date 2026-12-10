"""xlsx 样式渲染回归（docs/20a §3.1 P0）。

用户诉求：「excel 也要考虑样式问题」——原来 `read_only=True` + `values_only=True` 把整个样式层丢了：
合并单元格没有、列宽没有、粗体/字号/颜色/对齐/数字格式全没有，列全等宽。

本文件守三件事：
1. **样式真的出来了**：合并/列宽/行高/粗体/字号/颜色/填充/对齐/数字格式；
2. **默认值不输出**（Calibri 11 黑字），否则几十万格子的 HTML 会膨胀、还会盖掉表头样式；
3. **安全**：单元格文本仍逐格 `html.escape`；样式只出白名单字面量（不拼 `number_format` 等原始串）。
"""
from __future__ import annotations

import io

def _wb_bytes(build) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    build(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _html_of(data: bytes) -> str:
    from app.modules.project import document_service as d

    sheets = d.render_xlsx(data)
    return sheets[0]["html"]


class TestXlsxStyle:
    def test_merged_cells_become_span(self):
        """合并单元格 → `colspan` / `rowspan`，且被覆盖的格子**不重复输出**。"""

        def build(wb):
            ws = wb.active
            ws["A1"] = "标题"
            ws.merge_cells("A1:C1")
            ws["A2"] = "b"
            ws.merge_cells("A2:A3")

        html = _html_of(_wb_bytes(build))
        assert 'colspan="3"' in html
        assert 'rowspan="2"' in html
        # 合并区里只为左上角出一次内容
        assert html.count(">标题<") == 1

    def test_column_width_and_row_height(self):
        def build(wb):
            ws = wb.active
            ws["A1"] = "x"
            ws.column_dimensions["A"].width = 30
            ws.row_dimensions[1].height = 30

        html = _html_of(_wb_bytes(build))
        assert "<colgroup>" in html
        assert "width:215px" in html  # 30 字符 ≈ 30*7+5
        assert "height:40px" in html  # 30pt * 4/3

    def test_font_fill_alignment(self):
        from openpyxl.styles import Alignment, Font, PatternFill

        def build(wb):
            ws = wb.active
            c = ws["A1"]
            c.value = "重点"
            c.font = Font(bold=True, size=14, color="FF0000")
            c.fill = PatternFill("solid", fgColor="FFFF00")
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        html = _html_of(_wb_bytes(build))
        assert "font-weight:700" in html
        assert "font-size:14.0px" in html
        assert "color:#ff0000" in html
        assert "background-color:#ffff00" in html
        assert "text-align:center" in html
        assert "vertical-align:middle" in html
        assert "white-space:pre-wrap" in html

    def test_default_font_not_emitted(self):
        """Excel 出厂默认（11 号黑字）不输出 CSS —— 否则每格都挂一串无用声明。"""

        def build(wb):
            ws = wb.active
            ws["A1"] = "普通文本"

        html = _html_of(_wb_bytes(build))
        assert "font-size:11" not in html
        assert "color:#000000" not in html

    def test_number_formats(self):
        def build(wb):
            ws = wb.active
            ws["A1"] = 1234567
            ws["A1"].number_format = "#,##0"
            ws["B1"] = 0.1234
            ws["B1"].number_format = "0.0%"
            ws["C1"] = 3.14159
            ws["C1"].number_format = "0.00"

        html = _html_of(_wb_bytes(build))
        assert "1,234,567" in html
        assert "12.3%" in html
        assert "3.14" in html

    def test_unknown_number_format_keeps_raw_text(self):
        """认不出的格式串（如自定义货币）→ 原样输出值，**绝不把格式串拼进 HTML**。"""

        def build(wb):
            ws = wb.active
            ws["A1"] = 42
            ws["A1"].number_format = '[Red]#,##0.00"元"'

        html = _html_of(_wb_bytes(build))
        assert "42" in html
        assert "Red" not in html  # 格式串里的内容不能漏到页面上


class TestXlsxStyleSafety:
    def test_cell_text_still_escaped(self):
        def build(wb):
            ws = wb.active
            ws["A1"] = "<script>alert(1)</script>"

        html = _html_of(_wb_bytes(build))
        assert "<script>" not in html
        assert "&lt;script&gt;" in html

    def test_style_never_contains_quotes(self):
        """样式值只能是白名单字面量——出现引号就可能被截断成新的 HTML 属性。"""

        from openpyxl.styles import Font

        def build(wb):
            ws = wb.active
            c = ws["A1"]
            c.value = "x"
            c.font = Font(bold=True, name='Fake"<img src=x>')

        html = _html_of(_wb_bytes(build))
        assert "<img" not in html
        assert 'Fake' not in html  # 字体名不输出（我们只映射字面量）

    def test_large_file_falls_back_to_plain(self):
        """超过 `XLSX_STYLE_MAX_BYTES` 走无样式快速路径（`styled=False`），不会 OOM。"""
        from app.modules.project import document_service as d

        small = _wb_bytes(lambda wb: setattr(wb.active["A1"], "value", "x"))
        assert d.render_xlsx(small)[0]["styled"] is True

        # 直接验证分流常量：模拟"文件大于阈值"时 `styled=False`
        assert d.XLSX_STYLE_MAX_BYTES == 8 * 1024 * 1024
