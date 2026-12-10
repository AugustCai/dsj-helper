"""文件路由（docs/10 §8）：`/api/v1/files*`、`/api/v1/public/shares/{token}/files/{fid}`。"""
from __future__ import annotations

from urllib.parse import quote

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.core.errors import AppError, forbidden
from app.core.logging import get_logger
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.db.session import get_db
from app.modules.file import service

logger = get_logger(__name__)

router = APIRouter()

CONTENT_DISPOSITION_INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"}


@router.post("/files", status_code=201)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    biz_type: str | None = Form(default=None),
    biz_id: int | None = Form(default=None),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(get_current_user),
):
    data = await file.read()
    mime = file.content_type
    is_image = bool(mime and mime.startswith("image/")) or _is_image_name(file.filename)
    out = service.upload(
        db,
        data=data,
        filename=file.filename or "file",
        mime=mime,
        is_image=is_image,
        user_id=current.id,
        biz_type=biz_type,
        biz_id=biz_id,
    )
    db.commit()
    return out


def _is_image_name(name: str | None) -> bool:
    ext = (name or "").lower().rsplit(".", 1)[-1]
    return ext in {"png", "jpg", "jpeg", "gif", "webp", "svg"}


@router.get("/files/{file_id}")
def get_file(
    file_id: int,
    request: Request,
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(get_current_user),
):
    row = service.get_or_404(db, file_id)
    if not service.can_read(db, current, row):
        raise forbidden("无权访问该文件")
    data, mime, row = service.read_content(db, file_id)
    headers: dict[str, str] = {"Cache-Control": "private, max-age=600", "X-Content-Type-Options": "nosniff"}
    if download or mime not in CONTENT_DISPOSITION_INLINE:
        headers["Content-Disposition"] = _content_disposition(row.filename or f"file-{row.id}")
    return Response(content=data, media_type=mime, headers=headers)


def _content_disposition(filename: str, *, disposition: str = "attachment") -> str:
    """构造 Content-Disposition，**必须兼容非 ASCII 文件名**（中文名是常态）。

    ⚠️ HTTP 头只能是 latin-1，历史上直接写 `filename="测试.txt"` 会在 Starlette
    编码响应头时抛 `UnicodeEncodeError: 'latin-1' codec can't encode` → 下载接口 **500**，
    表现为"附件下载报错"（只要文件名带中文就必挂）。

    按 RFC 6266 / RFC 5987 双写：
    - `filename=` 给 ASCII 兜底名（非 ASCII 字符替换为 `_`，防老旧客户端乱码）；
    - `filename*=UTF-8''<percent-encoded>` 给现代浏览器还原成正确中文名。

    `disposition` 默认 `attachment`（下载），**默认行为一个字都不变**；只有内联预览
    （`/files/{id}/raw`）传 `inline`。
    """
    name = (filename or "download").replace("\r", "").replace("\n", "")
    # RFC 5987 编码（quote 保留 . - _ ~，其余全部百分号编码）
    encoded = quote(name, safe="")
    if disposition != "inline":
        # 纯 ASCII 兜底名：去掉引号/路径分隔符等会破坏头部的字符，非 ASCII 一律换成 _
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\/' else "_" for ch in name) or "download"
        return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
    # ⚠️ inline 分支**故意不带 ascii 兜底名**（docs/19 §3.23.5 坑 1）：
    # 中文名 `整改方案.pdf` 的兜底名是 `____.pdf`，浏览器的文件名解析按 RFC 6266 **先看
    # `filename=` 再看 `filename*=`**（多数实现一旦拿到可用的 ascii 名就不再回退），
    # 于是 PDF 被当成"有名字的附件"而**触发下载**、内联预览失效；表现为预览框里一片空白。
    # 只给 `filename*=` 时浏览器才会用 UTF-8 真实名去渲染（文件名只影响"另存为"的默认名）。
    return f"inline; filename*=UTF-8''{encoded}"


