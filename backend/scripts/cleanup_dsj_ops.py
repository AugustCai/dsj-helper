"""一次性清理脚本：从 dsj_ops 库删除本系统（dsj-helper）误建的表。

背景：2026-12-05 曾误把 dsj_ops 当成空库并执行 alembic upgrade，导致本系统的 52 张表
建进了另一个系统（AI 助手）的库里。本脚本按「创建时间 >= 2026-12-01」精确删除，
**绝不触碰 2026-11-30 创建的原表**（含同名 sys_user，它是原系统的）。

用法：
    python -m scripts.cleanup_dsj_ops [--dry-run]

安全措施：
- 只删除 creation_time >= CUTOFF 的表；sys_user 在白名单里永不删除；
- 默认 dry-run，加 --apply 才真正执行。
"""
from __future__ import annotations

import sys

import pymysql

DB = "dsj_ops"
CUTOFF = "2026-12-01"
# 永不删除（原系统 2026-11-30 建的表，硬编码兜底）
PROTECTED = {"sys_user", "flyway_schema_history", "conversation", "message", "assistant"}

QUOTED = chr(96)


def q(name: str) -> str:
    return f"{QUOTED}{name}{QUOTED}"


def main(apply: bool) -> int:
    conn = pymysql.connect(host="127.0.0.1", user="root", password="dsj_root_pwd", database=DB)
    cur = conn.cursor()
    cur.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=%s AND CREATE_TIME >= %s",
        (DB, CUTOFF),
    )
    mine = sorted(r[0] for r in cur.fetchall() if r[0] not in PROTECTED)
    cur.execute("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s", (DB,))
    before = cur.fetchone()[0]

    print(f"数据库: {DB} | 当前表数: {before}")
    print(f"待删除（创建于 {CUTOFF} 之后）: {len(mine)} 张")
    for t in mine:
        print(f"  - {t}")
    if not apply:
        print("\n[DRY-RUN] 未做任何修改。加 --apply 执行。")
        return 0

    cur.execute("SET FOREIGN_KEY_CHECKS=0")
    for t in mine:
        cur.execute(f"DROP TABLE IF EXISTS {q(t)}")
    cur.execute("SET FOREIGN_KEY_CHECKS=1")
    conn.commit()

    cur.execute("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s", (DB,))
    after = cur.fetchone()[0]
    print(f"\n已删除 {len(mine)} 张 | 剩余表数: {after}")
    return 0 if after == before - len(mine) else 1


if __name__ == "__main__":
    sys.exit(main("--apply" in sys.argv))
