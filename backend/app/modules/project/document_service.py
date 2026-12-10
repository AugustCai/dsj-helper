"""专项文档库业务层（docs/20 §3.3~§3.7、§5、§6、§8.3）。

设计要点（改代码前必读）：

1. **文件类型判定只有一份**：`KIND_EDITABLE / KIND_PREVIEW / KIND_LEGACY` 三个集合与 `classify()`
   是本文件的唯一事实来源。判定顺序 **editable → preview → legacy → binary**，先命中先得；
   取**最后一段**扩展名（`a.tar.gz` → `gz` → binary）；含宏容器（`docm/xlsm/pptm/dotm/xltm/potm`）
   **硬性归 binary**（宏是攻击面，只要下载）；`pptx/odt/ods/odp` 归 binary（P0/P1 不渲染）。
   前端从 `GET /projects/doc-kinds` 拉取，**不得硬编码**。

2. **上传必须流式**（AGENTS.md §5 规则 15）：`store.put_stream(UploadFile.file, ...)`，禁止
   `await file.read()`。单文件上限 `MAX_DOC_BYTES`（200MB），超限 **413**。

3. **文本编码**：读 utf-8 → utf-8-sig → gb18030，**保存按读取时的编码回写**（gbk 文件保存后仍是 gbk，
   否则下游脚本乱码）；**保持原换行符**（CRLF/LF）；含 NUL → 422 `BINARY_CONTENT`；可编辑上限 2MB。

4. **编辑锁**一文档一把，TTL 90s；保存带 `base_version` → 不一致 409 `VERSION_CONFLICT`；
   token 不符 409 `LOCK_LOST`。

5. **版本**：每次上传/编辑/重传/回滚新建一行，保留最近 50 版（`trim_versions` 给 worker 调用）。

6. **回收站**：软删 `deleted_at` + `trash_expire_at = deleted_at + 30d`；`restore` / `purge(confirm_name)`。

7. **xlsx/csv → HTML**：openpyxl `read_only=True, data_only=True`；**每个单元格 `html.escape`**；
   限 5000 行 × 100 列；文件 > 20MB 不渲染（`supported=false`，让前端降级下载）。

8. **文件夹**：树一次返回（≤500，**内存组装**，不用递归 CTE 以兼容 SQLite），5 层上限，
   同层同名 409 `NAME_CONFLICT`，非空删除 409 `FOLDER_NOT_EMPTY`（可 force），移到自己子树 422 `CYCLE_MOVE`。

9. **双闸门**：角色级权限由 router 的 `require_action` 判定；"这个人能不能对这份文档做"由本模块
   `get_project + _capability` 判定；两者都过才允许。非成员一律 404（防探测）。
"""
from __future__ import annotations

import base64
import csv
import hashlib
import html
import io
import mimetypes
import re
import secrets
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Iterable

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError, conflict, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.permissions import CurrentUser
from app.core.storage import get_store
from app.core.textdiff import diff_stats, make_summary, unified_diff
from app.core.timeutil import as_iso, now_utc
from app.modules.audit.service import record as audit_record
from app.modules.project.document_models import (
    ProjectDocLock,
    ProjectDocument,
    ProjectDocumentVersion,
    ProjectFolder,
    ProjectFolderRule,
)
from app.modules.project.models import Project

logger = get_logger(__name__)

# ====================================================================== 常量（唯一事实来源）
KIND_EDITABLE = "editable"
KIND_PREVIEW = "preview"
KIND_LEGACY = "legacy"
KIND_BINARY = "binary"
KIND_ORDER = [KIND_EDITABLE, KIND_PREVIEW, KIND_LEGACY, KIND_BINARY]

EDITABLE_EXTS = {
    "txt", "md", "markdown", "sql", "yml", "yaml", "json", "xml", "ini", "conf", "cfg",
    "log", "sh", "py", "js", "ts", "java", "go", "properties", "toml", "env",
}
PREVIEW_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "pdf", "xlsx", "csv", "docx", "pptx"}
LEGACY_EXTS = {"doc", "xls", "ppt", "wps", "et", "dps"}
# **含宏容器硬性归 binary**（即使本质是 docx/xlsx）：宏是本链路唯一能"执行"的东西，绝不在线渲染
MACRO_CONTAINER_EXTS = {"docm", "xlsm", "pptm", "dotm", "xltm", "potm"}
# 明确只下载的容器格式（docs/20a §3.6：老格式与 ODF 容器没有可用的渲染路线）
# ⚠️ `pptx` **已从本清单移出**（docs/20a P2 已落地 `pptx-preview`）：它现在归 `preview` 档，
# 由前端 `PptxViewer.vue` 自己解析；放到这里就等于"永远只下载"，两者互斥。
BINARY_ONLY_EXTS = {"odt", "ods", "odp", "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "exe", "bin"}

# 渲染方式（前端按此选预览组件；`client_*` = 前端自己解析，服务端不参与）
RENDER = {
    "xlsx": "server_html",
    "csv": "server_html",
    "docx": "server_html",
    # pptx 由前端 `PptxViewer.vue`（pptx-preview）渲染：**服务端没有 PPT 渲染器**，
    # 所以它必须自带降级链（解析失败 / 超时 → 下载），见 `DocPreviewDialog`
    "pptx": "client_pptx",
    "odt": "none",
    "ods": "none",
    "odp": "none",
}

# 服务端渲染（HTML）支持的扩展名
SERVER_RENDER_EXTS = {"xlsx", "csv", "docx"}

# ---- 限额 ----
# **唯一事实来源是 `app/core/config.py` 的 settings**（docs/20 §11.4）：
# 这里只做"读取 + 兜底"，**禁止**在此处再写一份字面量（否则运维改 .env 不生效）。
from app.core.config import settings as _settings  # noqa: E402

MAX_DOC_BYTES = int(_settings.MAX_DOC_BYTES)                 # 单文件上传上限（默认 200MB）
MAX_DOC_EDIT_BYTES = int(_settings.MAX_DOC_EDIT_BYTES)       # 可在线编辑上限（默认 2MB）
MAX_DOC_PREVIEW_BYTES = int(_settings.MAX_DOC_PREVIEW_BYTES)  # 服务端渲染预览上限（默认 20MB）
DOC_VERSION_KEEP = int(_settings.DOC_VERSION_KEEP)           # 每文档保留版本数（默认 50）
DOC_TRASH_DAYS = int(_settings.DOC_TRASH_DAYS)               # 回收站保留天数（默认 30）
DOC_LOCK_TTL_SECONDS = int(_settings.DOC_LOCK_TTL_SECONDS)   # 编辑锁 TTL（默认 90s）
# 以下为**纯前端/本模块结构常量**，settings 里没有对应项：
DOC_HEARTBEAT_SECONDS = 30                   # 前端心跳间隔（仅下发给前端）
FOLDER_MAX_DEPTH = 5                         # 文件夹层级上限
FOLDER_MAX_COUNT = 500                       # 单专项文件夹上限（树一次返回）
MAX_UPLOAD_BATCH = 20                        # 单次多文件上限
MAX_TAGS = 10
RENDER_MAX_ROWS = 5000                       # 单 sheet 渲染行上限
RENDER_MAX_COLS = 100                        # 单 sheet 渲染列上限
CSV_MAX_ROWS = 2000                          # csv 渲染行上限（安全：防超大 csv 打爆内存）
# xlsx **带样式**渲染的字节分界（docs/20a §3.1 P0）：`read_only=False` 才拿得到 merged_cells / 样式对象，
# 但它会把整本工作簿读进内存 → 只对"小表"开放；超过就走 read_only=True 的无样式快速路径。
XLSX_STYLE_MAX_BYTES = 8 * 1024 * 1024       # 8MB
# ---- docx → HTML（零依赖：zipfile + xml.etree.ElementTree，**不引 python-docx / lxml**） ----
DOCX_MAX_BLOCKS = 3000                       # docx 段落/表格块渲染上限（与 xlsx 5000 行同口径）
DOCX_MAX_IMAGE_BYTES = 5 * 1024 * 1024       # 单张内联图片上限（超限跳过）
DOCX_MAX_IMAGE_TOTAL_BYTES = 20 * 1024 * 1024  # 内联图片总字节上限（超限跳过）
DOCX_MAX_TABLE_ROWS = 2000                   # 单表行上限（超限截断该表）
DOCX_MAX_TABLE_COLS = 50                     # 单表列上限（超限截断该表）
DOCX_MAX_ZIP_MEMBER_BYTES = 40 * 1024 * 1024  # 单个 zip 成员解压上限（防 zip 炸弹，document.xml 通常 <2MB）
DOCX_IMAGE_MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
    "bmp": "image/bmp", "webp": "image/webp", "tif": "image/tiff", "tiff": "image/tiff",
    "emf": "image/emf", "wmf": "image/wmf", "svg": "image/svg+xml",
}
DIFF_KEEP_LINES = 200                        # diff 落库上限

TRASH_KIND = "trash"

# ---- 错误码 ----
ERR_BINARY_CONTENT = "BINARY_CONTENT"
ERR_TEXT_TOO_LARGE = "TEXT_TOO_LARGE"
ERR_FILE_KIND_NOT_EDITABLE = "FILE_KIND_NOT_EDITABLE"
ERR_VERSION_CONFLICT = "VERSION_CONFLICT"
ERR_LOCK_HELD = "LOCK_HELD"
ERR_LOCK_LOST = "LOCK_LOST"
ERR_NAME_CONFLICT = "NAME_CONFLICT"
ERR_FOLDER_NOT_EMPTY = "FOLDER_NOT_EMPTY"
ERR_FOLDER_TOO_DEEP = "FOLDER_TOO_DEEP"
ERR_CYCLE_MOVE = "CYCLE_MOVE"
ERR_FILE_TOO_LARGE = "FILE_TOO_LARGE"
ERR_PREVIEW_UNSUPPORTED = "PREVIEW_UNSUPPORTED"
ERR_PROJECT_ARCHIVED = "PROJECT_ARCHIVED"

# ====================================================================== 类型判定


