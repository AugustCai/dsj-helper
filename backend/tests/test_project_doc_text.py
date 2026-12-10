"""专项文档库 · **纯 service 层**回归测试（不经过 FastAPI app）。

拆出来的原因：`document_service` 是本模块的业务核心（类型判定 / 编码 / 换行 / 版本 / 锁 /
文件夹 / 回收站 / xlsx 转义），这些全部可以脱离 HTTP 层验证。`test_project_doc.py` 走 TestClient
覆盖路由与鉴权；本文件保证**有人并行改动 app.main 的模块导致 import 失败时**，业务层仍可独立验收。

约定：全部走真实 SQLite 会话（`db` fixture）+ 真实本地存储（`STORAGE_LOCAL_DIR`）。
"""
from __future__ import annotations

import io
from datetime import timedelta

import pytest

from app.modules.project import document_service as svc
from tests.test_access_catalog import _current, _make_user, seeded  # noqa: E402,F401


# ====================================================================== 夹具
@pytest.fixture()
def ctx(db, seeded):
    """专项 + 负责人 + 普通成员 + 非成员（含 `CurrentUser`）。"""
    from app.core.timeutil import now_utc
    from app.modules.project.models import Project, ProjectMember

    owner = _make_user(db, "svc_owner", "operator")
    member = _make_user(db, "svc_member", "operator")
    outsider = _make_user(db, "svc_outsider", "operator")
    cols = {c.name for c in Project.__table__.columns}
    kwargs = {"code": "SVC-001", "name": "服务层专项", "owner_id": owner.id, "created_by": owner.id}
    if "status" in cols:
        kwargs["status"] = "active"
    if "duration_type" in cols:
        kwargs["duration_type"] = "ongoing"
    p = Project(**kwargs)
    db.add(p)
    db.flush()
    mcols = {c.name for c in ProjectMember.__table__.columns}
    for uid, role in ((owner.id, "owner"), (member.id, "member")):
        mk = {"project_id": p.id, "user_id": uid, "role": role}
        if "status" in mcols:
            mk["status"] = "active"
        if "joined_at" in mcols:
            mk["joined_at"] = now_utc()
        db.add(ProjectMember(**mk))
    db.flush()
    return {
        "db": db,
        "pid": p.id,
        "owner": _current(db, owner),
        "member": _current(db, member),
        "outsider": _current(db, outsider),
    }


def _up(ctx, name: str, data: bytes, **kw) -> dict:
    out = svc.upload_document(
        ctx["db"], ctx["pid"], ctx["member"], fp=io.BytesIO(data), filename=name, mime=None, **kw
    )
    ctx["db"].flush()
    return out


def _raw(ctx, doc_id: int) -> bytes:
    from app.modules.project.document_models import ProjectDocument

    ctx["db"].flush()
    doc = ctx["db"].get(ProjectDocument, doc_id)
    return svc.get_store().get(doc.object_key)[0]


# ====================================================================== 类型判定
class TestKind:
    def test_order_and_last_segment(self):
        assert svc.classify("a.tar.gz") == ("gz", "binary")
        assert svc.classify("a.md") == ("md", "editable")
        assert svc.classify("a.XLSX") == ("xlsx", "preview")

    @pytest.mark.parametrize("name", ["a.docm", "a.xlsm", "a.pptm", "a.dotm", "a.xltm", "a.potm"])
    def test_macro_always_binary(self, name):
        assert svc.classify(name)[1] == "binary"

    # ⚠️ `pptx` 已于 2026-12-11 移出（docs/20a P2：前端 `PptxViewer.vue` 能预览），
    # 只有 ODF 容器仍归 `binary`（没有可用渲染路线）。
    @pytest.mark.parametrize("name", ["a.odt", "a.ods", "a.odp"])
    def test_office_containers_binary(self, name):
        assert svc.classify(name)[1] == "binary"

    def test_pptx_is_preview(self):
        """pptx 归 preview 档（前端 pptx-preview 渲染），**不再只下载**。"""
        assert svc.classify("a.pptx")[1] == "preview"

    def test_csv_is_preview(self):
        assert svc.classify("a.csv") == ("csv", "preview")


