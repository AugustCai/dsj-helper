"""命令行入口：python -m app.cli <command>

命令：
  init-db          执行迁移 + 种子（等价 alembic upgrade head + seed）
  create-admin     创建管理员（--username --password；缺省用 settings）
  seed             仅执行种子数据
  check            自检（数据库/Redis/存储/模型表数量）
  access-sync      菜单/页面/操作/权限码 代码→库 同步（--dry-run / --report）
  fix-subtask-files 修复历史子任务附件缺少 biz_type/biz_id（--dry-run / --file-ids）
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
    from sqlalchemy import func, select

    from app.db.seed import run_seed
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        result = run_seed(db)
        # ---------------------------------------------------------- 启动自检（v1.11）
        # 菜单/页面/操作是**侧栏渲染的唯一数据源**；为空时前端只会"没有任何菜单"，
        # 不报错、不打日志，现场极难判断。这里 seed 完立刻校验并明确报错。
        from app.modules.user.models import SysAction, SysMenu, SysPage

        counts = {
            "菜单": db.execute(select(func.count()).select_from(SysMenu)).scalar() or 0,
            "页面": db.execute(select(func.count()).select_from(SysPage)).scalar() or 0,
            "操作": db.execute(select(func.count()).select_from(SysAction)).scalar() or 0,
        }
        catalog = (result or {}).get("permissions", {}).get("catalog") or {}
        logger.info(
            "种子数据完成：菜单 %s / 页面 %s / 操作 %s（本次新增 菜单%s 页面%s 操作%s）",
            counts["菜单"], counts["页面"], counts["操作"],
            catalog.get("menus_created", 0), catalog.get("pages_created", 0), catalog.get("actions_created", 0),
        )
        if counts["菜单"] == 0:
            logger.error(
                "❌ 权限目录为空（sys_menu 0 条）！侧栏将没有任何菜单。"
                "常见原因：① 数据库迁移没跑到 0010_access_control（sys_menu 表缺失）；"
                "② seed 执行失败但被忽略。请运行："
                "alembic -c migrations/alembic.ini upgrade head && python -m app.cli seed"
            )
            return 2
        return 0
    finally:
        db.close()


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


def cmd_access_sync(args: argparse.Namespace) -> int:
    """代码 → 库 同步（菜单 / 页面 / 操作 / 权限码），只增不删。

    `--dry-run` 只报告差异；`--report` 额外输出各角色"现有授权 vs 默认授权"的差异，
    用于**升级后确认哪些角色需要补授权**（配合 ACCESS_STRICT=off 过渡期使用）。
    """
    from sqlalchemy import select

    from app.db.session import SessionLocal
    from app.modules.user import access_service
    from app.modules.user import permission_def as pd
    from app.modules.user.models import SysAction, SysMenu, SysPage, SysPermission, SysRole

    db = SessionLocal()
    try:
        if args.dry_run:
            db_codes = set(db.execute(select(SysPermission.code)).scalars().all())
            db_menus = set(db.execute(select(SysMenu.menu_key)).scalars().all())
            db_pages = set(db.execute(select(SysPage.page_key)).scalars().all())
            db_actions = set(db.execute(select(SysAction.action_key)).scalars().all())
            print("待同步（dry-run）：")
            print("  权限码:", sorted({p.code for p in pd.PERMISSION_CODES_DEF} - db_codes) or "无")
            print("  菜单:  ", sorted({m.key for m in pd.DEFAULT_NAV} - db_menus) or "无")
            print("  页面:  ", sorted({p.key for p in pd.PAGES} - db_pages) or "无")
            print("  操作:  ", sorted({a.key for a in pd.ACTIONS} - db_actions) or "无")
            print("  下线操作:", sorted(db_actions - {a.key for a in pd.ACTIONS}) or "无")
        else:
            stats = access_service.sync_permission_codes(db)
            catalog = access_service.sync_catalog(db)
            db.commit()
            print("同步完成：", stats)
            print("目录：", catalog)
        if args.report:
            for role in db.execute(select(SysRole).order_by(SysRole.sort)).scalars():
                cur = access_service._role_codes(db, role.id)
                want = set(pd.ROLE_DEFAULT_CODES.get(role.code, []))
                print(f"角色 {role.code}({role.name})：现有 {len(cur)} 项 | 默认应 {len(want)} 项")
                missing = sorted(want - cur)
                if missing:
                    print("   ⚠️ 未授权但默认应授权：", missing[:20], "..." if len(missing) > 20 else "")
                extra = sorted(cur - want)
                if extra:
                    print("   ℹ️ 已授权但非默认（管理员手工授予，保持不动）：", extra[:30], "..." if len(extra) > 30 else "")
    finally:
        db.close()
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from sqlalchemy import inspect as sqla_inspect, text

    from app.core.config import settings
    from app.core.dbguard import PROD_DB, TEST_DB_PREFIX, is_owned_database
    from app.db.base_import import metadata
    from app.db.session import engine

    with engine.connect() as conn:
        version = conn.execute(text("select version()")).scalar()
        current_db = conn.execute(text("select database()")).scalar()
    print(f"数据库：{version}")
    print(f"当前库：{current_db}（配置 DB_NAME={settings.DB_NAME}）")

    # 库名守卫（AGENTS.md §2.1）：连错库是最严重的一类事故，必须显式提示
    if not is_owned_database(str(current_db or "")):
        print(
            f"❌ 当前连接的不是本系统的库！\n"
            f"   本系统库：{PROD_DB}（生产/开发）或 {TEST_DB_PREFIX}*（测试）\n"
            f"   请检查 backend/.env 的 DB_NAME，**不要连他系统的库**。"
        )
        return 2

    tables = sorted(t for t in sqla_inspect(engine).get_table_names())
    print(f"已建表 {len(tables)} 张：{', '.join(tables)}")
    print(f"模型定义 {len(metadata().tables)} 张")
    missing = sorted(set(metadata().tables) - set(tables))
    if missing:
        print(f"⚠️ 未建表：{', '.join(missing)}")
        return 1
    return 0


def cmd_fix_subtask_files(args: argparse.Namespace) -> int:
    """修复历史子任务附件归属（v1.18）。

    背景：`TaskSubtaskPanel` 历史上传附件时没带 `biz_type`/`biz_id`，
    文件对「非上传者」一律 403，被指派人打不开自己步骤上的附件。
    本命令按 `task_subtask.file_ids` 回填归属，幂等、可重复执行。
    """
    from app.cli.fix_subtask_files import run

    only = None
    raw_ids = getattr(args, "file_ids", None)
    if raw_ids:
        try:
            only = {int(x.strip()) for x in str(raw_ids).split(",") if x.strip()}
        except ValueError:
            logger.error("--file-ids 必须是逗号分隔的数字")
            return 2
    result = run(dry_run=bool(getattr(args, "dry_run", False)), only_file_ids=only)
    print(
        f"{'[DRY-RUN] ' if getattr(args, 'dry_run', False) else ''}"
        f"完成：修复候选 {result['total']} 条"
        + ("（未写库）" if getattr(args, "dry_run", False) else "")
    )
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

    p = sub.add_parser("access-sync", help="菜单/页面/操作/权限码 代码→库 同步（只增不删）")
    p.add_argument("--dry-run", action="store_true", help="只报告差异，不写库")
    p.add_argument("--report", action="store_true", help="输出各角色现有授权与默认授权的差异")
    p.set_defaults(func=cmd_access_sync)

    p = sub.add_parser(
        "fix-subtask-files",
        help="修复历史子任务附件缺少 biz_type/biz_id（被指派人打不开附件，v1.18）",
    )
    p.add_argument("--dry-run", action="store_true", help="只打印计划，不写库（正式环境先跑这个）")
    p.add_argument("--file-ids", default=None, help="只修指定文件 id，逗号分隔")
    p.set_defaults(func=cmd_fix_subtask_files)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
