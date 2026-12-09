"""专项文档库 ORM（docs/20 §3.3 ~ §3.7）。

5 张表，**全部独立于 `file_object`**（理由见 docs/20 §3.3：`file_object` 是通用附件表，
"一文件一行"的语义与"一文档多版本"冲突，且 `can_read()` 只认 `biz_type='task'`）：

| 表 | 说明 |
|----|------|
| `project_document` | 文档元数据（含回收站字段 `deleted_at/trash_expire_at`）|
| `project_document_version` | 版本（每次上传/编辑/重传新增一行，**不覆盖**）|
| `project_folder` | 虚拟文件夹（父指针 + 内存组装树，**不用递归 CTE**，保证 SQLite 单测与 MySQL 一致）|
| `project_folder_rule` | 文件夹规则（资料收集箱 / 委派上传，最小规则集）|
| `project_doc_lock` | 文本在线编辑锁（一文档一把，TTL 90s 租约）|

约定：
- 主键统一 `app.modules.user.pk.PkMixin`（SQLite 下 BIGINT 主键不自增，公共 `app.db.base.PkMixin` 会踩坑）；
- 时间列存 UTC naive（`core/timeutil.now_utc`）；
- **不使用物理外键**（项目全局约定，应用层保证一致性，便于归档/分区）；
- 字节内容一律走 `core/storage`，本模块只存 `object_key`。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.modules.user.pk import PkMixin

# ---- 文档 kind（唯一事实来源在 document_service.KINDS，这里只做取值约束注释）----
DOC_KINDS = ("editable", "preview", "legacy", "binary")
# ---- 版本变更类型 ----
CHANGE_TYPES = ("upload", "edit", "replace", "rename", "restore")
# ---- 文件夹类型 ----
FOLDER_KINDS = ("normal", "intake")
# ---- 预览渲染状态（只有服务端渲染类 xlsx/csv 有意义，docs/20 §6.4）----
PREVIEW_STATUS = ("none", "ready", "failed")


class ProjectFolder(PkMixin, Base):
    """虚拟文件夹（docs/20 §3.5）。删除 = 软删（`deleted_at`），其下文档一并软删。"""

    __tablename__ = "project_folder"
    __table_args__ = (
        Index("idx_project_folder_project", "project_id", "parent_id", "deleted_at"),
        Index("idx_project_folder_parent", "parent_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属专项")
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="父文件夹，NULL=根")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="文件夹名（同层唯一）")
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="normal", server_default="normal", comment="normal/intake(资料收集箱)"
    )
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序（升序）")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后修改人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="创建时间(UTC)")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="更新时间(UTC)")
    # 回收站（文件夹删除时其下文档一并软删，folder_id 保留便于恢复）
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="软删除时间(UTC)，空=在用")
    deleted_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="删除人")


class ProjectDocument(PkMixin, Base):
    """文档元数据（docs/20 §3.3）。字节在 `core/storage`，按版本存 `object_key`。"""

    __tablename__ = "project_document"
    __table_args__ = (
        Index("idx_project_document_project", "project_id", "folder_id", "deleted_at"),
        Index("idx_project_document_sha", "project_id", "sha256"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属专项")
    folder_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="所属文件夹，NULL=根")
    name: Mapped[str] = mapped_column(String(255), nullable=False, comment="文件名（同目录内唯一）")
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="binary", server_default="binary", comment="editable/preview/legacy/binary"
    )
    ext: Mapped[str] = mapped_column(
        String(16), nullable=False, default="", server_default="", comment="小写扩展名（多点名取最后一段）"
    )
    mime: Mapped[str] = mapped_column(
        String(128), nullable=False, default="application/octet-stream",
        server_default="application/octet-stream", comment="归一 MIME",
    )
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0", comment="字节数")
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="", comment="内容指纹")
    object_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="当前版本存储 key")
    current_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1", comment="当前版本号（从 1 开始）"
    )
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="文档说明")
    tags: Mapped[Any | None] = mapped_column(JSON, nullable=True, comment="标签数组（≤10）")
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建/上传人")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后修改人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="创建时间(UTC)")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="更新时间(UTC)")
    # 回收站（docs/20 §3.3 / §8.3）
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="软删除时间(UTC)，空=在用")
    deleted_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="删除人")
    trash_expire_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="回收站到期(UTC)=deleted_at+30d，由 worker 清理"
    )
    preview_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="none", server_default="none", comment="none/ready/failed"
    )
    download_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="下载次数"
    )


class ProjectDocumentVersion(PkMixin, Base):
    """文档版本（docs/20 §3.4）。每次上传/在线编辑/重传新增一行，**不覆盖历史字节**。"""

    __tablename__ = "project_document_version"
    __table_args__ = (Index("idx_project_doc_version", "document_id", "version"),)

    document_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="文档 id")
    version: Mapped[int] = mapped_column(Integer, nullable=False, comment="版本号（同文档唯一）")
    object_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="该版本字节的存储 key")
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0", comment="字节数")
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="", comment="内容指纹")
    mime: Mapped[str] = mapped_column(
        String(128), nullable=False, default="application/octet-stream",
        server_default="application/octet-stream", comment="MIME",
    )
    change_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="upload", server_default="upload", comment="upload/edit/replace/rename/restore"
    )
    diff_stat: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="+12/-3")
    unified_diff: Mapped[str | None] = mapped_column(Text, nullable=True, comment="编辑类前 200 行 unified diff")
    summary: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="摘要")
    is_auto: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="1=前端自动保存（历史里默认折叠）"
    )
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="操作人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="创建时间(UTC)")


class ProjectFolderRule(PkMixin, Base):
    """文件夹规则（docs/20 §3.6）。最小规则集：委派上传 + 资料收集箱。

    `rule_json` 形如 `{"members": [uid...], "allow_upload": true, "allow_delegate": false, "allow_download": true}`。
    注意：规则只会**收窄**能力，不会把 `viewer` 提权成 `member`（双闸门：角色能力永远是上限）。
    """

    __tablename__ = "project_folder_rule"
    __table_args__ = (Index("idx_project_folder_rule_folder", "folder_id", unique=True),)

    folder_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="文件夹 id（一文件夹一条规则）")
    rule_json: Mapped[Any | None] = mapped_column(JSON, nullable=True, comment="规则 JSON")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后修改人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="创建时间(UTC)")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="更新时间(UTC)")


class ProjectDocLock(PkMixin, Base):
    """文本在线编辑锁（docs/20 §3.7）。`document_id` 唯一 = 一文档一把。

    TTL 90s / 心跳 30s（与 `task_edit_lock` 完全一致）。`base_version` 是拿锁时的版本，
    保存时做乐观冲突检测。锁过期即视为无人持有，可被他人抢占（**不要**把过期行当"被占用"）。
    """

    __tablename__ = "project_doc_lock"
    __table_args__ = (Index("idx_project_doc_lock_doc", "document_id", unique=True),)

    document_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="文档 id（唯一）")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="持锁人")
    token: Mapped[str] = mapped_column(String(64), nullable=False, comment="租约 token")
    base_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1", comment="拿锁时的版本（乐观冲突检测）"
    )
    acquired_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="拿锁时间(UTC)")
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="心跳时间(UTC)")
    expire_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, comment="过期时间(UTC)")
    client_info: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="UA 摘要（谁在编辑）")


__all__ = [
    "DOC_KINDS",
    "CHANGE_TYPES",
    "FOLDER_KINDS",
    "PREVIEW_STATUS",
    "ProjectFolder",
    "ProjectDocument",
    "ProjectDocumentVersion",
    "ProjectFolderRule",
    "ProjectDocLock",
]