def _ext_of(filename: str) -> str:
    """取**最后一段**扩展名（小写）：`a.tar.gz` → `gz`、`X.MD` → `md`、无扩展名 → `""`。"""
    name = (filename or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in name.lstrip("."):
        return ""
    return name.rsplit(".", 1)[-1].lower()[:16]


def classify(filename: str) -> tuple[str, str]:
    """返回 `(ext, kind)`。**判定顺序 editable → preview → legacy → binary，先命中先得。**

    唯一事实来源：前端不得硬编码扩展名列表，一律从 `GET /projects/doc-kinds` 拉取。
    """
    ext = _ext_of(filename)
    if ext in MACRO_CONTAINER_EXTS:  # 硬性归 binary，哪怕 docm 本质是 docx
        return ext, KIND_BINARY
    if ext in EDITABLE_EXTS:
        return ext, KIND_EDITABLE
    if ext in PREVIEW_EXTS:
        return ext, KIND_PREVIEW
    if ext in LEGACY_EXTS:
        return ext, KIND_LEGACY
    return ext, KIND_BINARY


def normalize_mime(ext: str, filename: str) -> str:
    """归一 MIME（扩展名优先，避免浏览器传 `application/octet-stream` 而图片无法内联）。"""
    guessed = mimetypes.guess_type(filename or f"x.{ext}")[0]
    if guessed:
        return guessed.lower()[:128]
    fallback = {"md": "text/markdown", "sql": "text/plain", "yml": "text/yaml", "yaml": "text/yaml", "csv": "text/csv"}
    return fallback.get(ext, "application/octet-stream")


def doc_kinds_payload(*, html_preview: bool = False) -> dict[str, Any]:
    """`GET /projects/doc-kinds` 的响应（docs/20 §5.1）。

    **`binary` 返回空数组**：它是兜底档而不是枚举 —— 前端拿到"不在前三个数组里"就显示「仅下载」，
    后端把某格式从一个数组挪到另一个即可，前端零改动。
    """
    return {
        "version": 1,
        "kind_order": list(KIND_ORDER),
        "kinds": {
            KIND_EDITABLE: sorted(EDITABLE_EXTS),
            KIND_PREVIEW: sorted(PREVIEW_EXTS | ({"html"} if html_preview else set())),
            KIND_LEGACY: sorted(LEGACY_EXTS),
            KIND_BINARY: [],
        },
        "binary_only": sorted(BINARY_ONLY_EXTS | MACRO_CONTAINER_EXTS),
        "render": dict(RENDER),
        "edit_limits": {"max_bytes": MAX_DOC_EDIT_BYTES, "max_lines": 50000},
        "preview_limits": {
            "server_render_max_bytes": MAX_DOC_PREVIEW_BYTES,
            "csv_max_rows": CSV_MAX_ROWS,
            "sheet_max_rows": RENDER_MAX_ROWS,
            "sheet_max_cols": RENDER_MAX_COLS,
        },
        "upload_limit_mb": MAX_DOC_BYTES // (1024 * 1024),
        "upload_batch_max": MAX_UPLOAD_BATCH,
        "folder": {"max_depth": FOLDER_MAX_DEPTH, "max_count": FOLDER_MAX_COUNT},
        "version_keep": DOC_VERSION_KEEP,
        "trash_days": DOC_TRASH_DAYS,
        "lock": {"ttl_seconds": DOC_LOCK_TTL_SECONDS, "heartbeat_seconds": DOC_HEARTBEAT_SECONDS},
        "features": {
            "html_preview": bool(html_preview),
            "lo_convert": lo_convert_enabled(),
            # 前端渲染能力位（docs/20a §4 的口径）：前端按能力位决定用哪个渲染器，
            # **不要另外按扩展名硬编码**。这三个都已在 `web/` 里实现（P1/P2 落地）。
            "pdf_js": True,          # PdfViewer.vue（pdfjs-dist，老浏览器兜底）
            "docx_client": False,    # 预留：docx 目前走服务端渲染，客户端 docx-preview 未接入时保持 False
            "pptx_client": True,     # PptxViewer.vue（pptx-preview）
            "xlsx_client": True,     # ExcelViewer.vue（exceljs 高保真档）
        },
    }


# ====================================================================== 鉴权（双闸门 · 业务层）

CAP_UPLOAD = "upload"
CAP_DOWNLOAD = "download"
CAP_EDIT = "edit"
CAP_DELETE_DOC = "delete_doc"
CAP_VIEW = "view"


def _capability(db: Session, project: Project, user: CurrentUser) -> set[str]:
    """专项内能力集合。**实现只有一份**（同伴A `project/service._capability`），这里只做容错调用。

    优先用 `project/service._capability`；若尚未提供（并行开发期），退回本文件的本地实现，
    保证文档模块可独立 import / 独立测试。
    """
    try:
        from app.modules.project.service import _capability as ext_capability  # noqa: PLC0415

        caps = ext_capability(db, project, user)
        if isinstance(caps, (set, frozenset, list, tuple)):
            return set(caps)
    except (ImportError, AttributeError):
        pass
    except TypeError:
        pass
    return _capability_fallback(db, project, user)


def _capability_fallback(db: Session, project: Project, user: CurrentUser) -> set[str]:
    """本地兜底（同伴A 的 `_capability` 就绪前的等价实现，口径见 docs/20 §4.3）。"""
    from app.core.permissions import SCOPE_ALL

    if user.is_admin:
        return {CAP_VIEW, CAP_UPLOAD, CAP_DOWNLOAD, CAP_EDIT, CAP_DELETE_DOC,
                "manage_member", "archive", "settings", "manage_phase", "link_task", "invite"}
    if project.owner_id == user.id:
        return {CAP_VIEW, CAP_UPLOAD, CAP_DOWNLOAD, CAP_EDIT, CAP_DELETE_DOC,
                "manage_member", "archive", "settings", "manage_phase", "link_task", "invite"}
    from app.modules.project.models import ProjectMember

    member = db.execute(
        select(ProjectMember).where(ProjectMember.project_id == project.id, ProjectMember.user_id == user.id)
    ).scalars().first()
    if member is not None:
        if user.data_scope == SCOPE_ALL:
            return {CAP_VIEW, CAP_DOWNLOAD}
        return {CAP_VIEW, CAP_UPLOAD, CAP_DOWNLOAD, CAP_EDIT, CAP_DELETE_DOC, "invite"}
    # 组长（TEAM 范围）+ 本组组员参与 → 监督态：可看可下载，不可写
    from app.core.permissions import team_user_ids

    scope_ids = team_user_ids(db, user)
    if scope_ids:
        hit = db.execute(
            select(func.count()).select_from(ProjectMember).where(
                ProjectMember.project_id == project.id, ProjectMember.user_id.in_(scope_ids)
            )
        ).scalar()
        if hit:
            return {CAP_VIEW, CAP_DOWNLOAD}
    return set()


def _need(caps: set[str], cap: str, msg: str) -> None:
    if cap not in caps:
        raise forbidden(msg)


def _get_project_for_docs(db: Session, project_id: int, user: CurrentUser) -> tuple[Project, set[str]]:
    """取专项 + 能力；不可见 → 404（防探测）。**非成员（无 view）也 404**。"""
    from app.modules.project.service import get_project

    project = get_project(db, project_id, user)
    caps = _capability(db, project, user)
    if CAP_VIEW not in caps:
        # 组长监督态也是 view；连 view 都没有 = 不是成员 → 404，不暴露存在性
        raise not_found("专项")
    return project, caps


def _assert_not_archived(project: Project) -> None:
    if getattr(project, "status", "active") == "archived":
        raise validation_error("专项已归档，请先恢复", {"code": ERR_PROJECT_ARCHIVED})


# ====================================================================== 序列化


def _user_names(db: Session, ids: Iterable[int | None]) -> dict[int, str]:
    wanted = {int(i) for i in ids if i}
    if not wanted:
        return {}
    from app.modules.user.models import SysUser

    rows = db.execute(select(SysUser).where(SysUser.id.in_(wanted))).scalars().all()
    return {u.id: (u.display_name or u.username) for u in rows}


def serialize_document(doc: ProjectDocument, *, names: dict[int, str] | None = None) -> dict[str, Any]:
    names = names or {}
    return {
        "id": doc.id,
        "project_id": doc.project_id,
        "folder_id": doc.folder_id,
        "name": doc.name,
        "kind": doc.kind,
        "ext": doc.ext,
        "mime": doc.mime,
        "size": doc.size,
        "sha256": doc.sha256,
        "current_version": doc.current_version,
        "description": doc.description,
        "tags": doc.tags or [],
        "uploaded_by": doc.uploaded_by,
        "uploaded_by_name": names.get(doc.uploaded_by or 0),
        "updated_by": doc.updated_by,
        "updated_by_name": names.get(doc.updated_by or 0),
        "created_at": as_iso(doc.created_at),
        "updated_at": as_iso(doc.updated_at),
        "deleted_at": as_iso(doc.deleted_at),
        "deleted_by": doc.deleted_by,
        "trash_expire_at": as_iso(doc.trash_expire_at),
        "preview_status": doc.preview_status,
        "download_count": doc.download_count,
        "render": RENDER.get(doc.ext, "none"),
        "in_trash": doc.deleted_at is not None,
    }


def serialize_folder(f: ProjectFolder) -> dict[str, Any]:
    return {
        "id": f.id,
        "project_id": f.project_id,
        "parent_id": f.parent_id,
        "name": f.name,
        "kind": f.kind,
        "sort": f.sort,
        "created_by": f.created_by,
        "created_at": as_iso(f.created_at),
        "updated_at": as_iso(f.updated_at),
        "deleted_at": as_iso(f.deleted_at),
    }


def serialize_version(v: ProjectDocumentVersion, *, names: dict[int, str] | None = None) -> dict[str, Any]:
    names = names or {}
    return {
        "id": v.id,
        "document_id": v.document_id,
        "version": v.version,
        "size": v.size,
        "sha256": v.sha256,
        "mime": v.mime,
        "change_type": v.change_type,
        "diff_stat": v.diff_stat,
        "summary": v.summary,
        "is_auto": bool(v.is_auto),
        "created_by": v.created_by,
        "created_by_name": names.get(v.created_by or 0),
        "created_at": as_iso(v.created_at),
    }


def _doc_names(db: Session, docs: Iterable[ProjectDocument]) -> dict[int, str]:
    ids = set()
    for d in docs:
        ids.add(d.uploaded_by)
        ids.add(d.updated_by)
        ids.add(d.deleted_by)
    return _user_names(db, ids)


def actions_for(doc: ProjectDocument, caps: set[str], user: CurrentUser) -> dict[str, bool]:
    """当前用户对该文档可做的动作（前端据此渲染按钮，**服务端仍是最终判定**）。"""
    in_trash = doc.deleted_at is not None
    mine = doc.uploaded_by == user.id
    can_edit = CAP_EDIT in caps and not in_trash
    can_delete = CAP_DELETE_DOC in caps and not in_trash
    # 删除：负责人/管理员可删全部；普通成员**仅自己的**（docs/20 §5.6）
    can_trash = can_delete and (bool(user.is_admin) or mine or _is_manager(caps))
    return {
        "edit": can_edit,
        "download": CAP_DOWNLOAD in caps,
        "rename": can_edit,
        "move": can_edit,
        "delete": can_trash,
        "restore": CAP_DELETE_DOC in caps and in_trash and (bool(user.is_admin) or _is_manager(caps)),
        "purge": CAP_DELETE_DOC in caps and in_trash and (bool(user.is_admin) or _is_manager(caps)),
        "history": CAP_VIEW in caps,
    }


def _is_manager(caps: set[str]) -> bool:
    """`manage_member` 能力 = 负责人 / 专项管理员（能力集合里最接近的口径）。"""
    return "manage_member" in caps or "settings" in caps


# ====================================================================== 文件夹

_MAX_NAME_LEN = 255


def _clean_name(name: str | None, *, field: str = "名称") -> str:
    value = (name or "").strip().replace("\x00", "")
    if not value:
        raise validation_error(f"{field}不能为空")
    if len(value) > _MAX_NAME_LEN:
        raise validation_error(f"{field}不能超过 {_MAX_NAME_LEN} 个字符")
    if "/" in value or "\\" in value:
        raise validation_error(f"{field}不能包含 / 或 \\")
    if value in (".", ".."):
        raise validation_error(f"{field}不合法")
    return value


def _folder_depth_from(db: Session, project_id: int, parent_id: int | None, *, cache: dict[int, ProjectFolder] | None = None) -> int:
    """父链上有几层文件夹（不含自己）。防脏数据死循环：最多走 5*2 步。"""
    depth = 0
    cur = parent_id
    seen: set[int] = set()
    while cur:
        if cur in seen or depth > FOLDER_MAX_DEPTH * 2:
            break
        seen.add(cur)
        folder = (cache or {}).get(cur) or db.get(ProjectFolder, cur)
        if folder is None or folder.project_id != project_id:
            break
        depth += 1
        cur = folder.parent_id
    return depth


def _folder_or_404(db: Session, folder_id: int, project_id: int | None = None, *, include_deleted: bool = False) -> ProjectFolder:
    folder = db.get(ProjectFolder, folder_id)
    if folder is None or (project_id is not None and folder.project_id != project_id):
        raise not_found("文件夹")
    if folder.deleted_at is not None and not include_deleted:
        raise not_found("文件夹")
    return folder


def _assert_folder_name_free(
    db: Session,
    project_id: int,
    parent_id: int | None,
    name: str,
    *,
    exclude_folder: int | None = None,
    exclude_doc: int | None = None,
) -> None:
    """同层同名（`deleted_at IS NULL` 时唯一）：文件夹与文档**共用命名空间**。

    ⚠️ 若只判文件夹不判文档，会出现"文件夹 A 与文件 A 同层并存"，用户看到两个同名条目无法区分。
    """
    stmt = select(ProjectFolder.id).where(
        ProjectFolder.project_id == project_id,
        ProjectFolder.deleted_at.is_(None),
        ProjectFolder.name == name,
    )
    stmt = stmt.where(ProjectFolder.parent_id.is_(None) if parent_id is None else ProjectFolder.parent_id == parent_id)
    if exclude_folder:
        stmt = stmt.where(ProjectFolder.id != exclude_folder)
    if db.execute(stmt).first() is not None:
        raise conflict(ERR_NAME_CONFLICT, "已存在同名文件或文件夹", {"name": name, "parent_id": parent_id})
    dstmt = select(ProjectDocument.id).where(
        ProjectDocument.project_id == project_id,
        ProjectDocument.deleted_at.is_(None),
        ProjectDocument.name == name,
    )
    dstmt = dstmt.where(ProjectDocument.folder_id.is_(None) if parent_id is None else ProjectDocument.folder_id == parent_id)
    if exclude_doc:
        dstmt = dstmt.where(ProjectDocument.id != exclude_doc)
    if db.execute(dstmt).first() is not None:
        raise conflict(ERR_NAME_CONFLICT, "已存在同名文件或文件夹", {"name": name, "parent_id": parent_id})


def list_folders(db: Session, project_id: int, user: CurrentUser) -> list[ProjectFolder]:
    _get_project_for_docs(db, project_id, user)
    return list(
        db.execute(
            select(ProjectFolder)
            .where(ProjectFolder.project_id == project_id, ProjectFolder.deleted_at.is_(None))
            .order_by(ProjectFolder.sort.asc(), ProjectFolder.id.asc())
        ).scalars().all()
    )


def folder_tree(db: Session, project_id: int, user: CurrentUser) -> dict[str, Any]:
    """全量树（一次返回，≤500 文件夹）。**内存组装**（不用递归 CTE，SQLite/MySQL 一致）。"""
    _get_project_for_docs(db, project_id, user)
    folders = list(
        db.execute(
            select(ProjectFolder)
            .where(ProjectFolder.project_id == project_id, ProjectFolder.deleted_at.is_(None))
            .order_by(ProjectFolder.sort.asc(), ProjectFolder.id.asc())
        ).scalars().all()
    )
    truncated = len(folders) > FOLDER_MAX_COUNT
    folders = folders[:FOLDER_MAX_COUNT]
    # 每个文件夹下的**在用**文档数（一次 group by，禁止逐行查）
    counts = dict(
        db.execute(
            select(ProjectDocument.folder_id, func.count())
            .where(ProjectDocument.project_id == project_id, ProjectDocument.deleted_at.is_(None))
            .group_by(ProjectDocument.folder_id)
        ).all()
    )
    root_files = int(counts.get(None, 0) or 0)
    nodes: dict[int, dict[str, Any]] = {}
    for f in folders:
        nodes[f.id] = {**serialize_folder(f), "children": [], "doc_count": int(counts.get(f.id, 0) or 0)}
    roots: list[dict[str, Any]] = []
    for f in folders:
        node = nodes[f.id]
        parent = nodes.get(f.parent_id) if f.parent_id else None
        if parent is not None:
            parent["children"].append(node)
        else:
            roots.append(node)
    return {
        "project_id": project_id,
        "total": len(nodes),
        "truncated": truncated,
        "root_doc_count": root_files,
        "folders": roots,
    }


def create_folder(
    db: Session, project_id: int, user: CurrentUser, *, name: str, parent_id: int | None = None,
    kind: str = "normal", sort: int = 0,
) -> dict[str, Any]:
    project, caps = _get_project_for_docs(db, project_id, user)
    _need(caps, CAP_UPLOAD, "无权在专项内新建文件夹")
    _assert_not_archived(project)
    parent = None
    if parent_id is not None:
        parent = _folder_or_404(db, parent_id, project_id)
    depth = _folder_depth_from(db, project_id, parent_id)
    if depth + 1 > FOLDER_MAX_DEPTH:
        raise AppError(ERR_FOLDER_TOO_DEEP, f"文件夹层级不能超过 {FOLDER_MAX_DEPTH} 层", 422, {"max_depth": FOLDER_MAX_DEPTH})
    count = db.execute(select(func.count()).select_from(ProjectFolder).where(
        ProjectFolder.project_id == project_id, ProjectFolder.deleted_at.is_(None)
    )).scalar() or 0
    if int(count) >= FOLDER_MAX_COUNT:
        raise validation_error(f"单个专项文件夹不能超过 {FOLDER_MAX_COUNT} 个")
    clean = _clean_name(name, field="文件夹名")
    _assert_folder_name_free(db, project_id, parent_id, clean)
    if kind not in ("normal", "intake"):
        raise validation_error("kind 只能是 normal / intake")
    if kind == "intake":
        exists = db.execute(select(func.count()).select_from(ProjectFolder).where(
            ProjectFolder.project_id == project_id, ProjectFolder.kind == "intake", ProjectFolder.deleted_at.is_(None)
        )).scalar() or 0
        if int(exists):
            raise conflict("INTAKE_EXISTS", "该专项已有资料收集箱", {})
    now = now_utc()
    row = ProjectFolder(
        project_id=project_id, parent_id=parent_id, name=clean, kind=kind, sort=int(sort or 0),
        created_by=user.id, updated_by=user.id, created_at=now, updated_at=now,
    )
    db.add(row)
    db.flush()
    audit_record(db, user=user, action="project_doc.folder_create", target_type="project_folder",
                 target_id=row.id, after={"project_id": project_id, "name": clean, "parent_id": parent_id})
    return serialize_folder(row)


def update_folder(
    db: Session, folder_id: int, user: CurrentUser, *, name: str | None = None,
    parent_id: int | None = None, move: bool = False, kind: str | None = None, sort: int | None = None,
) -> dict[str, Any]:
    folder = _folder_or_404(db, folder_id)
    project, caps = _get_project_for_docs(db, folder.project_id, user)
    _need(caps, CAP_EDIT, "无权重命名/移动文件夹")
    _assert_not_archived(project)
    before = {"name": folder.name, "parent_id": folder.parent_id, "kind": folder.kind, "sort": folder.sort}
    if name is not None:
        clean = _clean_name(name, field="文件夹名")
        if clean != folder.name:
            _assert_folder_name_free(db, folder.project_id, folder.parent_id, clean, exclude_folder=folder.id)
            folder.name = clean
    if move:
        new_parent = parent_id
        if new_parent is not None:
            target = _folder_or_404(db, new_parent, folder.project_id)
            if target.id == folder.id:
                raise AppError(ERR_CYCLE_MOVE, "不能移动到自己的子文件夹", 422)
            if _is_descendant(db, folder.project_id, folder.id, target.id):
                raise AppError(ERR_CYCLE_MOVE, "不能移动到自己的子文件夹", 422)
            depth_above = _folder_depth_from(db, folder.project_id, new_parent)
            subtree_h = _subtree_height(db, folder.project_id, folder.id)
            if depth_above + 1 + subtree_h > FOLDER_MAX_DEPTH:
                raise AppError(ERR_FOLDER_TOO_DEEP, f"移动后层级超过 {FOLDER_MAX_DEPTH} 层", 422, {"max_depth": FOLDER_MAX_DEPTH})
        _assert_folder_name_free(db, folder.project_id, new_parent, folder.name, exclude_folder=folder.id)
        folder.parent_id = new_parent
    if kind is not None:
        if kind not in ("normal", "intake"):
            raise validation_error("kind 只能是 normal / intake")
        folder.kind = kind
    if sort is not None:
        folder.sort = int(sort)
    folder.updated_by = user.id
    folder.updated_at = now_utc()
    db.flush()
    audit_record(db, user=user, action="project_doc.folder_update", target_type="project_folder",
                 target_id=folder.id, before=before, after={"name": folder.name, "parent_id": folder.parent_id,
                                                           "kind": folder.kind, "sort": folder.sort})
    return serialize_folder(folder)


def _is_descendant(db: Session, project_id: int, ancestor_id: int, candidate_id: int) -> bool:
    """`candidate` 是否是 `ancestor` 的子孙（内存组装父链，最多走 20 步防脏数据死循环）。"""
    cur: int | None = candidate_id
    steps = 0
    while cur and steps < 20:
        if cur == ancestor_id:
            return True
        row = db.get(ProjectFolder, cur)
        cur = row.parent_id if row is not None and row.project_id == project_id else None
        steps += 1
    return False


def _subtree_height(db: Session, project_id: int, folder_id: int) -> int:
    """以 `folder_id` 为根的子树高度（自己算 1 层）。"""
    rows = db.execute(
        select(ProjectFolder.id, ProjectFolder.parent_id).where(
            ProjectFolder.project_id == project_id, ProjectFolder.deleted_at.is_(None)
        )
    ).all()
    children: dict[int | None, list[int]] = {}
    for fid, pid in rows:
        children.setdefault(pid, []).append(int(fid))

    def _h(fid: int, guard: int = 0) -> int:
        kids = children.get(fid) or []
        if not kids or guard > 20:
            return 1
        return 1 + max(_h(k, guard + 1) for k in kids)

    return _h(folder_id)


def delete_folder(db: Session, folder_id: int, user: CurrentUser, *, force: bool = False) -> dict[str, Any]:
    """删除文件夹：**非空直接删 → 409 `FOLDER_NOT_EMPTY`**；`force=true` 连文档一起进回收站。"""
    folder = _folder_or_404(db, folder_id)
    project, caps = _get_project_for_docs(db, folder.project_id, user)
    _need(caps, CAP_DELETE_DOC, "无权删除文件夹")
    _assert_not_archived(project)
    subtree = _subtree_ids(db, folder.project_id, folder.id, include_self=True)
    doc_count = int(db.execute(
        select(func.count()).select_from(ProjectDocument).where(
            ProjectDocument.project_id == folder.project_id,
            ProjectDocument.deleted_at.is_(None),
            ProjectDocument.folder_id.in_(subtree),
        )
    ).scalar() or 0)
    sub_count = len(subtree) - 1
    if (doc_count or sub_count) and not force:
        raise conflict(
            ERR_FOLDER_NOT_EMPTY,
            f"文件夹非空（{doc_count} 个文档、{sub_count} 个子文件夹），请先清空或强制删除",
            {"doc_count": doc_count, "sub_count": sub_count, "folder_id": folder.id},
        )
    now = now_utc()
    expire = now + timedelta(days=DOC_TRASH_DAYS)
    docs = db.execute(
        select(ProjectDocument).where(
            ProjectDocument.project_id == folder.project_id,
            ProjectDocument.deleted_at.is_(None),
            ProjectDocument.folder_id.in_(subtree),
        )
    ).scalars().all()
    for d in docs:
        d.deleted_at = now
        d.deleted_by = user.id
        d.trash_expire_at = expire
    for fid in subtree:
        f = db.get(ProjectFolder, fid)
        if f is not None and f.deleted_at is None:
            f.deleted_at = now
            f.deleted_by = user.id
    db.flush()
    audit_record(db, user=user, action="project_doc.folder_delete", target_type="project_folder", target_id=folder.id,
                 after={"force": bool(force), "docs": len(docs), "folders": len(subtree)})
    return {"ok": True, "deleted_docs": len(docs), "deleted_folders": len(subtree)}


def _subtree_ids(db: Session, project_id: int, root_id: int, *, include_self: bool = False) -> list[int]:
    rows = db.execute(
        select(ProjectFolder.id, ProjectFolder.parent_id).where(
            ProjectFolder.project_id == project_id, ProjectFolder.deleted_at.is_(None)
        )
    ).all()
    children: dict[int | None, list[int]] = {}
    for fid, pid in rows:
        children.setdefault(pid, []).append(int(fid))
    out: list[int] = []
    stack = [int(root_id)]
    guard = 0
    while stack and guard < FOLDER_MAX_COUNT * 2:
        cur = stack.pop()
        if cur != int(root_id) or include_self:
            out.append(cur)
        stack.extend(children.get(cur) or [])
        guard += 1
    if include_self and int(root_id) not in out:
        out.append(int(root_id))
    return out


def get_folder_rules(db: Session, folder_id: int) -> dict[str, Any] | None:
    row = db.execute(select(ProjectFolderRule).where(ProjectFolderRule.folder_id == folder_id)).scalars().first()
    return row.rule_json if row is not None else None


def set_folder_rule(db: Session, folder_id: int, user: CurrentUser, rule: dict[str, Any] | None) -> dict[str, Any]:
    folder = _folder_or_404(db, folder_id)
    project, caps = _get_project_for_docs(db, folder.project_id, user)
    if not (_is_manager(caps) or CAP_DELETE_DOC in caps and user.is_admin):
        raise forbidden("仅负责人/专项管理员可配置文件夹规则")
    _assert_not_archived(project)
    row = db.execute(select(ProjectFolderRule).where(ProjectFolderRule.folder_id == folder_id)).scalars().first()
    now = now_utc()
    if rule is None:
        if row is not None:
            db.delete(row)
        db.flush()
        return {}
    members = [int(m) for m in (rule.get("members") or [])]
    clean = {
        "members": members,
        "allow_upload": bool(rule.get("allow_upload", True)),
        "allow_delegate": bool(rule.get("allow_delegate", False)),
        "allow_download": bool(rule.get("allow_download", True)),
    }
    if row is None:
        row = ProjectFolderRule(folder_id=folder_id, rule_json=clean, created_by=user.id,
                                updated_by=user.id, created_at=now, updated_at=now)
        db.add(row)
    else:
        row.rule_json = clean
        row.updated_by = user.id
        row.updated_at = now
    db.flush()
    return clean


# ====================================================================== 上传（流式）


def _doc_prefix(project_id: int | None) -> str | None:
    """专项文档的存储前缀：`projects/<pid>/docs`（见 `core/storage_paths`）。"""
    from app.core import storage_paths

    return storage_paths.project_docs(project_id)


@dataclass
class _Stored:
    key: str
    size: int
    sha256: str
    mime: str


def _store_stream(
    fp: BinaryIO, filename: str, mime: str, *, limit: int = MAX_DOC_BYTES, prefix: str | None = None
) -> _Stored:
    """流式落盘（**1MB 分块，不整体读内存**）+ 大小上限校验（超限 413）。

    `prefix` = 存储层虚拟目录，专项文档固定落在 `projects/<pid>/docs`（docs/AGENTS §存储路径）。
    """
    store = get_store()
    try:
        stored = store.put_stream(fp, filename, mime, size=None, prefix=prefix)
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("文档写入存储失败（%s）：%s", filename, exc)
        raise AppError("STORAGE_WRITE_FAILED", "文件写入失败，请稍后重试", 500) from exc
    if stored.size > limit:
        try:
            store.delete(stored.key)  # 立即回收，别把超限文件留在磁盘上
        except Exception:  # noqa: BLE001
            pass
        raise AppError(
            ERR_FILE_TOO_LARGE,
            f"单个文件不能超过 {limit // (1024 * 1024)}MB",
            413,
            {"limit_bytes": limit, "size": stored.size},
        )
    if stored.size <= 0:
        try:
            store.delete(stored.key)
        except Exception:  # noqa: BLE001
            pass
        raise validation_error("文件为空")
    return _Stored(key=stored.key, size=int(stored.size), sha256=stored.sha256, mime=mime)


def _assert_uploadable(doc_name: str) -> str:
    if not doc_name or not doc_name.strip():
        raise validation_error("文件名不能为空")
    return doc_name.strip().replace("\x00", "")


def _split_conflict_name(name: str, n: int) -> str:
    """`周报.xlsx` + 2 → `周报 (2).xlsx`（保留扩展名；无扩展名则直接追加）。"""
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        return f"{name} ({n})"
    return f"{stem} ({n}).{ext}"


def _auto_rename(db: Session, project_id: int, folder_id: int | None, name: str) -> str:
    candidate = name
    for i in range(2, 100):
        taken = db.execute(
            select(func.count()).select_from(ProjectDocument).where(
                ProjectDocument.project_id == project_id,
                ProjectDocument.folder_id == folder_id if folder_id is not None else ProjectDocument.folder_id.is_(None),
                ProjectDocument.deleted_at.is_(None),
                ProjectDocument.name == candidate,
            )
        ).scalar()
        taken = taken or 0
        f_taken = db.execute(
            select(func.count()).select_from(ProjectFolder).where(
                ProjectFolder.project_id == project_id,
                ProjectFolder.parent_id == folder_id if folder_id is not None else ProjectFolder.parent_id.is_(None),
                ProjectFolder.deleted_at.is_(None),
                ProjectFolder.name == candidate,
            )
        ).scalar()
        if not taken and not f_taken:
            return candidate
        candidate = _split_conflict_name(name, i)
    raise conflict(ERR_NAME_CONFLICT, "同名文件过多，请改名后重试")


def _find_same_name(db: Session, project_id: int, folder_id: int | None, name: str) -> ProjectDocument | None:
    stmt = select(ProjectDocument).where(
        ProjectDocument.project_id == project_id,
        ProjectDocument.deleted_at.is_(None),
        ProjectDocument.name == name,
    )
    stmt = stmt.where(ProjectDocument.folder_id.is_(None) if folder_id is None else ProjectDocument.folder_id == folder_id)
    return db.execute(stmt).scalars().first()


def _add_version(
    db: Session,
    doc: ProjectDocument,
    user_id: int,
    *,
    object_key: str,
    size: int,
    sha256: str,
    mime: str,
    change_type: str,
    diff_stat: str | None = None,
    unified: str | None = None,
    summary: str | None = None,
    is_auto: bool = False,
    first: bool = False,
) -> ProjectDocumentVersion:
    # 新建文档 `current_version` 已经是 1 → 首个版本行必须也是 1（不能 +1 变成 2）；
    # 之后每次保存 +1。用显式 `first=True` 而不是查库判断（避免额外 SELECT）。
    version = 1 if first else int(doc.current_version or 0) + 1
    row = ProjectDocumentVersion(
        document_id=doc.id,
        version=version,
        object_key=object_key,
        size=int(size),
        sha256=sha256,
        mime=mime,
        change_type=change_type,
        diff_stat=diff_stat,
        unified_diff=_clip_diff(unified),
        summary=(summary or None) and (summary or "")[:256],
        is_auto=1 if is_auto else 0,
        created_by=user_id,
        created_at=now_utc(),
    )
    db.add(row)
    doc.current_version = version
    db.flush()
    return row


def _clip_diff(text: str | None) -> str | None:
    if not text:
        return None
    lines = text.splitlines()
    if len(lines) <= DIFF_KEEP_LINES:
        return text
    return "\n".join(lines[:DIFF_KEEP_LINES])


def upload_document(
    db: Session,
    project_id: int,
    user: CurrentUser,
    *,
    fp: BinaryIO,
    filename: str,
    mime: str | None,
    size: int | None = None,
    folder_id: int | None = None,
    on_conflict: str = "rename",
    description: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """上传文档（**流式**）。

    重名处理（docs/20 §5.3）：
    - 同名 + sha256 相同 → **秒传**（返回已有文档，`deduplicated=true`，不新建版本）；
    - 同名 + 内容不同 → `on_conflict=overwrite` 覆盖（新增版本）/ 默认 `rename` 自动改名 `(2)`。
    """
    project, caps = _get_project_for_docs(db, project_id, user)
    _need(caps, CAP_UPLOAD, "无权上传文档")
    _assert_not_archived(project)
    name = _assert_uploadable(filename)
    if size is not None and size > MAX_DOC_BYTES:
        raise AppError(ERR_FILE_TOO_LARGE, f"单个文件不能超过 {MAX_DOC_BYTES // (1024 * 1024)}MB", 413,
                       {"limit_bytes": MAX_DOC_BYTES, "size": size})
    if folder_id is not None:
        _folder_or_404(db, folder_id, project_id)
    if on_conflict not in ("rename", "overwrite"):
        raise validation_error("on_conflict 只能是 rename / overwrite")
    ext, kind = classify(name)
    norm_mime = normalize_mime(ext, name)
    if mime and mime.startswith("text/") and norm_mime == "application/octet-stream":
        norm_mime = mime.lower()[:128]
    stored = _store_stream(fp, name, norm_mime, prefix=_doc_prefix(project_id))
    now = now_utc()
    existing = _find_same_name(db, project_id, folder_id, name)
    if existing is not None and existing.sha256 == stored.sha256 and existing.size == stored.size:
        # 秒传：同一份字节已在同目录，丢弃刚写入的副本
        _safe_delete(stored.key)
        out = serialize_document(existing, names=_user_names(db, {existing.uploaded_by, existing.updated_by}))
        out["deduplicated"] = True
        return out
    if existing is not None and on_conflict == "overwrite":
        old_text = _read_text_safe(existing) if existing.kind == KIND_EDITABLE else None
        _attach_new_bytes(db, existing, stored, ext, kind, user.id, change_type="replace")
        new_text = _read_text_safe(existing) if kind == KIND_EDITABLE else None
        diff, stat, summary = _diff_fields(old_text, new_text, fallback="重传文件")
        _add_version(db, existing, user.id, object_key=stored.key, size=stored.size, sha256=stored.sha256,
                     mime=norm_mime, change_type="replace", diff_stat=stat, unified=diff, summary=summary)
        db.flush()
        audit_record(db, user=user, action="project_doc.replace", target_type="project_document",
                     target_id=existing.id, after={"name": existing.name, "version": existing.current_version, "size": stored.size})
        return serialize_document(existing, names=_user_names(db, {existing.uploaded_by, existing.updated_by}))
    final_name = name if existing is None else _auto_rename(db, project_id, folder_id, name)
    if final_name != name:
        ext, kind = classify(final_name)
    doc = ProjectDocument(
        project_id=project_id,
        folder_id=folder_id,
        name=final_name,
        kind=kind,
        ext=ext,
        mime=norm_mime,
        size=stored.size,
        sha256=stored.sha256,
        object_key=stored.key,
        current_version=1,
        description=(description or None) and (description or "")[:512],
        tags=_clean_tags(tags),
        uploaded_by=user.id,
        updated_by=user.id,
        created_at=now,
        updated_at=now,
        preview_status="none",
        download_count=0,
    )
    db.add(doc)
    db.flush()
    _add_version(db, doc, user.id, object_key=stored.key, size=stored.size, sha256=stored.sha256,
                 mime=norm_mime, change_type="upload", summary="上传", first=True)
    db.flush()
    audit_record(db, user=user, action="project_doc.upload", target_type="project_document", target_id=doc.id,
                 after={"project_id": project_id, "name": final_name, "size": stored.size, "kind": kind,
                        "renamed_from": name if final_name != name else None})
    out = serialize_document(doc, names=_user_names(db, {doc.uploaded_by, doc.updated_by}))
    out["deduplicated"] = False
    return out


def _attach_new_bytes(
    db: Session, doc: ProjectDocument, stored: _Stored, ext: str, kind: str, user_id: int, *, change_type: str
) -> None:
    doc.object_key = stored.key
    doc.size = stored.size
    doc.sha256 = stored.sha256
    doc.mime = stored.mime
    doc.ext = ext
    doc.kind = kind
    doc.preview_status = "none"
    doc.updated_by = user_id
    doc.updated_at = now_utc()
    db.flush()


def _safe_delete(key: str | None) -> None:
    if not key:
        return
    try:
        get_store().delete(key)
    except Exception as exc:  # noqa: BLE001 - 清理失败不影响业务
        logger.warning("删除对象失败 key=%s：%s", key, exc)


def _clean_tags(tags: list[str] | None) -> list[str] | None:
    if not tags:
        return None
    out: list[str] = []
    for t in tags:
        s = (t or "").strip()[:32]
        if s and s not in out:
            out.append(s)
    if len(out) > MAX_TAGS:
        raise validation_error(f"标签不能超过 {MAX_TAGS} 个")
    return out or None


# ====================================================================== 文档查询


DOC_SORT_FIELDS = ("name", "size", "updated_at", "created_at")


def list_documents(
    db: Session,
    project_id: int,
    user: CurrentUser,
    *,
    folder_id: int | None = None,
    root_only: bool = False,
    kind: str | None = None,
    ext: str | None = None,
    keyword: str | None = None,
    uploaded_by: int | None = None,
    trash: bool = False,
    page: int = 1,
    page_size: int = 20,
    sort: str = "name",
) -> tuple[list[dict[str, Any]], int]:
    _get_project_for_docs(db, project_id, user)
    stmt = select(ProjectDocument).where(ProjectDocument.project_id == project_id)
    stmt = stmt.where(ProjectDocument.deleted_at.isnot(None) if trash else ProjectDocument.deleted_at.is_(None))
    if folder_id is not None:
        stmt = stmt.where(ProjectDocument.folder_id == folder_id)
    elif root_only:
        stmt = stmt.where(ProjectDocument.folder_id.is_(None))
    if kind:
        stmt = stmt.where(ProjectDocument.kind == kind)
    if ext:
        stmt = stmt.where(ProjectDocument.ext == ext.lower().lstrip("."))
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(ProjectDocument.name.like(like), ProjectDocument.description.like(like)))
    if uploaded_by:
        stmt = stmt.where(ProjectDocument.uploaded_by == uploaded_by)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    field = (sort or "name").lstrip("-")
    if field not in DOC_SORT_FIELDS:
        field = "name"
    col = getattr(ProjectDocument, field)
    order = col.desc() if (sort or "").startswith("-") else col.asc()
    rows = list(
        db.execute(stmt.order_by(order, ProjectDocument.id.asc()).offset((max(page, 1) - 1) * page_size).limit(page_size))
        .scalars()
        .all()
    )
    names = _doc_names(db, rows)
    return [serialize_document(r, names=names) for r in rows], total


def get_document_or_404(db: Session, doc_id: int, user: CurrentUser, *, allow_trash: bool = True) -> tuple[ProjectDocument, Project, set[str]]:
    """取文档 + 所属专项 + 能力。**非成员 404（防探测）**。"""
    doc = db.get(ProjectDocument, doc_id)
    if doc is None:
        raise not_found("文档")
    project, caps = _get_project_for_docs(db, doc.project_id, user)
    if doc.deleted_at is not None and not allow_trash:
        raise not_found("文档")
    return doc, project, caps


def get_document(db: Session, doc_id: int, user: CurrentUser) -> dict[str, Any]:
    doc, _project, caps = get_document_or_404(db, doc_id, user)
    # 在回收站里只能从"回收站"上下文操作，不允许直接当正常文档读写字节
    names = _user_names(db, {doc.uploaded_by, doc.updated_by, doc.deleted_by})
    out = serialize_document(doc, names=names)
    out["actions"] = actions_for(doc, caps, user)
    out["lock"] = _lock_state(db, doc.id)
    return out


def update_document(
    db: Session,
    doc_id: int,
    user: CurrentUser,
    *,
    name: str | None = None,
    folder_id: int | None = None,
    move: bool = False,
    description: str | None = None,
    tags: list[str] | None = None,
    set_description: bool = True,
) -> dict[str, Any]:
    doc, project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    _need(caps, CAP_EDIT, "无权编辑该文档")
    _assert_not_archived(project)
    before = {"name": doc.name, "folder_id": doc.folder_id, "description": doc.description}
    renamed = False
    if name is not None:
        clean = _clean_name(name, field="文件名")
        if clean != doc.name:
            _assert_folder_name_free(db, doc.project_id, doc.folder_id, clean, exclude_doc=doc.id)
            doc.name = clean
            ext, kind = classify(clean)
            doc.ext = ext
            doc.kind = kind
            doc.mime = normalize_mime(ext, clean)
            renamed = True
    if move:
        if folder_id is not None:
            _folder_or_404(db, folder_id, doc.project_id)
        if folder_id != doc.folder_id:
            _assert_folder_name_free(db, doc.project_id, folder_id, doc.name, exclude_doc=doc.id)
            doc.folder_id = folder_id
    if set_description:
        doc.description = (description or None) and (description or "")[:512]
    if tags is not None:
        doc.tags = _clean_tags(tags)
    doc.updated_by = user.id
    doc.updated_at = now_utc()
    if renamed:
        # 仅改名不改字节，但记一条版本便于审计（docs/20 §3.4）
        _add_version(db, doc, user.id, object_key=doc.object_key, size=doc.size, sha256=doc.sha256,
                     mime=doc.mime, change_type="rename", summary=f"重命名为 {doc.name}")
    db.flush()
    audit_record(db, user=user, action="project_doc.update", target_type="project_document", target_id=doc.id,
                 before=before, after={"name": doc.name, "folder_id": doc.folder_id, "description": doc.description})
    return serialize_document(doc, names=_user_names(db, {doc.uploaded_by, doc.updated_by}))


def replace_document(
    db: Session, doc_id: int, user: CurrentUser, *, fp: BinaryIO, filename: str, mime: str | None = None
) -> dict[str, Any]:
    """重传为新版本（`change_type=replace`）。文件类型由**新文件名**重新判定。"""
    doc, project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    _need(caps, CAP_UPLOAD, "无权重传该文档")
    _assert_not_archived(project)
    name = _assert_uploadable(filename or doc.name)
    ext, kind = classify(name)
    old_text = _read_text_safe(doc) if doc.kind == KIND_EDITABLE else None
    stored = _store_stream(fp, name, normalize_mime(ext, name), prefix=_doc_prefix(doc.project_id))
    _attach_new_bytes(db, doc, stored, ext, kind, user.id, change_type="replace")
    new_text = _read_text_safe(doc) if kind == KIND_EDITABLE else None
    diff, stat, summary = _diff_fields(old_text, new_text, fallback="重传文件")
    _add_version(db, doc, user.id, object_key=stored.key, size=stored.size, sha256=stored.sha256,
                 mime=doc.mime, change_type="replace", diff_stat=stat, unified=diff, summary=summary)
    trimmed = trim_versions(db, doc.id, keep=DOC_VERSION_KEEP)
    db.flush()
    audit_record(db, user=user, action="project_doc.replace", target_type="project_document", target_id=doc.id,
                 after={"name": doc.name, "version": doc.current_version, "size": stored.size})
    out = serialize_document(doc, names=_user_names(db, {doc.uploaded_by, doc.updated_by}))
    out["trimmed_versions"] = trimmed
    return out


# ====================================================================== 回收站


def trash_document(db: Session, doc_id: int, user: CurrentUser) -> dict[str, Any]:
    doc, project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    _need(caps, CAP_DELETE_DOC, "无权删除该文档")
    _assert_not_archived(project)
    mine = doc.uploaded_by == user.id
    if not (user.is_admin or mine or _is_manager(caps)):
        raise forbidden("只能删除自己上传的文档")
    now = now_utc()
    doc.deleted_at = now
    doc.deleted_by = user.id
    doc.trash_expire_at = now + timedelta(days=DOC_TRASH_DAYS)
    db.flush()
    audit_record(db, user=user, action="project_doc.trash", target_type="project_document", target_id=doc.id,
                 after={"name": doc.name, "trash_expire_at": as_iso(doc.trash_expire_at)})
    return serialize_document(doc, names=_user_names(db, {doc.deleted_by}))


def restore_document(db: Session, doc_id: int, user: CurrentUser) -> dict[str, Any]:
    doc, project, caps = get_document_or_404(db, doc_id, user)
    _need(caps, CAP_DELETE_DOC, "无权恢复该文档")
    _assert_not_archived(project)
    if doc.deleted_at is None:
        raise conflict("NOT_IN_TRASH", "该文档不在回收站", {})
    folder_id = doc.folder_id
    if folder_id is not None:
        folder = db.get(ProjectFolder, folder_id)
        if folder is None or folder.deleted_at is not None:
            # 原文件夹已被删：恢复到根目录，别让"恢复了但看不到"
            folder_id = None
    # 恢复时若同目录已有同名文档，自动改名而不是覆盖
    clash = _find_same_name(db, doc.project_id, folder_id, doc.name)
    if clash is not None and clash.id != doc.id:
        doc.name = _auto_rename(db, doc.project_id, folder_id, doc.name)
        ext, kind = classify(doc.name)
        doc.ext, doc.kind, doc.mime = ext, kind, normalize_mime(ext, doc.name)
    doc.folder_id = folder_id
    doc.deleted_at = None
    doc.deleted_by = None
    doc.trash_expire_at = None
    doc.updated_by = user.id
    doc.updated_at = now_utc()
    db.flush()
    audit_record(db, user=user, action="project_doc.restore", target_type="project_document", target_id=doc.id,
                 after={"name": doc.name, "folder_id": doc.folder_id})
    return serialize_document(doc, names=_user_names(db, {doc.uploaded_by, doc.updated_by}))


def purge_document(db: Session, doc_id: int, user: CurrentUser, *, confirm_name: str | None) -> dict[str, Any]:
    """彻底删除（**须 `confirm_name` 与文件名完全一致**，防误删）。"""
    doc, project, caps = get_document_or_404(db, doc_id, user)
    _need(caps, CAP_DELETE_DOC, "无权彻底删除该文档")
    if not user.is_admin and not _is_manager(caps):
        raise forbidden("仅负责人/专项管理员可彻底删除")
    if (confirm_name or "") != doc.name:
        raise validation_error("确认文件名与文档名不一致，未执行彻底删除", {"expected": doc.name})
    keys = [v.object_key for v in db.execute(
        select(ProjectDocumentVersion).where(ProjectDocumentVersion.document_id == doc.id)
    ).scalars().all()]
    keys.append(doc.object_key)
    db.execute(delete(ProjectDocumentVersion).where(ProjectDocumentVersion.document_id == doc.id))
    db.execute(delete(ProjectDocLock).where(ProjectDocLock.document_id == doc.id))
    db.delete(doc)
    db.flush()
    for key in {k for k in keys if k}:
        _safe_delete(key)
    audit_record(db, user=user, action="project_doc.purge", target_type="project_document", target_id=doc_id,
                 after={"name": dict(confirm_name=confirm_name)})
    return {"ok": True, "id": doc_id}


def list_trash(
    db: Session, project_id: int, user: CurrentUser, *, page: int = 1, page_size: int = 20
) -> tuple[list[dict[str, Any]], int]:
    _get_project_for_docs(db, project_id, user)
    stmt = select(ProjectDocument).where(
        ProjectDocument.project_id == project_id, ProjectDocument.deleted_at.isnot(None)
    )
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    rows = list(
        db.execute(
            stmt.order_by(ProjectDocument.deleted_at.desc(), ProjectDocument.id.desc())
            .offset((max(page, 1) - 1) * page_size)
            .limit(page_size)
        ).scalars().all()
    )
    names = _doc_names(db, rows)
    return [serialize_document(r, names=names) for r in rows], total


# ====================================================================== 字节读取（下载 / raw / 预览）


def open_document_stream(db: Session, doc_id: int, user: CurrentUser, *, count_download: bool = False) -> tuple[BinaryIO, ProjectDocument, str]:
    """鉴权 + 打开字节流（**流式**，不整体读内存）。"""
    doc, _project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    _need(caps, CAP_DOWNLOAD, "无权下载该文档")
    if count_download:
        doc.download_count = int(doc.download_count or 0) + 1
        db.flush()
    try:
        fp = get_store().open_stream(doc.object_key)
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("文档字节读取失败 id=%s key=%s：%s", doc.id, doc.object_key, exc)
        raise AppError("FILE_MISSING", "文件内容缺失，可能已被清理，请联系管理员", 404) from exc
    return fp, doc, doc.mime


def read_document_bytes(db: Session, doc_id: int, user: CurrentUser, *, limit: int | None = None) -> tuple[bytes, ProjectDocument]:
    """小文件整体读取（仅用于文本编辑 / HTML 渲染；大文件走流式下载）。"""
    doc, _project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    if CAP_DOWNLOAD not in caps:
        raise forbidden("无权读取该文档")
    if limit is not None and doc.size > limit:
        raise AppError(ERR_TEXT_TOO_LARGE, "文件过大，请下载后查看", 422, {"size": doc.size, "limit_bytes": limit})
    data, _mime = get_store().get(doc.object_key)
    return data, doc


def content_disposition(filename: str, *, inline: bool = False) -> str:
    """RFC 6266 / RFC 5987 双写（**中文文件名必须走 `filename*`**，否则 Starlette 编码响应头
    抛 `UnicodeEncodeError` → 下载 500）。与 `file/router._content_disposition` 同口径。

    ⚠️ **inline（预览）分支只发 `filename*=`，不带 ascii 兜底名**（2026-12-10 用户实测：
    「2020年下半年上午试卷.pdf」在专项里打不开）。浏览器的文件名解析按 RFC 6266 **先读
    `filename=` 再看 `filename*=`**，一旦拿到可用的 ascii 名（中文被替换成 `2020________.pdf`）
    就不再回退 → PDF 被当成"有名字的附件"而**触发下载/白框**。
    下载（`attachment`）方向必须保留兜底名：那是给"另存为"用的默认名，老客户端没有 `filename*` 支持。
    """
    from urllib.parse import quote

    name = (filename or "download").replace("\r", "").replace("\n", "")
    encoded = quote(name, safe="")
    if inline:
        return f"inline; filename*=UTF-8''{encoded}"
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\/' else "_" for ch in name) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


# ====================================================================== 文本：编码 / 换行 / NUL


@dataclass
class TextDoc:
    text: str
    encoding: str
    eol: str          # "crlf" / "lf"
    bom: bool
    version: int
    size: int
    sha256: str
    truncated: bool = False
    editable: bool = True

    def raw_text(self) -> str:
        """按原换行符还原成"落盘形态"的文本（保存时写这个）。"""
        return self.text.replace("\n", "\r\n") if self.eol == "crlf" else self.text

    def encode(self) -> bytes:
        data = self.raw_text().encode(self.encoding.replace("-sig", ""), errors="strict")
        if self.bom and self.encoding.replace("-sig", "") == "utf-8":
            data = b"\xef\xbb\xbf" + data
        return data


def detect_text(raw: bytes) -> tuple[str, str, bool, str]:
    """探测编码 + 换行。

    返回 `(text, encoding, bom, eol)`。编码顺序 **utf-8 → utf-8-sig → gb18030**（docs/20 §5.5）。
    含 NUL → 422 `BINARY_CONTENT`（引导下载，不进编辑器 —— NUL 进编辑器会把文件写坏）。
    """
    if b"\x00" in raw:
        raise AppError(ERR_BINARY_CONTENT, "文件包含二进制内容，无法在线编辑", 422)
    encoding = "utf-8"
    bom = False
    text: str | None = None
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            text = raw.decode("utf-8-sig")
            encoding, bom = "utf-8-sig", True
        except UnicodeDecodeError:
            text = None
    if text is None:
        for enc in ("utf-8", "gb18030"):
            try:
                text = raw.decode(enc)
                encoding = enc
                break
            except UnicodeDecodeError:
                continue
    if text is None:
        raise AppError("TEXT_DECODE_FAILED", "无法识别文件编码，请下载后用编辑器打开", 422)
    eol = "crlf" if "\r\n" in text else "lf"
    return text.replace("\r\n", "\n").replace("\r", "\n"), encoding, bom, eol


def _read_text_safe(doc: ProjectDocument) -> str | None:
    """内部用：尽力读出文本（失败返回 None，绝不打断主流程）。"""
    try:
        data, _ = get_store().get(doc.object_key)
        text, _enc, _bom, _eol = detect_text(data)
        return text
    except Exception:  # noqa: BLE001
        return None


def get_text(db: Session, doc_id: int, user: CurrentUser) -> dict[str, Any]:
    """读取文本内容（**可编辑档才有意义**，其余 422 `FILE_KIND_NOT_EDITABLE`）。"""
    doc, _project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    if doc.kind != KIND_EDITABLE:
        raise AppError(ERR_FILE_KIND_NOT_EDITABLE, "该文件类型不支持在线编辑", 422, {"kind": doc.kind, "ext": doc.ext})
    if CAP_EDIT not in caps:
        raise forbidden("无权在线编辑该文档")
    if doc.size > MAX_DOC_EDIT_BYTES:
        raise AppError(
            ERR_TEXT_TOO_LARGE,
            f"内容超过在线编辑上限（{MAX_DOC_EDIT_BYTES // (1024 * 1024)}MB），请下载后编辑",
            422,
            {"max_bytes": MAX_DOC_EDIT_BYTES, "size": doc.size},
        )
    data, _ = get_store().get(doc.object_key)
    text, encoding, bom, eol = detect_text(data)
    truncated = False
    if len(text.splitlines()) > 50000:
        truncated = True
    lock = _lock_state(db, doc.id)
    return {
        "document_id": doc.id,
        "name": doc.name,
        "text": text,
        "encoding": encoding,
        "eol": eol,
        "bom": bom,
        "version": doc.current_version,
        "size": doc.size,
        "sha256": doc.sha256,
        "truncated": truncated,
        "editable": (not truncated) and CAP_EDIT in caps,
        "max_bytes": MAX_DOC_EDIT_BYTES,
        "lock": lock,
    }


def save_text(
    db: Session,
    doc_id: int,
    user: CurrentUser,
    *,
    text: str,
    base_version: int | None = None,
    lock_token: str | None = None,
    note: str | None = None,
    is_auto: bool = False,
    encoding: str | None = None,
    eol: str | None = None,
) -> dict[str, Any]:
    """保存文本：**按读取时的编码回写、保持原换行符**。

    冲突处理：
    - `base_version != current_version` → 409 `VERSION_CONFLICT`（不覆盖，让用户先对比）；
    - `lock_token` 不符 → 409 `LOCK_LOST`；
    - 内容未变化 → **不建版本**（no-op 返回当前版本）。
    """
    doc, project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    if doc.kind != KIND_EDITABLE:
        raise AppError(ERR_FILE_KIND_NOT_EDITABLE, "该文件类型不支持在线编辑", 422, {"kind": doc.kind, "ext": doc.ext})
    _need(caps, CAP_EDIT, "无权在线编辑该文档")
    _assert_not_archived(project)
    if lock_token:
        _verify_lock(db, user, doc.id, lock_token)
    if base_version is not None and int(base_version) != int(doc.current_version):
        raise conflict(
            ERR_VERSION_CONFLICT,
            "内容已被他人修改（或版本已变化），请刷新对比后再提交",
            {"current_version": doc.current_version, "base_version": base_version},
        )
    if doc.size > MAX_DOC_EDIT_BYTES:
        raise AppError(ERR_TEXT_TOO_LARGE, "内容超过在线编辑上限（2MB）", 422,
                       {"max_bytes": MAX_DOC_EDIT_BYTES, "size": doc.size})
    old_data, _ = get_store().get(doc.object_key)
    try:
        old_text, old_enc, old_bom, old_eol = detect_text(old_data)
    except AppError:
        # 原文件是二进制/不可解码：用调用方指定的编码（默认 utf-8）
        old_text, old_enc, old_bom, old_eol = "", encoding or "utf-8", False, eol or "lf"
    use_enc = (encoding or old_enc or "utf-8")
    use_eol = (eol or old_eol or "lf")
    use_bom = old_bom and use_enc.replace("-sig", "") == "utf-8"
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if norm == old_text:
        return {
            "changed": False,
            "document": serialize_document(doc, names=_user_names(db, {doc.uploaded_by, doc.updated_by})),
        }
    save_form = TextDoc(text=norm, encoding=use_enc, eol=use_eol, bom=use_bom, version=doc.current_version,
                        size=0, sha256="")
    try:
        payload = save_form.encode()
    except UnicodeEncodeError as exc:
        raise AppError(
            "TEXT_ENCODE_FAILED",
            f"内容无法用原编码（{use_enc}）保存，请切换为 UTF-8 另存为新文件",
            422,
            {"encoding": use_enc, "position": exc.start},
        ) from exc
    if len(payload) > MAX_DOC_EDIT_BYTES:
        raise AppError(ERR_TEXT_TOO_LARGE, "内容超过在线编辑上限（2MB）", 422,
                       {"max_bytes": MAX_DOC_EDIT_BYTES, "size": len(payload)})
    stored = _store_stream(io.BytesIO(payload), doc.name, doc.mime or "text/plain", prefix=_doc_prefix(doc.project_id))
    added, removed = diff_stats(old_text, norm)
    diff = unified_diff(old_text, norm)
    summary = (note or ("自动保存" if is_auto else "在线编辑"))[:200]
    _attach_new_bytes(db, doc, stored, doc.ext, doc.kind, user.id, change_type="edit")
    ver = _add_version(db, doc, user.id, object_key=stored.key, size=stored.size, sha256=stored.sha256,
                       mime=doc.mime, change_type="edit", diff_stat=f"+{added}/-{removed}", unified=diff,
                       summary=summary, is_auto=is_auto)
    trimmed = trim_versions(db, doc.id, keep=DOC_VERSION_KEEP)
    db.flush()
    audit_record(db, user=user, action="project_doc.edit", target_type="project_document", target_id=doc.id,
                 before={"version": ver.version - 1, "lines": len(old_text.splitlines())},
                 after={"version": ver.version, "lines": len(norm.splitlines()), "diff": f"+{added}/-{removed}",
                        "encoding": use_enc, "eol": use_eol})
    out = serialize_document(doc, names=_user_names(db, {doc.uploaded_by, doc.updated_by}))
    return {
        "changed": True,
        "version": ver.version,
        "diff_stat": ver.diff_stat,
        "summary": ver.summary,
        "encoding": use_enc,
        "eol": use_eol,
        # `trimmed` 是前端契约字段名（= 本次因保留 50 版上限被清掉的旧版本数）；
        # `trimmed_versions` 为历史命名，保留兼容，两者同值。
        "trimmed": trimmed,
        "trimmed_versions": trimmed,
        "document": out,
    }


# ====================================================================== 版本


def list_versions(
    db: Session, doc_id: int, user: CurrentUser, *, page: int = 1, page_size: int = 20
) -> tuple[list[dict[str, Any]], int]:
    doc, _project, _caps = get_document_or_404(db, doc_id, user)
    stmt = select(ProjectDocumentVersion).where(ProjectDocumentVersion.document_id == doc.id)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    rows = list(
        db.execute(
            stmt.order_by(ProjectDocumentVersion.version.desc())
            .offset((max(page, 1) - 1) * page_size)
            .limit(page_size)
        ).scalars().all()
    )
    names = _user_names(db, {r.created_by for r in rows})
    return [serialize_version(r, names=names) for r in rows], total


def _version_or_404(db: Session, doc_id: int, version: int) -> ProjectDocumentVersion:
    row = db.execute(
        select(ProjectDocumentVersion).where(
            ProjectDocumentVersion.document_id == doc_id, ProjectDocumentVersion.version == int(version)
        )
    ).scalars().first()
    if row is None:
        raise not_found("版本")
    return row


def get_version(db: Session, doc_id: int, version: int, user: CurrentUser) -> dict[str, Any]:
    doc, _project, _caps = get_document_or_404(db, doc_id, user)
    row = _version_or_404(db, doc.id, version)
    out = serialize_version(row, names=_user_names(db, {row.created_by}))
    if doc.kind == KIND_EDITABLE:
        try:
            data, _ = get_store().get(row.object_key)
            text, enc, bom, eol = detect_text(data)
            out.update({"text": text, "encoding": enc, "eol": eol, "bom": bom})
        except Exception:  # noqa: BLE001 - 版本字节可能已被清理
            out.update({"text": None, "encoding": None, "eol": None, "unavailable": True})
    return out


def version_diff(db: Session, doc_id: int, v: int, to: int, user: CurrentUser) -> dict[str, Any]:
    doc, _project, _caps = get_document_or_404(db, doc_id, user)
    left = _version_or_404(db, doc.id, v)
    right = _version_or_404(db, doc.id, to)
    try:
        ldata, _ = get_store().get(left.object_key)
        rdata, _ = get_store().get(right.object_key)
        ltext = detect_text(ldata)[0]
        rtext = detect_text(rdata)[0]
    except AppError as exc:
        raise conflict("VERSION_BYTES_MISSING", f"版本内容不可读：{exc.message}", {}) from exc
    added, removed = diff_stats(ltext, rtext)
    return {
        "from": v,
        "to": to,
        "diff_stat": f"+{added}/-{removed}",
        "unified_diff": unified_diff(ltext, rtext),
        "summary": make_summary(ltext, rtext),
    }


def restore_version(db: Session, doc_id: int, version: int, user: CurrentUser, *, base_version: int | None = None) -> dict[str, Any]:
    """回滚：以历史版本内容**新建**一个版本（不删除历史）。"""
    doc, project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    _need(caps, CAP_EDIT, "无权重回该版本")
    _assert_not_archived(project)
    if base_version is not None and int(base_version) != int(doc.current_version):
        raise conflict(ERR_VERSION_CONFLICT, "内容已被他人修改，请刷新后再回滚",
                       {"current_version": doc.current_version, "base_version": base_version})
    src = _version_or_404(db, doc.id, version)
    data, _mime = get_store().get(src.object_key)
    old_text = _read_text_safe(doc) if doc.kind == KIND_EDITABLE else None
    stored = _store_stream(io.BytesIO(data), doc.name, src.mime or doc.mime or "application/octet-stream",
                           prefix=_doc_prefix(doc.project_id))
    _attach_new_bytes(db, doc, stored, doc.ext, doc.kind, user.id, change_type="restore")
    if doc.kind == KIND_EDITABLE:
        try:
            new_text = detect_text(data)[0]
        except AppError:
            new_text = None
        diff, stat, summary = _diff_fields(old_text, new_text, fallback=f"回滚到版本 {version}")
    else:
        diff, stat, summary = None, None, f"回滚到版本 {version}"
    ver = _add_version(db, doc, user.id, object_key=stored.key, size=stored.size, sha256=stored.sha256,
                       mime=doc.mime, change_type="restore", diff_stat=stat, unified=diff, summary=summary)
    trim_versions(db, doc.id, keep=DOC_VERSION_KEEP)
    db.flush()
    audit_record(db, user=user, action="project_doc.restore_version", target_type="project_document",
                 target_id=doc.id, after={"from_version": version, "new_version": ver.version})
    return {"ok": True, "version": ver.version, "document": serialize_document(doc)}


def _diff_fields(old: str | None, new: str | None, *, fallback: str) -> tuple[str | None, str | None, str]:
    if old is None or new is None:
        return None, None, fallback
    added, removed = diff_stats(old, new)
    return unified_diff(old, new), f"+{added}/-{removed}", make_summary(old, new)


def trim_versions(db: Session, document_id: int, *, keep: int = DOC_VERSION_KEEP) -> int:
    """只保留最近 `keep` 个版本，删除更老**且非当前**版本的字节（给 worker 每日调用）。"""
    rows = list(
        db.execute(
            select(ProjectDocumentVersion)
            .where(ProjectDocumentVersion.document_id == int(document_id))
            .order_by(ProjectDocumentVersion.version.desc())
        ).scalars().all()
    )
    if len(rows) <= keep:
        return 0
    doc = db.get(ProjectDocument, int(document_id))
    current_key = doc.object_key if doc is not None else None
    removed = 0
    for row in rows[keep:]:
        if current_key and row.object_key == current_key:
            continue
        key = row.object_key
        db.delete(row)
        removed += 1
        if key:
            _safe_delete(key)
    if removed:
        db.flush()
    return removed


def trim_all_versions(db: Session, *, keep: int = DOC_VERSION_KEEP, limit_docs: int = 200) -> int:
    """worker 批量版：先挑"版本数超限"的文档，再逐个 `trim_versions`（避免全表扫版本）。

    **返回值是 int = 本次清理掉的版本条数**（不是文档数）。需要分项统计时：
    `{"trimmed": trim_all_versions(db)}`。
    """
    rows = db.execute(
        select(ProjectDocumentVersion.document_id, func.count())
        .group_by(ProjectDocumentVersion.document_id)
        .having(func.count() > int(keep))
        .limit(int(limit_docs))
    ).all()
    return sum(trim_versions(db, int(doc_id), keep=keep) for doc_id, _ in rows)


def purge_trash(
    db: Session, *, limit: int = 100, only_expired: bool = True, now: datetime | None = None
) -> dict[str, int]:
    """worker 每日清理：回收站过期文档彻底删除（字节 + 版本 + 锁）。

    - `now`：**可注入的当前时间**（worker 单测要能构造"已过期/未过期"两种状态，不能硬编码时钟）；
      缺省取 `now_utc()`；
    - `only_expired=False`：清空整个回收站（运维手动清理用）。

    返回 `{"docs": n, "objects": m}`（删掉的文档数 / 对象字节数）。**不抛异常**（worker 不能被单条脏数据打死）。
    """
    now = now or now_utc()
    stmt = select(ProjectDocument).where(ProjectDocument.deleted_at.isnot(None))
    if only_expired:
        stmt = stmt.where(ProjectDocument.trash_expire_at.isnot(None), ProjectDocument.trash_expire_at <= now)
    rows = list(db.execute(stmt.limit(int(limit))).scalars().all())
    docs = objects = 0
    for doc in rows:
        try:
            keys = [v.object_key for v in db.execute(
                select(ProjectDocumentVersion).where(ProjectDocumentVersion.document_id == doc.id)
            ).scalars().all()] + [doc.object_key]
            db.execute(delete(ProjectDocumentVersion).where(ProjectDocumentVersion.document_id == doc.id))
            db.execute(delete(ProjectDocLock).where(ProjectDocLock.document_id == doc.id))
            db.delete(doc)
            db.flush()
            for key in {k for k in keys if k}:
                _safe_delete(key)
                objects += 1
            docs += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("回收站清理失败 doc=%s：%s", doc.id, exc)
            db.rollback()
    return {"docs": docs, "objects": objects}


# ====================================================================== 编辑锁


def _lock_ttl() -> int:
    return max(int(DOC_LOCK_TTL_SECONDS or 90), 15)


def read_lock(db: Session, document_id: int, user: CurrentUser) -> dict[str, Any]:
    """`GET /documents/{did}/lock`：读锁状态（进入编辑器前先看"谁在编辑"，避免无谓抢锁）。

    返回 `{held, lock|null, can_edit}`；**过期锁视为无人持有**（`held=false`）。
    与 `GET /content` 里的 `lock` 字段同源（`_lock_state`），无锁时为 `null`。
    """
    doc, _project, caps = get_document_or_404(db, document_id, user, allow_trash=False)
    state = _lock_state(db, doc.id)
    return {
        "document_id": doc.id,
        "held": state is not None,
        "lock": state,
        "can_edit": CAP_EDIT in caps and doc.kind == KIND_EDITABLE,
        "version": doc.current_version,
        "ttl_seconds": _lock_ttl(),
    }


def _lock_state(db: Session, document_id: int) -> dict[str, Any] | None:
    lock = db.execute(select(ProjectDocLock).where(ProjectDocLock.document_id == int(document_id))).scalars().first()
    if lock is None:
        return None
    if lock.expire_at is not None and lock.expire_at <= now_utc():
        return None  # 过期即视为无人持有（不删行，由下次拿锁抢占覆盖）
    names = _user_names(db, {lock.owner_id})
    return {
        "owner_id": lock.owner_id,
        "owner_name": names.get(lock.owner_id) or f"#{lock.owner_id}",
        "base_version": lock.base_version,
        "acquired_at": as_iso(lock.acquired_at),
        "heartbeat_at": as_iso(lock.heartbeat_at),
        "expire_at": as_iso(lock.expire_at),
        "client_info": lock.client_info,
    }


def _held_error(db: Session, lock: ProjectDocLock) -> AppError:
    names = _user_names(db, {lock.owner_id})
    holder = {
        "user_id": lock.owner_id,
        "user_name": names.get(lock.owner_id) or f"#{lock.owner_id}",
        "acquired_at": as_iso(lock.acquired_at),
        "expire_at": as_iso(lock.expire_at),
    }
    return AppError(ERR_LOCK_HELD, f"{holder['user_name']} 正在编辑该文档", 409, {"holder": holder})


def acquire_lock(db: Session, doc_id: int, user: CurrentUser, *, client_info: str | None = None) -> dict[str, Any]:
    doc, project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    if doc.kind != KIND_EDITABLE:
        raise AppError(ERR_FILE_KIND_NOT_EDITABLE, "该文件类型不支持在线编辑", 422, {"kind": doc.kind})
    _need(caps, CAP_EDIT, "无权在线编辑该文档")
    _assert_not_archived(project)
    now = now_utc()
    ttl = _lock_ttl()
    lock = db.execute(select(ProjectDocLock).where(ProjectDocLock.document_id == doc.id)).scalars().first()
    if lock is not None and lock.owner_id == user.id and (lock.expire_at is None or lock.expire_at > now):
        lock.heartbeat_at = now
        lock.expire_at = now + timedelta(seconds=ttl)
        lock.base_version = doc.current_version
        db.flush()
        return {"lock_token": lock.token, "expire_at": as_iso(lock.expire_at), "user_name": user.display_name,
                "base_version": doc.current_version}
    if lock is not None and lock.expire_at is not None and lock.expire_at > now:
        raise _held_error(db, lock)
    token = secrets.token_urlsafe(24)
    if lock is None:
        try:
            with db.begin_nested():
                db.add(ProjectDocLock(
                    document_id=doc.id, owner_id=user.id, token=token, base_version=doc.current_version,
                    acquired_at=now, heartbeat_at=now, expire_at=now + timedelta(seconds=ttl),
                    client_info=(client_info or None) and (client_info or "")[:128],
                ))
                db.flush()
        except IntegrityError:
            again = db.execute(select(ProjectDocLock).where(ProjectDocLock.document_id == doc.id)).scalars().first()
            if again is not None and again.owner_id == user.id:
                return {"lock_token": again.token, "expire_at": as_iso(again.expire_at),
                        "user_name": user.display_name, "base_version": again.base_version}
            if again is not None:
                raise _held_error(db, again)
            raise conflict(ERR_LOCK_HELD, "编辑锁正在被其他人获取，请稍后重试")
    else:  # 抢占过期锁
        lock.owner_id = user.id
        lock.token = token
        lock.base_version = doc.current_version
        lock.acquired_at = now
        lock.heartbeat_at = now
        lock.expire_at = now + timedelta(seconds=ttl)
        lock.client_info = (client_info or None) and (client_info or "")[:128]
        db.flush()
    return {"lock_token": token, "expire_at": as_iso(now + timedelta(seconds=ttl)),
            "user_name": user.display_name, "base_version": doc.current_version}


def heartbeat_lock(db: Session, doc_id: int, user: CurrentUser, *, lock_token: str | None, extend_base_version: int | None = None) -> dict[str, Any]:
    doc, _project, _caps = get_document_or_404(db, doc_id, user)
    lock = db.execute(select(ProjectDocLock).where(ProjectDocLock.document_id == doc.id)).scalars().first()
    if lock is None or not lock_token or lock.token != lock_token:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效，请重新获取")
    if lock.expire_at is not None and lock.expire_at <= now_utc():
        db.delete(lock)
        db.flush()
        raise conflict(ERR_LOCK_LOST, "编辑锁已过期，请重新获取")
    if lock.owner_id != user.id:
        raise conflict(ERR_LOCK_LOST, "编辑锁已被他人持有")
    now = now_utc()
    lock.heartbeat_at = now
    lock.expire_at = now + timedelta(seconds=_lock_ttl())
    if extend_base_version is not None:
        # 自己保存成功后把 base_version 追平（否则下一次自动保存会误报版本冲突）
        lock.base_version = int(extend_base_version)
    db.flush()
    return {"ok": True, "expire_at": as_iso(lock.expire_at), "base_version": lock.base_version}


def _verify_lock(db: Session, user: CurrentUser, doc_id: int, lock_token: str | None) -> ProjectDocLock:
    lock = db.execute(select(ProjectDocLock).where(ProjectDocLock.document_id == int(doc_id))).scalars().first()
    if lock is None or not lock_token or lock.token != lock_token:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效，请重新获取编辑权")
    if lock.expire_at is not None and lock.expire_at <= now_utc():
        raise conflict(ERR_LOCK_LOST, "编辑锁已过期，请重新获取编辑权")
    if lock.owner_id != user.id:
        raise conflict(ERR_LOCK_LOST, "编辑权已被他人收回")
    return lock


def release_lock(db: Session, doc_id: int, user: CurrentUser, *, lock_token: str | None = None, force: bool = False) -> dict[str, Any]:
    doc, _project, caps = get_document_or_404(db, doc_id, user)
    lock = db.execute(select(ProjectDocLock).where(ProjectDocLock.document_id == doc.id)).scalars().first()
    if lock is None:
        return {"ok": True, "released": False}
    if force:
        # 强制释放：仅负责人/专项管理员/管理员（本期不做"请求移交"，docs/20 §3.7）
        if not (user.is_admin or _is_manager(caps)):
            raise forbidden("仅负责人/专项管理员可强制释放编辑锁")
    elif lock.owner_id != user.id:
        raise forbidden("不能释放他人的编辑锁")
    elif lock_token and lock.token != lock_token:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效")
    db.delete(lock)
    db.flush()
    return {"ok": True, "released": True}


# ====================================================================== 预览渲染（xlsx / csv → HTML）


def _safe_cell(value: Any) -> str:
    """**每个单元格都必须 html.escape**（XSS 唯一防线：`<script>` 必须变成 `&lt;script&gt;`）。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        text = value.strftime("%Y-%m-%d %H:%M:%S") if (value.hour or value.minute or value.second) else value.strftime("%Y-%m-%d")
    else:
        text = str(value)
    return html.escape(text, quote=True)


# ---------------------------------------------------------------- xlsx 样式（docs/20a §3.1 P0）
#
# ⚠️ **安全硬约束（不可放宽）**：样式只允许**白名单枚举值**转成 CSS，
# **绝不把 `number_format`、字体名等任意字符串拼进 `style`**——它们是用户上传的内容，直接拼就是 CSS 注入。
# 具体做法见下面每个 `_style_*()`：先从 openpyxl 对象里取值，再映射成固定字面量，拼不出来的当没有。

# Excel 内置主题色（theme index）在预览里只能近似，取 Office 默认主题前 10 色
_THEME_COLORS = ["#ffffff", "#000000", "#e7e6e6", "#44546a", "#4472c4", "#ed7d31", "#a5a5a5", "#ffc000", "#5b9bd5", "#70ad47"]
# 命名颜色 → 十六进制（只收常用几个；其余一律忽略，**不要尝试解析任意颜色串**）
_NAMED_COLORS = {
    "black": "000000", "white": "ffffff", "red": "ff0000", "green": "008000", "blue": "0000ff",
    "yellow": "ffff00", "gray": "808080", "grey": "808080", "orange": "ffa500", "purple": "800080",
}


def _rgb_of(color: Any) -> str:
    """openpyxl `Color` → `#rrggbb`（失败返回空串 = 不设样式）。

    只接受 `rgb`（ARGB 八位，丢掉 alpha 与 `FF` 前缀）与 `theme+indexed` 的近似映射；
    **任何异常/非法值都返回空串**，绝不把原始字符串透出。
    """
    if color is None:
        return ""
    try:
        rgb = getattr(color, "rgb", None)
        if isinstance(rgb, str) and len(rgb) in (6, 8):
            hexpart = rgb[-6:].lower()
            if all(ch in "0123456789abcdef" for ch in hexpart):
                return f"#{hexpart}"
        theme = getattr(color, "theme", None)
        if isinstance(theme, int) and 0 <= theme < len(_THEME_COLORS):
            return _THEME_COLORS[theme]
        indexed = getattr(color, "indexed", None)
        if isinstance(indexed, int) and 0 <= indexed < 64:
            # 索引色不做完整映射（含义随调色板变），只认 64/65 号"自动"=不设
            return ""
        named = getattr(color, "type", None)
        if named == "rgb":
            return ""
    except Exception:  # noqa: BLE001 - 样式读不出来就当没有，不能影响正文
        return ""
    return ""


def _is_on(flag: Any) -> bool:
    return bool(flag)


def _cell_css(cell: Any) -> str:
    """单元格 → CSS 声明串（只含白名单属性，值全部来自固定枚举/数字）。

    覆盖：粗体、字号、颜色、填充色、水平/垂直对齐、换行、边框。
    ⚠️ 数字格式**不转 CSS**（那是 Excel 的格式串，用于值本身），只调 `_format_number()`。
    """
    parts: list[str] = []
    try:
        font = cell.font
        if font is not None:
            if _is_on(font.bold):
                parts.append("font-weight:700")
            # **默认值不输出**：Calibri 11 号黑字是 Excel 的出厂默认，几十万个格子都带一串
            # `font-size:11px;color:#000000` 只会撑大 HTML、还会盖掉 CSS 里给表头/斑马纹准备的样式。
            if isinstance(font.sz, (int, float)) and 1 <= float(font.sz) <= 200:
                sz = float(font.sz)
                if abs(sz - 11.0) > 0.01:
                    parts.append(f"font-size:{sz:.1f}px")
            color = _rgb_of(font.color)
            if color and color.lower() not in ("#000000",):
                parts.append(f"color:{color}")
            if _is_on(font.italic):
                parts.append("font-style:italic")
            if _is_on(font.underline):
                parts.append("text-decoration:underline")
        fill = cell.fill
        if fill is not None and getattr(fill, "fill_type", None) == "solid":
            bg = _rgb_of(getattr(fill, "fgColor", None))
            if bg and bg.lower() not in ("#ffffff", "#000000"):  # 纯白填充没有意义，省掉
                parts.append(f"background-color:{bg}")
        align = cell.alignment
        if align is not None:
            h = str(getattr(align, "horizontal", "") or "").lower()
            if h in ("left", "center", "right", "justify"):
                parts.append(f"text-align:{h}")
            v = str(getattr(align, "vertical", "") or "").lower()
            v_map = {"top": "top", "center": "middle", "bottom": "bottom"}
            if v in v_map:
                parts.append(f"vertical-align:{v_map[v]}")
            if _is_on(getattr(align, "wrap_text", False)):
                parts.append("white-space:pre-wrap")
        border = cell.border
        if border is not None and any(getattr(border, side, None) is not None and
                                      getattr(getattr(border, side), "style", None) for side in ("left", "right", "top", "bottom")):
            # 边框样式只区分"有/无"，不还原线条类型（虚线实线差异对预览价值低、易错）
            parts.append("border:1px solid var(--el-border-color,#dcdfe6)")
    except Exception:  # noqa: BLE001 - 单格样式异常不影响整表
        return ""
    return ";".join(parts)


# 数字格式 → `(千分位?, 小数位, 百分比?, 货币符)`；只认最常见的几类，其余原样输出
_NUM_FMT_PERCENT = re.compile(r"^0(?:\.(0+))?%$")
_NUM_FMT_DECIMAL = re.compile(r"^[#0,]*0(?:\.(0+))?$")
_NUM_FMT_THOUSANDS = re.compile(r"^#,##0(?:\.(0+))?$")


def _format_number(value: Any, number_format: str | None) -> str:
    """按 Excel 的数字格式渲染**显示文本**（不改变数据类型）。

    为什么不用 `openpyxl` 的格式化：它只支持"Excel 格式串"的一个子集且对 locale 敏感；
    这里只覆盖**千分位 / 百分比 / 小数位 / 日期**四类（业务表格 99% 用这些），
    其余格式（自定义串、货币符号、会计格式）**原样返回 str(value)**——宁可朴素，不能乱。
    """
    if value is None:
        return ""
    fmt = (number_format or "").strip()
    if isinstance(value, bool):
        return _safe_cell(value)
    if isinstance(value, datetime):
        return _safe_cell(value)
    if isinstance(value, (int, float)) and fmt:
        try:
            m = _NUM_FMT_PERCENT.match(fmt)
            if m:
                digits = len(m.group(1) or "")
                return html.escape(f"{float(value) * 100:.{max(digits, 0)}f}%")
            m = _NUM_FMT_THOUSANDS.match(fmt)
            if m:
                digits = len(m.group(1) or "")
                return html.escape(f"{float(value):,.{digits}f}")
            m = _NUM_FMT_DECIMAL.match(fmt)
            if m:
                digits = len(m.group(1) or "")
                s = f"{float(value):.{digits}f}"
                return html.escape(s if not fmt.startswith("#,##") else f"{float(value):,.{digits}f}")
        except (TypeError, ValueError, OverflowError):
            pass
    return _safe_cell(value)


def _col_width_px(width: Any) -> int:
    """Excel 列宽（字符数）→ 像素。`0`/非法值返回 0（不设宽）。"""
    try:
        w = float(width)
    except (TypeError, ValueError):
        return 0
    if not (0 < w <= 255):
        return 0
    # 经验换算：1 个字符宽 ≈ 7px + 5px padding（Excel 默认 8.43 字符 ≈ 64px）
    return int(min(600, max(20, w * 7 + 5)))


def _row_height_px(height: Any) -> int:
    try:
        h = float(height)
    except (TypeError, ValueError):
        return 0
    if not (0 < h <= 409):
        return 0
    return int(min(500, max(12, h * 4 / 3)))  # Excel 行高单位是磅（1pt ≈ 1.333px）


def _col_letters(idx: int) -> str:
    """0 基列号 → Excel 列字母（0→A、26→AA）。"""
    letters = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _table_html(rows: list[list[str]], *, truncated: bool, **kwargs: Any) -> str:
    """渲染 `<table>`（无样式路线，csv 与超大 xlsx 用）。

    `col_widths` / `row_heights` 可选：给定时输出 `<colgroup>` 与 `height`，
    这样即便拿不到单元格样式，表格也不会退化成"所有列等宽"。
    """
    col_widths: list[int] = kwargs.get("col_widths") or []
    row_heights: list[int] = kwargs.get("row_heights") or []
    parts = ['<table class="dsj-sheet">']
    if col_widths:
        parts.append("<colgroup>")
        for w in col_widths:
            parts.append(f'<col style="width:{w}px">' if w else "<col>")
        parts.append("</colgroup>")
    for ridx, row in enumerate(rows):
        h = row_heights[ridx] if ridx < len(row_heights) else 0
        row_attr = f' style="height:{h}px"' if h else ""
        parts.append(f"<tr{row_attr}>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>")
    parts.append("</table>")
    if truncated:
        parts.append(f'<p class="dsj-sheet-truncated">仅预览前 {RENDER_MAX_ROWS} 行 / {RENDER_MAX_COLS} 列</p>')
    return "".join(parts)


def _sheet_html_styled(ws: Any) -> tuple[str, bool]:
    """带样式的 sheet 渲染（P0：合并单元格 / 列宽 / 行高 / 粗体 / 字号 / 颜色 / 对齐 / 数字格式）。

    ⚠️ 一切都经白名单：单元格文本 `_safe_cell`、CSS 只出固定属性、合并区域只出整数坐标。
    """
    # 合并单元格：左上角格承载内容，其余格在 HTML 里**不输出**（用 colspan/rowspan 占位）
    covered: set[tuple[int, int]] = set()
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    try:
        for rng in ws.merged_cells.ranges:
            min_col, min_row = int(rng.min_col), int(rng.min_row)  # 1 基
            max_col, max_row = int(rng.max_col), int(rng.max_row)
            rowspan = max_row - min_row + 1
            colspan = max_col - min_col + 1
            if rowspan > 1 or colspan > 1:
                spans[(min_row, min_col)] = (rowspan, colspan)
            for r in range(min_row, max_row + 1):
                for c in range(min_col, max_col + 1):
                    if (r, c) != (min_row, min_col):
                        covered.add((r, c))
    except Exception:  # noqa: BLE001 - 合并信息坏了就当没有
        spans, covered = {}, set()

    max_row = min(int(ws.max_row or 0), RENDER_MAX_ROWS)
    max_col = min(int(ws.max_column or 0), RENDER_MAX_COLS)
    truncated = (ws.max_row or 0) > RENDER_MAX_ROWS or (ws.max_column or 0) > RENDER_MAX_COLS

    # 列宽 / 行高（Excel 里是 0 基字母 → dimension，行号 1 基）
    col_widths: list[int] = []
    for ci in range(max_col):
        dim = ws.column_dimensions.get(_col_letters(ci)) if hasattr(ws, "column_dimensions") else None
        col_widths.append(_col_width_px(getattr(dim, "width", None)) if dim is not None else 0)
    row_heights: list[int] = []
    for ri in range(1, max_row + 1):
        dim = ws.row_dimensions.get(ri) if hasattr(ws, "row_dimensions") else None
        row_heights.append(_row_height_px(getattr(dim, "height", None)) if dim is not None else 0)

    parts = ['<table class="dsj-sheet">']
    if any(col_widths):
        parts.append("<colgroup>")
        for w in col_widths:
            parts.append(f'<col style="width:{w}px">' if w else "<col>")
        parts.append("</colgroup>")

    for ri in range(1, max_row + 1):
        h = row_heights[ri - 1] if ri - 1 < len(row_heights) else 0
        row_attr = f' style="height:{h}px"' if h else ""
        cells_html: list[str] = []
        for ci in range(1, max_col + 1):
            if (ri, ci) in covered:
                continue  # 被上方/左侧的合并区吃掉
            cell = ws.cell(row=ri, column=ci)
            text = _format_number(cell.value, getattr(cell, "number_format", None))
            css = _cell_css(cell)
            rowspan, colspan = spans.get((ri, ci), (1, 1))
            attrs = []
            if colspan > 1:
                attrs.append(f'colspan="{colspan}"')
            if rowspan > 1:
                attrs.append(f'rowspan="{rowspan}"')
            if css:
                attrs.append(f'style="{css}"')  # css 只含白名单字面量，无引号字符
            cells_html.append(f"<td{' ' + ' '.join(attrs) if attrs else ''}>{text}</td>")
        parts.append(f"<tr{row_attr}>" + "".join(cells_html) + "</tr>")
    parts.append("</table>")
    if truncated:
        parts.append(f'<p class="dsj-sheet-truncated">仅预览前 {RENDER_MAX_ROWS} 行 / {RENDER_MAX_COLS} 列</p>')
    return "".join(parts), truncated


def _sheet_html_plain(ws: Any) -> tuple[str, bool]:
    """**无样式**快速路径（`read_only=True`）：超大表格用，只出文本，避免吃内存。"""
    rows: list[list[str]] = []
    truncated = False
    for idx, raw in enumerate(ws.iter_rows(values_only=True)):
        if idx >= RENDER_MAX_ROWS:
            truncated = True
            break
        cells = list(raw[:RENDER_MAX_COLS])
        if len(raw) > RENDER_MAX_COLS:
            truncated = True
        while cells and cells[-1] is None:  # 去掉行尾空列，否则每行都是 100 个空格子
            cells.pop()
        rows.append([_safe_cell(c) for c in cells])
    return _table_html(rows, truncated=truncated), truncated


def render_xlsx(data: bytes) -> list[dict[str, Any]]:
    """xlsx → 每个 sheet 一段 HTML（含样式，docs/20a §3.1 P0）。

    **两条路线**（`XLSX_STYLE_MAX_BYTES` 为分界）：
    - `≤ 8MB`：`read_only=False` —— 只有非只读模式才拿得到 `merged_cells` / `column_dimensions` /
      `cell.font` 等样式对象，这是"能看样式"的前提；
    - `> 8MB`：`read_only=True` —— 样式全丢，只保证不 OOM 且能看数据（与旧行为一致）。

    `data_only=True` 两条路线都一样：公式只显示**缓存值**（上一次在 Excel 里保存时的计算结果）。
    """
    from openpyxl import load_workbook

    styled = len(data) <= XLSX_STYLE_MAX_BYTES
    try:
        wb = load_workbook(io.BytesIO(data), read_only=not styled, data_only=True)
    except Exception as exc:  # noqa: BLE001 - 文件损坏 / 非 xlsx
        raise AppError("RENDER_FAILED", "表格文件无法解析（可能已损坏或不是真正的 xlsx）", 422,
                       {"reason": type(exc).__name__}) from exc
    out: list[dict[str, Any]] = []
    try:
        for ws in wb.worksheets:
            try:
                if styled:
                    sheet_html, truncated = _sheet_html_styled(ws)
                else:
                    sheet_html, truncated = _sheet_html_plain(ws)
            except Exception as exc:  # noqa: BLE001 - 某张表样式异常不能连累其它表
                logger.warning("xlsx sheet 渲染异常 sheet=%s: %s", getattr(ws, "title", "?"), type(exc).__name__)
                sheet_html, truncated = _table_html([["（该工作表预览失败）"]], truncated=False), False
            out.append({"name": html.escape(str(ws.title), quote=True), "html": sheet_html,
                        "truncated": truncated, "styled": styled})
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001
            pass
    return out


def render_csv(data: bytes) -> list[dict[str, Any]]:
    """csv → 一段 HTML。按行截断（≤2000 行，防超大 csv 打爆内存与浏览器）。"""
    text, encoding, _bom, _eol = detect_text(data)
    rows: list[list[str]] = []
    truncated = False
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        for idx, raw in enumerate(reader):
            if idx >= CSV_MAX_ROWS:
                truncated = True
                break
            cells = list(raw[:RENDER_MAX_COLS])
            if len(raw) > RENDER_MAX_COLS:
                truncated = True
            rows.append([_safe_cell(c) for c in cells])
    except csv.Error as exc:
        raise AppError("RENDER_FAILED", "CSV 解析失败", 422, {"reason": str(exc)}) from exc
    return [{"name": f"CSV（{encoding}）", "html": _table_html(rows, truncated=truncated), "truncated": truncated,
             "rows": len(rows)}]


# ---------------------------------------------------------------- docx → HTML（零依赖）
# docx = zip + OOXML。**只用标准库**（zipfile / xml.etree.ElementTree），不引 python-docx / lxml，
# 避免为在线预览给离线交付面加两个 wheel（含 C 扩展）。
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _w(tag: str) -> str:
    return f"{{{_W_NS}}}{tag}"


def _r(tag: str) -> str:
    return f"{{{_R_NS}}}{tag}"


def _wp(tag: str) -> str:
    return f"{{{_WP_NS}}}{tag}"


def _a(tag: str) -> str:
    return f"{{{_A_NS}}}{tag}"


def _wval(node: ET.Element | None) -> str:
    """读 `@w:val`（属性名带命名空间）。"""
    if node is None:
        return ""
    return node.get(_w("val")) or ""


def _escape(text: str) -> str:
    """**所有文本与属性值都必须 html.escape**（XSS 唯一防线）。"""
    return html.escape(text, quote=True)


_HEADING_RE = re.compile(r"(?i)^\s*(?:heading|标题)\s*([1-6])\s*$")
_HEADING_BARE_RE = re.compile(r"^\s*([1-6])\s*$")


def _heading_level(style_id: str) -> int:
    """样式 id → 标题级别（1~6），非标题返回 0。

    宽松匹配：`Heading1` / `heading 2` / `标题 1` / 纯数字 `1`（中文 Word 常见 `1`/`2`）。
    """
    if not style_id:
        return 0
    style_id = style_id.strip()
    m = _HEADING_RE.match(style_id)
    if m:
        return int(m.group(1))
    # 纯数字（中文 Word 的样式 id 可能就叫 "1" / "2"）——但长度必须为 1，避免误伤 "11"
    m = _HEADING_BARE_RE.match(style_id)
    if m:
        return int(m.group(1))
    # 末尾带数字的样式（如 "HeadingLevel3" / "MyTitle4" 之类兜底不做，避免误判正文）
    return 0


_BULLET_RE = re.compile(r"(?i)list\s*(?:paragraph\s*)?bullet|bullet|项目符号")
_NUMBER_RE = re.compile(r"(?i)list\s*(?:paragraph\s*)?number|numbering|编号")
_LISTISH_RE = re.compile(r"(?i)list\s*paragraph")


def _list_kind(style_id: str) -> str:
    """列表样式 → `ul` / `ol` / ""（非列表）。

    `List Bullet` → ul，`List Number` → ol，裸 `List Paragraph` → ul（Word 默认项目符号）。
    **判定顺序重要**：先判 Bullet/Number，再判 ListParagraph。
    """
    if not style_id:
        return ""
    if _BULLET_RE.search(style_id):
        return "ul"
    if _NUMBER_RE.search(style_id):
        return "ol"
    if _LISTISH_RE.search(style_id):
        return "ul"
    return ""


def _run_text(run: ET.Element) -> tuple[str, int]:
    """收集一个 run 的文本；返回 `(转义前的文本, 换行数)`。

    `w:t` → 文字；`w:tab` → 空格；`w:br` / `w:cr` → 换行占位（由调用方插 `<br>`）。
    **只取文本节点，绝不透传任何原始 XML。**
    """
    buf: list[str] = []
    breaks = 0
    for child in run:
        tag = child.tag
        if tag == _w("t"):
            buf.append(child.text or "")
        elif tag == _w("tab"):
            buf.append("\t")
        elif tag in (_w("br"), _w("cr")):
            buf.append("\n")
            breaks += 1
        elif tag == _w("noBreakHyphen"):
            buf.append("-")
    return "".join(buf), breaks


def _render_run(run: ET.Element, *, image_ctx: "_DocxImageCtx") -> str:
    """单个 run → HTML 片段（加粗/斜体/下划线 + 内联图片）。文本一律转义。"""
    rpr = run.find(_w("rPr"))
    text, _breaks = _run_text(run)
    out: list[str] = []
    if text:
        # 换行 → <br>（先整体转义，再按 \n 切，保证标签不被转义掉）
        escaped = _escape(text)
        seg = "<br>".join(part.replace("\t", " ") for part in escaped.split("\n"))
        if rpr is not None:
            # 加粗：<w:b/> 或 <w:b w:val="1|true|on">；w:val="0|false|off" 表示取消加粗
            b = rpr.find(_w("b"))
            if b is not None and _wval(b).lower() not in ("0", "false", "off"):
                seg = f"<strong>{seg}</strong>"
            i = rpr.find(_w("i"))
            if i is not None and _wval(i).lower() not in ("0", "false", "off"):
                seg = f"<em>{seg}</em>"
            u = rpr.find(_w("u"))
            # <w:u w:val="none"> 表示无下划线
            if u is not None and _wval(u).lower() != "none":
                seg = f"<u>{seg}</u>"
        out.append(seg)
    out.extend(image_ctx.render_run_images(run))
    return "".join(out)


class _DocxImageCtx:
    """内联图片上下文：持有 zip、关系表，做**尺寸限额**与 base64 内联。

    限额：单图 ≤ 5MB、总量 ≤ 20MB；超限**跳过该图**并在文档末尾记一条提示。
    """

    def __init__(self, zf: zipfile.ZipFile, rels: dict[str, str]):
        self._zf = zf
        self._rels = rels
        self.total_bytes = 0
        self.skipped: list[str] = []          # 跳过原因（每条对应一张图）

    def _rel_target(self, rid: str) -> str:
        target = self._rels.get(rid, "")
        if not target:
            return ""
        if target.startswith("/"):
            return target.lstrip("/")
        # 关系里的 target 相对 word/ 目录
        return "word/" + target

    def render_run_images(self, run: ET.Element) -> list[str]:
        out: list[str] = []
        for drawing in run.iter(_w("drawing")):
            for blip in drawing.iter(_a("blip")):
                rid = blip.get(_r("embed")) or blip.get(_r("link")) or ""
                if not rid:
                    continue
                piece = self._one_image(rid)
                if piece:
                    out.append(piece)
        # VML 老式图片（w:pict/v:imagedata）
        for pict in run.iter(_w("pict")):
            for img in pict.iter():
                if not img.tag.endswith("}imagedata"):
                    continue
                rid = img.get(_r("id")) or ""
                if rid:
                    piece = self._one_image(rid)
                    if piece:
                        out.append(piece)
        return out

    def _one_image(self, rid: str) -> str:
        path = self._rel_target(rid)
        if not path:
            self.skipped.append("图片关系缺失")
            return ""
        try:
            info = self._zf.getinfo(path)
        except KeyError:
            self.skipped.append("图片文件缺失")
            return ""
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        mime = DOCX_IMAGE_MIME.get(ext)
        if not mime:
            self.skipped.append(f"不支持的图片格式 {ext or '未知'}")
            return ""
        # svg/emf/wmf 浏览器支持不稳（svg 还可能内嵌脚本）→ 直接跳过，绝不给 XSS 留口
        if mime in ("image/svg+xml", "image/emf", "image/wmf"):
            self.skipped.append("该图片格式不支持在线预览")
            return ""
        size = info.file_size
        if size > DOCX_MAX_IMAGE_BYTES:
            self.skipped.append(f"单张图片超过 {DOCX_MAX_IMAGE_BYTES // (1024 * 1024)}MB")
            return ""
        if self.total_bytes + size > DOCX_MAX_IMAGE_TOTAL_BYTES:
            self.skipped.append(f"内联图片总量超过 {DOCX_MAX_IMAGE_TOTAL_BYTES // (1024 * 1024)}MB")
            return ""
        try:
            raw = self._zf.read(path)
        except Exception:  # noqa: BLE001 - 损坏的 zip 成员
            self.skipped.append("图片读取失败")
            return ""
        if not raw or len(raw) != size:  # 解压后大小与声明不符 → 可疑，跳过
            self.skipped.append("图片数据异常")
            return ""
        self.total_bytes += len(raw)
        b64 = base64.b64encode(raw).decode("ascii")
        # 属性值里只有 mime（来自白名单字典）与 base64（字符集安全），仍统一走 _escape
        return f'<img class="dsj-docx-img" alt="图片" src="data:{_escape(mime)};base64,{b64}">'


def _render_paragraph(p: ET.Element, *, image_ctx: "_DocxImageCtx") -> str:
    """段落 → `<h1..6>` / `<p>` / `<li>`。列表项由调用方包 `<ul>/<ol>`。"""
    ppr = p.find(_w("pPr"))
    style_id = _wval(ppr.find(_w("pStyle"))) if ppr is not None else ""
    inner = "".join(_render_run(run, image_ctx=image_ctx) for run in p.findall(_w("r")))
    # 超链接里的 run 是 w:hyperlink 的子节点，也要渲染（**只取文字，不输出 href**，避免 javascript: 注入）
    for link in p.findall(_w("hyperlink")):
        inner += "".join(_render_run(run, image_ctx=image_ctx) for run in link.findall(_w("r")))
    level = _heading_level(style_id)
    if level:
        return f"<h{level}>{inner}</h{level}>"
    # 空段落 → 保留间距
    if not inner.strip():
        return '<p class="dsj-docx-empty">&nbsp;</p>'
    return f"<p>{inner}</p>"


def _render_table(tbl: ET.Element, *, image_ctx: "_DocxImageCtx") -> tuple[str, bool]:
    """表格 → `<table>`（首行进 `<thead>`）。`gridSpan` → colspan；`vMerge` 的延续单元格跳过。

    返回 `(html, truncated)`。
    """
    rows = tbl.findall(_w("tr"))
    truncated = len(rows) > DOCX_MAX_TABLE_ROWS
    body_rows = rows[:DOCX_MAX_TABLE_ROWS]
    out: list[str] = ['<table class="dsj-docx-table">']
    head_done = False
    for ridx, tr in enumerate(body_rows):
        cells_html: list[str] = []
        col = 0
        cell_truncated = False
        # 首行进 <thead>（首行即表头是 docx 的通用约定；w:tblHeader 标记的也可作表头，这里统一用首行）
        cell_tag = "th" if ridx == 0 else "td"
        for tc in tr.findall(_w("tc")):
            tcpr = tc.find(_w("tcPr"))
            colspan = 1
            if tcpr is not None:
                span = _wval(tcpr.find(_w("gridSpan")))
                if span.isdigit() and int(span) > 1:
                    colspan = min(int(span), DOCX_MAX_TABLE_COLS)
                # vMerge 延续格（只有 w:vMerge 无 w:val 或 val=continue）→ 已被上方跨行吃掉，跳过
                vmerge = tcpr.find(_w("vMerge"))
                if vmerge is not None and _wval(vmerge).lower() not in ("restart",):
                    continue
            if col >= DOCX_MAX_TABLE_COLS:
                cell_truncated = True
                break
            inner = _cell_html(tc, image_ctx=image_ctx)
            span_attr = f' colspan="{colspan}"' if colspan > 1 else ""
            cells_html.append(f"<{cell_tag}{span_attr}>{inner}</{cell_tag}>")
            col += colspan
        if cell_truncated:
            truncated = True
        row_html = "<tr>" + "".join(cells_html) + "</tr>"
        if ridx == 0 and not head_done:
            head_done = True
            out.append("<thead>" + row_html + "</thead>")
        else:
            out.append(row_html)
    out.append("</table>")
    if truncated:
        out.append(f'<p class="dsj-docx-truncated">表格过长，仅预览前 {DOCX_MAX_TABLE_ROWS} 行 / {DOCX_MAX_TABLE_COLS} 列</p>')
    return "".join(out), truncated


def _cell_html(tc: ET.Element, *, image_ctx: "_DocxImageCtx") -> str:
    """单元格内容：拼接内部段落（保持粗体/图片）。单元格内只有一个空段落时输出空串。"""
    parts: list[str] = []
    for child in tc:
        if child.tag == _w("p"):
            piece = _render_paragraph(child, image_ctx=image_ctx)
            if piece.startswith('<p class="dsj-docx-empty"'):
                continue
            # 单元格里用 <p> 会带大间距 → 去掉外层 p，保留内联格式
            if piece.startswith("<p>") and piece.endswith("</p>"):
                piece = piece[3:-4]
            parts.append(piece)
        elif child.tag == _w("tbl"):
            nested, _t = _render_table(child, image_ctx=image_ctx)
            parts.append(nested)
    return "<br>".join(parts)


def _extract_rels(zf: zipfile.ZipFile) -> dict[str, str]:
    """读 `word/_rels/document.xml.rels` → {rId: target}。缺失/损坏 → 空表（图片全跳过，不影响正文）。"""
    try:
        raw = _safe_read_member(zf, "word/_rels/document.xml.rels")
    except Exception:  # noqa: BLE001
        return {}
    rels: dict[str, str] = {}
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}
    for rel in root.iter(f"{{{_PKG_REL_NS}}}Relationship"):
        rid = rel.get("Id")
        target = rel.get("Target")
        if rid and target:
            rels[rid] = target
    return rels


def _safe_read_member(zf: zipfile.ZipFile, name: str) -> bytes:
    """读 zip 成员并做**解压大小上限**校验（防 zip 炸弹）。"""
    info = zf.getinfo(name)
    if info.file_size > DOCX_MAX_ZIP_MEMBER_BYTES:
        raise AppError("RENDER_FAILED", "文档内部数据过大，无法在线预览", 422)
    return zf.read(name)


def render_docx(data: bytes) -> dict[str, Any]:
    """docx → 单个「正文」sheet 的 HTML。**零依赖**（标准库 zipfile + ElementTree）。

    返回 `{"html": str, "truncated": bool, "message": str}`。
    失败（非 zip / 无 document.xml / XML 损坏）→ 抛 `AppError(RENDER_FAILED)`，由 `render_html` 转成
    `supported=false`（**不 500**）。
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise AppError("RENDER_FAILED", "文档无法解析（可能已损坏、加密或不是真正的 docx）", 422,
                       {"reason": type(exc).__name__}) from exc
    try:
        try:
            xml_bytes = _safe_read_member(zf, "word/document.xml")
        except KeyError as exc:
            raise AppError("RENDER_FAILED", "文档结构不完整（缺少正文），请下载后用 Word 打开", 422) from exc
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError as exc:
            raise AppError("RENDER_FAILED", "文档内容损坏，无法解析", 422,
                           {"reason": "ParseError"}) from exc
        image_ctx = _DocxImageCtx(zf, _extract_rels(zf))
        body = root.find(_w("body"))
        blocks = list(body) if body is not None else []

        parts: list[str] = []
        truncated = False
        rendered_blocks = 0
        list_open: str | None = None    # 当前打开的列表标签 ("ul"/"ol")
        pending_li: list[str] = []

        def flush_list() -> None:
            nonlocal list_open, pending_li
            if list_open and pending_li:
                parts.append(f"<{list_open}>" + "".join(f"<li>{x}</li>" for x in pending_li) + f"</{list_open}>")
            list_open = None
            pending_li = []

        for blk in blocks:
            if rendered_blocks >= DOCX_MAX_BLOCKS:
                truncated = True
                break
            if blk.tag == _w("p"):
                ppr = blk.find(_w("pPr"))
                style_id = _wval(ppr.find(_w("pStyle"))) if ppr is not None else ""
                kind = _list_kind(style_id)
                if kind:
                    rendered_blocks += 1
                    if list_open != kind:
                        flush_list()
                        list_open = kind
                    # 列表项内部：去掉外层 <p>，保留内联格式
                    item = _render_paragraph(blk, image_ctx=image_ctx)
                    if item.startswith("<p>"):
                        item = item[3:-4]
                    elif item.startswith('<p class="dsj-docx-empty"'):
                        item = ""
                    pending_li.append(item)
                    continue
                flush_list()
                rendered_blocks += 1
                parts.append(_render_paragraph(blk, image_ctx=image_ctx))
            elif blk.tag == _w("tbl"):
                flush_list()
                rendered_blocks += 1
                tbl_html, tbl_trunc = _render_table(blk, image_ctx=image_ctx)
                parts.append(tbl_html)
                truncated = truncated or tbl_trunc
            else:
                # sectPr 等非内容节点直接忽略
                continue
        flush_list()

        if truncated:
            parts.append(f'<p class="dsj-docx-truncated">文档较长，仅预览前 {DOCX_MAX_BLOCKS} 个段落/表格</p>')
        if image_ctx.skipped:
            reasons = sorted(set(image_ctx.skipped))
            parts.append(
                '<p class="dsj-docx-truncated">以下图片未在线预览：'
                + _escape("；".join(reasons))
                + "（请下载原文档查看）</p>"
            )
        body_html = "".join(parts)
        if not body_html.strip():
            body_html = '<p class="dsj-docx-empty">（文档无正文内容）</p>'
        message = "" if not truncated else f"文档较长，仅预览前 {DOCX_MAX_BLOCKS} 个段落/表格"
        return {"html": f'<div class="dsj-docx">{body_html}</div>', "truncated": truncated, "message": message}
    finally:
        try:
            zf.close()
        except Exception:  # noqa: BLE001
            pass


def render_html(db: Session, doc_id: int, user: CurrentUser) -> dict[str, Any]:
    """`GET /documents/{did}/render/html`：**只读 GET、幂等**。

    分派：`xlsx/csv` → openpyxl/csv 表格；`docx` → 标准库 OOXML 解析（单个「正文」sheet）。
    超 20MB / 不支持的类型 / 文件损坏 → `supported=false` + 提示（**不静默失败、不 500**，前端降级为下载）。
    """
    doc, _project, caps = get_document_or_404(db, doc_id, user, allow_trash=False)
    need_download = CAP_DOWNLOAD not in caps
    base = {"document_id": doc.id, "name": doc.name, "ext": doc.ext, "kind": doc.kind, "size": doc.size}
    if doc.ext not in SERVER_RENDER_EXTS:
        return {**base, "supported": False, "reason": "TYPE_NOT_SUPPORTED", "sheets": [],
                "message": "该格式不支持在线预览，请下载后用本地软件打开"}
    if need_download:
        raise forbidden("无权预览该文档")
    if doc.size > MAX_DOC_PREVIEW_BYTES:
        # 大文件不渲染：返回提示让前端降级为下载（docs/20 §6.3）
        return {**base, "supported": False, "reason": "TOO_LARGE",
                "limit_bytes": MAX_DOC_PREVIEW_BYTES,
                "sheets": [], "message": f"文件超过 {MAX_DOC_PREVIEW_BYTES // (1024 * 1024)}MB，已提供下载"}
    data, _ = get_store().get(doc.object_key)

    # ---- docx：损坏/非法文件一律降级为"仅下载"，**不抛 500** ----
    if doc.ext == "docx":
        try:
            rendered = render_docx(data)
        except AppError as exc:
            doc.preview_status = "failed"
            db.flush()
            return {**base, "supported": False, "reason": "RENDER_FAILED", "sheets": [],
                    "message": exc.message}
        except Exception as exc:  # noqa: BLE001 - 兜底：任何意外都降级，绝不 500
            doc.preview_status = "failed"
            db.flush()
            logger.warning("docx 渲染异常 doc_id=%s: %s", doc.id, exc)
            return {**base, "supported": False, "reason": "RENDER_FAILED", "sheets": [],
                    "message": "文档无法解析（可能已损坏），请下载后用本地软件打开"}
        doc.preview_status = "ready"
        db.flush()
        sheet = {"name": "正文", "html": rendered["html"], "truncated": rendered["truncated"]}
        out = {**base, "supported": True, "render": "server_html", "sheets": [sheet],
               "limits": {"max_blocks": DOCX_MAX_BLOCKS,
                          "max_image_bytes": DOCX_MAX_IMAGE_BYTES,
                          "max_image_total_bytes": DOCX_MAX_IMAGE_TOTAL_BYTES}}
        if rendered["message"]:
            out["message"] = rendered["message"]
        return out

    try:
        sheets = render_xlsx(data) if doc.ext == "xlsx" else render_csv(data)
        doc.preview_status = "ready"
    except AppError as exc:
        doc.preview_status = "failed"
        db.flush()
        raise AppError(exc.code, exc.message, exc.status_code, {**exc.detail, **base}) from exc
    db.flush()
    return {**base, "supported": True, "render": "server_html", "sheets": sheets,
            "limits": {"max_rows": RENDER_MAX_ROWS if doc.ext == "xlsx" else CSV_MAX_ROWS,
                       "max_cols": RENDER_MAX_COLS}}


def html_preview_enabled() -> bool:
    """`HTML_PREVIEW_ENABLED`（默认 false；开启后 `html` 才进 preview 档）。"""
    return bool(getattr(_settings, "HTML_PREVIEW_ENABLED", False))


def lo_convert_enabled() -> bool:
    """`LO_CONVERT_ENABLED`（P3 可选增强，默认 false；当前只在 doc-kinds 里下发）。"""
    return bool(getattr(_settings, "LO_CONVERT_ENABLED", False))


__all__ = [
    "KIND_EDITABLE",
    "KIND_PREVIEW",
    "KIND_LEGACY",
    "KIND_BINARY",
    "KIND_ORDER",
    "EDITABLE_EXTS",
    "PREVIEW_EXTS",
    "LEGACY_EXTS",
    "classify",
    "doc_kinds_payload",
    "MAX_DOC_BYTES",
    "MAX_DOC_EDIT_BYTES",
    "MAX_DOC_PREVIEW_BYTES",
    "DOC_VERSION_KEEP",
    "DOC_TRASH_DAYS",
    "DOC_LOCK_TTL_SECONDS",
    "FOLDER_MAX_DEPTH",
    "FOLDER_MAX_COUNT",
    "purge_trash",
    "trim_versions",
    "trim_all_versions",
]
