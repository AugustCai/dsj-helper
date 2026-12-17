"""异步导入业务层（docs/10 §14）。

**为什么必须异步**：台账 Excel 最大 500MB，若在 HTTP 请求里解析，一次导入就会把 API 容器打满
（阻塞事件循环 + 内存翻倍）且浏览器一关就前功尽弃。因此拆成两段：

1. **上传阶段（API 线程）**：`UploadFile` → `store.put_stream()` 1MB 分块落盘（不读进内存）→
   建 `import_job(status='queued')` → **立即返回 job_id**；
2. **解析阶段（worker 线程）**：`run_one()` 取一条 queued → `openpyxl(read_only=True)` 逐行迭代
   → 每 `IMPORT_BATCH_ROWS`(500) 行提交一次 → 边跑边更新 `processed/success/failed_rows`
   → 结束时写 success/failed + 失败明细 Excel（`result_file_key`，有效期 90 天）。

**全局并发 1**（`settings.IMPORT_CONCURRENCY`，4C 机器必须为 1，否则 OOM）：
- 提交侧：已有 queued/running 任务时再提交 → 429 `IMPORT_BUSY`；
- 消费侧：`run_one` 内部再校验一次（防多 worker 实例 / 竞态），已有一条 running 就本轮不取。

并发控制只用 **DB 状态**（不依赖 Redis，内网可降级）。
"""
from __future__ import annotations

import io
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, forbidden, not_found
from app.core.logging import get_logger
from app.core.permissions import CurrentUser
from app.core.storage import (
    IMPORT_EXTS,
    KIND_IMPORT,
    get_store,
    upload_limit,
    validate_upload,
)
from app.core.timeutil import as_iso, now_utc
from app.modules.importer import adapters as _adapters
from app.modules.importer.adapters import action_code_for, get_adapter
from app.modules.importer.models import (
    ACTIVE_IMPORT_STATUSES,
    BIZ_HOLIDAY,
    BIZ_RESOURCE,
    ST_CANCELLED,
    ST_FAILED,
    ST_QUEUED,
    ST_RUNNING,
    ST_SUCCESS,
    ImportJob,
)

logger = get_logger(__name__)

# 失败明细保留 90 天 / 临时文件保留 30 天（docs/10 §14 约束 5，由 worker.retention 清理）
ERRORS_RETENTION_DAYS = 90
TMP_FILE_RETENTION_DAYS = 30
# 失败行明细最多保留多少行（防止 500MB 全错时把明细文件撑到几个 GB）
MAX_ERROR_ROWS = 10000
PROGRESS_FLUSH_ROWS = 500


# ====================================================================== 并发控制
def active_count(db: Session, biz_type: str | None = None) -> int:
    """当前排队 + 运行中的任务数（`IMPORT_CONCURRENCY` 判定依据）。"""
    stmt = select(func.count()).select_from(ImportJob).where(ImportJob.status.in_(ACTIVE_IMPORT_STATUSES))
    if biz_type:
        stmt = stmt.where(ImportJob.biz_type == biz_type)
    return int(db.execute(stmt).scalar() or 0)


def assert_can_submit(db: Session, biz_type: str = BIZ_RESOURCE) -> None:
    """已有导入任务在排队/执行时拒绝新任务：429 `IMPORT_BUSY`（docs/10 §14）。"""
    limit = max(1, int(getattr(settings, "IMPORT_CONCURRENCY", 1) or 1))
    if active_count(db, biz_type) >= limit:
        raise AppError(
            "IMPORT_BUSY",
            "已有导入任务正在排队或执行，请等待其完成后再提交（全局同一时刻只允许 1 个导入任务）",
            429,
            {"limit": limit, "biz_type": biz_type},
        )


