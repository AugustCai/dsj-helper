"""专项文档库回归测试（docs/20 §3.3~§3.7、§5、§6、§9.3）。

被测对象：`app/modules/project/document_models.py` / `document_service.py` / `router_doc.py`。

**并行开发容错**：同伴A 的 `permission_def` 权限点与 `service._capability` 可能尚未合并。
本文件用 autouse fixture 在 `conftest` 装载 app 之后**补注册**文档权限点（`proj.detail` +
`proj.doc.*`）与桩能力函数（若 A 的已就绪则**不覆盖**），保证本模块可独立验收；
A 合并后这些桩自动失效（真实实现优先）。
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import timedelta

import pytest

from app.modules.project import document_service as svc

# `seeded` / `_make_user` / `_current` 来自既有测试（AGENTS.md 约定复用，不重复实现）
from tests.test_access_catalog import _current, _make_user, seeded  # noqa: E402,F401


# ====================================================================== 基础设施（并行开发容错）
PAGE_KEY = "proj.detail"
ACTIONS = ["proj.doc.upload", "proj.doc.download", "proj.doc.edit", "proj.doc.delete"]
ALL_CAPS = {"view", "upload", "download", "edit", "delete_doc", "manage_member", "archive", "settings",
            "manage_phase", "link_task", "invite"}


def _ensure_permission_defs() -> None:
    """补注册权限点（同伴A 就绪后本函数是 no-op）。"""
    from app.modules.user import permission_def as pd

    if PAGE_KEY not in pd.PAGE_BY_KEY:
        page = pd.PageDef(PAGE_KEY, "专项详情", "project", "/project/:id", "project-detail", "专项", "Flag",
                          hidden_in_menu=True, description="文档库/任务/里程碑/成员/动态")
        pd.PAGES.append(page)
        pd.PAGE_BY_KEY[PAGE_KEY] = page
    for key, name in (("proj.doc.upload", "上传文档"), ("proj.doc.download", "下载文档"),
                      ("proj.doc.edit", "在线编辑文本"), ("proj.doc.delete", "删除文档")):
        if key in pd.ACTION_BY_KEY:
            continue
        action = pd.ActionDef(key, name, "project", description=name)
        pd.ACTIONS.append(action)
        pd.ACTION_BY_KEY[key] = action


def _drop_stale_stubs() -> None:
    """同伴A 的 `permission_def` 里若已有同 key 的真实定义，就把先前追加的桩 `ActionDef` 清掉。

    ⚠️ 踩坑：`_ensure_permission_defs()` 原来只 append `pd.ACTIONS` 与 `pd.ACTION_BY_KEY`，
    同一 pytest 进程里 A 的真实定义先到、桩后到时，`pd.ACTIONS` 里会**出现两条同 key**；
    更早的桩版本还把 `ActionDef(key, name, "project")` 当 code（`code='project'`），
    `pd.ACTION_BY_KEY[k].code` 于是取到 `'project'`，授权变成给角色授了一个不存在的码 →
    上传全部 403「缺少权限：proj.doc.upload」。根治办法：授权时直接用真实 `ActionDef.code` 兜底。
    """
    from app.modules.user import permission_def as pd

    real = pd.ACTION_BY_KEY
    seen: set[str] = set()
    kept = []
    for a in pd.ACTIONS:
        if a.key in real and real[a.key] is not a:
            continue  # 同伴A 的真实定义已在 ACTION_BY_KEY 里，丢掉桩
        if a.key in seen and a.key in real:
            continue
        seen.add(a.key)
        kept.append(a)
    pd.ACTIONS[:] = kept


@pytest.fixture(autouse=True)
def _prepare(monkeypatch, db):
    """1) 补权限点；2) 保证 `_capability` 可调用；3) 让管理员的角色拥有全部文档权限码。"""
    _ensure_permission_defs()
    _drop_stale_stubs()
    # 桩：能力集合由测试用 `_caps` 覆盖（见 _patch_caps）；默认走 service 的真实/兜底实现
    monkeypatch.setattr(svc, "_capability", svc._capability_fallback, raising=False)
    yield


def _grant_all_actions(db, role_code: str = "operator") -> None:
    """给某内置角色授权文档相关权限（含页面码 `menu:proj.detail`）。

    走 `access_service.set_role_permissions`（**唯一的写授权入口**，AGENTS.md 强制；直写
    `sys_role_permission` 会漏级联）。注意它收的是**权限码**（`code`）而不是操作 key：
    `proj.doc.upload` → `project_doc:upload`。

    ⚠️ docs/20 §4.2 明确「本期不改 ROLE_DEFAULT_CODES」：上线后**管理员必须在「权限配置」里
    给对应角色勾上这四个操作码**，否则所有成员上传/下载都会 403。本函数就是在模拟这一步。
    """
    from sqlalchemy import select

    from app.modules.user import access_service
    from app.modules.user import permission_def as pd
    from app.modules.user.models import SysPermission, SysRole, SysRolePermission

    role = db.execute(select(SysRole).where(SysRole.code == role_code)).scalars().first()
    assert role is not None, role_code
    existing = set(
        db.execute(
            select(SysPermission.code)
            .join(SysRolePermission, SysRolePermission.permission_id == SysPermission.id)
            .where(SysRolePermission.role_id == role.id)
        ).scalars().all()
    )
    wanted = {pd.menu_code(PAGE_KEY)} | {pd.ACTION_BY_KEY[k].code for k in ACTIONS}
    codes = sorted(existing | wanted)
    access_service.set_role_permissions(db, role.id, codes)
    db.flush()


def _make_project(db, owner_id: int, *, name: str = "测试专项") -> int:
    from app.modules.project.models import Project, ProjectMember
    from app.core.timeutil import now_utc

    cols = {c.name for c in Project.__table__.columns}
    kwargs = {"code": f"PD{owner_id}-{name}", "name": name, "owner_id": owner_id, "created_by": owner_id}
    if "status" in cols:
        kwargs["status"] = "active"
    if "duration_type" in cols:
        kwargs["duration_type"] = "ongoing"
    p = Project(**kwargs)
    db.add(p)
    db.flush()
    _add_member(db, p.id, owner_id, role="owner")
    return p.id


def _add_member(db, project_id: int, user_id: int, *, role: str = "member", status: str = "active") -> None:
    from app.modules.project.models import ProjectMember
    from app.core.timeutil import now_utc

    cols = {c.name for c in ProjectMember.__table__.columns}
    kwargs = {"project_id": project_id, "user_id": user_id, "role": role, "joined_at": now_utc()}
    if "status" in cols:
        kwargs["status"] = status
    db.add(ProjectMember(**kwargs))
    db.flush()


def _caps_for(db, project_id: int, user_id: int) -> set[str]:
    """测试桩：直接从成员关系给能力（不依赖同伴A 的 `_capability` 实现细节）。"""
    from app.modules.project.models import Project, ProjectMember
    from app.core.permissions import _load_user

    user = _load_user(db, user_id)
    project = db.get(Project, project_id)
    assert project is not None
    return svc._capability_fallback(db, project, user)


def _upload(client, project_id: int, filename: str, content: bytes, *, folder_id=None, on_conflict="rename",
            description=None, headers=None):
    data = {"on_conflict": on_conflict}
    if folder_id is not None:
        data["folder_id"] = str(folder_id)
    if description is not None:
        data["description"] = description
    files = {"file": (filename, content, "application/octet-stream")}
    return client.post(f"/api/v1/projects/{project_id}/documents", data=data, files=files, headers=headers or {})


@pytest.fixture()
def env(db):
    """一个完整环境：管理员 + operator(成员) + outsider(非成员) + 专项。"""
    from app.db.seed import seed_all

    seed_all(db, with_admin=True)
    db.flush()
    _grant_all_actions(db, "operator")
    admin = _make_user(db, "adm_doc", "admin", is_admin=True)
    member = _make_user(db, "mem_doc", "operator")
    outsider = _make_user(db, "out_doc", "operator")
    project_id = _make_project(db, member.id)  # 负责人成员行由 _make_project 一并写入
    db.flush()
    return {
        "db": db,
        "admin": admin,
        "member": member,
        "outsider": outsider,
        "project_id": project_id,
        "admin_cu": _current(db, admin),
        "member_cu": _current(db, member),
        "outsider_cu": _current(db, outsider),
    }


def _auth(client, user) -> dict[str, str]:
    """绕过登录：直接给 `get_current_user` 覆盖（TestClient 已覆盖 get_db）。"""
    from app.core.permissions import get_current_user
    from app.main import app as fastapi_app

    fastapi_app.dependency_overrides[get_current_user] = lambda: user
    return {}


@pytest.fixture()
def as_member(client, env):
    _auth(client, env["member_cu"])
    yield client
    _reset_auth()


@pytest.fixture()
def as_admin(client, env):
    _auth(client, env["admin_cu"])
    yield client
    _reset_auth()


@pytest.fixture()
def as_outsider(client, env):
    _auth(client, env["outsider_cu"])
    yield client
    _reset_auth()


def _reset_auth():
    from app.core.permissions import get_current_user
    from app.main import app as fastapi_app

    fastapi_app.dependency_overrides.pop(get_current_user, None)


# ====================================================================== 1. 类型三档
class TestClassify:
    @pytest.mark.parametrize("name,kind,ext", [
        ("a.md", "editable", "md"),
        ("A.MD", "editable", "md"),
        ("a.tar.gz", "binary", "gz"),
        ("a.xlsx", "preview", "xlsx"),
        ("a.csv", "preview", "csv"),
        ("a.docm", "binary", "docm"),
        ("a.xlsm", "binary", "xlsm"),
        ("a.pptm", "binary", "pptm"),
        ("a.dotm", "binary", "dotm"),
        ("a.xltm", "binary", "xltm"),
        ("a.potm", "binary", "potm"),
        # ⚠️ 2026-12-11：`pptx` 从 `binary` 移到 `preview` 档（docs/20a P2 落地前端 `PptxViewer.vue`）。
        # 它**不再是"只下载"**，改这一条是需求变更，不是放宽断言。
        ("a.pptx", "preview", "pptx"),
        ("a.odt", "binary", "odt"),
        ("a.ods", "binary", "ods"),
        ("a.odp", "binary", "odp"),
        ("a.doc", "legacy", "doc"),
        ("a.xls", "legacy", "xls"),
        ("a.zip", "binary", "zip"),
        ("noext", "binary", ""),
        ("没有扩展名", "binary", ""),
    ])
    def test_classify(self, name, kind, ext):
        assert svc.classify(name) == (ext, kind)

    def test_tar_gz_takes_last_segment(self):
        """`.tar.gz` 取**最后一段**扩展名 → gz → binary（不是 tar）。"""
        assert svc.classify("备份.tar.gz") == ("gz", "binary")

    def test_macro_containers_are_binary_even_though_docx_like(self):
        for n in ("a.docm", "a.xlsm", "a.pptm", "a.dotm", "a.xltm", "a.potm"):
            assert svc.classify(n)[1] == "binary"

    def test_doc_kinds_payload_shape(self):
        payload = svc.doc_kinds_payload()
        assert payload["kind_order"] == ["editable", "preview", "legacy", "binary"]
        assert payload["kinds"]["binary"] == []          # 兜底档不是枚举
        assert "gz" not in payload["kinds"]["editable"]
        assert "xlsx" in payload["kinds"]["preview"]
        assert "csv" in payload["kinds"]["preview"]
        assert "docx" in payload["kinds"]["preview"]
        assert "docm" not in json.dumps(payload["kinds"])  # 宏容器不在任何可预览档
        assert payload["upload_limit_mb"] == 200
        assert payload["edit_limits"]["max_bytes"] == 2 * 1024 * 1024
        assert payload["lock"]["ttl_seconds"] == 90

    def test_doc_kinds_endpoint_is_not_shadowed_by_project_id(self, as_member):
        """`GET /projects/doc-kinds` 必须命中字典接口，不能被 `/projects/{project_id}` 当成 id → 422。"""
        r = as_member.get("/api/v1/projects/doc-kinds")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["kinds"]["editable"] and body["kind_order"][0] == "editable"


# ====================================================================== 2. 上传 / 下载（含中文名头）
class TestUploadDownload:
    def test_upload_and_list(self, as_member, env):
        r = _upload(as_member, env["project_id"], "a.md", b"# hello\n")
        assert r.status_code == 201, r.text
        doc = r.json()
        assert doc["kind"] == "editable" and doc["ext"] == "md"
        assert doc["current_version"] == 1 and doc["deduplicated"] is False
        r2 = as_member.get(f"/api/v1/projects/{env['project_id']}/documents")
        assert r2.status_code == 200
        assert r2.json()["total"] == 1

    def test_chinese_filename_download_header(self, as_member, env):
        """**中文名下载头**：必须 RFC 5987 双写（否则 UnicodeEncodeError → 500）。"""
        from urllib.parse import quote

        name = "周报汇总.xlsx"
        r = _upload(as_member, env["project_id"], name, _xlsx_bytes([["a"]], ["x"]))
        assert r.status_code == 201, r.text
        did = r.json()["id"]
        d = as_member.get(f"/api/v1/documents/{did}/download")
        assert d.status_code == 200, d.text
        cd = d.headers["content-disposition"]
        assert cd.startswith("attachment;")
        assert f"filename*=UTF-8''{quote(name, safe='')}" in cd
        # ASCII 兜底名必须全部可编码为 latin-1（否则 Starlette 编码头失败）
        ascii_part = cd.split("filename=\"")[1].split("\"")[0]
        assert ascii_part.encode("latin-1")
        assert d.content == _xlsx_bytes([["a"]], ["x"])

    def test_raw_inline_headers(self, as_member, env):
        from urllib.parse import quote

        name = "说明.md"
        did = _upload(as_member, env["project_id"], name, "# x\n".encode()).json()["id"]
        r = as_member.get(f"/api/v1/documents/{did}/raw")
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("inline;")
        assert quote(name, safe="") in r.headers["content-disposition"]
        assert r.headers["x-content-type-options"] == "nosniff"
        # ⚠️ 2026-12-10 起**不再是** `sandbox`：`sandbox` 会劫持源，让浏览器内置 PDF 阅读器渲染失败
        # （用户实测「2020年下半年上午试卷.pdf」打不开）。详见 `router_doc._SAFE_HEADERS`，
        # 完整断言（含 PDF 等场景）在 `tests/test_project_doc_preview.py`。
        assert "sandbox" not in r.headers.get("content-security-policy", "")

    def test_tar_gz_uploaded_is_binary(self, as_member, env):
        r = _upload(as_member, env["project_id"], "备份.tar.gz", b"\x1f\x8b\x08\x00data")
        assert r.status_code == 201, r.text
        assert r.json()["kind"] == "binary"
        assert r.json()["ext"] == "gz"

    def test_macro_files_are_binary(self, as_member, env):
        for name in ("台账.xlsm", "报告.docm"):
            r = _upload(as_member, env["project_id"], name, b"PK\x03\x04fake")
            assert r.status_code == 201, r.text
            assert r.json()["kind"] == "binary", name

    def test_dedup_same_sha(self, as_member, env):
        body = b"same content"
        a = _upload(as_member, env["project_id"], "dup.txt", body).json()
        b = _upload(as_member, env["project_id"], "dup.txt", body).json()
        assert a["id"] == b["id"]
        assert b["deduplicated"] is True

    def test_rename_on_conflict(self, as_member, env):
        _upload(as_member, env["project_id"], "周报.xlsx", _xlsx_bytes([["a"]], ["x"]))
        r = _upload(as_member, env["project_id"], "周报.xlsx", _xlsx_bytes([["b"]], ["y"]))
        assert r.status_code == 201
        assert r.json()["name"] == "周报 (2).xlsx"

    def test_non_member_upload_forbidden(self, client, env):
        """**非成员**且角色无文档码 → 403。

        ⚠️ 口径变化（第 9 轮）：专项成员身份本身就是通行证。所以这里必须造一个
        **既不是成员、也没有任何 proj.* 码**的用户，否则测不到"未授权"。
        （旧断言用的是"该用户是自己建的专项的负责人"，那是 owner，理应能传，
        会被新口径正确放行——不是 bug。）
        """
        from app.core.permissions import get_current_user
        from app.main import app as fastapi_app

        from app.modules.user.models import SysRole, SysUserRole

        db = env["db"]
        role = SysRole(code="bare_doc_ro", name="bare_doc_ro", data_scope="SELF")
        db.add(role)
        db.flush()
        user = _make_user(db, "noperm_doc", "leader")
        db.add(SysUserRole(user_id=user.id, role_id=role.id))
        db.flush()
        # 把该用户从内置 leader 角色里摘掉，确保他没有任何 proj.* 授权
        from sqlalchemy import delete

        db.execute(delete(SysUserRole).where(SysUserRole.user_id == user.id, SysUserRole.role_id != role.id))
        db.flush()

        fastapi_app.dependency_overrides[get_current_user] = lambda: _current(db, user)
        try:
            # 专项负责人是**别人**（member），本用户不是成员
            # （`_make_project` 的 code 由 owner id 推导，这里要唯一化避免与其它用例撞）
            pid = _make_project(db, env["member"].id, name="非成员上传专项")
            r = _upload(client, pid, "x.txt", b"abc")
            assert r.status_code in (403, 404), r.text
        finally:
            fastapi_app.dependency_overrides.pop(get_current_user, None)

    def test_non_member_gets_404(self, as_outsider, env):
        """**非成员 404**（不暴露存在性）。"""
        r = as_outsider.get(f"/api/v1/projects/{env['project_id']}/documents")
        assert r.status_code == 404
        r2 = _upload(as_outsider, env["project_id"], "x.txt", b"abc")
        assert r2.status_code in (403, 404)

    def test_content_length_over_limit_413(self, as_member, env, monkeypatch):
        """超 200MB：Content-Length 先行拦截 → 413。"""
        r = as_member.post(
            f"/api/v1/projects/{env['project_id']}/documents",
            data={"on_conflict": "rename"},
            files={"file": ("big.bin", b"x", "application/octet-stream")},
            headers={"content-length": str(svc.MAX_DOC_BYTES + 10 * 1024 * 1024)},
        )
        assert r.status_code == 413, r.text
        assert r.json()["code"] == "FILE_TOO_LARGE"

    def test_stream_upload_does_not_read_whole_file(self, as_member, env, monkeypatch):
        """**流式**：`put_stream` 必须被调用，且不允许出现整体读（`put` 用 bytes）。"""
        calls: list[str] = []
        store = svc.get_store()

        def fake_put_stream(fp, filename, mime=None, *, size=None, prefix=None):
            calls.append("put_stream")
            from app.core.storage import StoredFile
            import hashlib

            data = fp.read()
            return StoredFile(key="k" + str(len(data)), size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                              mime=mime or "application/octet-stream", filename=filename)

        monkeypatch.setattr(store, "put_stream", fake_put_stream)
        r = _upload(as_member, env["project_id"], "stream.txt", b"hello stream")
        assert r.status_code == 201, r.text
        assert calls == ["put_stream"]


# ====================================================================== 3. 文本编辑（编码 / 换行 / NUL）
class TestTextEditing:
    def _doc(self, client, env, name, data: bytes) -> int:
        r = _upload(client, env["project_id"], name, data)
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def test_gbk_roundtrip_keeps_encoding(self, as_member, env):
        """**gbk 往返保持编码**：读 utf-8→utf-8-sig→gb18030；保存**按读取时的编码回写**。"""
        original = "第一行：中文内容\n第二行：数据\n"
        did = self._doc(as_member, env, "脚本.sql", original.encode("gb18030"))
        g = as_member.get(f"/api/v1/documents/{did}/content")
        assert g.status_code == 200, g.text
        body = g.json()
        assert body["encoding"] == "gb18030"
        assert body["text"] == original
        # 保存（加入一行中文）
        new_text = original + "第三行：新增\n"
        s = as_member.put(f"/api/v1/documents/{did}/content",
                          json={"text": new_text, "base_version": body["version"]})
        assert s.status_code == 200, s.text
        assert s.json()["changed"] is True
        assert s.json()["encoding"] == "gb18030"
        # 落盘字节必须仍是 gb18030（不能变 utf-8）
        raw = _read_object(env, did)
        assert raw.decode("gb18030") == new_text
        with pytest.raises(UnicodeDecodeError):
            raw.decode("utf-8")

    def test_crlf_preserved(self, as_member, env):
        """**CRLF 保持**：Windows 上传的 .sql 保存后不能变成 LF。"""
        did = self._doc(as_member, env, "win.sql", b"SELECT 1;\r\nSELECT 2;\r\n")
        g = as_member.get(f"/api/v1/documents/{did}/content").json()
        assert g["eol"] == "crlf"
        assert g["text"] == "SELECT 1;\nSELECT 2;\n"
        s = as_member.put(f"/api/v1/documents/{did}/content",
                          json={"text": "SELECT 1;\nSELECT 2;\nSELECT 3;\n", "base_version": g["version"]})
        assert s.status_code == 200, s.text
        raw = _read_object(env, did)
        assert raw == b"SELECT 1;\r\nSELECT 2;\r\nSELECT 3;\r\n"

    def test_utf8_bom_preserved(self, as_member, env):
        did = self._doc(as_member, env, "bom.md", b"\xef\xbb\xbf# \xe6\xa0\x87\xe9\xa2\x98\n")
        g = as_member.get(f"/api/v1/documents/{did}/content").json()
        assert g["encoding"] == "utf-8-sig" and g["bom"] is True
        assert g["text"] == "# 标题\n"
        s = as_member.put(f"/api/v1/documents/{did}/content",
                          json={"text": "# 标题\n\n正文\n", "base_version": g["version"]})
        assert s.status_code == 200, s.text
        assert _read_object(env, did).startswith(b"\xef\xbb\xbf")

    def test_nul_bytes_rejected(self, as_member, env):
        """**NUL 拒绝**：含 `\\x00` → 422 `BINARY_CONTENT`。"""
        did = self._doc(as_member, env, "fake.txt", b"abc\x00def")
        g = as_member.get(f"/api/v1/documents/{did}/content")
        assert g.status_code == 422, g.text
        assert g.json()["code"] == "BINARY_CONTENT"

    def test_non_editable_kind_rejected(self, as_member, env):
        did = _upload(as_member, env["project_id"], "a.xlsx", _xlsx_bytes([["a"]], ["x"])).json()["id"]
        g = as_member.get(f"/api/v1/documents/{did}/content")
        assert g.status_code == 422
        assert g.json()["code"] == "FILE_KIND_NOT_EDITABLE"

    def test_edit_too_large_422(self, as_member, env, monkeypatch):
        did = self._doc(as_member, env, "small.txt", b"x")
        g = as_member.get(f"/api/v1/documents/{did}/content").json()
        big = "a" * (svc.MAX_DOC_EDIT_BYTES + 10)
        s = as_member.put(f"/api/v1/documents/{did}/content", json={"text": big, "base_version": g["version"]})
        assert s.status_code == 422
        assert s.json()["code"] == "TEXT_TOO_LARGE"

    def test_noop_save_creates_no_version(self, as_member, env):
        did = self._doc(as_member, env, "noop.txt", b"same\n")
        g = as_member.get(f"/api/v1/documents/{did}/content").json()
        s = as_member.put(f"/api/v1/documents/{did}/content", json={"text": "same\n", "base_version": g["version"]})
        assert s.status_code == 200
        assert s.json()["changed"] is False
        v = as_member.get(f"/api/v1/documents/{did}/versions").json()
        assert v["total"] == 1

    def test_version_rows_and_diff(self, as_member, env):
        did = self._doc(as_member, env, "v.md", b"a\nb\n")
        g = as_member.get(f"/api/v1/documents/{did}/content").json()
        as_member.put(f"/api/v1/documents/{did}/content", json={"text": "a\nB\nc\n", "base_version": g["version"]})
        versions = as_member.get(f"/api/v1/documents/{did}/versions").json()
        assert versions["total"] == 2
        latest = versions["items"][0]
        assert latest["version"] == 2 and latest["change_type"] == "edit"
        assert latest["diff_stat"] == "+2/-1"
        d = as_member.get(f"/api/v1/documents/{did}/versions/1/diff", params={"to": 2})
        assert d.status_code == 200
        assert "-b" in d.json()["unified_diff"] and "+B" in d.json()["unified_diff"]

    def test_restore_version_creates_new_version(self, as_member, env):
        did = self._doc(as_member, env, "r.md", b"v1\n")
        g = as_member.get(f"/api/v1/documents/{did}/content").json()
        as_member.put(f"/api/v1/documents/{did}/content", json={"text": "v2\n", "base_version": g["version"]})
        r = as_member.post(f"/api/v1/documents/{did}/versions/1/restore")
        assert r.status_code == 200, r.text
        assert r.json()["version"] == 3
        raw = _read_object(env, did)
        assert raw == b"v1\n"
        assert as_member.get(f"/api/v1/documents/{did}/versions").json()["total"] == 3


# ====================================================================== 4. 锁 / 版本冲突
class TestLockAndConflict:
    def test_lock_held_then_lost(self, client, env, db):
        """锁：A 拿锁 → B 拿不到 409 `LOCK_HELD` → B 带着错 token 保存 409 `LOCK_LOST`。"""
        from app.core.permissions import get_current_user
        from app.main import app as fastapi_app

        other = _make_user(db, "other_doc", "operator")
        _add_member(db, env["project_id"], other.id, role="member")
        # 先以成员身份登录（拿锁 / 保存都需要登录态）
        fastapi_app.dependency_overrides[get_current_user] = lambda: env["member_cu"]
        try:
            did = _upload(client, env["project_id"], "lock2.md", b"# t\n").json()["id"]
            a = client.post(f"/api/v1/documents/{did}/lock")
            assert a.status_code == 200, a.text
            token = a.json()["lock_token"]
            # B（同组成员）拿不到
            fastapi_app.dependency_overrides[get_current_user] = lambda: _current(db, other)
            b = client.post(f"/api/v1/documents/{did}/lock")
            assert b.status_code == 409
            assert b.json()["code"] == "LOCK_HELD"
            # B 用错 token 保存 → LOCK_LOST
            s = client.put(f"/api/v1/documents/{did}/content",
                           json={"text": "# changed\n", "base_version": 1, "lock_token": "wrong"})
            assert s.status_code == 409
            assert s.json()["code"] == "LOCK_LOST"
            # A 心跳正常、保存正常
            fastapi_app.dependency_overrides[get_current_user] = lambda: env["member_cu"]
            h = client.patch(f"/api/v1/documents/{did}/lock", json={"lock_token": token})
            assert h.status_code == 200, h.text
            s2 = client.put(f"/api/v1/documents/{did}/content",
                            json={"text": "# changed\n", "base_version": 1, "lock_token": token})
            assert s2.status_code == 200, s2.text
        finally:
            fastapi_app.dependency_overrides.pop(get_current_user, None)

    def test_expired_lock_can_be_taken(self, as_member, env, db):
        from app.core.timeutil import now_utc
        from app.modules.project.document_models import ProjectDocLock

        did = _upload(as_member, env["project_id"], "exp.md", b"x\n").json()["id"]
        a = as_member.post(f"/api/v1/documents/{did}/lock").json()
        lock = db.execute(_select_lock(db, did)).scalars().first()
        lock.expire_at = now_utc() - timedelta(seconds=1)
        db.flush()
        b = as_member.post(f"/api/v1/documents/{did}/lock")
        assert b.status_code == 200, b.text
        assert b.json()["lock_token"] != a["lock_token"]

    def test_version_conflict_409(self, client, env, db, as_member):
        """**版本冲突 409**：保存带过期 `base_version` → `VERSION_CONFLICT`，不覆盖。"""
        client = as_member
        did = _upload(client, env["project_id"], "conf.md", b"v1\n").json()["id"]
        g = client.get(f"/api/v1/documents/{did}/content").json()
        ok = client.put(f"/api/v1/documents/{did}/content", json={"text": "v2\n", "base_version": g["version"]})
        assert ok.status_code == 200, ok.text
        # 另一个人（或同一标签页）仍拿 v1 提交
        stale = client.put(f"/api/v1/documents/{did}/content", json={"text": "v3\n", "base_version": 1})
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        assert stale.json()["detail"]["current_version"] == 2
        # 内容没被覆盖
        assert client.get(f"/api/v1/documents/{did}/content").json()["text"] == "v2\n"

    def test_release_lock(self, as_member, env):
        did = _upload(as_member, env["project_id"], "rel.md", b"x\n").json()["id"]
        tok = as_member.post(f"/api/v1/documents/{did}/lock").json()["lock_token"]
        r = as_member.delete(f"/api/v1/documents/{did}/lock", params={"lock_token": tok})
        assert r.status_code == 200 and r.json()["released"] is True
        assert as_member.post(f"/api/v1/documents/{did}/lock").status_code == 200


def _select_lock(db, did):
    from sqlalchemy import select

    from app.modules.project.document_models import ProjectDocLock

    return select(ProjectDocLock).where(ProjectDocLock.document_id == did)


# ====================================================================== 5. 预览渲染（转义）
class TestPreview:
    def test_xlsx_script_is_escaped(self, as_member, env):
        """**xlsx 转义**：单元格内容 `<script>` 输出后必须是转义文本，不是可执行的标签。"""
        data = _xlsx_bytes([["姓名", "备注"], ["<script>alert(1)</script>", "<img src=x onerror=alert(2)>"]],
                           ["人员", "备注"])
        did = _upload(as_member, env["project_id"], "危险.xlsx", data).json()["id"]
        r = as_member.get(f"/api/v1/documents/{did}/render/html")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["supported"] is True
        sheet_html = body["sheets"][0]["html"]
        assert "<script>" not in sheet_html
        assert "&lt;script&gt;" in sheet_html
        assert "onerror=alert(2)" not in sheet_html or "&lt;img" in sheet_html
        assert "&lt;img src=x onerror=alert(2)&gt;" in sheet_html
        assert r.headers["x-content-type-options"] == "nosniff"

    def test_csv_script_is_escaped(self, as_member, env):
        did = _upload(as_member, env["project_id"], "危险.csv", "<b>x</b>,y\n1,2\n".encode()).json()["id"]
        r = as_member.get(f"/api/v1/documents/{did}/render/html")
        assert r.status_code == 200, r.text
        html = r.json()["sheets"][0]["html"]
        assert "&lt;b&gt;x&lt;/b&gt;" in html
        assert "<b>x</b>" not in html

    def test_xlsx_row_limit_truncated(self, as_member, env, monkeypatch):
        monkeypatch.setattr(svc, "RENDER_MAX_ROWS", 3)
        rows = [[f"r{i}"] for i in range(10)]
        did = _upload(as_member, env["project_id"], "多行.xlsx", _xlsx_bytes(rows, ["表头"])).json()["id"]
        body = as_member.get(f"/api/v1/documents/{did}/render/html").json()
        assert body["sheets"][0]["truncated"] is True
        assert body["sheets"][0]["html"].count("<tr>") == 3

    def test_large_file_not_rendered(self, as_member, env, monkeypatch):
        monkeypatch.setattr(svc, "MAX_DOC_PREVIEW_BYTES", 10)  # 10 字节即"超大"
        did = _upload(as_member, env["project_id"], "big.xlsx", _xlsx_bytes([["a"]], ["x"])).json()["id"]
        body = as_member.get(f"/api/v1/documents/{did}/render/html").json()
        assert body["supported"] is False
        assert body["reason"] == "TOO_LARGE"
        assert body["sheets"] == []
        assert "下载" in body["message"]

    def test_unsupported_type(self, as_member, env):
        did = _upload(as_member, env["project_id"], "a.bin", b"\x00\x01").json()["id"]
        body = as_member.get(f"/api/v1/documents/{did}/render/html").json()
        assert body["supported"] is False and body["reason"] == "TYPE_NOT_SUPPORTED"


# ====================================================================== 6. 文件夹
class TestFolders:
    def test_folder_tree_and_depth_limit(self, as_member, env):
        """**5 层上限**：第 6 层 → 422 `FOLDER_TOO_DEEP`。"""
        pid = env["project_id"]
        parent = None
        for depth in range(1, 6):
            r = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": f"层{depth}", "parent_id": parent})
            assert r.status_code == 201, (depth, r.text)
            parent = r.json()["id"]
        r6 = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "层6", "parent_id": parent})
        assert r6.status_code == 422, r6.text
        assert r6.json()["code"] == "FOLDER_TOO_DEEP"
        tree = as_member.get(f"/api/v1/projects/{pid}/folders/tree").json()
        assert tree["total"] == 5
        node = tree["folders"][0]
        for _ in range(4):
            node = node["children"][0]
        assert node["children"] == []

    def test_same_level_name_conflict(self, as_member, env):
        pid = env["project_id"]
        assert as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "资料"}).status_code == 201
        r = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "资料"})
        assert r.status_code == 409
        assert r.json()["code"] == "NAME_CONFLICT"

    def test_folder_name_conflicts_with_document(self, as_member, env):
        pid = env["project_id"]
        _upload(as_member, pid, "同名条目", b"abc")
        r = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "同名条目"})
        assert r.status_code == 409 and r.json()["code"] == "NAME_CONFLICT"

    def test_non_empty_delete_409_then_force(self, as_member, env):
        """**非空删除 409**（`FOLDER_NOT_EMPTY`）；`force=true` 连文档一起进回收站。"""
        pid = env["project_id"]
        fid = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "有文件"}).json()["id"]
        doc = _upload(as_member, pid, "a.md", b"# a\n", folder_id=fid).json()
        r = as_member.delete(f"/api/v1/folders/{fid}")
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "FOLDER_NOT_EMPTY"
        assert r.json()["detail"]["doc_count"] == 1
        # 非空（子文件夹）
        fid2 = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "父"}).json()["id"]
        as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "子", "parent_id": fid2})
        r2 = as_member.delete(f"/api/v1/folders/{fid2}")
        assert r2.status_code == 409 and r2.json()["code"] == "FOLDER_NOT_EMPTY"
        # force
        r3 = as_member.delete(f"/api/v1/folders/{fid}", params={"force": "true"})
        assert r3.status_code == 200, r3.text
        assert r3.json()["deleted_docs"] == 1
        got = as_member.get(f"/api/v1/documents/{doc['id']}")
        assert got.json()["in_trash"] is True

    def test_cycle_move_422(self, as_member, env):
        """移到自己子树 → 422 `CYCLE_MOVE`。"""
        pid = env["project_id"]
        a = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "A"}).json()["id"]
        b = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "B", "parent_id": a}).json()["id"]
        r = as_member.put(f"/api/v1/folders/{a}", json={"parent_id": b})
        assert r.status_code == 422 and r.json()["code"] == "CYCLE_MOVE"
        r2 = as_member.put(f"/api/v1/folders/{a}", json={"parent_id": a})
        assert r2.status_code == 422 and r2.json()["code"] == "CYCLE_MOVE"

    def test_move_document_and_cycle_check(self, as_member, env):
        pid = env["project_id"]
        f1 = as_member.post(f"/api/v1/projects/{pid}/folders", json={"name": "F1"}).json()["id"]
        did = _upload(as_member, pid, "m.md", b"# m\n").json()["id"]
        r = as_member.put(f"/api/v1/documents/{did}/move", json={"folder_id": f1})
        assert r.status_code == 200 and r.json()["folder_id"] == f1
        r2 = as_member.get(f"/api/v1/projects/{pid}/documents", params={"folder_id": f1})
        assert r2.json()["total"] == 1


# ====================================================================== 7. 回收站 / 版本清理
class TestTrash:
    def test_trash_restore_purge(self, as_member, env):
        pid = env["project_id"]
        doc = _upload(as_member, pid, "删除我.md", b"# del\n").json()
        r = as_member.delete(f"/api/v1/documents/{doc['id']}")
        assert r.status_code == 200, r.text
        assert r.json()["in_trash"] is True
        assert r.json()["trash_expire_at"] is not None
        trash = as_member.get(f"/api/v1/projects/{pid}/trash").json()
        assert trash["total"] == 1
        # 恢复
        assert as_member.post(f"/api/v1/documents/{doc['id']}/restore").json()["in_trash"] is False
        # 再删 + 彻底删除（confirm_name 不一致 → 422）
        as_member.delete(f"/api/v1/documents/{doc['id']}")
        bad = as_member.delete(f"/api/v1/documents/{doc['id']}/purge", params={"confirm_name": "错误名"})
        assert bad.status_code == 422
        ok = as_member.delete(f"/api/v1/documents/{doc['id']}/purge", params={"confirm_name": "删除我.md"})
        assert ok.status_code == 200, ok.text
        assert as_member.get(f"/api/v1/documents/{doc['id']}").status_code == 404

    def test_purge_trash_worker(self, as_member, env, db):
        """worker 清理：过期文档彻底删除；未过期保留。"""
        from app.core.timeutil import now_utc
        from app.modules.project.document_models import ProjectDocument

        pid = env["project_id"]
        d1 = _upload(as_member, pid, "过期.md", b"x").json()
        d2 = _upload(as_member, pid, "未过期.md", b"y").json()
        as_member.delete(f"/api/v1/documents/{d1['id']}")
        as_member.delete(f"/api/v1/documents/{d2['id']}")
        row = db.get(ProjectDocument, d1["id"])
        row.trash_expire_at = now_utc() - timedelta(days=1)
        db.flush()
        out = svc.purge_trash(db)
        db.flush()
        assert out["docs"] == 1
        assert db.get(ProjectDocument, d1["id"]) is None
        assert db.get(ProjectDocument, d2["id"]) is not None

    def test_trim_versions_keeps_recent(self, as_member, env, db):
        pid = env["project_id"]
        did = _upload(as_member, pid, "many.txt", b"l0\n").json()["id"]
        for i in range(1, 12):
            g = as_member.get(f"/api/v1/documents/{did}/content").json()
            as_member.put(f"/api/v1/documents/{did}/content",
                          json={"text": "\n".join(f"l{j}" for j in range(i + 1)) + "\n", "base_version": g["version"]})
        assert as_member.get(f"/api/v1/documents/{did}/versions").json()["total"] == 12
        removed = svc.trim_versions(db, did, keep=5)
        db.flush()
        assert removed == 7
        left = as_member.get(f"/api/v1/documents/{did}/versions").json()
        assert left["total"] == 5
        assert [v["version"] for v in left["items"]] == [12, 11, 10, 9, 8]

    def test_replace_creates_new_version(self, as_member, env):
        pid = env["project_id"]
        did = _upload(as_member, pid, "re.txt", b"one\n").json()["id"]
        r = as_member.post(f"/api/v1/documents/{did}/replace", files={"file": ("re.txt", b"two\n", "text/plain")})
        assert r.status_code == 200, r.text
        assert r.json()["current_version"] == 2
        v = as_member.get(f"/api/v1/documents/{did}/versions").json()
        assert v["items"][0]["change_type"] == "replace"

    def test_trash_not_in_normal_list(self, as_member, env):
        pid = env["project_id"]
        did = _upload(as_member, pid, "t.md", b"x").json()["id"]
        as_member.delete(f"/api/v1/documents/{did}")
        assert as_member.get(f"/api/v1/projects/{pid}/documents").json()["total"] == 0
        assert as_member.get(f"/api/v1/projects/{pid}/documents", params={"trash": "true"}).json()["total"] == 1


# ====================================================================== 工具
def _xlsx_bytes(rows: list[list], headers: list[str] | None = None, sheet: str = "Sheet1") -> bytes:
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


def _read_object(env, doc_id: int) -> bytes:
    db = env["db"]
    from app.modules.project.document_models import ProjectDocument

    doc = db.get(ProjectDocument, doc_id)
    db.flush()
    data, _ = svc.get_store().get(doc.object_key)
    return data


def _unused():
    _ = (zipfile, ProjectDocument if False else None)  # noqa: F821


# ====================================================================== 存储真实路径（分目录）
class TestStoragePaths:
    """用户需求：上传的文件/附件/图片要按专项/任务分目录，不能全平铺在一个目录。

    文档：`projects/<pid>/docs/<uuid>.ext`；任务附件：`tasks/<tid>/` 或 `projects/<pid>/task-<tid>/`。
    """

    def test_document_object_key_has_project_dir(self, env, as_member):
        """专项文档的 object_key 必须落在 `projects/<pid>/docs/` 下（真实目录隔离）。"""
        from app.modules.project.document_models import ProjectDocument

        pid = env["project_id"]
        r = as_member.post(
            f"/api/v1/projects/{pid}/documents",
            files={"file": ("建表.sql", b"select 1;\n", "text/plain")},
        )
        assert r.status_code == 201, r.text
        doc = env["db"].get(ProjectDocument, r.json()["id"])
        assert doc is not None
        assert doc.object_key.startswith(f"projects/{pid}/docs/"), doc.object_key

    def test_version_keys_also_in_project_dir(self, env, as_member):
        """在线编辑产生的新版本也要进同一个专项目录（不能回落到根目录）。"""
        from app.modules.project.document_models import ProjectDocumentVersion

        pid = env["project_id"]
        r = as_member.post(
            f"/api/v1/projects/{pid}/documents",
            files={"file": ("a.md", b"# hi\n", "text/markdown")},
        )
        did = r.json()["id"]
        content = as_member.get(f"/api/v1/documents/{did}/content").json()
        r2 = as_member.put(
            f"/api/v1/documents/{did}/content",
            json={"text": "# hi\nedit\n", "base_version": content["version"]},
        )
        assert r2.status_code == 200, r2.text
        from sqlalchemy import select

        row = env["db"].execute(
            select(ProjectDocumentVersion)
            .where(ProjectDocumentVersion.document_id == did)
            .order_by(ProjectDocumentVersion.version.desc())
        ).scalars().first()
        assert row is not None and row.object_key.startswith(f"projects/{pid}/docs/"), row.object_key

    def test_legacy_flat_key_still_readable(self, env, as_member):
        """历史平铺 key（无目录）必须仍然可下载——不能因为改了路径就导致老文件 404。"""
        from app.core.storage import get_store
        from app.modules.project.document_models import ProjectDocument

        db, pid = env["db"], env["project_id"]
        stored = get_store().put(b"legacy-bytes", "old.txt", "text/plain")  # 无 prefix → 根目录平铺
        doc = ProjectDocument(
            project_id=pid, folder_id=None, name="old.txt", kind="editable", ext="txt",
            mime="text/plain", size=stored.size, sha256=stored.sha256, object_key=stored.key,
            current_version=1, uploaded_by=env["member"].id, updated_by=env["member"].id,
        )
        db.add(doc)
        db.flush()
        r = as_member.get(f"/api/v1/documents/{doc.id}/download")
        assert r.status_code == 200
        assert r.content == b"legacy-bytes"