# ====================================================================== 文本编码
class TestText:
    def test_gbk_roundtrip(self, ctx):
        original = "中文第一行\n中文第二行\n"
        doc = _up(ctx, "gbk.sql", original.encode("gb18030"))
        got = svc.get_text(ctx["db"], doc["id"], ctx["member"])
        assert got["encoding"] == "gb18030"
        assert got["text"] == original
        saved = svc.save_text(ctx["db"], doc["id"], ctx["member"], text=original + "新增\n",
                              base_version=got["version"])
        assert saved["changed"] is True and saved["encoding"] == "gb18030"
        assert _raw(ctx, doc["id"]).decode("gb18030") == original + "新增\n"

    def test_crlf_kept(self, ctx):
        doc = _up(ctx, "win.sql", b"a;\r\nb;\r\n")
        got = svc.get_text(ctx["db"], doc["id"], ctx["member"])
        assert got["eol"] == "crlf"
        svc.save_text(ctx["db"], doc["id"], ctx["member"], text="a;\nb;\nc;\n", base_version=got["version"])
        assert _raw(ctx, doc["id"]) == b"a;\r\nb;\r\nc;\r\n"

    def test_nul_rejected(self, ctx):
        doc = _up(ctx, "nul.txt", b"a\x00b")
        with pytest.raises(Exception) as ei:
            svc.get_text(ctx["db"], doc["id"], ctx["member"])
        assert "BINARY_CONTENT" in str(getattr(ei.value, "code", ""))

    def test_version_conflict(self, ctx):
        doc = _up(ctx, "v.md", b"one\n")
        got = svc.get_text(ctx["db"], doc["id"], ctx["member"])
        svc.save_text(ctx["db"], doc["id"], ctx["member"], text="two\n", base_version=got["version"])
        with pytest.raises(Exception) as ei:
            svc.save_text(ctx["db"], doc["id"], ctx["member"], text="three\n", base_version=got["version"])
        assert getattr(ei.value, "code", "") == "VERSION_CONFLICT"

    def test_trim_versions(self, ctx):
        doc = _up(ctx, "many.md", b"0\n")
        for i in range(1, 9):
            g = svc.get_text(ctx["db"], doc["id"], ctx["member"])
            svc.save_text(ctx["db"], doc["id"], ctx["member"], text="\n".join(str(j) for j in range(i + 1)) + "\n",
                          base_version=g["version"])
        assert svc.trim_versions(ctx["db"], doc["id"], keep=3) == 6
        items, total = svc.list_versions(ctx["db"], doc["id"], ctx["member"])
        assert total == 3


# ====================================================================== 锁
class TestLock:
    def test_lock_held_and_lost(self, ctx):
        doc = _up(ctx, "l.md", b"x\n")
        a = svc.acquire_lock(ctx["db"], doc["id"], ctx["member"])
        with pytest.raises(Exception) as ei:
            svc.acquire_lock(ctx["db"], doc["id"], ctx["owner"])
        assert getattr(ei.value, "code", "") == "LOCK_HELD"
        with pytest.raises(Exception) as ei2:
            svc.save_text(ctx["db"], doc["id"], ctx["owner"], text="y\n", base_version=1, lock_token="bad")
        assert getattr(ei2.value, "code", "") == "LOCK_LOST"
        assert svc.read_lock(ctx["db"], doc["id"], ctx["member"])["held"] is True
        _ = a

    def test_expired_lock_is_free(self, ctx):
        from app.core.timeutil import now_utc
        from app.modules.project.document_models import ProjectDocLock
        from sqlalchemy import select

        doc = _up(ctx, "e.md", b"x\n")
        svc.acquire_lock(ctx["db"], doc["id"], ctx["member"])
        lock = ctx["db"].execute(select(ProjectDocLock).where(ProjectDocLock.document_id == doc["id"])).scalars().one()
        lock.expire_at = now_utc() - timedelta(seconds=5)
        ctx["db"].flush()
        assert svc.read_lock(ctx["db"], doc["id"], ctx["owner"])["held"] is False
        svc.acquire_lock(ctx["db"], doc["id"], ctx["owner"])  # 不抛
        assert svc.read_lock(ctx["db"], doc["id"], ctx["owner"])["lock"]["owner_name"] == ctx["owner"].display_name


