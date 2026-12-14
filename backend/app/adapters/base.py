"""数据源适配器 SPI（docs/05 §1）。

设计要点：
- **只读（硬承诺：本系统绝不写任何数据源）**：三重保证
  ① SQL 只由模板 + 标识符白名单转义生成，不拼接任意用户 SQL；
  ② 每条要执行的语句都过 `assert_readonly_sql()`（首关键字 SELECT/SHOW/DESC 或只读 CTE（`WITH`）、
     禁止 `;`、禁止任何写/锁/DDL/文件/会话关键字、禁止写副作用函数、禁止 MySQL 可执行注释 `/*!`；
     模板被 `dialect_json.templates` 覆盖时同样校验）；
  ③ 会话层强制只读（PG: `default_transaction_read_only=on` / `SET TRANSACTION READ ONLY`；
     MySQL: `SET SESSION TRANSACTION READ ONLY`），源库侧兜底拒绝写。
- **轻**：默认用估算 + MAX(col)，尽量命中索引；COUNT(*) 仅在策略允许时执行。
- **稳**：三层超时（驱动 read_timeout / statement_timeout / 上层 future 超时）；
  错误统一分类为 `conn/auth/permission/timeout/sql/unsupported`，并**脱敏**（绝不回显密码、连接串）。

术语：
- `UpdateMode`：A 只判更新 / B 持续更新（日量）/ C 存量更新（每次量+全量+轨迹）。
- `CountStrategy`：exact / estimate / partition / none / auto。
"""
from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Any

# ------------------------------------------------------------------------------- 枚举与模型
class UpdateMode(str, Enum):
    A = "A"  # 只关心是否更新
    B = "B"  # 持续更新（日粒度量）
    C = "C"  # 存量更新（每次的量 + 全表量 + 轨迹 + 差异）


class CountStrategy(str, Enum):
    EXACT = "exact"
    ESTIMATE = "estimate"
    PARTITION = "partition"
    NONE = "none"
    AUTO = "auto"


class ErrorType(str, Enum):
    CONN = "conn"
    AUTH = "auth"
    PERMISSION = "permission"
    TIMEOUT = "timeout"
    SQL = "sql"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class Mode(str, Enum):
    """单次探测的模式：value 值探测（常规巡检） / partitions 分区明细 / both。"""

    VALUE = "value"
    PARTITIONS = "partitions"
    BOTH = "both"


@dataclass
class TestResult:
    ok: bool
    latency_ms: int | None = None
    server_version: str | None = None
    version_num: int | None = None
    dialect: str | None = None
    capabilities: list[str] = field(default_factory=list)
    error_type: str | None = None
    error_msg: str | None = None


@dataclass
class ObjectRef:
    schema: str | None
    name: str
    object_type: str = "TABLE"  # TABLE / VIEW
    row_estimate: int | None = None
    comment: str | None = None


@dataclass
class PartitionInfo:
    name: str
    rows: int | None = None
    max_value: str | None = None
    min_value: str | None = None
    updated_at: str | None = None
    latest: bool = False


@dataclass
class ResourceConf:
    """巡检所需的最小资源配置（与 ORM Resource 解耦，便于测试与 worker 复用）。"""

    id: int | None = None
    schema_name: str | None = None
    object_name: str = ""
    object_type: str = "TABLE"
    update_mode: str = UpdateMode.B.value
    time_column: str | None = None
    time_column_kind: str | None = None  # updated_at / id / biz_time
    count_strategy: str = CountStrategy.AUTO.value
    timeout_sec: int = 10


@dataclass
class DataSourceConf:
    """数据源连接配置（password 为已解密明文，仅在适配器内部使用，禁止日志/异常外泄）。"""

    id: int | None = None
    name: str = ""
    type: str = "mysql"
    host: str = ""
    port: int = 3306
    database_name: str | None = None
    username: str | None = None
    password: str | None = None
    conn_options: dict[str, Any] = field(default_factory=dict)
    dialect_json: dict[str, Any] | None = None
    extra_json: dict[str, Any] | None = None
    # 只读账号（数据源配置项 `readonly`）：True → 会话强制只读（默认）；False → 读写会话
    readonly: bool = True

    def safe_repr(self) -> str:
        return f"<DataSourceConf id={self.id} type={self.type} host={self.host}>"


@dataclass
class Budget:
    """本次探测的预算控制。"""

    timeout_sec: int = 10
    allow_exact_count: bool = True
    max_scan_rows: int | None = None


@dataclass
class ProbeRequest:
    ds: DataSourceConf
    resource: ResourceConf
    window: str | None = None  # 巡检时间窗标记，如 daily/hourly/5m
    budget: Budget = field(default_factory=Budget)
    mode: str = Mode.VALUE.value
    prev: dict[str, Any] | None = None  # 上次采集快照（row_count/max_value/...），用于前端预览与统计


@dataclass
class ProbeResult:
    ok: bool = False
    row_count: int | None = None
    row_count_exact: bool = False
    max_value: Any = None
    max_value_kind: str | None = None
    min_value: Any = None
    changed: bool = False
    delta_rows: int | None = None
    delta_max: int | None = None
    partition_summary: list[PartitionInfo] | None = None
    partition_count: int | None = None
    newest_partition: str | None = None
    signature: str | None = None
    duration_ms: int = 0
    error_type: str | None = None
    error_msg: str | None = None
    # 语义提示：某些"失败"不应被当作"数据未更新"（docs/05 §2.5 降级链原则）
    data_unavailable: bool = False
    superseded: bool = False
    # 若提供了上次快照（含 checked_at），本次探测的"测量时刻"（UTC naive）
    checked_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "row_count": self.row_count,
            "row_count_exact": self.row_count_exact,
            "max_value": self.max_value,
            "max_value_kind": self.max_value_kind,
            "min_value": self.min_value,
            "changed": self.changed,
            "delta_rows": self.delta_rows,
            "delta_max": self.delta_max,
            "partition_count": self.partition_count,
            "newest_partition": self.newest_partition,
            "partition_summary": [
                {
                    "name": p.name,
                    "rows": p.rows,
                    "max_value": p.max_value,
                    "min_value": p.min_value,
                    "updated_at": p.updated_at,
                    "latest": p.latest,
                }
                for p in (self.partition_summary or [])
            ],
            "signature": self.signature,
            "duration_ms": self.duration_ms,
            "error_type": self.error_type,
            "error_msg": self.error_msg,
            "data_unavailable": self.data_unavailable,
            "superseded": self.superseded,
            "extra": self.extra,
        }


