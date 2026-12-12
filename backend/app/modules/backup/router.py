"""数据备份接口（docs/29 §5.3）。

⚠️ **路由顺序铁律**：静态子路径 `/meta`、`/schedule` 必须定义在 `/{backup_id}` **之前**，
否则会被当成 id 解析 → 422（本项目反复踩过，AGENTS.md 有明文约定）。

权限口径：
- 读（列表/详情/meta/schedule）→ `require_action("sys.backup.read")`
- 手动备份 → `sys.backup.create`
- 下载     → `sys.backup.download`
- 删除     → `sys.backup.delete`
- 改定时   → `sys.backup.config`

⚠️ **传的是操作 key（`sys.backup.read`），不是权限码（`backup:view`）**：
项目口径是 `require_action(<action_key>)`，key 必须存在于 `permission_def.ACTIONS`；
`tests/test_access_catalog.py::test_every_referenced_action_key_is_defined` 会拦下写码名的写法
（历史上"配了权限但按钮不显示"就是因为前端/后端混用了两种写法）。

页面码是宿主页面 `menu:sys.settings`（`sys.backup` 是 `TabHiddenPageDef`，不单独发码），
所以这里**不写** `require_page("sys.backup")`（那会恒 403，见 permission_def 的 Tab 页说明）。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.errors import conflict, forbidden, not_found
from app.core.logging import get_logger
from app.core.permissions import CurrentUser, require_action
from app.db.session import get_db
from app.modules.audit import service as audit_service
from app.modules.backup import config_service, dumper, service
from app.modules.backup.schemas import (
    BackupCreateIn,
    BackupListOut,
    BackupMetaOut,
    BackupOut,
    ScheduleOut,
    ScheduleUpdateIn,
)

logger = get_logger(__name__)
router = APIRouter()


def _schedule_payload(db: Session) -> ScheduleOut:
    cfg = config_service.load_schedule(db)
    nxt = config_service.next_run_at(cfg)
    return ScheduleOut(
        **cfg.as_dict(),
        next_run_at=nxt,
        max_dom=config_service.MAX_DOM,
    )


# ====================================================================== 静态子路径（必须在 {backup_id} 之前）
@router.get("/system/backups/meta", response_model=BackupMetaOut)
def get_backup_meta(
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.backup.read")),
):
    """页面顶部：磁盘余量、统计、上次成功、下次定时执行时间。"""
    return service.meta(db)


@router.get("/system/backups/schedule", response_model=ScheduleOut)
def get_backup_schedule(
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.backup.read")),
):
    """读定时策略（含后端算好的 `next_run_at`）。"""
    return _schedule_payload(db)


@router.put("/system/backups/schedule", response_model=ScheduleOut)
def update_backup_schedule(
    payload: ScheduleUpdateIn = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("sys.backup.config")),
):
    """改定时策略。保存后返回**新的下次执行时间**，前端直接展示、不自己算。"""
    before = config_service.load_schedule(db).as_dict()
    try:
        config_service.save_schedule(db, payload.model_dump(exclude_none=True), user_id=user.id)
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=422, detail={"message": str(exc), "code": "INVALID_SCHEDULE"}
        ) from exc
    after = config_service.load_schedule(db).as_dict()
    audit_service.record(
        db,
        user,
        action="backup.schedule.update",
        target_type="backup_schedule",
        before=before,
        after=after,
        path="/system/backups/schedule",
    )
    db.commit()
    return _schedule_payload(db)


# ====================================================================== 列表 / 创建
@router.get("/system/backups", response_model=BackupListOut)
def list_backups(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    status: str | None = Query(None),
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.backup.read")),
):
    rows, total = service.list_backups(db, page=page, page_size=page_size, status=status)
    return BackupListOut(
        items=[BackupOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/system/backups", response_model=BackupOut, status_code=202)
def create_backup(
    payload: BackupCreateIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("sys.backup.create")),
):
    """立即备份 → **202 只入队**，由 worker 执行（与报告中心同款异步语义）。"""
    try:
        row = service.enqueue(db, triggered_by=user.id, source="manual", note=payload.note if payload else None)
    except service.BackupBusy as exc:
        raise conflict(
            "BACKUP_BUSY",
            "已有备份正在进行中，请等待完成后再试",
            {"filename": str(exc)},
        ) from exc
    audit_service.record(
        db,
        user,
        action="backup.create",
        target_type="backup",
        target_id=row.id,
        after={"filename": row.filename, "note": row.note},
        path="/system/backups",
    )
    db.commit()
    return BackupOut.model_validate(row)


# ====================================================================== 详情 / 下载 / 删除
@router.get("/system/backups/{backup_id}", response_model=BackupOut)
def get_backup(
    backup_id: int,
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.backup.read")),
):
    row = service.get(db, backup_id)
    if row is None:
        raise not_found("备份不存在")
    return BackupOut.model_validate(row)


@router.get("/system/backups/{backup_id}/download")
def download_backup(
    backup_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("sys.backup.download")),
):
    """下载 `.sql.gz`。只允许已成功的备份。"""
    row = service.get(db, backup_id)
    if row is None:
        raise not_found("备份不存在")
    if row.status != "success":
        raise conflict("BACKUP_NOT_READY", "该备份尚未成功完成，无法下载", {"status": row.status})
    try:
        path = dumper.resolve_path(row.filename)
    except dumper.BackupError as exc:
        raise conflict("BAD_FILENAME", str(exc)) from exc
    if not path.exists():
        raise conflict(
            "FILE_MISSING",
            "备份文件已丢失（可能被外部删除），请重新备份",
            {"filename": row.filename},
        )
    audit_service.record(
        db,
        user,
        action="backup.download",
        target_type="backup",
        target_id=row.id,
        after={"filename": row.filename, "size_bytes": row.size_bytes},
        path=f"/system/backups/{backup_id}/download",
    )
    db.commit()
    return FileResponse(
        path=str(path),
        media_type="application/gzip",
        filename=row.filename,
    )


@router.delete("/system/backups/{backup_id}")
def delete_backup(
    backup_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("sys.backup.delete")),
):
    """删除备份记录与文件（进行中的不允许删）。"""
    row = service.get(db, backup_id)
    if row is None:
        raise not_found("备份不存在")
    if row.status == "running":
        raise conflict("BACKUP_RUNNING", "备份正在执行中，无法删除", {"id": backup_id})
    snapshot = {"filename": row.filename, "status": row.status, "size_bytes": row.size_bytes}
    file_removed = service.delete_one(db, row)
    audit_service.record(
        db,
        user,
        action="backup.delete",
        target_type="backup",
        target_id=backup_id,
        before=snapshot,
        extra={"file_removed": file_removed},
        path=f"/system/backups/{backup_id}",
    )
    db.commit()
    return {"deleted": True, "file_removed": file_removed}
