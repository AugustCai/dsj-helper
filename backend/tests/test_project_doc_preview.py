"""专项文档库 · 预览与边角回归（`render_html` / 文件类型字典 / worker 清理钩子）。

拆分自 `test_project_doc.py`：这里只放**纯函数级**的断言，不依赖 HTTP 层，
便于在同伴模块（app.main 路由表）并行改动时依然可独立验收。
"""
from __future__ import annotations

import io
import zipfile
from datetime import timedelta

import pytest

from app.modules.project import document_service as svc
from tests.test_access_catalog import _current, _make_user, seeded  # noqa: E402,F401

# ---------------------------------------------------------------- docx 构造（标准库，零依赖）
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

# 1x1 PNG（最小合法图片）
_PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000100ffff03000006000557bfabd400"
    "00000049454e44ae426082"
)


def _esc_xml(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _run(text: str = "", *, bold=False, italic=False, underline=False, image_rid: str = "") -> str:
    rpr = ""
    if bold:
        rpr += "<w:b/>"
    if italic:
        rpr += "<w:i/>"
    if underline:
        rpr += '<w:u w:val="single"/>'
    rpr = f"<w:rPr>{rpr}</w:rPr>" if rpr else ""
    body = f'<w:t xml:space="preserve">{_esc_xml(text)}</w:t>' if text else ""
    if image_rid:
        body += (
            "<w:drawing><wp:inline><a:graphic><a:graphicData>"
            f'<a:blip r:embed="{image_rid}"/>'
            "</a:graphicData></a:graphic></wp:inline></w:drawing>"
        )
    return f"<w:r>{rpr}{body}</w:r>"


def _p(*runs: str, style: str = "") -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}{''.join(runs)}</w:p>"


def _tbl(rows: list[list[str]], *, header_span: int = 0) -> str:
    """rows 为二维列表；header_span>0 时首格加 gridSpan（测合并）。"""
    out = ['<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr>']
    for ridx, row in enumerate(rows):
        out.append("<w:tr>")
        for cidx, cell in enumerate(row):
            tcpr = ""
            if ridx == 0 and cidx == 0 and header_span > 1:
                tcpr = f'<w:tcPr><w:gridSpan w:val="{header_span}"/></w:tcPr>'
            out.append(f"<w:tc>{tcpr}{_p(_run(cell))}</w:tc>")
        out.append("</w:tr>")
    out.append("</w:tbl>")
    return "".join(out)


def _docx(body_xml: str, *, images: dict[str, bytes] | None = None) -> bytes:
    """现造一个最小 docx（zip + OOXML）。images: {rId: 图片字节} → word/media/img1.png。"""
    images = images or {}
    # 映射：把传入的 rid 顺序对应到 media/imgN
    rid_targets = {rid: f"media/img{i + 1}.png" for i, rid in enumerate(images)}
    rels = "".join(
        f'<Relationship Id="{rid}" Type="{_R_NS}/image" Target="{tgt}"/>'
        for rid, tgt in rid_targets.items()
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}" xmlns:r="{_R_NS}" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PKG_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_R_NS}/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr("word/document.xml", document)
        zf.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PKG_REL_NS}">{rels}</Relationships>',
        )
        for rid, raw in images.items():
            zf.writestr(f"word/{rid_targets[rid]}", raw)
    return buf.getvalue()


