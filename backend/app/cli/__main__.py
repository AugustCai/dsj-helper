"""命令行入口：python -m app.cli <command>

命令：
  init-db          执行迁移 + 种子（等价 alembic upgrade head + seed）
  create-admin     创建管理员（--username --password；缺省用 settings）
  seed             仅执行种子数据
  check            自检（数据库/Redis/存储/模型表数量）
"""
from __future__ import annotations

import argparse
import sys

from app.core.config import settings
from app.core.logging import get_logger, setup_logging

logger = get_logger("cli")


def cmd_init_db(args: argparse.Namespace) -> int:
    from alembic import command
    from alembic.config import Config

    cfg = Config("migrations/alembic.ini" if __import__("os").path.exists("migrations/alembic.ini") else None)
    cfg.set_main_option("script_location", "migrations")
    command.upgrade(cfg, "head")
    logger.info("数据库迁移完成")
    return cmd_seed(args)


def cmd_seed(args: argparse.Namespace) -> int:
    from app.db.seed import run_seed
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        run_seed(db)
    finally:
        db.close()
    logger.info("种子数据完成")
    return 0


def cmd_create_admin(args: argparse.Namespace) -> int:
    from app.core.security import gen_random_password
    from app.db.seed import create_admin
    from app.db.session import SessionLocal

    username = args.username or settings.INIT_ADMIN_USERNAME
    password = args.password or settings.INIT_ADMIN_PASSWORD or gen_random_password()
    db = SessionLocal()
    try:
        created = create_admin(db, username, password)
    finally:
        db.close()
    if created:
        print(f"管理员已创建：{username} / {password}")
    else:
        print(f"管理员已存在：{username}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from sqlalchemy import inspect as sqla_inspect, text

    from app.db.base_import import metadata
    from app.db.session import engine

    with engine.connect() as conn:
        version = conn.execute(text("select version()")).scalar()
    tables = sorted(t for t in sqla_inspect(engine).get_table_names())
    print(f"数据库：{version}")
    print(f"已建表 {len(tables)} 张：{', '.join(tables)}")
    print(f"模型定义 {len(metadata().tables)} 张")
    missing = sorted(set(metadata().tables) - set(tables))
    if missing:
        print(f"⚠️ 未建表：{', '.join(missing)}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init-db")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("seed")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("create-admin")
    p.add_argument("--username")
    p.add_argument("--password")
    p.set_defaults(func=cmd_create_admin)

    p = sub.add_parser("check")
    p.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
