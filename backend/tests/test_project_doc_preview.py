"""专项文档库 · 预览与边角回归（`render_html` / 文件类型字典 / worker 清理钩子）。

拆分自 `test_project_doc.py`：这里只放**纯函数级**的断言，不依赖 HTTP 层，
便于在同伴模块（app.main 路由表）并行改动时依然可独立验收。
"""
from __future__ import annotations

import io
from datetime import timedelta

import pytest

from app.modules.project import document_service as svc
from tests.test_access_catalog import _current, _make_user, seeded  # noqa: E402,F401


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
        assert render["docx"] == "client_mammoth"
        for ext in ("pptx", "odt", "ods", "odp"):
            assert render[ext] == "none"
        assert render["xlsx"] == "server_html" and render["csv"] == "server_html"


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