# ------------------------------------------------------------------------------- 标识符安全
# 库/表/列名只允许"字母数字下划线（可含 - 与 $，兼容 Hive/Doris 常见命名）"，且不能以数字开头；
# 不允许 . ` " ' ; 空格 注释符等一切可能改变语句结构字符。
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$\-]{0,127}$")
_MAX_IDENT_LEN = 128


def validate_ident(value: str | None, what: str = "identifier") -> str:
    """校验标识符（库/表/列名），不合法直接抛 ValueError（绝不静默放行）。"""
    if value is None or not isinstance(value, str):
        raise ValueError(f"非法{what}：不能为空")
    v = value.strip()
    if not v or len(v) > _MAX_IDENT_LEN or not _IDENT_RE.match(v):
        raise ValueError(f"非法{what}：{value!r}（仅允许字母/数字/下划线/-/$，且不能以数字开头）")
    if v.startswith("__") or v.startswith("information_schema_tmp"):
        raise ValueError(f"非法{what}：{value!r}")
    return v


def validate_qualified_name(name: str | None, what: str = "table") -> tuple[str | None, str]:
    """`db.tbl` / `tbl` → (schema, table)，两段都校验。"""
    if not name:
        raise ValueError(f"非法{what}：不能为空")
    parts = name.split(".")
    if len(parts) == 1:
        return None, validate_ident(parts[0], what)
    if len(parts) == 2:
        return validate_ident(parts[0], "schema"), validate_ident(parts[1], what)
    raise ValueError(f"非法{what}：{name!r}（最多两段 schema.table）")


def quote_ident(name: str, quote: str = "`") -> str:
    """转义标识符（先白名单校验，再用方言引号包裹）。

    MySQL 用反引号需把内部 ` 加倍；PG/Doris 用双引号需把内部 " 加倍。
    因为已白名单校验，内部不会出现引号，这里仍做加倍以防御未来放宽白名单。
    """
    v = validate_ident(name)
    if quote == "`":
        return "`" + v.replace("`", "``") + "`"
    return '"' + v.replace('"', '""') + '"'


def quote_qualified(schema: str | None, table: str, quote: str = "`", default_schema: str | None = None) -> str:
    tbl = quote_ident(table, quote)
    sch = schema or default_schema
    if sch:
        return f"{quote_ident(sch, quote)}.{tbl}"
    return tbl


# ------------------------------------------------------------------------------- 脱敏
_HOST_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})\b")


