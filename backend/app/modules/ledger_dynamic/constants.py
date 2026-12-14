"""动态台账常量（docs/31 §4.6 / §5）。

**禁止散落魔法数字**：行数上限、编码规则、kind 封闭集全在这一个文件里。

与台账框架的区别（刻意不共用）：
- `ledger.constants.EXPORT_MAX_ROWS` 是 **50000**，那是给"台账有物理表、可控"的场景；
  动态台账的列全部来自一条会被全量物化的子查询（§4.5 包装的代价），所以**单设** 10000，
  并对列表页再叠一层 `MAX_ROWS_PER_QUERY`（默认 5000）。
- `kind` 比台账少 `choice` / `text`（§5.2 说明了理由：码值映射交给 SQL 自己 JOIN 字典表）。
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------- 编码 / 标识符
#: 台账编码前缀。**用于 API 路径与前端 Tab key**，创建后不可改（改了等于换一张台账）
CODE_PREFIX = "dl_"
#: `dl_` + 1 位小写字母 + 最多 44 位，合计 ≤ 48（与列宽等长）
CODE_RE = re.compile(r"^dl_[a-z][a-z0-9_]{0,44}$")
#: 结果列别名（= 映射列的 `alias`）。只允许 ASCII 标识符：它会被 `quote_ident` 反引号/双引号包进 SQL
ALIAS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

# ---------------------------------------------------------------- kind
KIND_STR = "str"
KIND_INT = "int"
KIND_DECIMAL = "decimal"
KIND_DATE = "date"
KIND_DATETIME = "datetime"
KIND_BOOL = "bool"

#: 允许的列类型（**封闭集**）：比台账框架少 `choice` / `text`，见 §5.2
KINDS: tuple[str, ...] = (KIND_STR, KIND_INT, KIND_DECIMAL, KIND_DATE, KIND_DATETIME, KIND_BOOL)
KIND_SET = frozenset(KINDS)

TIME_KINDS = frozenset({KIND_DATE, KIND_DATETIME})
NUMERIC_KINDS = frozenset({KIND_INT, KIND_DECIMAL})
#: 导出时必须强制文本格式（`number_format='@'`）的 kind：防 Excel 把 `12-3` / `0.001` / `/2026/12` 转掉
TEXT_EXPORT_KINDS = frozenset({KIND_STR, KIND_BOOL})

# ---------------------------------------------------------------- filter_mode
FILTER_NONE = "none"
FILTER_EXACT = "exact"
FILTER_LIKE = "like"

FILTER_MODES: tuple[str, ...] = (FILTER_NONE, FILTER_EXACT, FILTER_LIKE)
FILTER_MODE_SET = frozenset(FILTER_MODES)

#: 允许 `exact` 的 kind（区间查询只对时间/数值有意义，见 §5.4）
EXACT_KINDS = frozenset({KIND_STR, KIND_INT, KIND_DECIMAL, KIND_BOOL, KIND_DATE, KIND_DATETIME})
#: 允许区间查询的 kind（前端两个输入框 → `>=` / `<`）
RANGE_KINDS = frozenset({KIND_INT, KIND_DECIMAL, KIND_DATE, KIND_DATETIME})
#: `like` 只允许配在 str 上（配在 int 上必然匹配不到，属管理员配错，保存时拦）
LIKE_KINDS = frozenset({KIND_STR})

# ---------------------------------------------------------------- 行数 / 分页
#: 单页返回上限的**全局硬顶**：单张台账的 `max_rows` 只是"它自己的期望"，生效值取二者较小
MAX_ROWS_PER_QUERY = 5000
#: 台账自选 `max_rows` 的合法区间（§5.1）
MIN_MAX_ROWS = 100
MAX_MAX_ROWS = 50000
DEFAULT_MAX_ROWS = 5000

#: 导出上限（**不复用** `ledger.constants.EXPORT_MAX_ROWS=50000`，理由见模块文档）
DYNAMIC_EXPORT_MAX_ROWS = 10000

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200

# ---------------------------------------------------------------- SQL 文本
SQL_MAX_LEN = 20000
#: 试跑返回的样例行数（§7.1：`SELECT` 包一层 `LIMIT 20`）
VERIFY_LIMIT = 20

# ---------------------------------------------------------------- 列数 / 审计
MAX_COLUMNS = 60
AUDIT_TARGET_TYPE = "ledger_dynamic"


def effective_max_rows(def_max_rows: int | None) -> int:
    """单页生效行数 = `min(台账 max_rows, 全局硬顶)`（§4.6）。"""
    try:
        own = int(def_max_rows or DEFAULT_MAX_ROWS)
    except (TypeError, ValueError):
        own = DEFAULT_MAX_ROWS
    return max(MIN_MAX_ROWS, min(own, MAX_ROWS_PER_QUERY))


def effective_export_rows(def_max_rows: int | None) -> int:
    """导出生效行数 = `min(台账 max_rows, DYNAMIC_EXPORT_MAX_ROWS)`（§4.6）。

    ⚠️ **不是** `min(max_rows, MAX_ROWS_PER_QUERY, 10000)`：台账把 `max_rows` 调到 20000 时，
    列表页仍按 5000 翻页，但导出可以一次拿 10000 行 —— 这是"列表有分页、导出是一次性快照"的正常差异。
    两张上限都写在错误文案里，避免用户以为数据丢了。
    """
    try:
        own = int(def_max_rows or DEFAULT_MAX_ROWS)
    except (TypeError, ValueError):
        own = DEFAULT_MAX_ROWS
    return max(MIN_MAX_ROWS, min(own, DYNAMIC_EXPORT_MAX_ROWS))


__all__ = [
    "ALIAS_RE",
    "AUDIT_TARGET_TYPE",
    "CODE_PREFIX",
    "CODE_RE",
    "DEFAULT_MAX_ROWS",
    "DEFAULT_PAGE_SIZE",
    "DYNAMIC_EXPORT_MAX_ROWS",
    "EXACT_KINDS",
    "FILTER_EXACT",
    "FILTER_LIKE",
    "FILTER_MODE_SET",
    "FILTER_MODES",
    "FILTER_NONE",
    "KINDS",
    "KIND_BOOL",
    "KIND_DATE",
    "KIND_DATETIME",
    "KIND_DECIMAL",
    "KIND_INT",
    "KIND_SET",
    "KIND_STR",
    "LIKE_KINDS",
    "MAX_COLUMNS",
    "MAX_MAX_ROWS",
    "MAX_PAGE_SIZE",
    "MAX_ROWS_PER_QUERY",
    "MIN_MAX_ROWS",
    "NUMERIC_KINDS",
    "RANGE_KINDS",
    "SQL_MAX_LEN",
    "TEXT_EXPORT_KINDS",
    "TIME_KINDS",
    "VERIFY_LIMIT",
    "effective_export_rows",
    "effective_max_rows",
]
