"""Alembic 环境：从 app.core.config 读取数据库地址（系统库为已有 MySQL 8.4）。

**库名守卫（2026-12-05 事故后强制加入）**：
迁移属于破坏性 DDL，执行前必须确认目标库属于本系统（`dsj_helper` 或 `dsj_t_*`）。
曾因把 `dsj_ops`（另一个系统的库）误判为空库而执行迁移，导致 52 张表建进他人库。
守卫见 `app/core/dbguard.py`；如需临时验证库，必须显式设 `DSJ_ALLOW_TEMP_DB=1`。
"""
from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import settings
from app.core.dbguard import ForbiddenDatabaseError, assert_owned_database
from app.db.session import build_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = None  # 迁移脚本以显式 DDL 编写，不依赖 autogenerate


def _guard_target_database() -> None:
    """执行迁移前校验目标库归属；不属于本系统则直接中止。"""
    allow_temp = os.environ.get("DSJ_ALLOW_TEMP_DB", "").strip() in {"1", "true", "yes"}
    try:
        assert_owned_database(settings.DB_NAME, operation="alembic 迁移", allow_temp=allow_temp)
    except ForbiddenDatabaseError as exc:  # noqa: PERF203
        raise SystemExit(
            f"\n[ABORT] {exc}\n\n"
            f"当前 DB_NAME={settings.DB_NAME}\n"
            f"如确为临时验证库，请设环境变量 DSJ_ALLOW_TEMP_DB=1 后再执行（用完须立即删除该库）。\n"
        ) from exc


def run_migrations_offline() -> None:
    _guard_target_database()
    context.configure(url=settings.database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    _guard_target_database()
    engine = build_engine(settings.database_url)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
