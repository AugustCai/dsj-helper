"""0012a：专项文档库（docs/20 §3.3 ~ §3.7）

Revision ID: 0012a_project_docs
Revises: 0012_project_center
Create Date: 2026-12-09

建 5 张表（**只建自己的表**，不碰 `project` / `project_member` 等同伴A的表）：

| 表 | 说明 |
|----|------|
| `project_folder` | 虚拟文件夹（父指针 + 5 层上限，服务层校验）|
| `project_document` | 文档元数据（含回收站 `deleted_at/trash_expire_at`）|
| `project_document_version` | 版本（每次上传/编辑/重传/回滚新增一行）|
| `project_folder_rule` | 文件夹规则（资料收集箱 / 委派上传）|
| `project_doc_lock` | 文本在线编辑锁（`document_id` 唯一 = 一文档一把）|

**幂等**：建表前先 `get_table_names()` 判断，已存在则跳过（可重复执行）。
**不建物理外键**（项目全局约定：应用层保证一致性，便于归档与分区）。

> 与 `file_object` 的关系：**不复用**（理由 docs/20 §3.3：`file_object` 是通用附件表，
> "一文件一行"语义与"一文档多版本"冲突；文档字节仍走 `core/storage`，本模块只存 `object_key`）。
"""
from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    inspect as sa_inspect,
)

from alembic import op

revision = "0012a_project_docs"
down_revision = "0012_project_center"
branch_labels = None
depends_on = None

# 主键类型与 `app.modules.user.pk.PK_TYPE` 一致：MySQL 用 BIGINT，SQLite（单测）用 INTEGER 以支持自增
PK = BigInteger().with_variant(Integer, "sqlite")


def _tables(bind) -> set[str]:
    return set(sa_inspect(bind).get_table_names())


