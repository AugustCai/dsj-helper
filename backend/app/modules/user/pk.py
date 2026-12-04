"""SQLite/MySQL 兼容的主键 Mixin（本 unit 各模块共用）。

公共 `app/db/base.PkMixin` 用裸 `BigInteger`：MySQL 下自增正常；但 **SQLite 中 BIGINT 主键不是
`INTEGER PRIMARY KEY` 别名，不会自增**（报 `NOT NULL constraint failed: xxx.id`）。公共文件由 root 维护、
本 unit 不能修改，因此各模块 models 统一使用这里的 `PkMixin`：

- SQLite  → `INTEGER PRIMARY KEY AUTOINCREMENT`
- 其他（MySQL 8.4）→ `BIGINT` 自增主键（与 `app/db/base.PkMixin` 完全等价）

列的属性名/列名仍是 `id`，与文档、接口一致。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Integer
from sqlalchemy.orm import Mapped, mapped_column

PK_TYPE = BigInteger().with_variant(Integer, "sqlite")


class PkMixin:
    """自增主键（SQLite 兼容版）。所有 b1 模块的 ORM 都继承它而不是 app.db.base.PkMixin。"""

    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True, comment="主键")
