"""文件路由（docs/10 §8）：`/api/v1/files*`、`/api/v1/public/shares/{token}/files/{fid}`。"""
from __future__ import annotations

from urllib.parse import quote

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.errors import AppError, forbidden
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.db.session import get_db
from app.modules.file import service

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


__all__ = ["router"]