@router.delete("/files/{file_id}")
def delete_file(file_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    row = service.get_or_404(db, file_id)
    if not (current.is_admin or row.uploaded_by == current.id):
        raise forbidden("只能删除自己上传的文件")
    out = service.delete_file(db, file_id)
    db.commit()
    return out


@router.get("/public/shares/{token}/files/{file_id}")
def public_share_file(token: str, file_id: int, request: Request, sig: str | None = None, db: Session = Depends(get_db)):
    """免登录分享页图片：`?sig=` 短期签名校验（同时校验 share 未失效）。"""
    from app.modules.task.service import _find_share, _assert_share_alive  # noqa: SLF001

    share = _find_share(db, token)
    _assert_share_alive(share)
    if not service.verify_file_sig(file_id, sig, token):
        raise AppError("SIGNATURE_INVALID", "文件签名无效或已过期", 403)
    data, mime, row = service.read_content(db, file_id)
    headers = {"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
    if mime not in CONTENT_DISPOSITION_INLINE:
        headers["Content-Disposition"] = f'attachment; filename="file-{row.id}"'
    return Response(content=data, media_type=mime, headers=headers)


@router.get("/files/{file_id}/meta")
def file_meta(file_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)) -> dict[str, Any]:
    row = service.get_or_404(db, file_id)
    if not service.can_read(db, current, row):
        raise forbidden("无权访问该文件")
    return service.serialize(db, row)


@router.get("/files/{file_id}/raw")
def file_raw(file_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    """任务附件**内联预览**用的字节端点（docs/19 §3.23.4）。

    与 `GET /files/{file_id}` 的区别只有响应头：这里**始终**以 `inline` 返回，
    让浏览器/前端 `fetch → blob` 拿到原始字节自己渲染（PDF / 图片 / 文本），
    而不是被当成附件触发下载。

    ⚠️ 鉴权必须与 `GET /files/{file_id}` **完全一致**（`service.can_read`：上传者 / 管理员 /
    任务可见人）——不能复用专项文档库的 `/documents/{did}/raw`，那套走 `_capability()`
    的专项成员判定，两套鉴权不能互换（AGENTS §5.17）。

    ⚠️ 路由位置：按项目约定（AGENTS §1「静态子路径必须定义在动态路由之前」，同 `/files/{file_id}/meta`），
    两段式静态子路径与单段 `{file_id}` 不同宽度不会互相抢占，但**不得**在它之前插入更宽的通配路由；
    前端调用方一律用完整路径 `/api/v1/files/{id}/raw`，不要拼成 `/files/raw`（后者会被当 id 解析 → 422）。
    """
    row = service.get_or_404(db, file_id)
    if not service.can_read(db, current, row):
        raise forbidden("无权访问该文件")
    # 用 read_content() 归一后的 mime：直接按文件名猜会把 PDF/文本猜成 octet-stream，
    # 而 octet-stream 一律不进内联白名单，预览就会退化成下载。
    data, mime, row = service.read_content(db, file_id)
    headers: dict[str, str] = {
        "Content-Type": mime,
        "Content-Disposition": _content_disposition(row.filename or f"file-{row.id}", disposition="inline"),
        # 不让浏览器按内容嗅探改类型（内联渲染 PDF/文本时是安全底线）
        "X-Content-Type-Options": "nosniff",
        # 私有缓存 10 分钟（与 GET /files/{file_id} 同口径）：反复预览同一附件不必重复拉字节；
        # 用 private 是因为附件属于个人/任务可见范围，绝不能被共享缓存（代理）留存
        "Cache-Control": "private, max-age=600",
    }
    return Response(content=data, media_type=mime, headers=headers)


# ====================================================================== 任务附件的服务端渲染
#
# **为什么需要这个端点**：浏览器没有 Office 渲染能力。文档库的 `/documents/{did}/render/html`
# 走 `project._capability()` 鉴权、吃的是"文档 id"，任务附件用不了。
# **渲染代码只有一份**：全部复用 `document_service` 的 `render_docx/render_xlsx/render_csv`，
# 这里只做"取字节 + 判大小 + 同构响应"，不复制任何渲染逻辑（AGENTS §5 的"不要重复实现"）。
_RENDER_EXTS = {"xlsx", "csv", "docx"}

# mime → 扩展名兜底表：只覆盖**能服务端渲染**的三种格式（其余格式前端自己处理，不需要在这里登记）
_RENDER_MIME_EXT = {
    "text/csv": "csv",
    "application/csv": "csv",
    "application/vnd.ms-excel": "csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}


def _render_ext(filename: str, mime: str) -> str:
    """判断这份附件该用哪个渲染器：**文件名优先，mime 兜底**。

    `POST /files` 不强制文件名带扩展名，而对象存储里 mime 是权威的；
    两处都判不出来 → 返回空串（调用方按 `TYPE_NOT_SUPPORTED` 降级下载）。
    """
    name = (filename or "").strip().lower()
    if "." in name:
        ext = name.rsplit(".", 1)[-1]
        if ext in _RENDER_EXTS:
            return ext
    return _RENDER_MIME_EXT.get((mime or "").split(";")[0].strip().lower(), "")


@router.get("/files/{file_id}/render/html")
def file_render_html(file_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    """任务附件的 HTML 渲染（Word / Excel / CSV 只读预览）。

    鉴权与 `GET /files/{file_id}` **完全一致**（`service.can_read`），不可见 → 403、未登录 → 401。

    响应结构与文档库 `render/html` 保持一致，前端可以复用同一段渲染代码：
    `{supported, reason?, message?, render: 'server_html', sheets: [{name, html, truncated}], limits}`。

    **失败一律 `supported=false` 而不是 500**（类型不支持 / 超 20MB / 文件损坏），
    前端据此降级为"下载查看"，绝不出现白框。
    """
    from app.modules.project import document_service as doc_svc
    from app.modules.project.document_service import MAX_DOC_PREVIEW_BYTES

    row = service.get_or_404(db, file_id)
    if not service.can_read(db, current, row):
        raise forbidden("无权访问该文件")
    # 取扩展名：**先看文件名，再退回 mime**。
    # 为什么要有 mime 兜底：`POST /files` 允许客户端不带扩展名（或名字里没有点），
    # 而 csv 这类格式在 mime 里是可判定的；只看文件名会让"明细.csv 但 mime=text/plain"以外的情况
    # 一律落到 TYPE_NOT_SUPPORTED（前端表现为"明明能渲染却说只支持下载"）。
    ext = _render_ext(row.filename or "", row.mime or "")
    base = {"file_id": row.id, "name": row.filename, "ext": ext, "size": row.size, "sheets": []}
    if ext not in _RENDER_EXTS:
        return JSONResponse(
            {**base, "supported": False, "reason": "TYPE_NOT_SUPPORTED",
             "message": "该格式不支持在线预览，请下载后用本地软件打开"},
            headers=_RENDER_HEADERS,
        )
    if (row.size or 0) > MAX_DOC_PREVIEW_BYTES:
        return JSONResponse(
            {**base, "supported": False, "reason": "TOO_LARGE",
             "message": f"文件超过 {MAX_DOC_PREVIEW_BYTES // (1024 * 1024)}MB，已提供下载"},
            headers=_RENDER_HEADERS,
        )
    try:
        data, _mime, row = service.read_content(db, file_id)
    except AppError as exc:
        return JSONResponse(
            {**base, "supported": False, "reason": "READ_FAILED", "message": exc.message},
            headers=_RENDER_HEADERS,
        )
    try:
        if ext == "docx":
            rendered = doc_svc.render_docx(data)
            sheets = [{"name": "正文", "html": rendered["html"], "truncated": rendered["truncated"]}]
            out = {**base, "supported": True, "render": "server_html", "sheets": sheets,
                   "limits": {"max_blocks": doc_svc.DOCX_MAX_BLOCKS,
                              "max_image_bytes": doc_svc.DOCX_MAX_IMAGE_BYTES,
                              "max_image_total_bytes": doc_svc.DOCX_MAX_IMAGE_TOTAL_BYTES}}
            if rendered["message"]:
                out["message"] = rendered["message"]
            return JSONResponse(out, headers=_RENDER_HEADERS)
        sheets = doc_svc.render_xlsx(data) if ext == "xlsx" else doc_svc.render_csv(data)
        return JSONResponse(
            {**base, "supported": True, "render": "server_html", "sheets": sheets,
             "limits": {"max_rows": doc_svc.RENDER_MAX_ROWS if ext == "xlsx" else doc_svc.CSV_MAX_ROWS,
                        "max_cols": doc_svc.RENDER_MAX_COLS}},
            headers=_RENDER_HEADERS,
        )
    except AppError as exc:
        # 损坏 / 非法文件：降级为下载（**不 500**，与文档库 render_html 同口径）
        return JSONResponse(
            {**base, "supported": False, "reason": "RENDER_FAILED", "message": exc.message},
            headers=_RENDER_HEADERS,
        )
    except Exception as exc:  # noqa: BLE001 - 兜底：任何意外都降级，绝不 500
        logger.warning("附件渲染异常 file_id=%s: %s", row.id, type(exc).__name__)
        return JSONResponse(
            {**base, "supported": False, "reason": "RENDER_FAILED",
             "message": "文件无法解析（可能已损坏），请下载后用本地软件打开"},
            headers=_RENDER_HEADERS,
        )


# 渲染结果是 JSON（前端拿 `sheets[].html` 插 DOM），CSP 只是额外一层保险：禁脚本/外连
_RENDER_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'",
    "Cache-Control": "private, max-age=60",
}


__all__ = ["router"]