def sanitize_error_message(msg: str | None, ds: DataSourceConf | None = None, limit: int = 500) -> str:
    """错误信息脱敏：去掉密码、连接串中的密码段、超长内容截断。"""
    if not msg:
        return ""
    text = str(msg)
    secrets: list[str] = []
    if ds is not None:
        if ds.password:
            secrets.append(str(ds.password))
        if ds.username:
            secrets.append(str(ds.username))
    for s in secrets:
        if s and len(s) >= 2:
            text = text.replace(s, "***")
    # user:pass@host 形式
    text = re.sub(r"(?i)(password|passwd|pwd)\s*=\s*[^\s;&'\"]+", r"\1=***", text)
    text = re.sub(r"//([^:/@\s]+):([^@\s]+)@", r"//\1:***@", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


# ------------------------------------------------------------------------------- 错误分类
def classify_error(exc: BaseException) -> str:
    """把驱动异常分类为 conn/auth/permission/timeout/sql/unsupported（docs/05 §4）。"""
    name = exc.__class__.__name__
    mod = exc.__class__.__module__ or ""
    text = f"{name} {str(exc)[:300]}".lower()

    # 超时优先（pymysql.err.OperationalError(3024) / psycopg2 QueryCanceled）
    if "timeout" in name.lower() or "timeouterror" in text or "timed out" in text:
        return ErrorType.TIMEOUT.value
    if name in {"QueryCanceled", "QueryCanceledError"} or "canceling statement due to statement timeout" in text:
        return ErrorType.TIMEOUT.value
    if "maximum execution time" in text or "max_execution_time" in text:
        return ErrorType.TIMEOUT.value
    # 连接类
    if mod.startswith("pymysql"):
        # pymysql 异常 args 形如 (errno, message) 或 ("(errno, \"msg\")",)
        code: int | None = None
        if exc.args:
            first = exc.args[0]
            try:
                code = int(first)
            except (TypeError, ValueError):
                m = re.match(r"^\((\d{3,5}),", str(first))
                code = int(m.group(1)) if m else None
        if code in (1045, 1044, 1698):  # Access denied (认证/库权限)
            return ErrorType.AUTH.value
        if code in (2003, 2005, 2006, 2013, 2055, 2002, 1203):  # 连不上 / 连接丢失 / 超并发
            return ErrorType.CONN.value
        if code == 3024:
            return ErrorType.TIMEOUT.value
        if code in (1142, 1143, 1227, 1370):  # 表/列无权限
            return ErrorType.PERMISSION.value
        if code in (1049, 1146, 1054, 1064, 1052, 1109):  # 未知库/表/列/语法
            return ErrorType.SQL.value
        if code is None:
            return ErrorType.CONN.value
        return ErrorType.SQL.value
    if name in {"OperationalError", "InterfaceError"} and mod.startswith("psycopg2"):
        # psycopg2.OperationalError(sqlstate)
        pgcode = getattr(exc, "pgcode", None) or getattr(exc, "sqlstate", None)
        if pgcode in {"28P01", "28000"}:
            return ErrorType.AUTH.value
        if pgcode in {"42501", "42P01", "42703"}:
            return ErrorType.PERMISSION.value if pgcode == "42501" else ErrorType.SQL.value
        if "password authentication failed" in text or "no password supplied" in text:
            return ErrorType.AUTH.value
        if "could not connect" in text or "connection refused" in text or "server closed the connection" in text:
            return ErrorType.CONN.value
        if "permission denied" in text:
            return ErrorType.PERMISSION.value
        if "canceling statement due to statement timeout" in text:
            return ErrorType.TIMEOUT.value
        return ErrorType.SQL.value if pgcode else ErrorType.CONN.value
    if name == "ProgrammingError" and mod.startswith("psycopg2"):
        if "permission denied" in text:
            return ErrorType.PERMISSION.value
        if "does not exist" in text:
            return ErrorType.SQL.value
        return ErrorType.SQL.value
    if name in {"InternalError", "DatabaseError", "DataError"}:
        if "permission" in text or "denied" in text:
            return ErrorType.PERMISSION.value
        if "exists" in text or "syntax" in text:
            return ErrorType.SQL.value
        return ErrorType.SQL.value
    if "permission" in text or "access denied" in text or "denied" in text:
        return ErrorType.PERMISSION.value
    if "authentication" in text or "auth failed" in text:
        return ErrorType.AUTH.value
    if "connection" in text or "refused" in text or "unreachable" in text or "network" in text:
        return ErrorType.CONN.value
    if "read only" in text or "read-only" in text:
        return ErrorType.PERMISSION.value
    if isinstance(exc, (ValueError, NotImplementedError)):
        return ErrorType.UNSUPPORTED.value
    if name in {"SQLError", "SQLParseError"}:
        return ErrorType.SQL.value
    return ErrorType.UNKNOWN.value


# ------------------------------------------------------------------------------- 只读闸门
# `dialect_json.templates` 允许覆盖 SQL 模板；历史实现只检查**首关键字**是 SELECT/SHOW/DESC，
# 但 SELECT 尾部可以挂写操作——`SELECT ... INTO OUTFILE/DUMPFILE`（MySQL，写服务器文件）、
# `SELECT ... INTO 新表`（PG，建表）、`SELECT ... FOR UPDATE`（加锁）；`SHOW` 与多语句 `;` 同样可被利用。
# 本系统承诺**绝不写数据源**，因此发往源库的每条语句都必须：
#   ① 整条语句首关键字是 SELECT/SHOW/DESC（允许以括号起步的子查询），
#      或首关键字是 `WITH`（CTE）且**顶层只有一条** SELECT/VALUES 查询主干；
#   ② 不含 `;`（杜绝多语句）与任何写/锁/DDL/文件关键字（字符串字面量与注释先剔除再判定）；
#   ③ 不含"有写副作用 / 读服务器文件 / 拖死连接"的函数（`nextval` `pg_terminate_backend` …），
#      **含引号包裹函数名**的写法（`"nextval"('s')` / `` `nextval`('s') ``）；
#   ④ 不含 MySQL 可执行注释 `/*!...*/`（源库会执行注释里的语句）。
# 这是与"会话只读（PG default_transaction_read_only / MySQL TRANSACTION READ ONLY）"并列的第二道闸，
# 任一失效另一道仍在；**不得**为了兼容个别模板而放宽本闸门。
#
# v1.13（docs/31 P0，动态台账的前置硬依赖）补齐 4 类**实测绕过**，均为"闸门本身的结构性缺口"：
# - T1 CTE：`WITH t AS (SELECT 1) SELECT * FROM t` 曾被首关键字规则**误杀**（合法只读被拦）；
#   现按**括号深度**判"顶层查询主干"，`WITH ... DELETE/INSERT` 仍拦（关键字黑名单 + 顶层结构双保险）。
# - T2 写副作用函数：`nextval/setval/pg_terminate_backend/...` 是**函数名**，不在关键字清单里 → 补函数黑名单。
# - T2' 引号包裹函数名：`_sql_for_check()` 把 `"nextval"` 当字符串剔除、反引号隔断 `nextval\s*\(`
#   → 改为**两阶段扫描**（先只剔注释与单引号字面量，保留引号标识符，跑函数黑名单）。
# - T5 可执行注释：`/*!50000 UPDATE t SET a=1*/` 整条时剔完注释 `body` 为空 → 旧实现 `if not body: return`
#   **直接放行**，源库却会执行注释内的 UPDATE/OUTFILE → 现在剔注释**之前**就拒绝，并收紧"空 body"口径。

# 首关键字：允许 `(SELECT ...)` 这种从子查询起步的只读写法
_READONLY_HEAD_RE = re.compile(r"^\s*\(*\s*(select|show|desc|describe)\b", re.IGNORECASE)
# CTE 头（docs/31 D2 要求支持）：`WITH ... SELECT` 只读；`WITH ... DELETE/INSERT` 由下方结构校验 + 关键字黑名单拦
_CTE_HEAD_RE = re.compile(r"^\s*with\b", re.IGNORECASE)

_UNSAFE_SQL_WORDS = (
    # 写数据
    "insert\s+into", "insert\s+ignore", "update\s+\S+\s+set", "delete\s+from", "replace\s+into",
    "merge\s+into", "upsert", "truncate",
    # 改结构 / 改库对象
    "(?<!\bshow\s)create\s+(?:or\s+replace\s+)?(?:temporary\s+|unique\s+|algorithm\s*=\S+\s+|definer\s*=\s*\S+\s+)?"
    "(?:table|database|schema|index|view|user|role|trigger|function|procedure|sequence|extension|type|domain|"
    "materialized|tablespace|server|event|publication|subscription|foreign\s+table)",
    "alter\s+(?:table|database|schema|user|role|view|index|sequence|system|event)",
    "drop\s+(?:table|database|schema|index|view|user|role|trigger|function|procedure|sequence|extension|type|"
    "materialized|tablespace|server|event|owned)",
    "rename\s+(?:table|column|index)", "grant\s", "revoke\s", "comment\s+on",
    # 文件与数据外带
    "into\s+(?:outfile|dumpfile)", "outfile", "dumpfile", "into\s+(?:table\s+)?\S+\s+from\s",
    "copy\s+\S+\s+(?:to|from)\s+'", "load\s+(?:data|xml)", "into\s+(?:temporary\s+)?table",
    # 锁 / 事务 / 会话 / 过程 / 运维命令
    "for\s+(?:update|share|no\s+key\s+update|key\s+share)", "lock\s+(?:in\s+share\s+mode|tables)",
    "unlock\s+tables", "start\s+transaction", "begin\s*(?:;|work|transaction)", "commit\b", "rollback\b",
    "savepoint", "set\s+(?:session|global|local|names|@|autocommit|transaction|sql_|character)", "reset\b",
    "call\s+\S+\s*\(", "do\s+\S", "prepare\b", "execute\s+\S+\s+using", "handler\s+\S+\s+open",
    "analyze\b", "optimize\s+table", "repair\s+table", "checksum\s+table", "flush\s", "purge\s",
    "install\s+plugin", "uninstall\s+plugin", "shutdown", "kill\s", "inherit\b", "vacuum\b",
    "listen\b", "notify\b", "refresh\s+materialized", "discard\s+all", "checkpoint\b",
)
_UNSAFE_SQL_RE = re.compile("(" + "|".join(_UNSAFE_SQL_WORDS) + ")", re.IGNORECASE)

# 写副作用 / 读服务器文件 / 拖死连接的函数（docs/31 T2；`_UNSAFE_SQL_WORDS` 只匹配关键字，覆盖不到函数名）。
# 这些调用在只读事务里**通常**会失败（PG 的 nextval 在只读事务报错），但会话只读只是兜底、
# 且数据源的 `readonly` 开关可以被管理员关掉，因此必须在语句层拦住。
_UNSAFE_SQL_FUNCS = (
    # PG：序列推进 / 杀会话 / 读改配置 / 读写服务器文件 / 大对象 / 外部连接 / 拖时间
    "nextval", "setval", "pg_terminate_backend", "pg_cancel_backend",
    "pg_reload_conf", "pg_rotate_logfile", "pg_read_file", "pg_read_binary_file",
    "pg_ls_dir", "pg_sleep", "lo_import", "lo_export", "lo_unlink",
    "dblink(?:\\w+)?",
    # MySQL：读服务器文件 / 压测 / 拖时间
    "load_file", "benchmark", "sleep",
)
# 引号包裹也算（T2'）：`"nextval"('s')` / `` `nextval`('s') `` 在 PG/MySQL 里都是函数调用
_UNSAFE_SQL_FUNC_RE = re.compile(
    r'(?<![\w$])(?:["`])?(' + "|".join(_UNSAFE_SQL_FUNCS) + r')(?:["`])?\s*\(',
    re.IGNORECASE,
)

_COMMENT_RE = re.compile(r"/\*.*?\*/|--[^\n]*|#[^\n]*", re.S)
_STRING_RE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
# 单引号字面量（T2' 第一阶段：只剔它，保留 `"` / 反引号标识符，才能识别 `"nextval"(`
_SQ_STRING_RE = re.compile(r"'(?:[^']|'')*'")
# 反引号标识符（仅用于结构扫描：标识符不参与"顶层查询主干"判定）
_TICK_IDENT_RE = re.compile(r"`(?:[^`]|``)*`")
# 结构扫描词元：单词 或 括号（其它字符忽略）
_STRUCT_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*|[()]")
# 集合运算词（顶层出现第二个 SELECT 的唯一合法来源）
_SET_OP_WORDS = frozenset({"union", "intersect", "except", "all", "distinct"})


def _assert_no_exec_comment(raw: str) -> None:
    """拒绝 MySQL 可执行注释 `/*! ... */`（T5）。

    源库会把注释内容当作 SQL **执行**（`/*!50000 UPDATE t SET a=1*/` 就是一条 UPDATE）；
    而旧实现剔注释后 `body` 为空、`assert_readonly_sql()` 直接 return，等于放行。
    单引号字面量里的 `/*!` 无害，先剔掉再判。
    """
    if "/*!" in _SQ_STRING_RE.sub("''", raw or ""):
        raise AdapterError(
            ErrorType.UNSUPPORTED.value,
            "只读保护：不允许 MySQL 可执行注释（`/*!`），其内容会被源库执行",
        )


def _sql_for_check(sql: str) -> str:
    """剔除注释与字符串字面量（`WHERE type='delete'` 不应误判），并折叠空白。

    ⚠️ 本函数**会抛 `AdapterError`**（`/*!` 可执行注释，见 T5）——它不只是格式化工具。
    """
    raw = sql or ""
    _assert_no_exec_comment(raw)
    text = _COMMENT_RE.sub(" ", raw)
    text = _STRING_RE.sub("''", text)
    return re.sub(r"\s+", " ", text).strip()


def _assert_no_unsafe_function(sql: str) -> None:
    """拒绝写副作用 / 读服务器文件 / 拖死连接的函数调用（T2 + T2'）。

    两阶段扫描：只剔注释与**单引号**字面量（保留 `"` / 反引号），否则
    `SELECT "nextval"('s')` 会被当成字符串剔除、反引号又会隔断 `nextval\\s*\\(` 而漏网。
    """
    text = _COMMENT_RE.sub(" ", sql or "")
    text = _SQ_STRING_RE.sub("''", text)
    m = _UNSAFE_SQL_FUNC_RE.search(text)
    if m:
        name = " ".join(m.group(1).split()).upper()
        raise AdapterError(
            ErrorType.UNSUPPORTED.value,
            f"只读保护：语句调用了非只读函数 `{name}`，本系统不允许写数据源/读服务器文件",
        )


def _top_level_tokens(body: str) -> list[str] | None:
    """按**括号深度**取顶层词元（小写）；括号不配平返回 None。

    不能用正则数 SELECT —— CTE 体内部的 SELECT 也是 SELECT，只有括号深度能区分"顶层查询主干"。
    """
    scan = _TICK_IDENT_RE.sub("_ident_", body)
    tokens: list[str] = []
    depth = 0
    for m in _STRUCT_TOKEN_RE.finditer(scan):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
            if depth < 0:
                return None
        elif depth == 0:
            tokens.append(tok.lower())
    if depth != 0:
        return None
    return tokens


def _assert_cte_readonly(body: str) -> None:
    """CTE（`WITH ...`）只允许"一条只读查询主干"（T1，docs/31 D2）。

    - 顶层必须出现 SELECT 或 VALUES（`WITH ... DELETE/INSERT/UPDATE` 没有查询主干 → 拦）；
    - 顶层出现第二个 SELECT 时，只允许它跟随 `UNION/INTERSECT/EXCEPT [ALL|DISTINCT]`
      （否则是拼进去的第二条语句）。
    写子句本身另有 `_UNSAFE_SQL_RE` 兜底（`delete from` / `insert into` / `update ... set` 等）。
    """
    tokens = _top_level_tokens(body)
    if tokens is None:
        raise AdapterError(ErrorType.UNSUPPORTED.value, "只读保护：语句括号不配平，拒绝执行")
    seen_main = False
    prev: str | None = None
    for tok in tokens:
        if tok in ("select", "values"):
            if prev is not None and prev in _SET_OP_WORDS:
                pass  # 集合运算后的第二个查询主干（UNION ALL SELECT …）
            elif seen_main:
                raise AdapterError(
                    ErrorType.UNSUPPORTED.value,
                    "只读保护：`WITH` 之后只允许一条查询主干（不允许拼接第二条语句）",
                )
            else:
                seen_main = True
        prev = tok
    if not seen_main:
        raise AdapterError(
            ErrorType.UNSUPPORTED.value,
            "只读保护：`WITH` 之后必须是 SELECT/VALUES 查询，不允许写语句",
        )


def assert_readonly_sql(sql: str) -> None:
    """**唯一**的只读校验入口（MySQL/PG/Doris/Libra/动态台账共用）。不合法抛 AdapterError(unsupported)。"""
    raw = sql or ""
    if not raw.strip():
        return  # 空语句不会发给源库，静默放行（**仅限原文全为空白**，见下）
    body = _sql_for_check(raw)
    if not body:
        # 原文非空、剔完注释/字面量为空（如"整条都是注释"）：旧实现 return 直接放行，正是 `/*!` 绕过的成因
        raise AdapterError(
            ErrorType.UNSUPPORTED.value, "只读保护：语句除注释外没有任何内容，拒绝执行"
        )
    if ";" in body:
        raise AdapterError(ErrorType.UNSUPPORTED.value, "只读保护：不允许一次执行多条语句（包含 `;`）")
    if _CTE_HEAD_RE.match(body):
        _assert_cte_readonly(body)
    elif not _READONLY_HEAD_RE.match(body):
        raise AdapterError(
            ErrorType.UNSUPPORTED.value, "只读保护：适配器只允许 SELECT / SHOW / DESC / WITH 只读语句"
        )
    # SHOW CREATE TABLE / SHOW CREATE VIEW 是读元数据：先剥掉 "SHOW CREATE <obj>" 的 CREATE 前缀再判定
    body_for_words = re.sub(r"^(\s*\(*\s*show\s+)create\s+", r"\1", body, flags=re.IGNORECASE)
    m = _UNSAFE_SQL_RE.search(body_for_words)
    if m:
        word = " ".join(m.group(1).split()).upper()
        raise AdapterError(
            ErrorType.UNSUPPORTED.value,
            f"只读保护：语句包含非只读关键字 `{word}`，本系统不允许写数据源",
        )
    _assert_no_unsafe_function(raw)


# 兼容旧名（外部可能有引用）
assert_unsafe_sql = assert_readonly_sql


class AdapterError(Exception):
    """适配器内部异常：携带分类后的 error_type（message 已脱敏）。"""

    def __init__(self, error_type: str, message: str) -> None:
        self.error_type = error_type
        self.message = message
        super().__init__(f"[{error_type}] {message}")


# ------------------------------------------------------------------------------- 值处理
_TS_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
    "%Y-%m-%d %H:%M",
)

