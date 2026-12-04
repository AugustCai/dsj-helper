"""跨数据库列类型。

SQLite 只有 `INTEGER PRIMARY KEY` 才能自增；MySQL 用 `BIGINT`。
统一使用 `PK_TYPE` 定义主键，保证单元测试（SQLite）与生产（MySQL 8.4）行为一致。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Integer

PK_TYPE = BigInteger().with_variant(Integer, "sqlite")
