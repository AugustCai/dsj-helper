"""专项文档库 HTTP 路由（docs/20 §9.3）。

**路由顺序铁律（AGENTS.md §1）**：静态子路径必须定义在任何 `/projects/{project_id}` 之前，
否则 `GET /projects/doc-kinds` 会被当成 `project_id` 解析 → 422。本文件因此：
1. 第一组 = `doc-kinds`（**必须保持在文件最前面**，且本 router 必须在 `registry.ROUTERS`
   里排在 `app.modules.project.router` **之前**注册）；
2. 第二组 = `/projects/{project_id}/folders|documents|trash`；
3. 第三组 = `/folders/{fid}`、`/documents/{did}/...`（不同前缀，不会被 `/projects/{id}` 抢）。

鉴权一律"双闸门"：角色级 `require_project_access()` / `require_action("proj.doc.*")`，
对象级 `document_service._capability()`（非成员 404）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.core.errors import AppError, not_found
from app.core.pagination import make_page, parse_page
from app.core.permissions import CurrentUser
from app.modules.project.access import require_project_access, require_project_action
from app.core.storage import STREAM_CHUNK_BYTES
from app.db.session import get_db
from app.modules.project import document_service as svc

router = APIRouter()

# 页面 / 操作权限点（由同伴A在 permission_def 中定义）
PAGE = "proj.detail"
ACT_UPLOAD = "proj.doc.upload"
ACT_DOWNLOAD = "proj.doc.download"
ACT_EDIT = "proj.doc.edit"
ACT_DELETE = "proj.doc.delete"

# 预览端点安全响应头（docs/20 §5.7：预览 = 攻击面扩大）
#
# ⚠️ **不能加 `Content-Security-Policy: sandbox`**（2026-12-10 用户实测：「2020年下半年上午试卷.pdf」打不开）。
# `sandbox`（不带任何 allow-*）会把文档丢进**不透明源**，浏览器内置 PDF 阅读器在那里渲染不稳：
# 表现为白框或直接触发下载。这条与 `filename=` 的 ascii 兜底名是两个独立成因，**必须一起修才对**
# （见 `document_service.content_disposition` 的 inline 分支与 docs/20a §3.3.2）。
#
# 现在改用的策略**不劫持源**（不加 sandbox），但把能"执行/外连"的路都掐死：
# - 内联图片（docx 正文里的 base64 图）要 `img-src data: blob:`；
# - docx 的排版是内联 style，要 `style-src 'unsafe-inline'`（只影响样式，不影响脚本）；
# - 不要脚本、不要表单、不要插件（PDF 阅读器是浏览器内建能力，不受 `object-src` 影响）。
_SAFE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; font-src data:",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "private, max-age=60",
}


# ====================================================================== 0. 类型字典（必须在最前）
@router.get("/projects/doc-kinds")
def get_doc_kinds(current: CurrentUser = Depends(require_project_access())) -> dict[str, Any]:
    """文件类型三档（**唯一事实来源**，前端不得硬编码扩展名，docs/20 §5.1）。

    `binary` 返回空数组：它是兜底档而不是枚举。
    """
    return svc.doc_kinds_payload(html_preview=svc.html_preview_enabled())


# ====================================================================== 1. 文件夹（项目级）
@router.get("/projects/{project_id}/folders/tree")
def folder_tree(
    project_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    return svc.folder_tree(db, project_id, current)


@router.post("/projects/{project_id}/folders", status_code=201)
def create_folder(
    project_id: int,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_UPLOAD)),
) -> dict[str, Any]:
    out = svc.create_folder(
        db,
        project_id,
        current,
        name=payload.get("name") or "",
        parent_id=payload.get("parent_id"),
        kind=payload.get("kind") or "normal",
        sort=int(payload.get("sort") or 0),
    )
    db.commit()
    return out


# ====================================================================== 2. 文档列表 / 上传（项目级）
@router.get("/projects/{project_id}/documents")
def list_documents(
    project_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
    folder_id: int | None = Query(default=None),
    root_only: bool = Query(default=False, description="只看根目录文件（与 folder_id 互斥，folder_id 优先）"),
    kind: str | None = Query(default=None),
    ext: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    uploaded_by: int | None = Query(default=None),
    trash: bool = Query(default=False),
    sort: str = Query(default="name", description="name/size/updated_at/created_at，前缀 - 表示倒序"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> Any:
    params = parse_page(page=page, page_size=page_size, sort=sort)
    items, total = svc.list_documents(
        db,
        project_id,
        current,
        folder_id=folder_id,
        root_only=root_only,
        kind=kind,
        ext=ext,
        keyword=keyword,
        uploaded_by=uploaded_by,
        trash=trash,
        page=params.page,
        page_size=params.limit,
        sort=sort,
    )
    return make_page(items, total, params)


@router.post("/projects/{project_id}/documents", status_code=201)
async def upload_document(
    project_id: int,
    request: Request,
    file: UploadFile = File(...),
    folder_id: int | None = Form(default=None),
    on_conflict: str = Form(default="rename"),
    description: str | None = Form(default=None),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_UPLOAD)),
) -> dict[str, Any]:
    """上传文档（**流式**：直接传 `UploadFile.file` 给 `store.put_stream`，禁止 `await file.read()`）。

    单文件上限 200MB，超限 **413** `FILE_TOO_LARGE`。
    """
    # Content-Length 先行拦截（超限直接在收字节前 413，不必等 Files 把 200MB 落盘）
    declared = _content_length(request)
    if declared is not None and declared > svc.MAX_DOC_BYTES + 64 * 1024:  # 留 multipart 边界余量
        raise AppError(
            svc.ERR_FILE_TOO_LARGE,
            f"单个文件不能超过 {svc.MAX_DOC_BYTES // (1024 * 1024)}MB",
            413,
            {"limit_bytes": svc.MAX_DOC_BYTES, "size": declared},
        )
    out = svc.upload_document(
        db,
        project_id,
        current,
        fp=file.file,
        filename=file.filename or "file",
        mime=file.content_type,
        folder_id=folder_id,
        on_conflict=on_conflict,
        description=description,
    )
    db.commit()
    return out


def _content_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


@router.get("/projects/{project_id}/trash")
def list_trash(
    project_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_DELETE)),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> Any:
    params = parse_page(page=page, page_size=page_size)
    items, total = svc.list_trash(db, project_id, current, page=params.page, page_size=params.limit)
    return make_page(items, total, params)


# ====================================================================== 3. 文件夹（文件夹级）
@router.put("/folders/{folder_id}")
def update_folder(
    folder_id: int,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    out = svc.update_folder(
        db,
        folder_id,
        current,
        name=payload.get("name"),
        parent_id=payload.get("parent_id"),
        move=("parent_id" in payload),
        kind=payload.get("kind"),
        sort=payload.get("sort"),
    )
    db.commit()
    return out


@router.delete("/folders/{folder_id}")
def delete_folder(
    folder_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_DELETE)),
    force: bool = Query(default=False),
) -> dict[str, Any]:
    out = svc.delete_folder(db, folder_id, current, force=force)
    db.commit()
    return out


@router.get("/folders/{folder_id}/rule")
def get_folder_rule(
    folder_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    out = svc.get_folder_rules(db, folder_id)
    return {"folder_id": folder_id, "rule": out or {}}


@router.put("/folders/{folder_id}/rule")
def set_folder_rule(
    folder_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    rule = payload.get("rule") if isinstance(payload.get("rule"), dict) else payload
    out = svc.set_folder_rule(db, folder_id, current, rule or None)
    db.commit()
    return {"folder_id": folder_id, "rule": out}


# ====================================================================== 4. 文档（文档级）
@router.get("/documents/{doc_id}")
def get_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    return svc.get_document(db, doc_id, current)


@router.put("/documents/{doc_id}")
def update_document(
    doc_id: int,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    out = svc.update_document(
        db,
        doc_id,
        current,
        name=payload.get("name"),
        folder_id=payload.get("folder_id"),
        move=("folder_id" in payload),
        description=payload.get("description"),
        tags=payload.get("tags"),
        set_description=("description" in payload),
    )
    db.commit()
    return out


@router.put("/documents/{doc_id}/move")
def move_document(
    doc_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    out = svc.update_document(db, doc_id, current, folder_id=payload.get("folder_id"), move=True, set_description=False)
    db.commit()
    return out


@router.post("/documents/{doc_id}/replace")
async def replace_document(
    doc_id: int,
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_UPLOAD)),
) -> dict[str, Any]:
    """重传为新版本（流式）。"""
    declared = _content_length(request)
    if declared is not None and declared > svc.MAX_DOC_BYTES + 64 * 1024:
        raise AppError(svc.ERR_FILE_TOO_LARGE, "文件过大", 413, {"limit_bytes": svc.MAX_DOC_BYTES, "size": declared})
    out = svc.replace_document(
        db, doc_id, current, fp=file.file, filename=file.filename or "file", mime=file.content_type
    )
    db.commit()
    return out


@router.delete("/documents/{doc_id}")
def trash_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_DELETE)),
) -> dict[str, Any]:
    out = svc.trash_document(db, doc_id, current)
    db.commit()
    return out


@router.delete("/documents/{doc_id}/purge")
def purge_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_DELETE)),
    confirm_name: str | None = Query(default=None, description="必须与文件名完全一致"),
) -> dict[str, Any]:
    out = svc.purge_document(db, doc_id, current, confirm_name=confirm_name)
    db.commit()
    return out


@router.post("/documents/{doc_id}/restore")
def restore_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_DELETE)),
) -> dict[str, Any]:
    out = svc.restore_document(db, doc_id, current)
    db.commit()
    return out


# ====================================================================== 5. 字节：下载（流式）/ 内联预览


@router.get("/documents/{doc_id}/download")
def download_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_DOWNLOAD)),
) -> StreamingResponse:
    """流式下载。`Content-Disposition` 用 RFC 5987 双写（**中文名必须**，否则编码响应头报 500）。"""
    fp, doc, mime = svc.open_document_stream(db, doc_id, current, count_download=True)
    db.commit()
    headers = {
        "Content-Disposition": svc.content_disposition(doc.name),
        "Content-Length": str(int(doc.size or 0)),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=0",
    }
    return StreamingResponse(_iter(fp), media_type=mime or "application/octet-stream", headers=headers)


@router.get("/documents/{doc_id}/raw")
def raw_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_DOWNLOAD)),
) -> StreamingResponse:
    """内联字节（预览用）：`Content-Disposition: inline`（**只发 `filename*=`**）+
    `X-Content-Type-Options: nosniff` + 不劫持源的 CSP（**不是 `sandbox`**，原因见 `_SAFE_HEADERS`）。

    ⚠️ 这两个头是"PDF 能不能在弹窗里显示"的**唯一决定因素**，改任何一个都会让专项文档与
    任务附件（`/files/{id}/raw`）表现不一致；回归用例见 `tests/test_project_doc_preview.py`。
    """
    fp, doc, mime = svc.open_document_stream(db, doc_id, current, count_download=False)
    db.commit()
    headers = {
        "Content-Disposition": svc.content_disposition(doc.name, inline=True),
        "Content-Length": str(int(doc.size or 0)),
        **_SAFE_HEADERS,
    }
    return StreamingResponse(_iter(fp), media_type=mime or "application/octet-stream", headers=headers)


def _iter(fp):
    """1MB 分块 yield（全程不整体读入内存），结束关闭底层流。"""
    try:
        while True:
            chunk = fp.read(STREAM_CHUNK_BYTES)
            if not chunk:
                break
            yield chunk
    finally:
        try:
            fp.close()
        except Exception:  # noqa: BLE001
            pass


# ====================================================================== 6. 预览渲染


@router.get("/documents/{doc_id}/render/html")
def render_html(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
) -> JSONResponse:
    """xlsx / csv → HTML 表格；docx → HTML 正文（**均已 html.escape**，零依赖 OOXML 解析）。

    超 20MB / 文件损坏 / 不支持的类型 → `supported=false` 让前端降级下载（**不 500**）。
    """
    out = svc.render_html(db, doc_id, current)
    db.commit()
    return JSONResponse(out, headers=_SAFE_HEADERS)


# ====================================================================== 7. 文本在线编辑


@router.get("/documents/{doc_id}/content")
def get_text_content(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    return svc.get_text(db, doc_id, current)


@router.put("/documents/{doc_id}/content")
def save_text_content(
    doc_id: int,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    if not isinstance(payload.get("text"), str):
        from app.core.errors import validation_error

        raise validation_error("text 必须是字符串")
    out = svc.save_text(
        db,
        doc_id,
        current,
        text=payload["text"],
        base_version=payload.get("base_version"),
        lock_token=payload.get("lock_token"),
        note=payload.get("note"),
        is_auto=bool(payload.get("is_auto")),
        encoding=payload.get("encoding"),
        eol=payload.get("eol"),
    )
    db.commit()
    return out


# ====================================================================== 8. 版本


@router.get("/documents/{doc_id}/versions")
def list_versions(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> Any:
    params = parse_page(page=page, page_size=page_size)
    items, total = svc.list_versions(db, doc_id, current, page=params.page, page_size=params.limit)
    return make_page(items, total, params)


@router.get("/documents/{doc_id}/versions/{version}/diff")
def version_diff(
    doc_id: int,
    version: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
    to: int = Query(..., description="对比的目标版本号"),
) -> dict[str, Any]:
    return svc.version_diff(db, doc_id, version, to, current)


@router.post("/documents/{doc_id}/versions/{version}/restore")
def restore_version(
    doc_id: int,
    version: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    out = svc.restore_version(db, doc_id, version, current, base_version=payload.get("base_version"))
    db.commit()
    return out



def get_version(
    doc_id: int,
    version: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    return svc.get_version(db, doc_id, version, current)


# ====================================================================== 9. 编辑锁


@router.post("/documents/{doc_id}/lock")
def acquire_lock(
    doc_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    ua = (request.headers.get("user-agent") or "")[:128] or None
    out = svc.acquire_lock(db, doc_id, current, client_info=ua)
    db.commit()
    return out


@router.get("/documents/{doc_id}/lock")
def read_lock(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    """读锁状态（进编辑器前调用，`held=true` 时显示"X 正在编辑"）。"""
    return svc.read_lock(db, doc_id, current)


@router.patch("/documents/{doc_id}/lock")
def heartbeat_lock(
    doc_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    out = svc.heartbeat_lock(
        db,
        doc_id,
        current,
        lock_token=payload.get("lock_token"),
        extend_base_version=payload.get("base_version"),
    )
    db.commit()
    return out


@router.post("/documents/{doc_id}/lock/heartbeat")
def heartbeat_lock_alias(
    doc_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
) -> dict[str, Any]:
    """`POST .../lock/heartbeat` 与 `PATCH .../lock` 等价（docs/20 §3.7 提到 heartbeat 路径）。"""
    return heartbeat_lock(doc_id, payload, db, current)


@router.delete("/documents/{doc_id}/lock")
def release_lock(
    doc_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_project_action(ACT_EDIT)),
    lock_token: str | None = Query(default=None),
    force: bool = Query(default=False),
) -> dict[str, Any]:
    out = svc.release_lock(db, doc_id, current, lock_token=lock_token, force=force)
    db.commit()
    return out


__all__ = ["router"]