def _xlsx(rows, headers=None, sheet="Sheet1") -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    if headers:
        ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestSafeCell:
    @pytest.mark.parametrize("raw,expect", [
        ("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
        ('"><img onerror=x>', "&quot;&gt;&lt;img onerror=x&gt;"),
        ("a & b", "a &amp; b"),
        ("正常中文 1.5%", "正常中文 1.5%"),
    ])
    def test_escape(self, raw, expect):
        assert svc._safe_cell(raw) == expect

    def test_none_is_empty(self):
        assert svc._safe_cell(None) == ""

    def test_datetime_formatted(self):
        from datetime import datetime

        assert svc._safe_cell(datetime(2026, 12, 9)) == "2026-12-09"
        assert svc._safe_cell(datetime(2026, 12, 9, 8, 30)) == "2026-12-09 08:30:00"


class TestRenderEdge:
    def test_col_limit_truncated(self):
        rows = [[f"c{i}" for i in range(150)]]
        data = _xlsx(rows)
        sheets = svc.render_xlsx(data)
        assert sheets[0]["truncated"] is True
        assert sheets[0]["html"].count("<td>") == svc.RENDER_MAX_COLS

    def test_multiple_sheets(self):
        from openpyxl import Workbook

        wb = Workbook()
        wb.active.title = "第一表"
        wb.active.append(["a"])
        wb.create_sheet("第二表").append(["b"])
        buf = io.BytesIO()
        wb.save(buf)
        sheets = svc.render_xlsx(buf.getvalue())
        assert [s["name"] for s in sheets] == ["第一表", "第二表"]
        assert all("<table" in s["html"] for s in sheets)

    def test_broken_xlsx_raises(self):
        from app.core.errors import AppError

        with pytest.raises(AppError) as ei:
            svc.render_xlsx(b"not a zip at all")
        assert ei.value.code == "RENDER_FAILED"

    def test_csv_truncated(self, monkeypatch):
        monkeypatch.setattr(svc, "CSV_MAX_ROWS", 3)
        data = "\n".join(f"r{i},v{i}" for i in range(10)).encode()
        sheets = svc.render_csv(data)
        assert sheets[0]["truncated"] is True
        assert sheets[0]["html"].count("<tr>") == 3

    def test_csv_gbk(self):
        data = "名称,数量\n中文,1\n".encode("gb18030")
        sheets = svc.render_csv(data)
        assert "中文" in sheets[0]["html"]
        assert "gb18030" in sheets[0]["name"]

    def test_html_preview_toggle_in_payload(self, monkeypatch):
        from app.modules.project import document_service as ds

        assert "html" not in ds.doc_kinds_payload()["kinds"]["preview"]
        assert "html" in ds.doc_kinds_payload(html_preview=True)["kinds"]["preview"]

    def test_render_dict_covers_office(self):
        render = svc.doc_kinds_payload()["render"]
        # docx 改走服务端渲染（原 `client_mammoth` 前端从未接入 mammoth → 等于没人处理）
        assert render["docx"] == "server_html"
        # ⚠️ 2026-12-11（docs/20a P2）：pptx 改为 `client_pptx`（前端 pptx-preview 渲染），
        # 不再是 `none`；ODF 三个容器仍没有渲染路线，保持 `none`。
        assert render["pptx"] == "client_pptx"
        for ext in ("odt", "ods", "odp"):
            assert render[ext] == "none"
        assert render["xlsx"] == "server_html" and render["csv"] == "server_html"


class TestRenderDocx:
    """docx → HTML（零依赖 OOXML 解析）。"""

    def test_heading_bold_table(self):
        """① 标题/加粗/表格 → <h1>/<strong>/<table>。"""
        body = (
            _p(_run("专项报告"), style="Heading1")
            + _p(_run("这是"), _run("加粗重点", bold=True))
            + _tbl([["名称", "数量"], ["资源A", "12"]])
        )
        out = svc.render_docx(_docx(body))
        html = out["html"]
        assert "<h1>专项报告</h1>" in html
        assert "<strong>加粗重点</strong>" in html
        assert "<table" in html and "<thead>" in html and "<th>" in html
        assert "资源A" in html and "12" in html
        assert out["truncated"] is False

    def test_italic_underline(self):
        html = svc.render_docx(_docx(_p(_run("斜", italic=True), _run("下划", underline=True))))["html"]
        assert "<em>斜</em>" in html
        assert "<u>下划</u>" in html

    def test_heading_styles_variants(self):
        """中文 Word 的样式 id 可能是 `1`/`标题 2`，要宽松匹配。"""
        body = _p(_run("甲"), style="1") + _p(_run("乙"), style="标题 2") + _p(_run("丙"), style="Heading 3")
        html = svc.render_docx(_docx(body))["html"]
        assert "<h1>甲</h1>" in html and "<h2>乙</h2>" in html and "<h3>丙</h3>" in html

    def test_lists(self):
        body = (
            _p(_run("项一"), style="List Bullet")
            + _p(_run("项二"), style="List Bullet")
            + _p(_run("编号一"), style="List Number")
        )
        html = svc.render_docx(_docx(body))["html"]
        assert "<ul>" in html and html.count("<li>") >= 2
        assert "<ol>" in html

    def test_image_base64_inline(self):
        body = _p(_run("前"), _run(image_rid="imgA"))
        html = svc.render_docx(_docx(body, images={"imgA": _PNG_1PX}))["html"]
        assert 'src="data:image/png;base64,' in html
        assert "<img" in html

    def test_image_over_single_limit_skipped(self, monkeypatch):
        """单图超 5MB → 跳过该图 + 末尾提示（响应不能被撑爆）。"""
        monkeypatch.setattr(svc, "DOCX_MAX_IMAGE_BYTES", 100)
        body = _p(_run(image_rid="imgA"))
        out = svc.render_docx(_docx(body, images={"imgA": _PNG_1PX * 10}))
        assert "base64" not in out["html"]
        assert "以下图片未在线预览" in out["html"]

    def test_image_total_limit_skipped(self, monkeypatch):
        """总量超上限 → 后续图片跳过。"""
        monkeypatch.setattr(svc, "DOCX_MAX_IMAGE_TOTAL_BYTES", len(_PNG_1PX) + 1)
        body = _p(_run(image_rid="imgA"), _run(image_rid="imgB"))
        html = svc.render_docx(_docx(body, images={"imgA": _PNG_1PX, "imgB": _PNG_1PX}))["html"]
        assert html.count("<img") == 1
        assert "以下图片未在线预览" in html

    def test_xss_script_escaped(self):
        """② 注入 <script> 必须被转义（不可执行）。"""
        html = svc.render_docx(_docx(_p(_run("<script>alert(1)</script>"))))["html"]
        assert "&lt;script&gt;" in html
        assert "<script>" not in html

    def test_xss_attribute_and_javascript_href(self):
        """属性注入 / javascript: 链接：不输出任何 href、on* 属性。

        注意断言口径：`onerror` 文字本身可以**作为纯文本**出现（已转义成 `&lt;img ...&gt;`，
        浏览器不会当标签解析）。真正要保证的是**没有任何可执行的标签/属性被拼出来**。
        """
        body = (
            _p(_run('"><img src=x onerror=alert(1)>'))
            + '<w:p><w:hyperlink r:id="rL1">' + _run("点我") + "</w:hyperlink></w:p>"
        )
        html = svc.render_docx(_docx(body))["html"]
        low = html.lower()
        # 不能出现未转义的 img 标签（注入的 <img> 必须在文本里被转义掉）
        assert "<img src=x" not in low
        assert "&lt;img src=x onerror=alert(1)&gt;" in html
        # 全局：不出现 <script>/<style>/<a href>/on*= 属性
        assert "<script" not in low and "<style" not in low
        assert "<a " not in low and 'href="javascript' not in low
        assert not __import__("re").search(r"<[^>]*\son[a-z]+\s*=", low)   # 任何标签上的 on* 属性
        assert "点我" in html

    def test_table_gridspan(self):
        body = _tbl([["合并", "x"], ["a", "b"]], header_span=2)
        html = svc.render_docx(_docx(body))["html"]
        assert 'colspan="2"' in html

    def test_vmerge_continue_skipped(self):
        """vMerge 延续格跳过、不报错。"""
        body = (
            "<w:tbl><w:tr><w:tc>" + _p(_run("A")) + "</w:tc><w:tc>" + _p(_run("B")) + "</w:tc></w:tr>"
            '<w:tr><w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr>' + _p(_run("跨")) + "</w:tc>"
            '<w:tc><w:tcPr><w:vMerge/></w:tcPr>' + _p(_run("被合并")) + "</w:tc></w:tr></w:tbl>"
        )
        html = svc.render_docx(_docx(body))["html"]
        assert "跨" in html
        assert "被合并" not in html   # 延续格内容不重复输出

    def test_truncated_blocks(self, monkeypatch):
        """段落 >上限 → truncated=true + 提示。"""
        monkeypatch.setattr(svc, "DOCX_MAX_BLOCKS", 3)
        body = "".join(_p(_run(f"段落{i}")) for i in range(10))
        out = svc.render_docx(_docx(body))
        assert out["truncated"] is True
        assert "仅预览前 3 个段落" in out["html"]

    def test_empty_paragraph_keeps_spacing(self):
        html = svc.render_docx(_docx(_p(_run("上")) + _p() + _p(_run("下"))))["html"]
        assert "dsj-docx-empty" in html

    def test_broken_bytes_raises_apperror(self):
        """③ 损坏 docx → AppError（由 render_html 转 supported=false，不 500）。"""
        from app.core.errors import AppError

        with pytest.raises(AppError) as ei:
            svc.render_docx(b"this is definitely not a zip file")
        assert ei.value.code == "RENDER_FAILED"

    def test_zip_without_document_xml_raises(self):
        from app.core.errors import AppError

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("hello.txt", "x")
        with pytest.raises(AppError) as ei:
            svc.render_docx(buf.getvalue())
        assert ei.value.code == "RENDER_FAILED"

    def test_malformed_xml_raises(self):
        from app.core.errors import AppError

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", "<w:document><not closed")
        with pytest.raises(AppError) as ei:
            svc.render_docx(buf.getvalue())
        assert ei.value.code == "RENDER_FAILED"


class TestRenderHtmlDispatch:
    """`render_html()` 按扩展名分派 + 服务端整条链路（含 docx 降级不 500）。"""

    @pytest.fixture()
    def ctx(self, db, seeded):
        from app.core.timeutil import now_utc
        from app.modules.project.models import Project, ProjectMember

        owner = _make_user(db, "docx_owner", "operator")
        cols = {c.name for c in Project.__table__.columns}
        kw = {"code": "DX-1", "name": "docx 专项", "owner_id": owner.id, "created_by": owner.id}
        if "status" in cols:
            kw["status"] = "active"
        if "duration_type" in cols:
            kw["duration_type"] = "ongoing"
        p = Project(**kw)
        db.add(p)
        db.flush()
        mc = {c.name for c in ProjectMember.__table__.columns}
        m = {"project_id": p.id, "user_id": owner.id, "role": "owner"}
        if "status" in mc:
            m["status"] = "active"
        if "joined_at" in mc:
            m["joined_at"] = now_utc()
        db.add(ProjectMember(**m))
        db.flush()
        return {"db": db, "pid": p.id, "user": _current(db, owner)}

    def _upload(self, ctx, name, data):
        out = svc.upload_document(ctx["db"], ctx["pid"], ctx["user"], fp=io.BytesIO(data), filename=name, mime=None)
        ctx["db"].flush()
        return out

    def test_docx_render_html_supported(self, ctx):
        body = _p(_run("专项报告"), style="Heading1") + _p(_run("重点", bold=True)) + _tbl([["K", "V"], ["a", "1"]])
        d = self._upload(ctx, "报告.docx", _docx(body))
        out = svc.render_html(ctx["db"], d["id"], ctx["user"])
        assert out["supported"] is True
        assert out["render"] == "server_html"
        assert len(out["sheets"]) == 1 and out["sheets"][0]["name"] == "正文"
        html = out["sheets"][0]["html"]
        assert "<h1>" in html and "<strong>" in html and "<table" in html
        assert out["sheets"][0]["truncated"] is False

    def test_docx_xss_via_service(self, ctx):
        d = self._upload(ctx, "注入.docx", _docx(_p(_run("<script>alert(1)</script>"))))
        out = svc.render_html(ctx["db"], d["id"], ctx["user"])
        html = out["sheets"][0]["html"]
        assert "&lt;script&gt;" in html
        assert "<script>" not in html

    def test_broken_docx_not_500(self, ctx):
        """③ 损坏 docx → supported=false + message，**不抛异常**。"""
        d = self._upload(ctx, "坏.docx", b"PK\x03\x04 not really a docx")
        out = svc.render_html(ctx["db"], d["id"], ctx["user"])
        assert out["supported"] is False
        assert out["reason"] == "RENDER_FAILED"
        assert out["message"]
        assert out["sheets"] == []

    def test_doc_legacy_still_unsupported(self, ctx):
        """④ 老 .doc 仍只下载。"""
        d = self._upload(ctx, "老格式.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 binary")
        out = svc.render_html(ctx["db"], d["id"], ctx["user"])
        assert out["supported"] is False
        assert out["reason"] == "TYPE_NOT_SUPPORTED"
        assert "下载" in out["message"]

    def test_xlsx_still_works(self, ctx):
        """xlsx 链路未被改坏。"""
        d = self._upload(ctx, "表.xlsx", _xlsx([["甲", "乙"], ["1", "2"]]))
        out = svc.render_html(ctx["db"], d["id"], ctx["user"])
        assert out["supported"] is True
        assert "<table" in out["sheets"][0]["html"]
        assert out["limits"]["max_rows"] == svc.RENDER_MAX_ROWS

    def test_docx_too_large_degrades(self, ctx, monkeypatch):
        monkeypatch.setattr(svc, "MAX_DOC_PREVIEW_BYTES", 10)
        d = self._upload(ctx, "大.docx", _docx(_p(_run("内容" * 100))))
        out = svc.render_html(ctx["db"], d["id"], ctx["user"])
        assert out["supported"] is False
        assert out["reason"] == "TOO_LARGE"


class TestWorkerJobs:
    @pytest.fixture()
    def ctx(self, db, seeded):
        from app.core.timeutil import now_utc
        from app.modules.project.models import Project, ProjectMember

        owner = _make_user(db, "wk_owner", "operator")
        cols = {c.name for c in Project.__table__.columns}
        kw = {"code": "WK-1", "name": "worker 专项", "owner_id": owner.id, "created_by": owner.id}
        if "status" in cols:
            kw["status"] = "active"
        if "duration_type" in cols:
            kw["duration_type"] = "ongoing"
        p = Project(**kw)
        db.add(p)
        db.flush()
        mc = {c.name for c in ProjectMember.__table__.columns}
        m = {"project_id": p.id, "user_id": owner.id, "role": "owner"}
        if "status" in mc:
            m["status"] = "active"
        if "joined_at" in mc:
            m["joined_at"] = now_utc()
        db.add(ProjectMember(**m))
        db.flush()
        return {"db": db, "pid": p.id, "user": _current(db, owner)}

    def _upload(self, ctx, name, data):
        out = svc.upload_document(ctx["db"], ctx["pid"], ctx["user"], fp=io.BytesIO(data), filename=name, mime=None)
        ctx["db"].flush()
        return out

    def test_purge_trash_injected_now(self, ctx):
        """**`purge_trash(now=)` 必须可注入时间**（worker 单测要能构造过期/未过期）。"""
        from app.core.timeutil import now_utc
        from app.modules.project.document_models import ProjectDocument

        d1 = self._upload(ctx, "过期.md", b"x")
        d2 = self._upload(ctx, "未过期.md", b"y")
        svc.trash_document(ctx["db"], d1["id"], ctx["user"])
        svc.trash_document(ctx["db"], d2["id"], ctx["user"])
        row = ctx["db"].get(ProjectDocument, d1["id"])
        row.trash_expire_at = now_utc() - timedelta(hours=1)
        ctx["db"].flush()
        # 注入"当前时间"——不会删除未过期那条
        out = svc.purge_trash(ctx["db"], now=now_utc())
        ctx["db"].flush()
        assert out["docs"] == 1
        assert ctx["db"].get(ProjectDocument, d1["id"]) is None
        assert ctx["db"].get(ProjectDocument, d2["id"]) is not None
        # 未来时间点 → 另一条也过期了
        out2 = svc.purge_trash(ctx["db"], now=now_utc() + timedelta(days=31))
        ctx["db"].flush()
        assert out2["docs"] == 1
        assert ctx["db"].get(ProjectDocument, d2["id"]) is None

    def test_purge_trash_only_expired_false(self, ctx):
        from app.modules.project.document_models import ProjectDocument

        d = self._upload(ctx, "a.md", b"x")
        svc.trash_document(ctx["db"], d["id"], ctx["user"])
        out = svc.purge_trash(ctx["db"], only_expired=False)
        ctx["db"].flush()
        assert out["docs"] == 1
        assert ctx["db"].get(ProjectDocument, d["id"]) is None

    def test_trim_all_versions_returns_int(self, ctx):
        d = self._upload(ctx, "v.md", b"0\n")
        for i in range(1, 8):
            g = svc.get_text(ctx["db"], d["id"], ctx["user"])
            svc.save_text(ctx["db"], d["id"], ctx["user"], text="\n".join(str(j) for j in range(i + 1)) + "\n",
                          base_version=g["version"])
        out = svc.trim_all_versions(ctx["db"], keep=3)
        assert isinstance(out, int) and out == 5
        _, total = svc.list_versions(ctx["db"], d["id"], ctx["user"])
        assert total == 3
