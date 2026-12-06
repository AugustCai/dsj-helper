"""数据库白名单保护（防误操作）。

**事故背景（2026-12-05）**：曾把 `dsj_ops`（另一个系统的库，库名含 ops 容易误解为"运维支撑平台"）
误判为空库并执行 `alembic upgrade head`，导致本系统 52 张表建进他人库。已清理，但必须建立机制防止再犯。

**本模块的职责**：在执行**破坏性 DDL/写操作**前，校验目标库是否属于本系统。

规则（详见 AGENTS.md §2.1）：
- 本系统**唯一生产/开发库**：`dsj_helper`
- 本系统**测试库**：`dsj_t_*`（如 `dsj_t_it` / `dsj_t_b1`）
- **禁止列表**：其他任何库（尤其 `dsj_ops`、`restaurantdb`、`mysql`、`sys` 等他人/系统库）
- 创建新库或临时验证库：必须显式传 `allow(temp=True)` 并打印醒目提示
"""
from __future__ import annotations

import re

# 本系统允许操作的全部库名（精确匹配或前缀匹配）
PROD_DB = "dsj_helper"
TEST_DB_PREFIX = "dsj_t_"
# 明确禁止的库（即使前缀碰巧匹配也不允许）——列出已知的他系统库
FORBIDDEN_DBS = {
    "mysql",
    "sys",
    "information_schema",
    "performance_schema",
    "restaurantdb",  # 另一个业务系统
    "dsj_ops",       # 另一个系统（AI 助手平台）；**名字含 ops 但与"运维支撑平台"无关**
}

_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


class ForbiddenDatabaseError(RuntimeError):
    """目标库不属于本系统，拒绝执行。"""


def is_owned_database(name: str) -> bool:
    """判断库名是否属于本系统（生产库 or 测试库）。"""
    if not name or not _NAME_RE.match(name):
        return False
    if name in FORBIDDEN_DBS:
        return False
    return name == PROD_DB or name.startswith(TEST_DB_PREFIX)


def assert_owned_database(name: str, *, operation: str = "操作", allow_temp: bool = False) -> None:
    """在破坏性操作前调用；不属于本系统则抛异常。

    Args:
        name: 目标库名
        operation: 操作描述（用于报错信息，如 "alembic upgrade" / "DROP TABLE"）
        allow_temp: 仅用于**明确知情**的临时验证库（会打印提示）；默认 False
    """
    if is_owned_database(name):
        return
    if allow_temp:
        print(
            f"[WARN] {operation} 作用在非本系统库 `{name}`（已显式 allow_temp）；"
            f"请确认这是临时验证库，用完立即删除。"
        )
        return
    raise ForbiddenDatabaseError(
        f"拒绝在库 `{name}` 上执行「{operation}」：该库不属于本系统。\n"
        f"  - 本系统生产/开发库：{PROD_DB}\n"
        f"  - 本系统测试库：{TEST_DB_PREFIX}*（如 dsj_t_it）\n"
        f"  - 已知他系统库（禁止）：{', '.join(sorted(FORBIDDEN_DBS))}\n"
        f"  如确需临时库，请显式传 allow_temp=True 并自建自删。"
    )


def owned_databases(cursor, *, include_test: bool = True) -> list[str]:
    """列出本系统在 MySQL 上的库（用于自检/CLI check）。"""
    cursor.execute("SHOW DATABASES")
    names = [r[0] for r in cursor.fetchall()]
    return [n for n in names if is_owned_database(n) and (include_test or n == PROD_DB)]


__all__ = [
    "PROD_DB",
    "TEST_DB_PREFIX",
    "FORBIDDEN_DBS",
    "ForbiddenDatabaseError",
    "is_owned_database",
    "assert_owned_database",
    "owned_databases",
]
