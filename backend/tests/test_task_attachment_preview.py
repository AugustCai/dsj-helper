"""任务附件统一预览（docs/19 §3.23，S1 后端部分）。

用户诉求原话：「把这个预览的功能拓展到任务详情的附件预览」。

后端契约（光靠 `GET /files/{id}` 做不到，所以新增了 `/raw`）：
- `GET /files/{id}/raw`：**始终** `inline` 返回字节，供前端 `fetch → blob` 自己渲染 PDF/图片/文本；
  鉴权与 `GET /files/{id}` 完全一致（上传者 / 管理员 / 所属任务的可见人），其余 403、未登录 401；
- ⚠️ **坑 1（docs/19 §3.23.5）**：`inline` 分支的 `Content-Disposition` **只给 `filename*=`、
  不给 `filename="..."` 的 ASCII 兜底名** —— 中文名 PDF 的兜底名是 `____.pdf`，浏览器拿到可用的
  ASCII 名后就不再回退到 `filename*`，会把 PDF 当附件**下载**（预览框一片空白）；
- **下载接口行为一个字不变**（`_content_disposition()` 的 `disposition` 默认仍是 `attachment`，
  双写保留）——由本文件与 `tests/test_file_download.py` 共同守回归；
- `GET /tasks/{id}` 的 `screenshots[]` 补 `mime`（前端无扩展名时按 MIME 选图标）。

⚠️ 造 file 必须有真实字节：`/raw` 会读对象存储，纯 DB 行（`test_task_progress_files.py` 的 `_file`）
只能测元信息，测不到字节端点。所以这里一律走 `POST /files` 真上传。
"""
from __future__ import annotations

from urllib.parse import unquote

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _upload(ctx, name: str, data: bytes = b"payload", mime: str = "text/plain", who: str = "alice") -> dict:
    """真上传：返回 file_object 序列化结果（含 id / url / mime）。"""
    resp = ctx.client().post(f"{BASE}/files", files={"file": (name, data, mime)}, headers=ctx.headers(who))
    return api_ok(resp, 201)


