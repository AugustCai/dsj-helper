"""文件业务层（docs/04 §8、docs/10 §8）：上传落对象存储 + 元数据落 `file_object`。

- 开发/测试 `STORAGE_BACKEND=local`（`LocalFileStore`），生产 MinIO（`S3FileStore`），接口一致；
- 图片 ≤10MB / 附件 ≤50MB（`validate_upload`）；
- 读取鉴权：登录用户需在数据范围内；分享页通过 `?sig=`（短期 HMAC 签名）或 config 同 token 校验。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, forbidden, not_found
from app.core.logging import get_logger
from app.core.storage import get_store, validate_upload
from app.core.timeutil import as_iso, now_utc
from app.modules.file.models import FileObject

logger = get_logger(__name__)

SIGN_TTL_SECONDS = 600  # 分享页图片短期签名 10 分钟


def _signing_key() -> bytes:
    return hashlib.sha256(f"{settings.SECRET_KEY}:file-sign".encode("utf-8")).digest()


def sign_file(file_id: int, share_token: str | None = None, ttl: int = SIGN_TTL_SECONDS) -> str:
    """生成短期签名：`{exp}.{hmac}`（分享页图片 URL 用）。"""
    exp = int(time.time()) + ttl
    payload = f"{file_id}:{share_token or ''}:{exp}".encode("utf-8")
    sig = hmac.new(_signing_key(), payload, hashlib.sha256).hexdigest()[:32]
    return f"{exp}.{sig}"


def verify_file_sig(file_id: int, sig: str | None, share_token: str | None = None) -> bool:
    if not sig or "." not in sig:
        return False
    exp_part, _, sig_part = sig.partition(".")
    try:
        exp = int(exp_part)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    payload = f"{file_id}:{share_token or ''}:{exp}".encode("utf-8")
    expected = hmac.new(_signing_key(), payload, hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, sig_part)


def file_url(file_obj_id: int, *, share_token: str | None = None) -> str:
    if share_token:
        return f"/api/v1/public/shares/{share_token}/files/{file_obj_id}?sig={sign_file(file_obj_id, share_token)}"
    return f"/api/v1/files/{file_obj_id}"


def upload(
    db: Session,
    *,
    data: bytes,
    filename: str,
    mime: str | None,
    is_image: bool,
    user_id: int | None,
    biz_type: str | None = None,
    biz_id: int | None = None,
) -> dict[str, Any]:
    mime = validate_upload(filename, mime, len(data), is_image)
    stored = get_store().put(data, filename or "file", mime)
    row = FileObject(
        object_key=stored.key,
        filename=(filename or "")[:255] or None,
        mime=stored.mime or mime,
        size=stored.size,
        sha256=stored.sha256,
        is_image=is_image,
        biz_type=biz_type,
        biz_id=biz_id,
        uploaded_by=user_id,
        created_at=now_utc(),
    )
    db.add(row)
    db.flush()
    return serialize(db, row, url=file_url(row.id))


def serialize(db: Session, row: FileObject, *, url: str | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "url": url or file_url(row.id),
        "filename": row.filename,
        "size": row.size,
        "mime": row.mime,
        "sha256": row.sha256,
        "is_image": bool(row.is_image),
        "biz_type": row.biz_type,
        "biz_id": row.biz_id,
        "uploaded_by": row.uploaded_by,
        "created_at": as_iso(row.created_at),
    }


def get_or_404(db: Session, file_id: int) -> FileObject:
    row = db.get(FileObject, file_id)
    if row is None:
        raise not_found("文件")
    return row


_EXT_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


def _mime_from_name(name: str | None) -> str | None:
    """按扩展名推断 mime（部分客户端上传时不带 Content-Type，row.mime 会是空）。"""
    ext = (name or "").lower().rsplit(".", 1)[-1]
    return _EXT_MIME.get(ext)


def read_content(db: Session, file_id: int) -> tuple[bytes, str, FileObject]:
    row = get_or_404(db, file_id)
    try:
        data, mime = get_store().get(row.object_key)
    except AppError:
        raise not_found("文件") from None
    # 顺序：上传时记录的 mime → 存储层返回的 mime → 按文件名推断 → 兜底。
    # 这里若直接回落 octet-stream，图片会被当成附件（Content-Disposition=attachment），
    # 一旦浏览器开始"下载"而不是内联渲染，正文里 `<img>` 就看不到图。
    if not row.mime and not mime:
        mime = _mime_from_name(row.filename)
    resolved = row.mime or mime or "application/octet-stream"
    if resolved == "application/octet-stream":
        resolved = _mime_from_name(row.filename) or resolved
    return data, resolved, row


def _owning_task_ids(db: Session, row: FileObject) -> list[int]:
    """这个文件"属于"哪些任务（用于判定可见范围）。

    ⚠️ **不能只信 `biz_id`**（历史 bug，见 `can_read` 注释）：
    1. `biz_type='task'` 且 `biz_id` 是**真实任务** → 就是它；
    2. `biz_type='task'` 且 `biz_id` 其实是**子任务 id** → 转换成该子任务的 `task_id`；
    3. `biz_type`/`biz_id` 为 NULL 的存量附件（旧前端上传时没带）→ 反查**引用了它的子任务**，
       取其 `task_id`。这一条是"负责人打不开子任务附件"的兜底：
       否则除上传者本人与管理员，任何人都读不了，而附件就挂在步骤上、负责人明明看得见它。

    返回去重后的任务 id 列表（正常情况只有一个）。
    """
    out: list[int] = []
    biz_id = getattr(row, "biz_id", None)
    if row.biz_type == "task" and biz_id:
        from app.modules.task.models import Task

        if db.get(Task, biz_id) is not None:
            out.append(int(biz_id))
        else:
            # 可能是子任务 id（早期实现把 biz_id 当成了子任务 id 存）
            from app.modules.task.models import TaskSubtask

            sub = db.get(TaskSubtask, biz_id)
            if sub is not None and sub.task_id:
                out.append(int(sub.task_id))
    # 反查引用：不论 biz_* 是否为空都跑（存量 NULL 数据的唯一补救途径）。
    # 命中多个任务说明数据异常，按"全部可见才可见"处理，宁可少放行也不越权。
    #
    # ⚠️ 这里在 **Python 侧**过滤，不用 `JSON_CONTAINS`：`task_subtask.file_ids` 是 SQLAlchemy `JSON`
    # 列，测试跑 SQLite、生产跑 MySQL，函数名/语义都不通用。每台任务服务器上带附件的子任务数量很小
    # （单任务 ≤20 个步骤），只取 `file_ids` 一列的成本远小于一次越权。
    from app.modules.task.models import TaskProgress, TaskSubtask

    id_str = str(int(row.id))
    for task_id, raw in db.execute(
        select(TaskSubtask.task_id, TaskSubtask.file_ids).where(TaskSubtask.file_ids.isnot(None))
    ).all():
        if not task_id or task_id in out:
            continue
        if isinstance(raw, (list, tuple)) and id_str in {str(x) for x in raw}:
            out.append(int(task_id))

    # 处理记录附件（流转动作 / 补记 / 子任务变更）：历史数据上传时没带 biz_*，
    # 只把 file_id 写进 `task_progress.file_ids` → 非上传者预览/下载 403。
    # 与子任务附件同一套兜底：按处理记录反查真实所属任务；SQL 侧先用 LIKE 粗筛，
    # Python 侧再做精确匹配（JSON 列在 SQLite/MySQL 的文本形态不同，最终仍按列表比对）。
    # 新写入的记录由 `_write_progress` / `_write_subtask_change` 当场挂到任务上（biz_type=task）。
    from sqlalchemy import String, cast

    for task_id, raw in db.execute(
        select(TaskProgress.task_id, TaskProgress.file_ids).where(
            TaskProgress.file_ids.isnot(None),
            cast(TaskProgress.file_ids, String).like(f"%{id_str}%"),
        )
    ).all():
        if not task_id or task_id in out:
            continue
        if isinstance(raw, (list, tuple)) and id_str in {str(x) for x in raw}:
            out.append(int(task_id))
    return out


def can_read(db: Session, user: Any, row: FileObject) -> bool:
    """登录用户读取：上传者/管理员可直接读；其余按所属任务的可见范围判定。

    ⚠️ **事故（"被指派人上传的附件，任务负责人下载报 403"）**：早期这里只看 `biz_id` 指向的那一条
    `task` 行。只要 `biz_type`/`biz_id` 没写对（旧前端上传不带、或存成了子任务 id），
    负责人就永远读不到——而**上传者本人走"本人上传"短路，一切正常**，所以只有"别人下载"才暴露。
    现在改为经 `_owning_task_ids()` 解析真实所属任务，拿不到归属的不放行（不静默放开）。
    """
    try:
        if getattr(user, "is_admin", False):
            return True
        if row.uploaded_by and row.uploaded_by == getattr(user, "id", None):
            return True
        from app.modules.task import service as task_service
        from app.modules.task.models import Task

        for task_id in _owning_task_ids(db, row):
            task = db.get(Task, task_id)
            if task is not None and task_service.can_view(task, db, user):
                return True
        return False
    except Exception:  # noqa: BLE001 - 依赖模块未就绪时保守拒绝
        return False


def delete_file(db: Session, file_id: int) -> dict[str, Any]:
    row = get_or_404(db, file_id)
    try:
        get_store().delete(row.object_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("delete object failed: %s", exc)
    db.delete(row)
    db.flush()
    return {"ok": True, "id": file_id}


__all__ = ["upload", "serialize", "get_or_404", "read_content", "can_read", "delete_file", "file_url", "sign_file", "verify_file_sig"]


def _b64(data: str) -> str:  # pragma: no cover - 预留
    return base64.b64encode(data.encode()).decode()


def check_forbidden(user: Any) -> None:  # pragma: no cover - 语义占位
    if user is None:
        raise forbidden()