def upgrade() -> None:
    bind = op.get_bind()
    existing = _tables(bind)

    if "project_folder" not in existing:
        op.create_table(
            "project_folder",
            Column("id", PK, primary_key=True, autoincrement=True, comment="主键"),
            Column("project_id", BigInteger(), nullable=False, comment="所属专项"),
            Column("parent_id", BigInteger(), nullable=True, comment="父文件夹，NULL=根"),
            Column("name", String(128), nullable=False, comment="文件夹名（同层唯一）"),
            Column("kind", String(16), nullable=False, server_default="normal", comment="normal/intake"),
            Column("sort", Integer(), nullable=False, server_default="0", comment="排序（升序）"),
            Column("created_by", BigInteger(), nullable=True, comment="创建人"),
            Column("updated_by", BigInteger(), nullable=True, comment="最后修改人"),
            Column("created_at", DateTime(), nullable=True, comment="创建时间(UTC)"),
            Column("updated_at", DateTime(), nullable=True, comment="更新时间(UTC)"),
            Column("deleted_at", DateTime(), nullable=True, comment="软删除时间(UTC)，空=在用"),
            Column("deleted_by", BigInteger(), nullable=True, comment="删除人"),
        )
        op.create_index("idx_project_folder_project", "project_folder", ["project_id", "parent_id", "deleted_at"])
        op.create_index("idx_project_folder_parent", "project_folder", ["parent_id"])

    if "project_document" not in existing:
        op.create_table(
            "project_document",
            Column("id", PK, primary_key=True, autoincrement=True, comment="主键"),
            Column("project_id", BigInteger(), nullable=False, comment="所属专项"),
            Column("folder_id", BigInteger(), nullable=True, comment="所属文件夹，NULL=根"),
            Column("name", String(255), nullable=False, comment="文件名（同目录内唯一）"),
            Column("kind", String(16), nullable=False, server_default="binary",
                   comment="editable/preview/legacy/binary"),
            Column("ext", String(16), nullable=False, server_default="", comment="小写扩展名（最后一段）"),
            Column("mime", String(128), nullable=False, server_default="application/octet-stream", comment="归一 MIME"),
            Column("size", BigInteger(), nullable=False, server_default="0", comment="字节数"),
            Column("sha256", String(64), nullable=False, server_default="", comment="内容指纹"),
            Column("object_key", String(255), nullable=False, comment="当前版本存储 key"),
            Column("current_version", Integer(), nullable=False, server_default="1", comment="当前版本号"),
            Column("description", String(512), nullable=True, comment="文档说明"),
            Column("tags", JSON(), nullable=True, comment="标签数组（≤10）"),
            Column("uploaded_by", BigInteger(), nullable=True, comment="创建/上传人"),
            Column("updated_by", BigInteger(), nullable=True, comment="最后修改人"),
            Column("created_at", DateTime(), nullable=True, comment="创建时间(UTC)"),
            Column("updated_at", DateTime(), nullable=True, comment="更新时间(UTC)"),
            Column("deleted_at", DateTime(), nullable=True, comment="软删除时间(UTC)，空=在用"),
            Column("deleted_by", BigInteger(), nullable=True, comment="删除人"),
            Column("trash_expire_at", DateTime(), nullable=True, comment="回收站到期=deleted_at+30d"),
            Column("preview_status", String(16), nullable=False, server_default="none", comment="none/ready/failed"),
            Column("download_count", Integer(), nullable=False, server_default="0", comment="下载次数"),
        )
        op.create_index("idx_project_document_project", "project_document", ["project_id", "folder_id", "deleted_at"])
        op.create_index("idx_project_document_sha", "project_document", ["project_id", "sha256"])

    if "project_document_version" not in existing:
        op.create_table(
            "project_document_version",
            Column("id", PK, primary_key=True, autoincrement=True, comment="主键"),
            Column("document_id", BigInteger(), nullable=False, comment="文档 id"),
            Column("version", Integer(), nullable=False, comment="版本号（同文档唯一）"),
            Column("object_key", String(255), nullable=False, comment="该版本字节的存储 key"),
            Column("size", BigInteger(), nullable=False, server_default="0", comment="字节数"),
            Column("sha256", String(64), nullable=False, server_default="", comment="内容指纹"),
            Column("mime", String(128), nullable=False, server_default="application/octet-stream", comment="MIME"),
            Column("change_type", String(16), nullable=False, server_default="upload",
                   comment="upload/edit/replace/rename/restore"),
            Column("diff_stat", String(32), nullable=True, comment="+12/-3"),
            Column("unified_diff", Text(), nullable=True, comment="编辑类前 200 行 diff"),
            Column("summary", String(256), nullable=True, comment="摘要"),
            Column("is_auto", Integer(), nullable=False, server_default="0", comment="1=自动保存"),
            Column("created_by", BigInteger(), nullable=True, comment="操作人"),
            Column("created_at", DateTime(), nullable=True, comment="创建时间(UTC)"),
        )
        op.create_index("idx_project_doc_version", "project_document_version", ["document_id", "version"])

    if "project_folder_rule" not in existing:
        op.create_table(
            "project_folder_rule",
            Column("id", PK, primary_key=True, autoincrement=True, comment="主键"),
            Column("folder_id", BigInteger(), nullable=False, comment="文件夹 id（一文件夹一条规则）"),
            Column("rule_json", JSON(), nullable=True, comment="规则 JSON"),
            Column("created_by", BigInteger(), nullable=True, comment="创建人"),
            Column("updated_by", BigInteger(), nullable=True, comment="最后修改人"),
            Column("created_at", DateTime(), nullable=True, comment="创建时间(UTC)"),
            Column("updated_at", DateTime(), nullable=True, comment="更新时间(UTC)"),
        )
        op.create_index("idx_project_folder_rule_folder", "project_folder_rule", ["folder_id"], unique=True)

    if "project_doc_lock" not in existing:
        op.create_table(
            "project_doc_lock",
            Column("id", PK, primary_key=True, autoincrement=True, comment="主键"),
            Column("document_id", BigInteger(), nullable=False, comment="文档 id（唯一）"),
            Column("owner_id", BigInteger(), nullable=False, comment="持锁人"),
            Column("token", String(64), nullable=False, comment="租约 token"),
            Column("base_version", Integer(), nullable=False, server_default="1", comment="拿锁时的版本"),
            Column("acquired_at", DateTime(), nullable=True, comment="拿锁时间(UTC)"),
            Column("heartbeat_at", DateTime(), nullable=True, comment="心跳时间(UTC)"),
            Column("expire_at", DateTime(), nullable=True, comment="过期时间(UTC)"),
            Column("client_info", String(128), nullable=True, comment="UA 摘要（谁在编辑）"),
        )
        op.create_index("idx_project_doc_lock_doc", "project_doc_lock", ["document_id"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    existing = _tables(bind)
    for table, index in (
        ("project_doc_lock", "idx_project_doc_lock_doc"),
        ("project_folder_rule", "idx_project_folder_rule_folder"),
        ("project_document_version", "idx_project_doc_version"),
        ("project_document", None),
        ("project_folder", None),
    ):
        if table not in existing:
            continue
        idx_names = {i["name"] for i in sa_inspect(bind).get_indexes(table)}
        if index and index in idx_names:
            op.drop_index(index, table_name=table)
        if table == "project_document":
            for name in ("idx_project_document_project", "idx_project_document_sha"):
                if name in idx_names:
                    op.drop_index(name, table_name=table)
        if table == "project_folder":
            for name in ("idx_project_folder_project", "idx_project_folder_parent"):
                if name in idx_names:
                    op.drop_index(name, table_name=table)
        op.drop_table(table)
