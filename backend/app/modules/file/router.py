"""文件路由（docs/10 §8）：`/api/v1/files*`、`/api/v1/public/shares/{token}/files/{fid}`。"""
from __future__ import annotations

from urllib.parse import quote

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.errors import AppError, forbidden
from app.core.permissions import CurrentUser, get_current_user, require_perm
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
    current: CurrentUser = Depends(require_perm("task:create", "task:edit", "resource:write", "report:view:team", "system:config")),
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


def _content_disposition(filename: str) -> str:
    """构造 Content-Disposition，**必须兼容非 ASCII 文件名**（中文名是常态）。

    ⚠️ HTTP 头只能是 latin-1，历史上直接写 `filename="测试.txt"` 会在 Starlette
    编码响应头时抛 `UnicodeEncodeError: 'latin-1' codec can't encode` → 下载接口 **500**，
    表现为"附件下载报错"（只要文件名带中文就必挂）。

    按 RFC 6266 / RFC 5987 双写：
    - `filename=` 给 ASCII 兜底名（非 ASCII 字符替换为 `_`，防老旧客户端乱码）；
    - `filename*=UTF-8''<percent-encoded>` 给现代浏览器还原成正确中文名。
    """
    name = (filename or "download").replace("\r", "").replace("\n", "")
    # 纯 ASCII 兜底名：去掉引号/路径分隔符等会破坏头部的字符，非 ASCII 一律换成 _
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\/' else "_" for ch in name) or "download"
    # RFC 5987 编码（quote 保留 . - _ ~，其余全部百分号编码）
    encoded = quote(name, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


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


__all__ = ["router"]
