"""数据修复脚本（需求 4a）：把已部署库里「专项管理」菜单从顶层移入「工作任务」分组。

背景
----
`permission_def.DEFAULT_NAV` 只影响**新装库**：`access_service.sync_catalog()` 在库里没有该
`menu_key` 时才新增。已经在跑的库有两种情况：

1. `sys_menu.is_dirty = 0`（管理员没改过该菜单）→ 跑一次
   `python3 -m app.cli access-sync` 就会跟随代码更新 `parent_menu_key` / `sort`
   （见 `access_service.sync_catalog` 的 `menus_updated` 分支），**本脚本不需要**；
2. `sys_menu.is_dirty = 1` 或 `source = 'ui'`（管理员在「权限配置 → 菜单树」里动过）→
   `sync_catalog` **故意不覆盖**，菜单仍然停在顶层。

本脚本处理的就是情况 2：显式把 `menu_key='menu.proj.list'` 这一行的
`parent_menu_key` 改成 `menu.task`、`sort` 改成 24，并同步把 `is_dirty` 置 0，
让这行重新回到"跟随代码"的状态（否则下次谁在界面上点一下，它又会被判成"管理员定制"）。

安全性
------
- **幂等**：目标值已经一致时不写库，重复执行结果不变（输出「无需修改」）；
- **先打印影响行数**：执行前逐行打印 `menu_key / 改前 → 改后`，默认 dry-run 不写库；
- **只动一行**：`WHERE menu_key='menu.proj.list'`，不碰其它菜单、不碰授权（`sys_role_permission`）；
- 加 `--apply` 才真正提交事务。

用法
----
    cd backend
    python3 -m scripts.fix_proj_menu_group            # 只看差异（默认 dry-run）
    python3 -m scripts.fix_proj_menu_group --apply    # 真正修复

执行完让管理员刷新页面即可（侧栏菜单来自 `GET /nav/menu`，不缓存到前端）。

补充说明：SQL 等价写法（不想跑脚本时可直接在库里执行，**同样幂等**）

    -- 先看一眼现在是什么状态
    SELECT id, menu_key, parent_menu_key, sort, is_dirty, source, status
      FROM sys_menu WHERE menu_key = 'menu.proj.list';

    -- 再修
    UPDATE sys_menu
       SET parent_menu_key = 'menu.task', sort = 24, is_dirty = 0
     WHERE menu_key = 'menu.proj.list'
       AND (parent_menu_key <> 'menu.task' OR sort <> 24 OR is_dirty <> 0);
"""
from __future__ import annotations

import argparse
import sys

# 目标状态（与 permission_def.DEFAULT_NAV 里 `_leaf("proj.list", ..., sort=24, group_key="menu.task")` 保持一致）
MENU_KEY = "menu.proj.list"
TARGET_PARENT = "menu.task"
TARGET_SORT = 24
# 分组必须存在，否则改了父键菜单会整枝消失（build_nav 只渲染 parent 存在的叶子）
TARGET_GROUP = "menu.task"

# 代码里可能自动跟随时需要清理的其它字段：leaves 的 path 由页面表决定，这里不涉及
WATCH_FIELDS = ("parent_menu_key", "sort", "is_dirty")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把「专项管理」菜单移入「工作任务」分组（幂等）")
    parser.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run）")
    args = parser.parse_args(argv)

    # 延迟导入：保证 --help 在没装依赖的环境里也能用
    from sqlalchemy import select

    from app.db.session import SessionLocal
    from app.modules.user.models import SysMenu

    db = SessionLocal()
    try:
        group = db.execute(select(SysMenu).where(SysMenu.menu_key == TARGET_GROUP)).scalars().first()
        if group is None:
            print(f"[ABORT] 目标分组 {TARGET_GROUP} 在 sys_menu 里不存在 —— 先跑 "
                  f"`python3 -m app.cli access-sync` 把菜单目录补齐，避免把菜单改丢。")
            return 2

        rows = db.execute(select(SysMenu).where(SysMenu.menu_key == MENU_KEY)).scalars().all()
        print(f"目标：{MENU_KEY} → parent_menu_key={TARGET_PARENT}, sort={TARGET_SORT}, is_dirty=0")
        print(f"命中行数：{len(rows)}")
        if not rows:
            print(f"[SKIP] sys_menu 里没有 {MENU_KEY}；新装库直接由出厂默认树创建，无需修复。")
            return 0

        dirty_rows = []
        for row in rows:
            before = {f: getattr(row, f) for f in WATCH_FIELDS}
            after = {"parent_menu_key": TARGET_PARENT, "sort": TARGET_SORT, "is_dirty": False}
            changed = {f: (before[f], after[f]) for f in WATCH_FIELDS if before[f] != after[f]}
            print(f"  - id={row.id} menu_key={row.menu_key} title={row.title!r} "
                  f"source={getattr(row, 'source', None)!r} status={row.status}")
            print(f"    改前：{before}")
            if not changed:
                print("    改后：（无需修改）")
                continue
            print(f"    改后：{after}  差异字段={sorted(changed)}")
            dirty_rows.append(row)

        print(f"需要修改的行数：{len(dirty_rows)} / {len(rows)}")
        if not dirty_rows:
            print("[OK] 已是目标状态，无需修改（幂等）。")
            return 0
        if not args.apply:
            print("\n[DRY-RUN] 未做任何修改。加 --apply 执行。")
            return 0

        for row in dirty_rows:
            row.parent_menu_key = TARGET_PARENT
            row.sort = TARGET_SORT
            # 置 0 = 重新跟随代码：下次 access-sync 也会保持这个归属
            row.is_dirty = False
        db.commit()
        print(f"\n[OK] 已修复 {len(dirty_rows)} 行并提交。请刷新页面查看侧栏「工作任务 → 专项管理」。")
        return 0
    except Exception as exc:  # noqa: BLE001 - 脚本入口统一给失败码
        db.rollback()
        print(f"[ERROR] 修复失败，已回滚：{exc}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