def _create(ctx, who="alice", **payload):
    body = {"task_type": "ops", "title": "附件预览任务", "reporter_name": "张伟", "description": "初始问题"}
    body.setdefault("category_id", ctx.categories["ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _disposition(resp) -> str:
    return resp.headers.get("content-disposition", "")


# ====================================================================== 鉴权（与 GET /files/{id} 同口径）
def test_raw_readable_by_uploader(b3):
    """上传者本人可读：200，且拿到的是原始字节。"""
    payload = b"%PDF-1.4 fake pdf bytes"
    fid = _upload(b3, "report.pdf", payload, "application/pdf")["id"]
    resp = b3.client().get(f"{BASE}/files/{fid}/raw", headers=b3.headers("alice"))
    assert resp.status_code == 200, resp.text
    assert resp.content == payload


def test_raw_readable_by_task_viewer(b3):
    """任务可见人可读：附件挂在任务上时，能看该任务的人也能预览附件（file.can_read 的 task 分支）。"""
    task = _create(b3)
    tid = task["id"]
    file_info = _upload(b3, "问题截图.txt", b"hello", "text/plain")
    # 把附件挂到任务上（走问题描述附件接口，顺带验证 attach 逻辑）
    api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/problem", json={"file_ids": [file_info["id"]]}, headers=b3.headers("alice"))
    )
    # bob 不是上传者，但作为任务成员（可见人）必须能读——走 `POST /tasks/{id}/members`
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/members", json={"user_ids": [b3.users["bob"]["id"]]}, headers=b3.headers("alice")))
    resp = b3.client().get(f"{BASE}/files/{file_info['id']}/raw", headers=b3.headers("bob"))
    assert resp.status_code == 200, resp.text
    assert resp.content == b"hello"


def test_raw_forbidden_for_unrelated_user(b3):
    """无关用户 403（不能因为"登录了"就能读任何附件）。"""
    fid = _upload(b3, "secret.txt", b"top secret")["id"]
    resp = b3.client().get(f"{BASE}/files/{fid}/raw", headers=b3.headers("bob"))
    assert resp.status_code == 403, resp.text


def test_raw_requires_login(b3):
    """未登录 401。"""
    fid = _upload(b3, "a.txt")["id"]
    resp = b3.client().get(f"{BASE}/files/{fid}/raw")
    assert resp.status_code == 401, resp.text


def test_raw_missing_file_404(b3):
    """不存在的文件 404（不是 500、也不是空 200）。"""
    resp = b3.client().get(f"{BASE}/files/999999/raw", headers=b3.headers("alice"))
    assert resp.status_code == 404, resp.text


# ====================================================================== 响应头（坑 1）
def test_raw_chinese_pdf_is_inline_without_ascii_fallback(b3):
    """中文名 PDF：`inline` 开头、**只有 `filename*=`、没有 `filename="..."` 兜底名**，Content-Type 为 PDF。

    这是坑 1 的核心断言：兜底名 `____.pdf` 会让浏览器把 PDF 当附件下载，预览框空白。
    """
    fid = _upload(b3, "整改方案.pdf", b"%PDF-1.4 fake", "application/pdf")["id"]
    resp = b3.client().get(f"{BASE}/files/{fid}/raw", headers=b3.headers("alice"))
    assert resp.status_code == 200, resp.text
    cd = _disposition(resp)
    assert cd.startswith("inline"), cd
    assert "filename*=UTF-8''" in cd, cd
    # ⚠️ 关键：不得出现 ascii 兜底名（`filename="..."`）
    assert 'filename="' not in cd, f"inline 分支不允许带 ascii 兜底名：{cd}"
    assert "____" not in cd, cd
    # 中文名能原样还原
    assert unquote(cd.split("filename*=UTF-8''", 1)[1].strip()) == "整改方案.pdf"
    assert resp.headers.get("content-type", "").startswith("application/pdf"), resp.headers.get("content-type")


def test_raw_sets_preview_headers(b3):
    """`nosniff` + 私有缓存，且不缓存成 public（附件属于个人/任务可见范围）。"""
    fid = _upload(b3, "运维日志.log", b"2026-12-08 12:00:00 INFO ok", "text/plain")["id"]
    resp = b3.client().get(f"{BASE}/files/{fid}/raw", headers=b3.headers("alice"))
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("x-content-type-options") == "nosniff"
    cache = resp.headers.get("cache-control", "")
    assert "private" in cache and "max-age=600" in cache, cache


def test_raw_text_content_is_original_bytes(b3):
    """文本附件：字节原样返回（前端 `blob.text()` 预览只读文本靠它）。"""
    body = "第一行\n第二行\n".encode("utf-8")
    fid = _upload(b3, "说明.txt", body, "text/plain")["id"]
    resp = b3.client().get(f"{BASE}/files/{fid}/raw", headers=b3.headers("alice"))
    assert resp.status_code == 200
    assert resp.content == body


# ====================================================================== 回归：下载接口行为不变
def test_download_still_attachment_and_double_written(b3):
    """`?download=1` 仍是 `attachment` 且仍是双写（`filename=` + `filename*=`）——默认值不变。"""
    fid = _upload(b3, "整改方案.pdf", b"%PDF-1.4 fake", "application/pdf")["id"]
    resp = b3.client().get(f"{BASE}/files/{fid}", params={"download": 1}, headers=b3.headers("alice"))
    assert resp.status_code == 200, resp.text
    cd = _disposition(resp)
    assert cd.startswith("attachment"), cd
    assert 'filename="' in cd, f"下载接口必须保留 ascii 兜底名：{cd}"
    assert "filename*=UTF-8''" in cd, cd
    assert unquote(cd.split("filename*=UTF-8''", 1)[1].strip()) == "整改方案.pdf"


def test_content_disposition_default_is_attachment():
    """函数级回归：不传 `disposition` 时输出与老实现**逐字节一致**（双写 + ascii 兜底）。"""
    from app.modules.file.router import _content_disposition

    cd = _content_disposition("整改方案.pdf")
    assert cd == "attachment; filename=\"____.pdf\"; filename*=UTF-8''%E6%95%B4%E6%94%B9%E6%96%B9%E6%A1%88.pdf", cd
    # 显式传 attachment 与默认完全等价
    assert _content_disposition("整改方案.pdf", disposition="attachment") == cd
    # 纯 ASCII 名在下载分支里保留可读名
    assert _content_disposition("report.xlsx") == "attachment; filename=\"report.xlsx\"; filename*=UTF-8''report.xlsx"


# ====================================================================== 详情：screenshots[].mime
def test_task_detail_screenshots_include_mime(b3):
    """`GET /tasks/{id}` 的 `screenshots[]` 必须带 `mime`（前端无扩展名时按 MIME 选图标）。"""
    task = _create(b3)
    tid = task["id"]
    # 走问题描述附件接口挂附件（与详情读 screenshots 是同一条 `file_object.biz_type=task` 数据源）
    pdf = _upload(b3, "附件.pdf", b"%PDF-1.4 fake", "application/pdf")
    no_ext = _upload(b3, "noext", b"raw", "text/plain")
    api_ok(
        b3.client().patch(f"{BASE}/tasks/{tid}/problem", json={"file_ids": [pdf["id"], no_ext["id"]]}, headers=b3.headers("alice"))
    )
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    shots = {s["name"]: s for s in detail["screenshots"]}
    assert pdf["filename"] in shots and no_ext["filename"] in shots, detail["screenshots"]
    for s in detail["screenshots"]:
        assert "mime" in s, f"screenshots[] 缺 mime：{s}"
    # 无扩展名的文件也能量出类型（图标兜底的关键场景）
    assert shots["noext"]["mime"] == "text/plain"
    assert shots["附件.pdf"]["mime"] == "application/pdf"