# 时间字符串（用于 measured_at 解析，统一按"业务时区"解释 naive 值）
_NUMERIC_TS_PREFIX = re.compile(r"^\s*(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?\s*$")
_TS_NUM_FALLBACK = (946684800, 4102444800)  # 2000-01-01 ~ 2100-01-01（秒）


def stringify_value(value: Any) -> str | None:
    """把 DB 返回的任意值转为快照字符串（兼容 datetime/date/Decimal/bytes）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S.%f") if value.microsecond else value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8", "replace")
        except Exception:  # pragma: no cover
            return repr(value)
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def to_epoch_seconds(value: Any, tz_offset_seconds: int = 8 * 3600) -> float | None:
    """把 MAX(时间列) 的值转成 epoch 秒（用于"最近更新时间"与未更新判定）。

    支持：datetime/date、数字（秒或毫秒；或 `yyyyMMdd` / `yyyyMMddHHmmss` 分区值）、
    字符串时间。无法识别时返回 None（调用方回退到"检测到变化的时刻"）。
    """
    if value is None:
        return None
    try:
        if isinstance(value, datetime):
            dt = value
            if dt.tzinfo is not None:
                return dt.timestamp()
            return (dt - datetime(1970, 1, 1)).total_seconds() - tz_offset_seconds
        if isinstance(value, date):
            return (datetime(value.year, value.month, value.day) - datetime(1970, 1, 1)).total_seconds() - tz_offset_seconds
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            num = float(value)
            if _TS_NUM_FALLBACK[0] <= num <= _TS_NUM_FALLBACK[1]:
                return num - tz_offset_seconds
            if num > 1e12:  # 毫秒
                return num / 1000.0
            if num > 1e9:
                return num
            return None
        text = str(value).strip()
        if not text:
            return None
        m = _NUMERIC_TS_PREFIX.match(text)
        if m:
            y, mo, d, hh, mi, ss = m.groups()
            return (
                datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0)) - datetime(1970, 1, 1)
            ).total_seconds() - tz_offset_seconds
        if text.isdigit():
            return to_epoch_seconds(int(text), tz_offset_seconds)
        txt = text.replace("T", " ").replace("Z", "")
        for fmt in _TS_FORMATS:
            try:
                return (datetime.strptime(txt, fmt) - datetime(1970, 1, 1)).total_seconds() - tz_offset_seconds
            except ValueError:
                continue
        return None
    except Exception:
        return None


def values_equal(a: Any, b: Any) -> bool:
    """比较两次 MAX(col) 是否相同（字符串归一化，避免 Decimal/float 误判）。"""
    sa, sb = stringify_value(a), stringify_value(b)
    if sa is None and sb is None:
        return True
    if sa is None or sb is None:
        return False
    if sa == sb:
        return True
    # 数值型（如 0012 / 12.000）归一比较
    try:
        from decimal import Decimal

        return Decimal(sa) == Decimal(sb)
    except Exception:
        return False


def compute_changed(
    prev: dict[str, Any] | None,
    max_value: Any = None,
    row_count: int | None = None,
    time_column: str | None = None,
    has_max: bool = True,
    prev_checked_at: datetime | str | None = None,
    now: datetime | None = None,
    tz_offset_seconds: int = 8 * 3600,
) -> bool:
    """判断"本次相比上次是否有更新"。

    规则（docs/05 §2.1 / §3.3）：
    - 有更新列：MAX(col) 变化 ⇒ 有更新；**MAX 未变但"测量时刻"变化 ⇒ 有更新**
      （时间列只到秒精度时，同一秒内多次写入会被漏判；上一行是上一次**检查时刻**快照时会补齐）；
    - 无更新列：全表行数变化 ⇒ 有更新（两次都为 None 视为无变化）；
    - 无上次记录 ⇒ True（首次采集）。
    """
    if not prev:
        return True
    if has_max and time_column:
        if not values_equal(prev.get("max_value"), max_value):
            return True
        # MAX 未变：仅当"上次快照记录的 MAX == 上次检查时刻"（秒级精度表常见）且本次检查时刻已推进，
        # 说明源表在同一秒内继续写入被精确比较漏掉 → 以测量时刻推进判定为"有更新"。
        if prev_checked_at is not None:
            prev_epoch = to_epoch_seconds(prev_checked_at, tz_offset_seconds)
            prev_max_epoch = to_epoch_seconds(prev.get("max_value"), tz_offset_seconds)
            cur_epoch = to_epoch_seconds(now or utc_now(), tz_offset_seconds)
            if prev_epoch is not None and prev_max_epoch is not None and cur_epoch is not None:
                if abs(prev_max_epoch - prev_epoch) <= 1 and cur_epoch > prev_epoch:
                    return True
        return False
    prev_rc = prev.get("row_count")
    if prev_rc is None and row_count is None:
        return False
    if prev_rc is None or row_count is None:
        return False
    return int(prev_rc) != int(row_count)


def compute_deltas(prev: dict[str, Any] | None, row_count: int | None, max_value: Any, max_kind: str | None) -> tuple[int | None, int | None]:
    """返回 (delta_rows, delta_max)。delta_max 仅对数值/时间型 MAX 有意义。"""
    if not prev:
        return None, None
    delta_rows: int | None = None
    if prev.get("row_count") is not None and row_count is not None:
        try:
            delta_rows = int(row_count) - int(prev["row_count"])
        except (TypeError, ValueError):
            delta_rows = None
    delta_max: int | None = None
    pm = prev.get("max_value")
    if pm is not None and max_value is not None:
        if max_kind in (None, "id", "int", "numeric", "bigint"):
            try:
                delta_max = int(max_value) - int(pm)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                delta_max = None
        if delta_max is None and max_kind in ("datetime", "date", "biz_time", "updated_at"):
            a, b = to_epoch_seconds(max_value), to_epoch_seconds(pm)
            if a is not None and b is not None and a >= b:
                delta_max = int(a - b)
    return delta_rows, delta_max


def infer_max_kind(value: Any, time_column_kind: str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return "datetime" if isinstance(value, datetime) else "date"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "id" if (time_column_kind or "").lower() in ("", "id") else (time_column_kind or "int")
    text = str(value)
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return "datetime"
    if re.match(r"^\d+$", text):
        return "id" if (time_column_kind or "").lower() in ("", "id") else (time_column_kind or "int")
    return time_column_kind or "str"


def inferred_expected_partitions(
    newest: str | None,
    required_days: int = 2,
    today: date | None = None,
) -> list[str]:
    """由"最新分区名"推算应有日期分区（用于 partition_missing / partition_stale）。

    识别 `yyyyMMdd`（可带前后缀）与 `yyyy-MM-dd` 两种命名；无法识别返回 []。
    """
    if not newest:
        return []
    m8 = re.search(r"(20\d{2})(\d{2})(\d{2})", newest)
    m_dash = re.search(r"(20\d{2})-(\d{2})-(\d{2})", newest)
    base: date | None = None
    pattern = "%Y%m%d"
    if m_dash:
        base = date(int(m_dash.group(1)), int(m_dash.group(2)), int(m_dash.group(3)))
        pattern = "%Y-%m-%d"
    elif m8:
        base = date(int(m8.group(1)), int(m8.group(2)), int(m8.group(3)))
    if base is None:
        return []
    return [(base + timedelta(days=i)).strftime(pattern) for i in range(max(required_days, 1))]


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------------------------- 基类
class BaseAdapter(ABC):
    """数据源适配器基类。子类实现 `test_connection` / `probe`，并声明能力集合。"""

    type: str = "base"
    dialect: str = "base"
    capabilities: set[str] = {
        "table_scan",  # 支持导表：MAX/COUNT
        "rowid",  # 支持自增/单调 ID 差分
    }
    default_port: int = 0

    # ---- 子类必须实现 ----
    @abstractmethod
    def test_connection(self, ds: DataSourceConf) -> TestResult:
        """连接测试：返回版本、方言、能力；失败返回 ok=False + error_type（不抛异常）。"""

    @abstractmethod
    def probe(self, req: ProbeRequest) -> ProbeResult:
        """执行一次探测（不抛异常；失败返回 ok=False + error_type/message）。"""

    # ---- 可覆盖 ----
    def build_query(self, req: ProbeRequest) -> str:
        """返回本次探测会执行的 SQL 预览（调试用，不含密码）。子类覆盖。"""
        return ""

    def discover_objects(self, ds: DataSourceConf, schema: str | None = None) -> list[ObjectRef]:
        """发现 schema 下可纳管对象（V1.5 批量纳管）。默认不支持。"""
        return []

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def need_partitions(self, req: ProbeRequest) -> bool:
        """该资源/模式下是否值得抓分区明细（避免对无分区表做无用查询）。"""
        if not self.supports_partition:
            return False
        strategy = (req.resource.count_strategy or "auto").lower()
        if strategy == CountStrategy.PARTITION.value:
            return True
        # auto：分区行数可直读的方言（Doris）值得抓；其它留给 evaluator 的按需检查
        return strategy == CountStrategy.AUTO.value and self.capability_partition_rows()

    # ---- 公共工具 ----
    @staticmethod
    def failure(
        error_type: str, message: str, duration_ms: int = 0, ds: DataSourceConf | None = None
    ) -> ProbeResult:
        return ProbeResult(
            ok=False,
            error_type=error_type,
            error_msg=sanitize_error_message(message, ds),
            duration_ms=duration_ms,
        )

    def _timed(self) -> float:
        return time.monotonic()

    @staticmethod
    def _elapsed_ms(start: float) -> int:
        return int((time.monotonic() - start) * 1000)


class TableAdapter(BaseAdapter):
    """基于 SQL 模板的表格类适配器骨架（MySQL / PG / Doris 复用）。

    真正的连接/执行由子类 `_execute(ds, sqls)` 完成；这里只做：
    参数校验（标识符白名单）→ 组装 SQL → 调用 `_execute` → 组装 ProbeResult。
    """

    identifier_quote: str = "`"
    supports_partition: bool = False

    # ---- 子类：打开连接并执行一组只读 SQL，返回 [(rows, columns), ...] ----
    @abstractmethod
    def _execute(self, ds: DataSourceConf, sqls: list[str], timeout_sec: int) -> list[tuple[list[tuple], list[str]]]:
        ...

    # ---- SQL 模板（可被 dialect_json 覆盖）----
    def templates(self, ds: DataSourceConf) -> dict[str, Any]:
        return {}

    def _quote(self, name: str) -> str:
        return quote_ident(name, self.identifier_quote)

    def _qualified(self, req: ProbeRequest) -> str:
        r = req.resource
        schema = r.schema_name or req.ds.database_name
        return quote_qualified(schema, r.object_name, self.identifier_quote)

    def resolve_count_strategy(self, req: ProbeRequest, supports_partition: bool | None = None) -> CountStrategy:
        """解析计数策略链：auto → 有分区用 partition（PG 无分区行数统计则 estimate），否则 estimate。

        - A 模式：默认 none（只判更新）；
        - B/C 模式：auto → estimate（PG/Doris）或 partition（MySQL 分区表）；
        - exact 只做 COUNT(*)；partition 走分区行数汇总。
        """
        raw = (req.resource.count_strategy or CountStrategy.AUTO.value).lower()
        has_partition = self.supports_partition if supports_partition is None else supports_partition
        if raw == CountStrategy.AUTO.value:
            if req.resource.update_mode in (UpdateMode.A.value, UpdateMode.A.name):
                return CountStrategy.NONE
            if has_partition and self.capability_partition_rows():
                return CountStrategy.PARTITION
            return CountStrategy.ESTIMATE
        try:
            st = CountStrategy(raw)
        except ValueError:
            return CountStrategy.ESTIMATE
        if st == CountStrategy.PARTITION and not has_partition:
            return CountStrategy.ESTIMATE
        if st == CountStrategy.EXACT and not req.budget.allow_exact_count:
            return CountStrategy.ESTIMATE
        return st

    def capability_partition_rows(self) -> bool:
        """分区能否直接给出行数（MySQL information_schema.TABLE_ROWS / Doris 分区 RowCount）；
        PG 继承子表的行数只能靠 COUNT/reltuples，故默认 False。"""
        return False

    def build_queries(self, req: ProbeRequest) -> tuple[list[str], dict[str, Any]]:
        """组装 (sqls, meta)；子类覆盖方言细节。"""
        raise NotImplementedError

    # ---- 探测主流程 ----
    def probe(self, req: ProbeRequest) -> ProbeResult:
        start = self._timed()
        ds = req.ds
        try:
            self._validate(req)
            sqls, meta = self.build_queries(req)
        except ValueError as exc:
            return self.failure(ErrorType.UNSUPPORTED.value, str(exc), self._elapsed_ms(start), ds)
        except NotImplementedError as exc:
            return self.failure(ErrorType.UNSUPPORTED.value, str(exc), self._elapsed_ms(start), ds)
        timeout_sec = max(1, int(req.budget.timeout_sec or req.resource.timeout_sec or 10))
        checked_at = utc_now()
        try:
            # 第二道闸：模板可被 `dialect_json.templates` 覆盖，这里对**最终要执行的每条 SQL** 再过一次只读校验，
            # 不依赖子类 `_execute` 自觉调用（将来新增方言忘了校验也拦得住）。
            for sql in sqls:
                assert_readonly_sql(sql)
            result_sets = self._execute(ds, sqls, timeout_sec)
        except AdapterError as exc:
            return self.failure(exc.error_type, exc.message, self._elapsed_ms(start), ds)
        except Exception as exc:  # noqa: BLE001 - 统一分类，绝不外泄原始异常中的密码
            return self.failure(classify_error(exc), str(exc), self._elapsed_ms(start), ds)
        try:
            probe, results = self._build_result(req, result_sets, meta)
            probe = self._finalize(req, probe, results, meta)
        except Exception as exc:  # noqa: BLE001
            return self.failure(ErrorType.UNKNOWN.value, f"结果解析失败：{exc}", self._elapsed_ms(start), ds)
        probe.duration_ms = self._elapsed_ms(start)
        probe.checked_at = checked_at
        return probe

    def _validate(self, req: ProbeRequest) -> None:
        if not req.resource.object_name:
            raise ValueError("资源缺少表名 object_name")
        validate_ident(req.resource.object_name, "表名")
        if req.resource.schema_name:
            validate_ident(req.resource.schema_name, "schema 名")
        if req.resource.time_column:
            validate_ident(req.resource.time_column, "时间列")
        # 模板里的占位符只允许来自 `_fmt_ctx`（table/table_full/schema/col/raw_col），
        # 防止 `dialect_json.templates` 覆盖时写入其它字段。
        ds = req.ds
        allowed = {"table", "table_full", "schema", "col", "raw_col", "count_expr"}
        for key, raw in (self.templates(ds) or {}).items():
            if not isinstance(raw, str) or "{" not in raw:
                continue
            for field in re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", raw):
                if field not in allowed:
                    raise ValueError(f"模板 {key} 使用了不允许的占位符：{{{field}}}")

    def _build_result(
        self, req: ProbeRequest, result_sets: list[tuple[list[tuple], list[str]]], meta: dict[str, Any]
    ) -> tuple[ProbeResult, dict[str, tuple[list[tuple], list[str]]]]:
        """从执行结果组装 ProbeResult（默认实现：value row + 可选 partition rows）。

        返回 (probe, named_results)，named_results 供子类 `_finalize` 做方言补充。
        每个 SQL 的返回列名（小写）都保存在 named_results[key] 中。
        """
        probe = ProbeResult(ok=True)
        named: dict[str, tuple[list[tuple], list[str]]] = {}
        for idx, (rows, cols) in enumerate(result_sets):
            keys = meta.get("result_keys", [])
            key = str(keys[idx]) if idx < len(keys) else f"rs{idx}"
            named[key] = (rows, [str(c).lower() for c in cols])

        value_rows, value_cols = named.get("value", ([], []))
        value_row = value_rows[0] if value_rows else None
        if value_row is None and meta.get("expect_value", True):
            raise ValueError("空结果集")

        if value_row is not None:
            row = dict(zip(value_cols, value_row))
            self._apply_value_row(req, probe, row)

        part_rows, part_cols = named.get("partitions", ([], []))
        if part_rows:
            probe.partition_summary = self._parse_partitions(part_rows, part_cols, meta)

        # 分区汇总补位行数
        if probe.row_count is None and probe.partition_summary and meta.get("sum_partition_rows"):
            rows_ = [p.rows for p in probe.partition_summary if p.rows is not None]
            if rows_:
                probe.row_count = int(sum(rows_))
                probe.row_count_exact = False

        # 变更与增量
        prev = req.prev
        probe.changed = compute_changed(
            prev,
            probe.max_value,
            probe.row_count,
            req.resource.time_column,
            has_max=probe.max_value is not None,
            prev_checked_at=(prev or {}).get("checked_at"),
        )
        probe.delta_rows, probe.delta_max = compute_deltas(
            prev, probe.row_count, probe.max_value, probe.max_value_kind
        )
        if probe.partition_summary is not None:
            probe.partition_count = len(probe.partition_summary)
            probe.newest_partition = next((p.name for p in probe.partition_summary if p.latest), None) or (
                probe.partition_summary[-1].name if probe.partition_summary else None
            )
        if probe.partition_count is None and meta.get("partition_count") is not None:
            probe.partition_count = int(meta["partition_count"])
        return probe, named

    def _apply_value_row(self, req: ProbeRequest, probe: ProbeResult, row: dict[str, Any]) -> None:
        """把 value 结果集的一行写进 probe（列名已小写）。"""
        if row.get("row_count") is not None:
            try:
                probe.row_count = int(row["row_count"])
            except (TypeError, ValueError):
                probe.row_count = None
        if "max_value" in row:
            probe.max_value = row["max_value"]
            probe.max_value_kind = infer_max_kind(row["max_value"], req.resource.time_column_kind)
        if "min_value" in row:
            probe.min_value = row["min_value"]
        if row.get("signature") is not None:
            probe.signature = stringify_value(row["signature"])

    def _finalize(
        self,
        req: ProbeRequest,
        probe: ProbeResult,
        results: dict[str, tuple[list[tuple], list[str]]],
        meta: dict[str, Any],
    ) -> ProbeResult:
        """方言补充钩子（估算计数 / Doris 分区行数汇总等）。默认原样返回。"""
        return probe

    def _parse_partitions(self, rows: Iterable[tuple], cols: list[str], meta: dict[str, Any]) -> list[PartitionInfo]:
        """子类按方言解析分区；默认假设列名（小写）：name, row_count, max_value, min_value, updated_at。"""
        infos: list[PartitionInfo] = []
        for row in rows:
            d = dict(zip(cols, row))
            name = stringify_value(d.get("name") or d.get("partition_name") or d.get("partitionname")) or ""
            if not name:
                continue
            info = PartitionInfo(
                name=name,
                rows=self._to_int(d.get("row_count") if d.get("row_count") is not None else d.get("rows")),
                max_value=stringify_value(d.get("max_value") if d.get("max_value") is not None else d.get("bounds")),
                min_value=stringify_value(d.get("min_value")),
                updated_at=stringify_value(d.get("updated_at")),
            )
            infos.append(info)
        if meta.get("partition_sort", "name") == "name":
            infos.sort(key=lambda p: p.name)
        if infos:
            infos[-1].latest = True
        return infos

    @staticmethod
    def _to_int(v: Any) -> int | None:
        if v is None:
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