# ====================================================================== 创建任务
def create_job(
    db: Session,
    user: CurrentUser,
    *,
    file_name: str,
    size: int,
    biz_type: str = BIZ_RESOURCE,
    file_key: str | None = None,
    mime: str | None = None,
    sha256: str | None = None,
) -> ImportJob:
    """建一条 queued 记录（上传文件已由调用方流式落盘）。

    - 校验扩展名（`.xlsx/.xlsm/.csv`）与大小（≤ `MAX_IMPORT_BYTES`）；
    - **不允许在请求里解析**：这里只建记录，解析由 worker 的 importer 线程完成；
    - `biz_type` 白名单 = `adapters.ADAPTERS` 的 key（docs/23a §4.4，新增台账只加一行注册）。
    """
    # 白名单先于鉴权：未注册的类型明确 422，不走"缺权限"误导
    adapter = get_adapter(biz_type)
    _check_perm(user, biz_type)
    ext = _check_ext(file_name)
    validate_upload(file_name, mime, size, kind=KIND_IMPORT)
    assert_can_submit(db, biz_type)
    api_limit = upload_limit(KIND_IMPORT)
    if size > api_limit:
        raise AppError("FILE_TOO_LARGE", f"导入文件不能超过 {api_limit // (1024 * 1024)}MB", 413)

    job = ImportJob(
        biz_type=biz_type,
        file_name=(file_name or "")[:255],
        file_key=file_key,
        file_size=int(size),
        total_rows=0,
        processed_rows=0,
        success_rows=0,
        failed_rows=0,
        status=ST_QUEUED,
        created_by=user.id,
        created_at=now_utc(),
    )
    db.add(job)
    db.flush()
    logger.info("导入任务已入队 job=%s file=%s size=%s ext=%s", job.id, job.file_name, size, ext)
    return job


def _check_perm(user: CurrentUser, biz_type: str = BIZ_RESOURCE) -> None:
    """按 `biz_type` 取鉴权码（`adapters.ADAPTERS[biz_type].action_code`）；resource 仍是 `resource:import`。"""
    code = action_code_for(biz_type)
    if not user.has(code):
        raise forbidden(f"缺少权限：{code}")


def _check_ext(file_name: str) -> str:
    ext = Path(file_name or "").suffix.lower()
    if ext not in IMPORT_EXTS:
        raise AppError(
            "INVALID_FILE_TYPE",
            f"导入文件仅支持 {', '.join(sorted(IMPORT_EXTS))}：{file_name}",
            422,
        )
    return ext


def create_job_from_stream(
    db: Session,
    user: CurrentUser,
    *,
    fp: Any,
    file_name: str,
    size: int,
    mime: str | None = None,
    biz_type: str = BIZ_RESOURCE,
) -> ImportJob:
    """流式落盘 + 建 queued 记录（API 层用）。

    `fp` 是 `UploadFile.file`（同步文件对象）；**边收边写 1MB 分块**，不整体读内存。
    """
    # 白名单先于鉴权（与 `create_job` 同口径，避免不支持的 biz_type 被落盘成孤儿对象）
    get_adapter(biz_type)
    _check_perm(user, biz_type)
    _check_ext(file_name)
    validate_upload(file_name, mime, size, kind=KIND_IMPORT)
    assert_can_submit(db, biz_type)
    store = get_store()
    stored = store.put_stream(fp, file_name, mime or "application/octet-stream", size=int(size))
    job = create_job(
        db,
        user,
        file_name=file_name,
        size=stored.size,
        biz_type=biz_type,
        file_key=stored.key,
        mime=stored.mime,
    )
    return job


# ====================================================================== 查询 / 序列化
def get_job(db: Session, job_id: int, user: CurrentUser | None = None) -> ImportJob:
    job = db.get(ImportJob, job_id)
    if job is None:
        raise not_found("导入任务")
    if user is not None and not user.is_admin and job.created_by not in (None, user.id):
        raise not_found("导入任务")  # 越权返回 404，不暴露存在性
    return job


