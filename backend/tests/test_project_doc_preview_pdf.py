"""专项文档库 PDF 预览回归（docs/20a §3.3.2 P0-1，2026-12-10）。

背景（用户实测）：专项里的「2020年下半年上午试卷.pdf」点预览看不到内容。
根因是 `/documents/{id}/raw` 的两个响应头，**缺一不可**：

1. `Content-Disposition` 带了 ascii 兜底名 `2020________.pdf` —— 浏览器按 RFC 6266 先读
   `filename=`，拿到"可用名字"就不再回退 `filename*=`，于是把 PDF 当**附件**触发下载/白框；
2. `Content-Security-Policy: sandbox` —— 不带 allow-* 的 sandbox 把文档丢进**不透明源**，
   浏览器内置阅读器在那里渲染不稳。

本文件只测这两条（以及下载方向必须**保留**兜底名的对照），不重复 `test_project_doc.py`
里已有的鉴权/渲染用例。
"""
from __future__ import annotations

from urllib.parse import quote

import pytest

from tests.test_project_doc import _upload, as_member, env  # noqa: F401 - fixture 复用

# PDF 1.4 最小文件（`%%EOF` 必须在末尾 1024 字节内，浏览器/阅读器靠它判完整性）
MINIMAL_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj
trailer<</Root 1 0 R>>
%%EOF
"""

CHINESE_PDF_NAME = "2020年下半年上午试卷.pdf"


def _upload_pdf(as_member, project_id: int) -> int:
    r = _upload(as_member, project_id, CHINESE_PDF_NAME, MINIMAL_PDF)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["ext"] == "pdf"
    assert body["kind"] == "preview"
    return body["id"]


class TestPdfInlinePreview:
    def test_pdf_raw_is_inline_without_ascii_fallback(self, as_member, env):
        """PDF 预览头：`inline` + **只有 `filename*=`** + 没有 ascii 兜底名。

        兜底名（`2020________.pdf`）会让浏览器把响应当"有名字的附件"直接下载 —— 这就是
        用户看到的"预览看不到内容"。断言写成"不含 `filename=`"是为了以后有人加回来时会红。
        """
        did = _upload_pdf(as_member, env["project_id"])
        r = as_member.get(f"/api/v1/documents/{did}/raw")
        assert r.status_code == 200, r.text
        cd = r.headers["content-disposition"]
        assert cd.startswith("inline;"), cd
        # 关键断言：没有 ascii 兜底名
        assert 'filename="' not in cd, f"inline 分支不得带 ascii 兜底名：{cd}"
        assert f"filename*=UTF-8''{quote(CHINESE_PDF_NAME, safe='')}" in cd, cd
        # MIME 必须是真 PDF（octet-stream 不会进内联白名单）
        assert r.headers["content-type"].startswith("application/pdf")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.content == MINIMAL_PDF

    def test_pdf_raw_csp_does_not_sandbox(self, as_member, env):
        """CSP 不得把文档丢进不透明源（旧实现是 `Content-Security-Policy: sandbox`）。

        允许改成"不劫持源但掐断脚本/外连"的白名单策略，**唯一红线是没有 `sandbox` 指令**。
        """
        did = _upload_pdf(as_member, env["project_id"])
        r = as_member.get(f"/api/v1/documents/{did}/raw")
        assert r.status_code == 200, r.text
        csp = r.headers.get("content-security-policy", "")
        assert "sandbox" not in csp, f"CSP 不能让 PDF 阅读器失效：{csp}"
        # 但不能因此放飞：脚本/表单/插件一律禁止
        assert "default-src" in csp
        assert "script-src" not in csp or "'none'" in csp

    def test_download_keeps_ascii_fallback(self, as_member, env):
        """下载方向**必须**保留 ascii 兜底名（给"另存为"和老客户端用），与 inline 方向相反。"""
        did = _upload_pdf(as_member, env["project_id"])
        d = as_member.get(f"/api/v1/documents/{did}/download")
        assert d.status_code == 200, d.text
        cd = d.headers["content-disposition"]
        assert cd.startswith("attachment;"), cd
        assert 'filename="' in cd, cd
        ascii_part = cd.split('filename="')[1].split('"')[0]
        ascii_part.encode("latin-1")  # 必须能编码，否则 Starlette 编响应头 500
        assert f"filename*=UTF-8''{quote(CHINESE_PDF_NAME, safe='')}" in cd

    @pytest.mark.parametrize("name", ["报告.pdf", "plain.pdf", "带 空格 的名字.pdf"])
    def test_inline_header_is_ascii_safe(self, as_member, env, name):
        """`filename*=` 是百分号编码，响应头整体必须能按 latin-1 编码（否则 Starlette 500）。"""
        r = _upload(as_member, env["project_id"], name, MINIMAL_PDF)
        assert r.status_code == 201, r.text
        raw = as_member.get(f"/api/v1/documents/{r.json()['id']}/raw")
        assert raw.status_code == 200, raw.text
        raw.headers["content-disposition"].encode("latin-1")