# ====================================================================== 文件夹
class TestFolder:
    def test_depth_limit(self, ctx):
        parent = None
        for d in range(5):
            parent = svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name=f"L{d}", parent_id=parent)["id"]
        with pytest.raises(Exception) as ei:
            svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="L5", parent_id=parent)
        assert getattr(ei.value, "code", "") == "FOLDER_TOO_DEEP"

    def test_name_conflict(self, ctx):
        svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="资料")
        with pytest.raises(Exception) as ei:
            svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="资料")
        assert getattr(ei.value, "code", "") == "NAME_CONFLICT"

    def test_non_empty_delete(self, ctx):
        fid = svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="F")["id"]
        _up(ctx, "in.md", b"# x\n", folder_id=fid)
        with pytest.raises(Exception) as ei:
            svc.delete_folder(ctx["db"], fid, ctx["member"])
        assert getattr(ei.value, "code", "") == "FOLDER_NOT_EMPTY"
        out = svc.delete_folder(ctx["db"], fid, ctx["member"], force=True)
        assert out["deleted_docs"] == 1

    def test_cycle_move(self, ctx):
        a = svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="A")["id"]
        b = svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="B", parent_id=a)["id"]
        with pytest.raises(Exception) as ei:
            svc.update_folder(ctx["db"], a, ctx["member"], parent_id=b, move=True)
        assert getattr(ei.value, "code", "") == "CYCLE_MOVE"

    def test_tree(self, ctx):
        a = svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="A")["id"]
        svc.create_folder(ctx["db"], ctx["pid"], ctx["member"], name="A1", parent_id=a)
        tree = svc.folder_tree(ctx["db"], ctx["pid"], ctx["member"])
        assert tree["total"] == 2 and tree["folders"][0]["children"][0]["name"] == "A1"


# ====================================================================== 预览
class TestRender:
    def test_xlsx_escaped(self, ctx):
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["<script>alert(1)</script>", "ok"])
        buf = io.BytesIO()
        wb.save(buf)
        doc = _up(ctx, "x.xlsx", buf.getvalue())
        out = svc.render_html(ctx["db"], doc["id"], ctx["member"])
        html = out["sheets"][0]["html"]
        assert "<script>" not in html and "&lt;script&gt;" in html

    def test_csv_escaped(self, ctx):
        doc = _up(ctx, "x.csv", "a,<b>c</b>\n".encode())
        html = svc.render_html(ctx["db"], doc["id"], ctx["member"])["sheets"][0]["html"]
        assert "&lt;b&gt;c&lt;/b&gt;" in html and "<b>" not in html


# ====================================================================== 鉴权
class TestCapability:
    def test_outsider_cannot_see(self, ctx):
        with pytest.raises(Exception) as ei:
            svc.list_documents(ctx["db"], ctx["pid"], ctx["outsider"])
        assert getattr(ei.value, "status_code", 0) == 404

    def test_outsider_cannot_upload(self, ctx):
        with pytest.raises(Exception) as ei:
            svc.upload_document(ctx["db"], ctx["pid"], ctx["outsider"], fp=io.BytesIO(b"x"), filename="a.md", mime=None)
        assert getattr(ei.value, "status_code", 0) in (403, 404)

    def test_capability_uses_service_module(self, ctx):
        """能力集合来自 `project/service._capability`（单一事实来源）。"""
        from app.modules.project.service import _capability
        from app.modules.project.models import Project

        p = ctx["db"].get(Project, ctx["pid"])
        caps = _capability(ctx["db"], p, ctx["member"])
        assert {"view", "upload", "download", "edit", "delete_doc"} <= caps
        assert _capability(ctx["db"], p, ctx["outsider"]) == set()
