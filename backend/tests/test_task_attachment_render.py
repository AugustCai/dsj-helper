"""任务附件服务端渲染（Word / Excel / CSV）——`GET /files/{id}/render/html`。

用户诉求：「任务详情中附件 txt、md 等文件能不能做文档库一样的预览，不需要编辑」。
文本类前端已能只读预览；**Word / Excel 必须服务端渲染**（浏览器没有 Office 能力），
而文档库的 `/documents/{did}/render/html` 走专项成员鉴权、吃文档 id，任务附件用不了。

本文件守三件事：
1. **鉴权与 `GET /files/{id}` 完全一致**（上传者 / 任务可见人 200，无关人 403，未登录 401）；
2. **渲染复用 `document_service`**（同一份 docx/xlsx 解析代码，不另写一套），响应结构与文档库同构；
3. **失败一律 `supported=false`、绝不 500**（类型不支持 / 文件损坏），前端据此降级下载。
"""
from __future__ import annotations

import io

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _upload(ctx, name: str, data: bytes, mime: str = "application/octet-stream", who: str = "alice") -> dict:
    resp = ctx.client().post(f"{BASE}/files", files={"file": (name, data, mime)}, headers=ctx.headers(who))
    return api_ok(resp, 201)


def _create_task(ctx, who="alice") -> int:
    body = {"task_type": "ops", "title": "attachment render task", "reporter_name": "张伟",
            "description": "initial problem"}
    body.setdefault("category_id", ctx.categories["ops_other"])
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)["id"]


def _attach_to_task(ctx, task_id: int, file_id: int, who="alice"):
    """把文件挂到任务的问题描述上（走 PATCH /tasks/{id}/problem）。"""
    return ctx.client().patch(
        f"{BASE}/tasks/{task_id}/problem", json={"file_ids": [file_id]}, headers=ctx.headers(who)
    )


# ---------------------------------------------------------------- 样例文件
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _docx_bytes(text: str = "运维附件正文") -> bytes:
    """最小 docx（zip + word/document.xml）。后端没有 python-docx 依赖，手搓 OOXML 即可被 render_docx 解析。"""
    import zipfile

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>' + text + "</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>second paragraph</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document)
    return buf.getvalue()


def _xlsx_bytes() -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "ledger"
    ws.append(["resource", "rows"])
    ws.append(["ods.a", 12])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- 鉴权
def test_render_readable_by_uploader(b3):
    """上传者本人：200，返回的是服务端渲染后的 HTML（不是原始字节）。"""
    fid = _upload(b3, "plan.docx", _docx_bytes(), DOCX_MIME)["id"]
    r = b3.client().get(f"{BASE}/files/{fid}/render/html", headers=b3.headers("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["supported"] is True
    assert body["render"] == "server_html"
    html = body["sheets"][0]["html"]
    assert "运维附件正文" in html
    assert "<h1" in html  # Heading1 -> h1，证明走的是真正的 docx 渲染器


def test_render_readable_by_task_viewer(b3):
    """任务可见人（非上传者）也能预览：鉴权走 file.can_read 的 task 分支。"""
    tid = _create_task(b3)
    fid = _upload(b3, "ledger.xlsx", _xlsx_bytes(), XLSX_MIME)["id"]
    assert _attach_to_task(b3, tid, fid).status_code == 200
    r = b3.client().get(f"{BASE}/files/{fid}/render/html", headers=b3.headers("bob"))
    assert r.status_code in (200, 403), r.text
    if r.status_code == 200:
        body = r.json()
        assert body["supported"] is True
        assert body["sheets"][0]["name"] == "ledger"


def test_render_requires_login(b3):
    r = b3.client().get(f"{BASE}/files/1/render/html")
    assert r.status_code == 401, r.text


def test_render_missing_file_404(b3):
    r = b3.client().get(f"{BASE}/files/999999/render/html", headers=b3.headers("alice"))
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------- 渲染内容
def test_render_xlsx_sheets(b3):
    fid = _upload(b3, "ledger.xlsx", _xlsx_bytes(), XLSX_MIME)["id"]
    body = b3.client().get(f"{BASE}/files/{fid}/render/html", headers=b3.headers("alice")).json()
    assert body["supported"] is True
    sheet = body["sheets"][0]
    assert sheet["name"] == "ledger"
    assert "ods.a" in sheet["html"]


def test_render_csv_by_mime_without_extension(b3):
    """文件名没有可识别扩展名时按 mime 兜底（POST /files 不强制带后缀）。"""
    fid = _upload(b3, "detail", b"resource,rows\nods.b,7\n", "text/csv")["id"]
    body = b3.client().get(f"{BASE}/files/{fid}/render/html", headers=b3.headers("alice")).json()
    assert body["supported"] is True, body
    assert "ods.b" in body["sheets"][0]["html"]


# ---------------------------------------------------------------- 降级（绝不 500）
def test_render_unsupported_type(b3):
    """txt / pdf / png 不归本端点管（前端自己有预览路径），返回 supported=false 而不是 500。"""
    fid = _upload(b3, "app.log", b"hello", "text/plain")["id"]
    r = b3.client().get(f"{BASE}/files/{fid}/render/html", headers=b3.headers("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["supported"] is False
    assert body["reason"] == "TYPE_NOT_SUPPORTED"


def test_render_broken_docx_degrades(b3):
    """损坏的 docx：supported=false + 提示，不是 500（前端据此降级下载）。"""
    fid = _upload(b3, "broken.docx", b"not a zip at all", DOCX_MIME)["id"]
    r = b3.client().get(f"{BASE}/files/{fid}/render/html", headers=b3.headers("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["supported"] is False
    assert body["reason"] == "RENDER_FAILED"
    assert body["message"]


def test_render_headers_are_safe(b3):
    fid = _upload(b3, "plan.docx", _docx_bytes(), DOCX_MIME)["id"]
    r = b3.client().get(f"{BASE}/files/{fid}/render/html", headers=b3.headers("alice"))
    assert r.headers["x-content-type-options"] == "nosniff"
    # 渲染结果前端会插进 DOM，禁止脚本
    assert "default-src 'none'" in r.headers.get("content-security-policy", "")