def serialize(job: ImportJob) -> dict[str, Any]:
    total = int(job.total_rows or 0)
    done = int(job.processed_rows or 0)
    return {
        "id": job.id,
        "biz_type": job.biz_type,
        "file_name": job.file_name,
        "file_size": int(job.file_size or 0),
        "status": job.status,
        "total_rows": total,
        "processed_rows": done,
        "success_rows": int(job.success_rows or 0),
        "failed_rows": int(job.failed_rows or 0),
        "progress": round(done / total, 4) if total > 0 else (1.0 if job.status == ST_SUCCESS else 0.0),
        "error_msg": job.error_msg,
        "has_errors": bool(job.failed_rows or 0),
        "result_file_key": job.result_file_key,
        "result_download_url": (f"/api/v1/imports/{job.id}/errors" if job.result_file_key else None),
        "created_by": job.created_by,
        "created_at": as_iso(job.created_at),
        "started_at": as_iso(job.started_at),
        "finished_at": as_iso(job.finished_at),
    }


def list_jobs(
    db: Session,
    user: CurrentUser,
    *,
    biz_type: str | None = None,
    status: str | None = None,
    mine_only: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """导入历史：普通用户只看自己的；管理员看全部（`mine_only=True` 时只给自己）。"""
    stmt = select(ImportJob)
    cnt = select(func.count()).select_from(ImportJob)
    conds = []
    if not user.is_admin or mine_only:
        conds.append(ImportJob.created_by == user.id)
    if biz_type:
        conds.append(ImportJob.biz_type == biz_type)
    if status:
        conds.append(ImportJob.status == status)
    for c in conds:
        stmt = stmt.where(c)
        cnt = cnt.where(c)
    total = int(db.execute(cnt).scalar() or 0)
    rows = (
        db.execute(stmt.order_by(ImportJob.created_at.desc(), ImportJob.id.desc()).offset((page - 1) * page_size).limit(page_size))
        .scalars()
        .all()
    )
    return [serialize(r) for r in rows], total


# ====================================================================== 取消
def request_cancel(db: Session, job_id: int, user: CurrentUser) -> ImportJob:
    """取消（仅 queued/running）。running 任务由 worker 在下一个批边界自行退出。"""
    job = get_job(db, job_id, user)
    if job.status == ST_QUEUED:
        job.status = ST_CANCELLED
        job.finished_at = now_utc()
        db.flush()
    elif job.status == ST_RUNNING:
        job.status = ST_CANCELLED
        db.flush()
    else:
        raise AppError("IMPORT_NOT_CANCELLABLE", f"任务已是 {job.status} 状态，无法取消", 409, {"status": job.status})
    logger.info("导入任务取消 job=%s by=%s", job_id, user.id)
    return job


def is_cancelled(db: Session, job_id: int) -> bool:
    """每个批边界检查一次（只读列，避免整行 ORM 开销）。"""
    try:
        st = db.execute(select(ImportJob.status).where(ImportJob.id == job_id)).scalar()
        return st == ST_CANCELLED
    except Exception:  # noqa: BLE001 - 取消判定失败不阻塞导入
        return False


# ====================================================================== 执行（worker 调用）
def claim_one(db: Session, biz_type: str | None = None) -> ImportJob | None:
    """取一条 queued → 置 running。**全局并发 1**：已有 running 时直接返回 None。"""
    limit = max(1, int(getattr(settings, "IMPORT_CONCURRENCY", 1) or 1))
    running = int(
        db.execute(select(func.count()).select_from(ImportJob).where(ImportJob.status == ST_RUNNING)).scalar() or 0
    )
    if running >= limit:
        return None
    stmt = select(ImportJob).where(ImportJob.status == ST_QUEUED)
    if biz_type:
        stmt = stmt.where(ImportJob.biz_type == biz_type)
    job = db.execute(stmt.order_by(ImportJob.created_at.asc(), ImportJob.id.asc())).scalars().first()
    if job is None:
        return None
    job.status = ST_RUNNING
    job.started_at = now_utc()
    db.commit()
    db.refresh(job)
    return job


def run_one(db: Session, *, file_stream: Any = None, on_tick: Any = None) -> dict[str, Any] | None:
    """消费一条 queued 任务并执行解析；没有任务返回 None。

    - `file_stream`：测试/本地场景直接给文件对象（跳过对象存储）；生产从 `store.open_stream(file_key)` 取；
    - `on_tick(stage, payload)`：**进度联动测试钩子**，解析过程中每行回调一次
      （stage ∈ `running` / `row` / `done`），测试可在此打断（模拟取消 / 模拟崩溃）；
    - 返回 `{"job_id", "status", "success_rows", "failed_rows", "processed_rows", "total_rows"}`。
    """
    job = claim_one(db)
    if job is None:
        return None
    return _run_claimed(db, job, file_stream=file_stream, on_tick=on_tick)


def run_job(
    db: Session, job: ImportJob, *, file_stream: Any = None, on_tick: Any = None
) -> dict[str, Any]:
    """执行指定任务（已 queued 的会先置 running；runner 已置 running 的直接解析）。"""
    if job.status == ST_QUEUED:
        job.status = ST_RUNNING
        job.started_at = now_utc()
        db.commit()
        db.refresh(job)
    return _run_claimed(db, job, file_stream=file_stream, on_tick=on_tick)


def _run_claimed(
    db: Session, job: ImportJob, *, file_stream: Any = None, on_tick: Any = None
) -> dict[str, Any]:
    """执行已认领的任务。

    **本函数只负责调度**（进度 flush / 取消检查 / 失败明细 / 状态收尾），业务解析一律经
    `adapters.get_adapter(job.biz_type)` 分派（docs/23a §4.4）——改造前这里硬绑定 resource_service。
    """
    job_id = job.id
    batch_rows = max(1, int(getattr(settings, "IMPORT_BATCH_ROWS", 500) or 500))
    user = _job_user(db, job)
    stats: dict[str, Any] = {
        "job_id": job_id,
        "status": ST_RUNNING,
        "total_rows": 0,
        "processed_rows": 0,
        "success_rows": 0,
        "failed_rows": 0,
    }
    wb = None
    opened = None
    try:
        # 未注册的 biz_type：在认领环节就失败（走下方 except → job=FAILED），不静默去跑资源导入
        adapter = get_adapter(job.biz_type)
        _reset_adapter(adapter)
        # 可选钩子（docs/33 P1）：让适配器按当次任务会话解析"运行期配置"（如内置台账字段显隐）。
        # 资源适配器无此方法，行为不变。必须在 open() 之前调用（表头匹配已依赖生效字段）。
        bind_db = getattr(adapter, "bind_db", None)
        if callable(bind_db):
            bind_db(db)
        opened = file_stream or _open_job_file(job)
        ws, col_index, wb = adapter.open(opened)
        errors: list[dict[str, Any]] = []
        success = failed = processed = 0
        truncated = False

        def _flush(status: str = ST_RUNNING) -> None:
            job.processed_rows = processed
            job.success_rows = success
            job.failed_rows = failed
            job.total_rows = max(int(job.total_rows or 0), processed)
            db.commit()

        for row_no, row in adapter.iter_rows(ws, col_index):
            if on_tick is not None:
                on_tick("row", {"row": row_no, "processed": processed})
            if processed % PROGRESS_FLUSH_ROWS == 0:
                _flush()
                if is_cancelled(db, job_id):
                    logger.info("导入任务在批边界被取消 job=%s", job_id)
                    _finish_cancelled(db, job, success=success, failed=failed, processed=processed)
                    stats.update(
                        status=ST_CANCELLED, processed_rows=processed, success_rows=success, failed_rows=failed
                    )
                    return stats
            result = adapter.parse_row(db, row, col_index, user)
            if result["ok"]:
                success += 1
            else:
                failed += 1
                if len(errors) < MAX_ERROR_ROWS:
                    errors.append({"row": row_no, "error": result["error"]})
                elif not truncated:
                    truncated = True
                    errors.append({"row": row_no, "error": f"失败行超过 {MAX_ERROR_ROWS} 行，后续仅计数不再记录明细"})
            processed += 1
            if processed % batch_rows == 0:
                _flush()

        total_rows = processed
        job.total_rows = total_rows
        job.processed_rows = processed
        job.success_rows = success
        job.failed_rows = failed
        job.error_msg = f"有 {failed} 行失败，可下载失败明细" if failed else None
        job.status = ST_SUCCESS
        job.finished_at = now_utc()
        db.commit()
        # 失败明细单独一步：生成失败不影响主结果
        if errors and failed:
            try:
                key = _write_error_file(job_id, job.file_name, errors)
                job.result_file_key = key
                db.commit()
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.warning("失败明细生成失败 job=%s：%s", job_id, exc)
        logger.info("导入完成 job=%s success=%s failed=%s", job_id, success, failed)
        stats.update(
            status=ST_SUCCESS,
            total_rows=total_rows,
            processed_rows=processed,
            success_rows=success,
            failed_rows=failed,
        )
        if on_tick is not None:
            on_tick("done", dict(stats))
        return stats
    except Exception as exc:  # noqa: BLE001 - 单任务失败不能拖垮 worker
        db.rollback()
        detail = exc.message if isinstance(exc, AppError) else f"{type(exc).__name__}: {exc}"
        logger.exception("导入任务失败 job=%s", job_id)
        try:
            job = db.get(ImportJob, job_id) or job
            job.status = ST_FAILED
            job.error_msg = (detail or "未知错误")[:2000]
            job.finished_at = now_utc()
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
        stats.update(status=ST_FAILED)
        if on_tick is not None:
            on_tick("done", dict(stats))
        return stats
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:  # noqa: BLE001
                pass
        if opened is not None and file_stream is None:
            try:
                opened.close()
            except Exception:  # noqa: BLE001
                pass


def _job_user(db: Session, job: ImportJob) -> CurrentUser:
    """还原发起人上下文（资源归属 / 权限判定用；发起人被删时退化为只判权限点）。"""
    from app.core.permissions import _load_user  # noqa: PLC2701 - 同仓复用

    user = _load_user(db, job.created_by) if job.created_by else None
    if user is None:
        # 鉴权码按 biz_type 取（resource → resource:import，与改造前一致）
        code = action_code_for(job.biz_type)
        user = CurrentUser(
            id=int(job.created_by or 0),
            username="importer",
            display_name="导入任务",
            org_id=None,
            is_admin=False,
            roles=[],
            permissions={code},
        )
    return user


def _reset_adapter(adapter: Any) -> None:
    """任务开始时重置 adapter 内部缓存（目前只有 `ResourceAdapter` 有任务级上下文）。"""
    reset = getattr(adapter, "reset", None)
    if callable(reset):
        reset()


def _open_job_file(job: ImportJob) -> Any:
    if not job.file_key:
        raise AppError("IMPORT_FILE_MISSING", "导入文件不存在（可能已被清理），请重新上传", 410)
    return get_store().open_stream(job.file_key)


def _finish_cancelled(db: Session, job: ImportJob, *, success: int, failed: int, processed: int) -> None:
    job.status = ST_CANCELLED
    job.processed_rows = processed
    job.success_rows = success
    job.failed_rows = failed
    job.error_msg = "用户已取消导入；已处理的行已入库"
    job.finished_at = now_utc()
    db.commit()


# ====================================================================== 失败明细
def _write_error_file(job_id: int, file_name: str, errors: list[dict[str, Any]]) -> str:
    data = build_error_workbook(file_name, errors)
    store = get_store()
    stored = store.put_stream(io.BytesIO(data), f"import-{job_id}-errors.xlsx", EXCEL_MIME, size=len(data))
    logger.info("失败明细已生成 job=%s rows=%s key=%s", job_id, len(errors), stored.key)
    return stored.key


EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def build_error_workbook(file_name: str, errors: list[dict[str, Any]]) -> bytes:
    """生成失败行明细 Excel（行号 + 原因），**只含失败行**。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "失败明细"
    ws.append(["原始文件", (file_name or "")[:200]])
    ws.append(["失败行数", len(errors)])
    ws.append([])
    ws.append(["Excel 行号", "失败原因"])
    for c in ws[4]:
        c.font = Font(bold=True)
    for e in errors:
        ws.append([int(e.get("row") or 0), str(e.get("error") or "")[:300]])
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 90
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def read_result_file(db: Session, job_id: int, user: CurrentUser) -> tuple[bytes, str]:
    """下载失败明细：`(content, filename)`。"""
    job = get_job(db, job_id, user)
    if not job.result_file_key:
        raise AppError("IMPORT_ERRORS_NOT_READY", "该任务没有失败行，或明细尚未生成", 404, {"status": job.status})
    try:
        content, _mime = get_store().get(job.result_file_key)
    except AppError as exc:
        raise AppError("IMPORT_ERRORS_EXPIRED", "失败明细文件已过期或被清理", 410) from exc
    base = (job.file_name or "import").rsplit(".", 1)[0][:80]
    return content, f"{base}-失败明细-{job.id}.xlsx"


# ====================================================================== retention
def purge_old_jobs(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """清理过期导入任务（临时文件 30 天 / 失败明细 90 天，docs/10 §14 约束 5）。

    只清对象存储与列表记录，**不物理删行**（保留审计线索），改为把 `file_key/result_file_key` 置空。
    """
    now = now or now_utc()
    result = {"files": 0, "error_files": 0}
    store = get_store()
    tmp_cutoff = now - timedelta(days=TMP_FILE_RETENTION_DAYS)
    err_cutoff = now - timedelta(days=ERRORS_RETENTION_DAYS)
    try:
        stale = (
            db.execute(
                select(ImportJob).where(
                    ImportJob.file_key.isnot(None),
                    ImportJob.finished_at.isnot(None),
                    ImportJob.finished_at < tmp_cutoff,
                )
            )
            .scalars()
            .all()
        )
        for job in stale:
            try:
                store.delete(job.file_key)  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001
                pass
            job.file_key = None
            result["files"] += 1
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("清理导入临时文件失败")
    try:
        stale_err = (
            db.execute(
                select(ImportJob).where(
                    ImportJob.result_file_key.isnot(None),
                    ImportJob.finished_at.isnot(None),
                    ImportJob.finished_at < err_cutoff,
                )
            )
            .scalars()
            .all()
        )
        for job in stale_err:
            try:
                store.delete(job.result_file_key)  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001
                pass
            job.result_file_key = None
            result["error_files"] += 1
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("清理导入失败明细失败")
    return result


__all__ = [
    "create_job",
    "create_job_from_stream",
    "get_job",
    "serialize",
    "list_jobs",
    "request_cancel",
    "claim_one",
    "run_one",
    "run_job",
    "build_error_workbook",
    "read_result_file",
    "active_count",
    "assert_can_submit",
    "purge_old_jobs",
    "SUPPORTED_BIZ_TYPES",
    "MAX_ERROR_ROWS",
    "ERRORS_RETENTION_DAYS",
    "TMP_FILE_RETENTION_DAYS",
    "BIZ_RESOURCE",
    "BIZ_HOLIDAY",
]


def __getattr__(name: str):
    """`SUPPORTED_BIZ_TYPES` 动态代理到 `adapters` 模块（PEP 562）。

    ⚠️ 不要改成 `from ...adapters import SUPPORTED_BIZ_TYPES`：那样在 import 时就固化成
    `('resource',)` 的快照，而 `register_adapter()` 是用 `global` **重新绑定**
    `adapters.SUPPORTED_BIZ_TYPES`（tuple 不可变），本模块的名字永远不会跟着变——
    `service.SUPPORTED_BIZ_TYPES` 会一直停在初始值，新注册的业务类型查不出来。
    """
    if name == "SUPPORTED_BIZ_TYPES":
        return _adapters.SUPPORTED_BIZ_TYPES
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
