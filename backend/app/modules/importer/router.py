"""异步导入 HTTP 路由（docs/10 §14）。

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/imports/resources` | multipart 上传台账（≤500MB）→ **流式落盘 + 建 queued 记录**，立即返回 `{import_job_id,status}` |
| GET  | `/api/v1/imports`          | 我的导入历史（管理员可看全部，`mine_only` 只看自己） |
| GET  | `/api/v1/imports/{id}`     | 进度 `{status,total_rows,processed_rows,success_rows,failed_rows,progress,...}` |
| GET  | `/api/v1/imports/{id}/errors` | 下载失败行明细（xlsx） |
| POST | `/api/v1/imports/{id}/cancel` | 取消（仅 queued/running） |

**关键约束**（docs/10 §14 实现约束 1/4）：
- 上传**流式落盘**（`UploadFile.file` → `put_stream` 1MB 分块），绝不 `await file.read()` 整体读内存；
- **API 只入队不解析**：本路由内不做任何 openpyxl 解析，解析由 worker 的 importer 线程完成；
- 已有排队/运行中的任务时再提交 → 429 `IMPORT_BUSY`（全局并发 1）；
- 超过 `MAX_IMPORT_BYTES`(500MB) → 413（同时用 Content-Length 前置拦截，避免白传 500MB）。

路由顺序：静态子路径（`/imports/resources`）在 `{job_id}` 之前定义（AGENTS.md 路由约定）。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, validation_error
from app.core.logging import get_logger
from app.core.pagination import make_page, parse_page
from app.core.permissions import CurrentUser, require_action, require_page
from app.db.session import get_db
from app.modules.importer import service
from app.modules.importer.models import BIZ_RESOURCE, IMPORT_STATUSES

logger = get_logger(__name__)

router = APIRouter()

EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _declared_size(request: Request) -> int | None:
    """从 Content-Length 读声明大小（multipart 含边界开销，仅供前置拦截用）。"""
    raw = request.headers.get("content-length")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


@router.post("/imports/resources", response_model=dict, status_code=202)
async def upload_resource_import(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("res.import")),
) -> dict[str, Any]:
    """上传台账并创建异步导入任务（**立即返回，不在请求内解析**）。"""
    limit = int(settings.MAX_IMPORT_BYTES)
    declared = _declared_size(request)
    if declared is not None and declared > limit:
        # 前置拦截：不读 body 直接 413，避免客户端白传 500MB（Nginx 侧另有 510m 兜底）
        raise AppError(
            "FILE_TOO_LARGE",
            f"导入文件不能超过 {limit // (1024 * 1024)}MB",
            413,
            {"limit_bytes": limit, "declared_bytes": declared},
        )

    filename = file.filename or ""
    # UploadFile.file 是同步 SpooledTemporaryFile：小文件在内存、大文件自动落磁盘（Starlette 行为），
    # 我们只做 1MB 分块转发，绝不 `.read()` 整体读。
    fp = file.file
    try:
        size = _size_of(fp)
        job = service.create_job_from_stream(
            db,
            user,
            fp=fp,
            file_name=filename,
            size=size,
            mime=file.content_type,
            biz_type=BIZ_RESOURCE,
        )
        db.commit()
        db.refresh(job)
    finally:
        try:
            fp.close()
        except Exception:  # noqa: BLE001
            pass
    logger.info("导入任务已创建 job=%s file=%s size=%s", job.id, job.file_name, job.file_size)
    return {
        "import_job_id": job.id,
        "id": job.id,
        "status": job.status,
        "file_name": job.file_name,
        "file_size": int(job.file_size or 0),
        "message": "文件已上传，正在排队解析；请轮询 GET /api/v1/imports/{id} 查看进度",
    }


def _size_of(fp: Any) -> int:
    """取上传流长度（游标回卷到 0，供后续分块读取）。"""
    try:
        fp.seek(0, 2)
        size = int(fp.tell())
        fp.seek(0)
        return size
    except Exception as exc:  # noqa: BLE001
        raise validation_error("无法读取上传文件大小") from exc


@router.get("/imports", response_model=dict)
def list_imports(
    biz_type: str | None = Query(default=None),
    status: str | None = Query(default=None, description=f"可选：{','.join(IMPORT_STATUSES)}"),
    mine_only: bool = Query(default=False, description="管理员：只看自己提交的"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("res.import")),
) -> dict[str, Any]:
    params = parse_page(page=page, page_size=page_size, sort="-created_at")
    items, total = service.list_jobs(
        db,
        user,
        biz_type=biz_type,
        status=status,
        mine_only=mine_only,
        page=params.page,
        page_size=params.limit,
    )
    return make_page(items, total, params)


@router.get("/imports/{job_id}", response_model=dict)
def get_import(
    job_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("res.import")),
) -> dict[str, Any]:
    return service.serialize(service.get_job(db, job_id, user))


@router.get("/imports/{job_id}/errors")
def download_import_errors(
    job_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("res.import")),
) -> Response:
    """下载失败行明细（xlsx，含 Excel 行号 + 失败原因）。"""
    content, filename = service.read_result_file(db, job_id, user)
    return Response(
        content=content,
        media_type=EXCEL_MIME,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Content-Length": str(len(content)),
        },
    )


@router.post("/imports/{job_id}/cancel", response_model=dict)
def cancel_import(
    job_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("res.import")),
) -> dict[str, Any]:
    job = service.request_cancel(db, job_id, user)
    db.commit()
    db.refresh(job)
    return service.serialize(job)
