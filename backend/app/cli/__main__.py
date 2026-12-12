"""命令行入口：python -m app.cli <command>

命令：
  init-db          执行迁移 + 种子（等价 alembic upgrade head + seed）
  create-admin     创建管理员（--username --password；缺省用 settings）
  seed             仅执行种子数据
  check            自检（数据库/Redis/存储/模型表数量）
  access-sync      菜单/页面/操作/权限码 代码→库 同步（--dry-run / --report）
  backup           立即备份数据库（--wait 同步等待；升级脚本用它，失败返回非 0 中止升级）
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


def cmd_report_enqueue(args: argparse.Namespace) -> int:
    """补派某一周的周报（docs/27 §6.7）。

    典型场景：① 该周日 worker 整天没起来；② 刚改完模板想立刻看效果；
    ③ 改了生成时间后想核对"下次到底什么时候跑"。
    """
    from datetime import date, timedelta

    from app.core.timeutil import today_local
    from app.db.session import SessionLocal
    from app.modules.report import dispatch, service

    raw = getattr(args, "week", None)
    if raw:
        try:
            base = date.fromisoformat(str(raw))
        except ValueError:
            logger.error("--week 必须是 YYYY-MM-DD")
            return 2
    else:
        base = today_local()
    week_start = service.normalize_week(base)
    user_ids = None
    if getattr(args, "user", None):
        user_ids = [int(x) for x in str(args.user).split(",") if x.strip()]
    db = SessionLocal()
    try:
        result = dispatch.enqueue_week(
            db,
            week_start,
            user_ids=user_ids,
            trigger="cli",
            force=bool(getattr(args, "force", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
        )
    finally:
        db.close()
    prefix = "[DRY-RUN] " if getattr(args, "dry_run", False) else ""
    if result.get("skipped"):
        print(f"{prefix}跳过：{result.get('reason')}（周次 {result['week_start']}）")
        return 0
    print(
        f"{prefix}周次 {result['week_start']} ~ {result['week_end']}："
        f"入队 {result.get('total', 0)} 份（候选 {result.get('owners', 0)} 人）"
        + ("" if getattr(args, "dry_run", False) else f"，批次 job={result.get('job_id')}")
    )
    print("提示：生成由 worker 的 report_jobs 线程消费，进度见「报告中心」顶部进度条。")
    return 0


def cmd_report_schedule(args: argparse.Namespace) -> int:
    """打印当前生成设置 + 下次触发时刻与目标周次（docs/27 §6.7）。"""
    from app.db.session import SessionLocal
    from app.modules.report import config_service
    from app.modules.report.schedule_view import schedule_payload

    db = SessionLocal()
    try:
        sched = config_service.load_schedule(db)
        payload = schedule_payload(sched)
    finally:
        db.close()
    print(f"自动生成时间：{payload['cron_label']}（{payload['time']}，星期 {payload['dow']}）")
    print(f"补跑窗口：错过触发后 {payload['catchup_days']} 天内仍会补跑")
    print(f"下次触发：{payload['next_run_at_local']}")
    print(f"将生成：本周 {payload['next_period']['label']} "
          f"（{payload['next_period']['start']} ~ {payload['next_period']['end']}）")
    window = payload["current_window"]
    print(f"当前窗口：上次触发 {window['due_local']}，目标周 {window['start']} ~ {window['end']}，"
          f"{'可派发' if window['ready'] else '未到/已过窗口'}")
    if payload["week_completeness_warn"]:
        print("⚠️ 生成日设在周一~周四：周报统计「本周」，会漏掉当周剩余天数的工作，建议周五~周日。")
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    """立即备份数据库（docs/29）。

    **升级脚本依赖它**：`--wait` 时同步执行，成功返回 0、失败返回 1，
    `upgrade.sh` 据此**中止升级**（用户已确认：备份失败不继续）。

    走 CLI 而不是 HTTP 的两个理由：
    1. 不需要管理员 token（也就不需要伪造一个）；
    2. 能在**旧镜像的 api 容器**里执行 —— 备份必须发生在 `docker compose up` 之前。
    """
    import time

    from app.core.timeutil import now_utc
    from app.db.session import SessionLocal
    from app.modules.backup import dumper, service

    repo = SessionLocal()
    try:
        try:
            row = service.enqueue(
                repo,
                triggered_by=None,
                source="upgrade" if str(getattr(args, "note", "") or "").startswith("upgrade") else "cli",
                note=getattr(args, "note", None),
                # 命令行备份**不因已有任务而失败**：排队即可（但要提醒）
                allow_duplicate=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("备份入队失败：%s", exc)
            return 1
        backup_id = int(row.id)
        print(f"备份已入队：id={backup_id} filename={row.filename}")
        if not getattr(args, "wait", False):
            print("提示：由 worker 的 backup_jobs 线程执行，可在「系统设置 → 数据备份」查看进度")
            return 0

        print("等待备份完成…")
        timeout = int(getattr(args, "timeout", 0) or 0) or getattr(settings, "BACKUP_TIMEOUT_SECONDS", 1800)
        deadline = time.monotonic() + max(10, timeout)
        # CLI 自己执行（不依赖 worker 是否在跑）：先抢一次 claim，成功就直接跑，
        # 抢不到说明 worker 正在跑别的备份 → 轮询等它把自己这条领走。
        result: dict | None = None
        while time.monotonic() < deadline:
            claimed = service.claim_one(repo, worker_id="cli")
            if claimed is not None and int(claimed.id) == backup_id:
                result = service.execute(repo, claimed, timeout=timeout)
                break
            repo.expire_all()
            fresh = service.get(repo, backup_id)
            if fresh is None:
                print("❌ 备份记录已被删除")
                return 1
            if fresh.status == "success":
                result = {"status": "success", "filename": fresh.filename, "size_bytes": fresh.size_bytes}
                break
            if fresh.status == "failed":
                result = {"status": "failed", "error": fresh.error_msg}
                break
            time.sleep(2)

        if result is None:
            print(f"❌ 等待备份超时（>{timeout}s）")
            return 1
        if result.get("status") != "success":
            print(f"❌ 备份失败：{result.get('error')}")
            return 1
        size = result.get("size_bytes") or 0
        path = dumper.backup_dir() / str(result.get("filename"))
        print(f"✅ 备份完成：{result.get('filename')}（{size / 1024 / 1024:.2f} MB）")
        print(f"   位置：{path}")
        print(f"   时间：{now_utc().isoformat(timespec='seconds')}（UTC）")
        return 0
    finally:
        repo.close()


def cmd_backup_schedule(args: argparse.Namespace) -> int:
    """打印定时备份设置与下次执行时间（运维核对用）。"""
    from app.db.session import SessionLocal
    from app.modules.backup import config_service

    db = SessionLocal()
    try:
        cfg = config_service.load_schedule(db)
        nxt = config_service.next_run_at(cfg)
        window = config_service.due_window(cfg, last_run=config_service.last_run_local(db))
    finally:
        db.close()
    print(f"定时备份：{'已开启' if cfg.enabled else '已关闭'}（{cfg.cron_label}）")
    print(f"保留份数：{cfg.keep}")
    print(f"补跑窗口：错过执行后 {cfg.catchup_hours} 小时内仍补跑")
    print(f"下次执行：{nxt.strftime('%Y-%m-%d %H:%M') if nxt else '（未开启）'}")
    if cfg.enabled:
        due = window["due_at"]
        due_text = due.strftime("%Y-%m-%d %H:%M") if due else "-"
        print(f"本轮到点：{'是' if window['ready'] else '否'}（本轮计划时刻 {due_text}）")
    else:
        print("提示：在「系统设置 → 数据备份」中开启后才会自动执行")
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

    p = sub.add_parser("report-enqueue", help="补派某一周的周报（默认本周）")
    p.add_argument("--week", default=None, help="周内任意一天 YYYY-MM-DD，缺省=本周")
    p.add_argument("--user", default=None, help="只派指定用户，逗号分隔")
    p.add_argument("--force", action="store_true", help="已派过也重派")
    p.add_argument("--dry-run", action="store_true", help="只打印会生成谁，不写库")
    p.set_defaults(func=cmd_report_enqueue)

    p = sub.add_parser("report-schedule", help="打印周报生成设置与下次触发时刻")
    p.set_defaults(func=cmd_report_schedule)

    p = sub.add_parser("backup", help="立即备份数据库（升级脚本用它，--wait 失败即返回非 0）")
    p.add_argument("--wait", action="store_true", help="同步等待完成（升级脚本必须加）")
    p.add_argument("--note", default=None, help="备注，如 'upgrade to 1.0.16'")
    p.add_argument("--timeout", type=int, default=0, help="等待/执行超时秒数，默认取 BACKUP_TIMEOUT_SECONDS")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("backup-schedule", help="打印定时备份设置与下次执行时间")
    p.set_defaults(func=cmd_backup_schedule)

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
