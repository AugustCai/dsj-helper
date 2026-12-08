"""文件下载 —— 中文文件名不得导致 500（docs/10 §8）。

**踩坑**：`GET /api/v1/files/{id}?download=1` 曾直接写
`Content-Disposition: attachment; filename="测试.txt"`，
而 HTTP 头只能是 latin-1 → Starlette 编码响应头时抛
`UnicodeEncodeError: 'latin-1' codec can't encode` → **500**。
表现为"任务详情里下载附件报错"，且**只要文件名含中文就必挂**。

修复按 RFC 6266/5987 双写：`filename=`（ASCII 兜底）+ `filename*=UTF-8''<percent-encoded>`。
"""
from __future__ import annotations

from urllib.parse import unquote

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _upload(ctx, name: str, data: bytes = b"payload", mime: str = "text/plain") -> int:
    resp = ctx.client().post(f"{BASE}/files", files={"file": (name, data, mime)}, headers=ctx.headers("alice"))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _disposition(resp) -> str:
    return resp.headers.get("content-disposition", "")


def test_download_chinese_filename_does_not_fail(b3):
    """中文文件名下载必须 200 且带 RFC 5987 编码的文件名。"""
    fid = _upload(b3, "测试.txt")
    resp = b3.client().get(f"{BASE}/files/{fid}", params={"download": 1}, headers=b3.headers("alice"))
    assert resp.status_code == 200, resp.text
    cd = _disposition(resp)
    assert "attachment" in cd
    # filename* 必须存在并能还原出中文原名
    assert "filename*=UTF-8''" in cd, cd
    encoded = cd.split("filename*=UTF-8''", 1)[1].strip()
    assert unquote(encoded) == "测试.txt"


def test_download_chinese_with_spaces_and_brackets(b3):
    """空格、全角括号等同样不能炸（不是纯 ASCII 就会走同一路径）。"""
    # 图片扩展名必须配 image/* MIME，否则会被 `validate_upload` 判为非法图片类型
    cases = [
        ("运维日志 2026-12-08.log", "text/plain"),
        ("问题截图（1）.png", "image/png"),
        ("数据 明细(终版).xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ]
    for name, mime in cases:
        fid = _upload(b3, name, mime=mime)
        resp = b3.client().get(f"{BASE}/files/{fid}", params={"download": 1}, headers=b3.headers("alice"))
        assert resp.status_code == 200, f"{name}: {resp.text}"
        cd = _disposition(resp)
        assert unquote(cd.split("filename*=UTF-8''", 1)[1].strip()) == name


def test_download_ascii_filename_keeps_plain_name(b3):
    """纯 ASCII 名要保留可读的 `filename=`，老客户端也能拿到正确名字。"""
    fid = _upload(b3, "report.xlsx")
    resp = b3.client().get(f"{BASE}/files/{fid}", params={"download": 1}, headers=b3.headers("alice"))
    assert resp.status_code == 200
    cd = _disposition(resp)
    assert 'filename="report.xlsx"' in cd, cd


def test_ascii_fallback_strips_illegal_chars(b3):
    """中文名要降级成 `_`，不能把 `"` / 路径分隔符写进头部（会被注入或破坏解析）。"""
    from app.modules.file.router import _content_disposition

    cd = _content_disposition('恶意"名字/带路径.txt')
    plain = cd.split('filename="', 1)[1].split('"', 1)[0]
    assert '"' not in plain and "/" not in plain
    # 中文仍能通过 filename* 还原
    assert unquote(cd.split("filename*=UTF-8''", 1)[1]) == '恶意"名字/带路径.txt'


def test_download_without_param_on_document_forces_attachment(b3):
    """非图片不带 download 参数也应作为附件返回（不能内联渲染）。"""
    fid = _upload(b3, "说明.txt")
    resp = b3.client().get(f"{BASE}/files/{fid}", headers=b3.headers("alice"))
    assert resp.status_code == 200
    assert "attachment" in _disposition(resp)


# ====================================================================== 存储写入失败（v1.11）
def test_local_store_permission_denied_is_readable(tmp_path):
    """附件目录不可写时，必须返回**可读的错误码**，而不是裸 500 traceback。

    生产环境以 uid 10001 非 root 跑容器、附件目录是宿主卷；
    宿主目录属 root:root 时写入被拒，现场只看到"上传附件 500"。
    """
    import os

    from app.core.errors import AppError
    from app.core.storage import LocalFileStore

    d = tmp_path / "files"
    d.mkdir()
    store = LocalFileStore(str(d))
    os.chmod(d, 0o500)  # r-x：不可写
    try:
        import pytest

        with pytest.raises(AppError) as ei:
            store.put(b"x", "a.txt", "text/plain")
        assert ei.value.code == "STORAGE_PERMISSION_DENIED"
        assert "10001" in ei.value.message  # 提示里给出修复命令
    finally:
        os.chmod(d, 0o700)


def test_local_store_put_stream_permission_denied_is_readable(tmp_path):
    import io
    import os

    import pytest

    from app.core.errors import AppError
    from app.core.storage import LocalFileStore

    d = tmp_path / "files2"
    d.mkdir()
    store = LocalFileStore(str(d))
    os.chmod(d, 0o500)
    try:
        with pytest.raises(AppError) as ei:
            store.put_stream(io.BytesIO(b"x"), "a.txt", "text/plain")
        assert ei.value.code == "STORAGE_PERMISSION_DENIED"
    finally:
        os.chmod(d, 0o700)
        # 临时文件不能残留
        assert [p.name for p in d.iterdir() if p.name.endswith(".part")] == []
