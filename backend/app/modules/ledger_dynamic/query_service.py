"""动态台账查询引擎（docs/31 §4.4 / §4.5 / §5.4 / §7.2）：**唯一执行用户 SQL 的地方**。

## 三条硬约束（都有回归用例）

1. **值一律参数化**（§4.4）：查询条件值只进 `cur.execute(sql, params)`，**绝不拼进 SQL 文本**。
   列名不可参数化，所以列名**只从列映射白名单取**（`LedgerCol.alias`，已过 `ALIAS_RE`），
   再经 `quote_ident` 反引号/双引号包裹 —— 前端传什么都不会变成 SQL 结构。
2. **包装而非改写**（§4.5）：用户 SQL 是黑盒，只去掉首尾空白与**至多一个**结尾分号，
   然后包成 `SELECT * FROM ( {user_sql} ) __dl`。筛选 / 排序 / 分页全部作用在**外层**。
   用户 SQL 中间的 `;` 是多语句 → 由全局闸门拒绝（不在本层猜测拆分）。
3. **只读闸门只有一把尺子**：执行前 `datasource.service._readonly_execute()` 会调用
   `adapters.base.assert_readonly_sql()` —— 与巡检适配器**同一道闸门**。
   本模块**不另写**关键字黑名单（否则两处口径必然漂移，P0 的加固会被绕过）。

## 一个坑：`LIMIT/OFFSET` 只能出现在 `_build_final_sql()`

列表页、导出、`COUNT(*)` 三条路径共用它；`tests/test_dynamic_ledger_query.py`
用源码扫描断言"全文件只有一处拼 `LIMIT`"，防止有人另写一条导出 SQL 绕过页大小上限。

## 分页 / 总数的成本口径（§7.2）

`COUNT(*)` 包一层子查询在大表上很贵，因此：
- `total` **延迟计算**：只有前端点"查看总数"（`with_total=true`）才执行；
- 执行失败/超时 → `count_skipped=true`，**不 500**（前端显示"总数未知"）；
- 是否还有下一页靠"多取 1 行"判断：取 `limit + 1`，多出来就是 `truncated=true`。
"""
from __future__ import annotations

import contextlib
import json
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from sqlalchemy.orm import Session

from app.adapters.base import AdapterError, sanitize_error_message
from app.core.errors import AppError, forbidden, validation_error
from app.core.logging import get_logger
from app.modules.ledger.spec import LedgerSpec
from app.modules.ledger_dynamic import config_service as cfg
from app.modules.ledger_dynamic.constants import (
    DEFAULT_PAGE_SIZE,
    FILTER_EXACT,
    FILTER_LIKE,
    FILTER_NONE,
    KIND_BOOL,
    KIND_DATE,
    KIND_DATETIME,
    KIND_DECIMAL,
    KIND_INT,
    KIND_STR,
    MAX_PAGE_SIZE,
    RANGE_KINDS,
    TIME_KINDS,
    VERIFY_LIMIT,
    effective_export_rows,
    effective_max_rows,
)
from app.modules.ledger_dynamic.models import LedgerDynamicCol, LedgerDynamicDef

logger = get_logger(__name__)

#: 子查询别名（MySQL **强制**要求派生子查询带别名，PG 可选；两者都接受 `__dl`）
SUBQUERY_ALIAS = "__dl"

#: 数据源类型 → 方言（决定引号风格；参数占位 `%s` PyMySQL / psycopg2 都认，无需分支）
_DIALECT_OF = {"mysql": "mysql", "doris": "mysql", "pgsql": "pgsql", "libra": "pgsql"}
_QUOTE_OF = {"mysql": "`", "pgsql": '"'}

#: 动态台账的连接/语句超时口径（§4.6）：缺省 30s、**上限 30s**（要放宽必须改全局 `_conn_params`）
DEFAULT_TIMEOUT_SEC = 30
MAX_TIMEOUT_SEC = 30

#: `_classify_error` 里"连接/认证/权限/库不存在"这一类 → 502 数据源不可用（不是用户的 SQL 写错了）
_UNAVAILABLE_ERRORS = frozenset({"conn", "auth", "database", "permission"})


# ====================================================================== 方言 / 标识符
def dialect_of(ds_type: str) -> str:
    """数据源类型 → SQL 方言（未知类型按 MySQL 协议兜底，校验层已挡掉非法类型）。"""
    return _DIALECT_OF.get((ds_type or "").strip().lower(), "mysql")


def quote_ident(name: str, dialect: str) -> str:
    """列名加引号。`name` **必须先过白名单**（`ALIAS_RE`）——本函数只负责加外壳，不做校验。

    双保险的意义：即使将来有人绕过 `ALIAS_RE`，反引号/双引号也挡住了 `a"; DROP` 这类结构注入。
    """
    q = _QUOTE_OF.get(dialect, "`")
    return f"{q}{name}{q}"


# ====================================================================== SQL 包装
def normalize_inner(sql_text: str) -> str:
    """用户 SQL 归一：去首尾空白 + **至多去掉一个**结尾分号（§4.5，与 `config_service` 同口径）。"""
    return cfg.normalize_sql(sql_text)


def _where_clause(where: Iterable[str]) -> str:
    parts = [p for p in where if p]
    return f" WHERE {' AND '.join(parts)}" if parts else ""


def _build_final_sql(
    user_sql: str,
    *,
    dialect: str,
    where: Iterable[str] = (),
    where_params: Iterable[Any] = (),
    order_by: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    count: bool = False,
) -> tuple[str, list[Any]]:
    """**唯一**组装最终 SQL 的位置（列表 / 导出 / `COUNT(*)` 共用）。

    ```sql
    SELECT * FROM ( {user_sql} ) __dl [WHERE ...] [ORDER BY ...] LIMIT %s OFFSET %s
    ```

    - `limit/offset` 也走参数化：不是字符串拼接，少一个注入面；
    - `count=True` 时只出 `SELECT COUNT(*)`（不带 ORDER BY / LIMIT，省一次无意义的排序）。
    """
    inner = normalize_inner(user_sql)
    if not inner:
        raise AppError("DYNAMIC_LEDGER_SQL_NOT_READONLY", "查询语句不能为空", 422, {"reason": "empty"})
    head = "SELECT COUNT(*)" if count else "SELECT *"
    sql = f"{head} FROM (\n{inner}\n) {SUBQUERY_ALIAS}{_where_clause(where)}"
    params: list[Any] = list(where_params)
    if not count:
        if order_by:
            sql += f" ORDER BY {order_by}"
        if limit is not None:
            # ⚠️ 全文件唯一拼 LIMIT 的位置（测试用源码扫描守）；参数化传值
            sql += " LIMIT %s"
            params.append(int(limit))
            if offset:
                sql += " OFFSET %s"
                params.append(int(offset))
    return sql, params


# ====================================================================== 筛选值解析
def _as_date(value: Any, kind: str) -> date | datetime | None:
    """把前端传来的日期/时间串解析成对象（**不做时区换算**，源库给什么查什么）。"""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip().replace("/", "-")
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            # `2026-12` / `2026-12-14 10` 这类残缺写法不接受：明确报错比"查出来是空"强
            raise AppError(
                "DYNAMIC_LEDGER_FILTER_INVALID",
                f"日期格式不合法：{value!r}（需 YYYY-MM-DD 或 YYYY-MM-DD HH:mm:ss）",
                422,
                {"value": str(value)},
            ) from None
    return dt if kind == KIND_DATETIME else dt.date()


def _as_number(value: Any, kind: str) -> Any:
    text = str(value).strip().replace(",", "")
    if kind == KIND_INT:
        try:
            return int(Decimal(text))
        except (InvalidOperation, ValueError):
            raise AppError(
                "DYNAMIC_LEDGER_FILTER_INVALID", f"数字不合法：{value!r}", 422, {"value": str(value)}
            ) from None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        raise AppError(
            "DYNAMIC_LEDGER_FILTER_INVALID", f"数字不合法：{value!r}", 422, {"value": str(value)}
        ) from None


_TRUE_WORDS = frozenset({"1", "true", "t", "yes", "y", "是"})
_FALSE_WORDS = frozenset({"0", "false", "f", "no", "n", "否"})


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    raise AppError("DYNAMIC_LEDGER_FILTER_INVALID", f"布尔值不合法：{value!r}", 422, {"value": str(value)})


def escape_like(value: str) -> str:
    """`LIKE` 值转义（§5.4）：`%` / `_` / `\\` 一律按字面处理，配合下方 `ESCAPE` 子句使用。

    反斜杠必须**先**替换，否则会把后面补的转义符再转义一遍。
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_escape_clause(dialect: str) -> str:
    """`ESCAPE` 子句 —— **两种方言的字面量写法不同**（不是笔误，改之前先看这段）：

    - MySQL/Doris：反斜杠在字符串字面量里要写两个（`'\\\\'`），否则 `'\\'` 会把结尾引号转义掉；
    - PostgreSQL/Libra：`standard_conforming_strings=on`（9.1+ 默认）下反斜杠**不再**是转义符，
      写 `'\\\\'` 会被当成两个字符 → 直接报 "invalid escape string"，必须写 `'\\'`。
    """
    return "ESCAPE '\\\\'" if dialect == "mysql" else "ESCAPE '\\'"


def build_filters(
    raw: str | None, colmap: dict[str, LedgerDynamicCol], dialect: str
) -> tuple[list[str], list[Any], list[str]]:
    """筛选条件 → `(where 片段, 参数, warnings)`。

    `raw` 是 **JSON 字符串**（§7.2）：`{"shop_name":{"mode":"like","v":"华为"},
    "stat_date":{"from":"2026-12-01","to":"2026-12-14"}}`。

    - **未知 key 忽略**（前端旧缓存/拼错列名不该让整个 Tab 打不开），只记 warning；
    - `filter_mode=none` 的列**不接受**筛选（§5.4：列表上没有它的控件，服务端也不认）；
    - 日期区间用**半开区间**：`to` 一律换成次日 `00:00:00` + `<`，否则 `datetime` 列会漏掉
      `23:59:59.xxx` 的行（§5.4 末条，正文表格里的"闭区间"是旧口径）。
    """
    text = (raw or "").strip()
    if not text:
        return [], [], []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AppError(
            "DYNAMIC_LEDGER_FILTER_INVALID", f"筛选条件不是合法 JSON：{exc.msg}", 422, {"filters": text[:200]}
        ) from None
    if not isinstance(payload, dict):
        raise AppError("DYNAMIC_LEDGER_FILTER_INVALID", "筛选条件必须是对象", 422, {"filters": text[:200]})

    where: list[str] = []
    params: list[Any] = []
    warnings: list[str] = []
    for alias, cond in payload.items():
        col = colmap.get(str(alias))
        if col is None:
            warnings.append(f"未知筛选列 {alias}（已忽略）")
            continue
        if col.filter_mode == FILTER_NONE:
            warnings.append(f"列「{col.label}」未配置筛选（已忽略）")
            continue
        if cond in (None, "", {}):
            continue
        if not isinstance(cond, dict):
            cond = {"v": cond}

        ref = f"{SUBQUERY_ALIAS}.{quote_ident(col.alias, dialect)}"
        if col.filter_mode == FILTER_LIKE:
            value = cond.get("v")
            if value in (None, ""):
                continue
            where.append(f"{ref} LIKE %s {_like_escape_clause(dialect)}")
            params.append(f"%{escape_like(str(value))}%")
            continue

        # FILTER_EXACT：单值（=）或区间（from/to）
        has_range = cond.get("from") not in (None, "") or cond.get("to") not in (None, "")
        if has_range and col.kind in RANGE_KINDS:
            start, end = cond.get("from"), cond.get("to")
            if start not in (None, ""):
                where.append(f"{ref} >= %s")
                params.append(_as_date(start, col.kind) if col.kind in TIME_KINDS else _as_number(start, col.kind))
            if end not in (None, ""):
                if col.kind in TIME_KINDS:
                    day = _as_date(end, KIND_DATE)
                    where.append(f"{ref} < %s")
                    params.append(datetime(day.year, day.month, day.day) + timedelta(days=1))
                else:
                    where.append(f"{ref} <= %s")
                    params.append(_as_number(end, col.kind))
            continue

        value = cond.get("v")
        if value in (None, ""):
            continue
        where.append(f"{ref} = %s")
        if col.kind in TIME_KINDS:
            params.append(_as_date(value, col.kind))
        elif col.kind in (KIND_INT, KIND_DECIMAL):
            params.append(_as_number(value, col.kind))
        elif col.kind == KIND_BOOL:
            params.append(_as_bool(value))
        else:
            params.append(str(value))
    return where, params, warnings


def parse_sort(
    sort: str | None, colmap: dict[str, LedgerDynamicCol], default_sort: str | None, dialect: str
) -> tuple[str | None, str | None]:
    """排序参数 → `(outer order by 片段, 生效的排序串)`。

    **非法排序静默回落 `default_sort`，不抛错**（§7.2）：Tab 一切换就弹红是最糟的体验，
    而排序本身不影响数据正确性。回落规则与台账框架 `apply_sort` 同口径（`-col` 倒序）。
    """
    for candidate in (sort, default_sort):
        text = (candidate or "").strip()
        if not text:
            continue
        desc = text.startswith("-")
        alias = text[1:].strip() if desc else text
        col = colmap.get(alias)
        if col is None or not col.sortable:
            continue
        ref = f"{SUBQUERY_ALIAS}.{quote_ident(col.alias, dialect)}"
        return f"{ref} {'DESC' if desc else 'ASC'}", text
    return None, None


# ====================================================================== 连接 / 执行
def _timeout_of(ds: Any) -> int:
    """连接/语句超时（§4.6）：取数据源 `conn_options.timeout_sec`，缺省 30、钳在 1~30。"""
    opts = getattr(ds, "conn_options", None) or {}
    try:
        value = int(opts.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SEC
    return max(1, min(value, MAX_TIMEOUT_SEC))


def _open(ds: Any):
    """连数据源（**测试的 monkeypatch 点**：P2 用例用 stub cursor 替换它，不需要真库）。

    复用 `datasource.service` 的连接实现（同一套 SSL / 只读会话 / statement_timeout），
    不在这里另写一份 —— 否则"连接测试能连上、动态台账连不上"这种割裂迟早出现。
    """
    from app.modules.datasource import service as ds_service

    timeout = _timeout_of(ds)
    params = ds_service._conn_params(
        ds.type,
        ds.host,
        ds.port,
        ds.database_name,
        ds.username,
        ds_service._resolve_password(ds),
        {**(ds.conn_options or {}), "timeout_sec": timeout},
        readonly=getattr(ds, "readonly", True),
    )
    conn, kind = ds_service._connect(params)
    if kind == "mysql":
        # 语句级超时（§4.6：MySQL 5.7+ 仅作用于 SELECT；Doris 老内核不认 → 忽略）。
        # ⚠️ 与 `adapters/mysql.py::_execute` 同口径：**会话设置语句不经只读闸门**，
        #    它不读也不写业务数据，且闸门本身禁 `SET SESSION`；业务 SQL 一律过闸门。
        with contextlib.suppress(Exception):
            cur = conn.cursor()
            cur.execute(f"SET SESSION MAX_EXECUTION_TIME={timeout * 1000}")
            cur.close()
    return conn, kind, timeout


def _execute(ds: Any, sql: str, params: list[Any] | None = None) -> tuple[list[tuple], list[str], int]:
    """执行一条只读 SQL，返回 `(rows, 列名, 耗时ms)`；异常统一翻译成业务错误码。

    只读闸门在 `_readonly_execute` 内部（`assert_readonly_sql`）——**执行路径二次校验**
    正是"有人直接改库里的 `sql_text` 成 UPDATE"的唯一拦截点（§10 用例）。
    """
    from app.modules.datasource import service as ds_service

    conn = None
    started = time.perf_counter()
    try:
        conn, kind, _timeout = _open(ds)
        cur = conn.cursor()
        try:
            rows = ds_service._readonly_execute(cur, sql, params or None, kind=kind)
            names = [str(d[0]) for d in (cur.description or [])]
        finally:
            with contextlib.suppress(Exception):
                cur.close()
        return list(rows or []), names, int((time.perf_counter() - started) * 1000)
    except AdapterError as exc:
        if exc.error_type == "unsupported":
            # 闸门拒绝（不是源库报错）：这是配置/越权问题，必须 422 且原样告诉用户是哪条规则
            raise AppError(
                "DYNAMIC_LEDGER_SQL_NOT_READONLY",
                exc.message,
                422,
                {"reason": "readonly_gate", "error_type": exc.error_type},
            ) from None
        raise _translate(exc, ds) from None
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001 - 连接/驱动异常都是正常业务路径
        raise _translate(exc, ds) from None
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def _translate(exc: BaseException, ds: Any) -> AppError:
    """异常 → `AppError`（§7.2 错误码表）：连接类 502 / 超时 504 / 其余（多为 SQL 写错）422。"""
    from app.modules.datasource import service as ds_service

    err_type = ds_service._classify_error(exc) if isinstance(exc, Exception) else "unknown"
    message = sanitize_error_message(str(exc), None, limit=300) or "查询执行失败"
    if err_type == "unknown":
        # `datasource._classify_error()` 只覆盖它自己见过的文案（巡检路径）；动态台账拿到的
        # 驱动原文更杂，这里补一层连接类识别，避免"连不上"被当成"SQL 写错"（422 vs 502 传错语义）。
        low = message.lower()
        if any(k in low for k in ("can't connect", "connection refused", "could not connect", "lost connection")):
            err_type = "conn"
    detail = {"error_type": err_type}
    if err_type == "timeout":
        return AppError(
            "DYNAMIC_LEDGER_TIMEOUT",
            f"查询超时（数据源响应超过 {_timeout_of(ds)} 秒），请缩小时间范围或给 SQL 加过滤条件",
            504,
            {**detail, "timeout_sec": _timeout_of(ds)},
        )
    if err_type in _UNAVAILABLE_ERRORS:
        return AppError(
            "DYNAMIC_LEDGER_DS_OFFLINE",
            f"数据源连接失败（{err_type}）：{message}",
            502,
            detail,
        )
    return AppError("DYNAMIC_LEDGER_SQL_FAILED", f"查询执行失败：{message}", 422, detail)


# ====================================================================== 定义解析
def _host_spec(host_code: str) -> LedgerSpec:
    spec = cfg.REGISTRY.get((host_code or "").strip())
    if spec is None:
        raise AppError(
            "DYNAMIC_LEDGER_HOST_INVALID",
            f"台账页面 {host_code!r} 不存在或已下线",
            404,
            {"host_ledger_code": host_code},
        )
    return spec


def resolve(db: Session, host_spec: LedgerSpec, code: str, *, need_enabled: bool = True) -> tuple[LedgerDynamicDef, list[LedgerDynamicCol]]:
    """按 `(宿主, code)` 取定义 —— **宿主隔离的唯一入口**（§10「宿主隔离」用例）。

    路径里的 host 段决定鉴权常量，这里再校验"这张动态台账确实挂在这个宿主下"：
    挂在 `ledger_delivery` 的 code 从别的 base 访问 → **404**（不是 403：对外不暴露存在性）。
    """
    defn = cfg.get_by_code(db, code)
    if defn is None or defn.host_ledger_code != host_spec.code:
        raise AppError(
            "DYNAMIC_LEDGER_NOT_FOUND",
            f"动态台账 {code!r} 不存在或不属于 {host_spec.title}",
            404,
            {"code": code, "host_ledger_code": host_spec.code},
        )
    if need_enabled and not defn.enabled:
        raise AppError(
            "DYNAMIC_LEDGER_NOT_FOUND",
            f"动态台账「{defn.name}」已停用",
            404,
            {"code": code, "enabled": False},
        )
    cols = cfg.columns_of(db, [int(defn.id)]).get(int(defn.id), [])
    if not cols:
        # 定义存在但没列映射 = 配坏了：明确报错，不返回"空表头空数据"让人以为源库没数据
        raise AppError(
            "DYNAMIC_LEDGER_COLUMN_INVALID",
            f"动态台账「{defn.name}」没有配置列映射",
            422,
            {"code": code},
        )
    return defn, cols


def _load_ds(db: Session, ds_id: int) -> Any:
    from app.modules.datasource.models import Datasource

    ds = db.get(Datasource, int(ds_id))
    if ds is None:
        raise AppError("DYNAMIC_LEDGER_DS_OFFLINE", "绑定的数据源已不存在，请重新选择", 502, {"ds_id": ds_id})
    if not ds.enabled:
        raise AppError(
            "DYNAMIC_LEDGER_DS_DISABLED",
            f"数据源「{ds.name}」已停用，请先在数据源管理里启用",
            409,
            {"ds_id": int(ds.id), "name": ds.name},
        )
    return ds


def _colmap(cols: Iterable[LedgerDynamicCol]) -> dict[str, LedgerDynamicCol]:
    return {str(c.alias): c for c in cols}


# ====================================================================== 行值序列化
def value_out(kind: str, value: Any) -> Any:
    """源库原始值 → JSON（§5.3：**不做时区换算、不做小数本地化**）。

    - `datetime` → `YYYY-MM-DD HH:mm:ss`（源库原值，前端不再换时区）；
    - `date` → `YYYY-MM-DD`；
    - `decimal` → 字符串（保留源值小数位；转 float 会丢精度，§5.3 "不做四舍五入"）；
    - `bool` → JSON `true/false`（前端显示"是/否"）；
    - `str` → 原样（超长截断由前端做，tooltip 展示全文）。
    """
    if value is None:
        return None
    if kind == KIND_BOOL:
        if isinstance(value, str):
            low = value.strip().lower()
            if low in _TRUE_WORDS:
                return True
            if low in _FALSE_WORDS:
                return False
            return value
        return bool(value)
    if kind == KIND_DATE:
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d")
        if isinstance(value, date):
            return value.isoformat()
        return str(value)
    if kind == KIND_DATETIME:
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(value, date):
            return f"{value.isoformat()} 00:00:00"
        return str(value)
    if kind == KIND_DECIMAL:
        return str(value) if isinstance(value, Decimal) else value
    if kind == KIND_INT:
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    if kind == KIND_STR:
        return value if isinstance(value, str) else str(value)
    return value


def rows_to_items(rows: list[tuple], names: list[str], cols: list[LedgerDynamicCol]) -> list[dict[str, Any]]:
    """结果行 → `{alias: value}`（按列映射白名单取，源库多返回的列一律丢弃）。"""
    index = {name: i for i, name in enumerate(names)}
    missing = [c.alias for c in cols if c.alias not in index]
    if missing:
        raise AppError(
            "DYNAMIC_LEDGER_MISSING_COLUMN",
            f"查询结果里缺少列：{', '.join(missing)}（请重新试跑并更新列映射）",
            422,
            {"missing": missing, "available": names},
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for col in cols:
            item[col.alias] = value_out(col.kind, row[index[col.alias]])
        out.append(item)
    return out


# ====================================================================== 列表查询
def query_rows(
    db: Session,
    *,
    host_spec: LedgerSpec,
    code: str,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort: str | None = None,
    filters: str | None = None,
    with_total: bool = False,
) -> dict[str, Any]:
    """分页查询（§7.2）：本页行数 + 是否还有下一页 + 可选总数。"""
    defn, cols = resolve(db, host_spec, code)
    ds = _load_ds(db, defn.ds_id)
    dialect = dialect_of(ds.type)

    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE))
    cap = effective_max_rows(defn.max_rows)
    limit = min(page_size, cap)
    offset = (page - 1) * page_size

    colmap = _colmap(cols)
    where, where_params, warnings = build_filters(filters, colmap, dialect)
    order_by, effective_sort = parse_sort(sort, colmap, defn.default_sort, dialect)

    if offset >= cap:
        # 越过台账自己的行数上限：不再打源库（大表上这一下很贵），直接给空页 + 明确提示
        return {
            "items": [],
            "total": None,
            "page": page,
            "page_size": page_size,
            "truncated": False,
            "has_more": False,
            "effective_max_rows": cap,
            "sort": effective_sort,
            "elapsed_ms": 0,
            "count_skipped": bool(with_total),
            "warnings": [*warnings, f"已超过该台账的行数上限（{cap} 行），请用筛选条件缩小范围"],
        }

    # 多取 1 行判断"还有没有下一页"，比 COUNT(*) 便宜得多（§7.2）
    sql, params = _build_final_sql(
        defn.sql_text,
        dialect=dialect,
        where=where,
        where_params=where_params,
        order_by=order_by,
        limit=limit + 1,
        offset=offset,
    )
    raw, names, elapsed = _execute(ds, sql, params)

    truncated = len(raw) > limit
    if truncated:
        raw = raw[:limit]
    items = rows_to_items(raw, names, cols)

    total: int | None = None
    count_skipped = False
    if with_total:
        try:
            count_sql, count_params = _build_final_sql(
                defn.sql_text, dialect=dialect, where=where, where_params=where_params, count=True
            )
            count_rows, _names, _ms = _execute(ds, count_sql, count_params)
            total = int(count_rows[0][0]) if count_rows else 0
        except AppError as exc:
            # 总数是"锦上添花"：超时/源库拒绝都只降级，不能让整页打不开（§7.2）
            count_skipped = True
            warnings.append(f"总数统计失败（{exc.code}），已跳过")
            logger.info("动态台账 COUNT 失败 code=%s err=%s", code, exc.code)

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "truncated": truncated,
        "has_more": truncated,
        "effective_max_rows": cap,
        "sort": effective_sort,
        "elapsed_ms": elapsed,
        "count_skipped": count_skipped,
        "warnings": warnings,
    }


# ====================================================================== 导出取数
def parse_picked(raw: str | None) -> list[int] | None:
    """解析「导出选中」的全局行号（0 起，逗号分隔）→ 去重升序。

    动态台账是任意只读 SQL 的结果，**没有主键**可以当 `ids` 用；列表按
    「当前筛选 + 排序」的全局序号（`(page-1)*page_size + 行下标`）定位一行，
    导出时按同一套 SQL 重新取数并按序号挑行（与下发台账按 id 挑选等价）。
    空/未传 → None（整表导出，保持原行为）；非法内容 → 422，不能静默当整表导出。
    """
    text = (raw or "").strip()
    if not text:
        return None
    out: set[int] = set()
    for part in text.split(","):
        token = part.strip()
        if not token:
            continue
        if not token.isdigit():
            raise validation_error("picked 参数必须是逗号分隔的非负整数行号")
        out.add(int(token))
    return sorted(out) or None


def export_data(
    db: Session,
    *,
    host_spec: LedgerSpec,
    code: str,
    sort: str | None = None,
    filters: str | None = None,
    picked: Iterable[int] | None = None,
) -> tuple[LedgerDynamicDef, list[LedgerDynamicCol], list[dict[str, Any]], dict[str, Any]]:
    """导出的**取数**部分（列表与导出共用同一套 SQL 组装，页大小换成导出行数上限）。

    超过 `effective_export_rows` → 422 `DYNAMIC_LEDGER_EXPORT_TOO_LARGE`（提示缩小筛选范围），
    不静默截断 —— 用户下载到的文件必须与"你以为导了多少行"一致。

    `picked` 非空 = 「导出选中」：行号是当前筛选+排序结果里的 **0 起全局序号**
    （`页面第 page 页第 i 行（0 起）→ (page-1)*page_size + i`）。仍走同一条 `_build_final_sql`，
    只是把 LIMIT 收到 `max(picked)+1` 再按序号挑行；序号越界说明数据已变，422 让用户刷新重选。
    """
    defn, cols = resolve(db, host_spec, code)
    ds = _load_ds(db, defn.ds_id)
    dialect = dialect_of(ds.type)
    cap = effective_export_rows(defn.max_rows)

    colmap = _colmap(cols)
    where, where_params, warnings = build_filters(filters, colmap, dialect)
    order_by, effective_sort = parse_sort(sort, colmap, defn.default_sort, dialect)

    wanted: list[int] | None = None
    limit = cap + 1
    if picked is not None:
        cleaned = sorted({int(p) for p in picked if int(p) >= 0})
        if cleaned:
            if cleaned[-1] >= cap:
                raise AppError(
                    "DYNAMIC_LEDGER_EXPORT_TOO_LARGE",
                    f"导出选中行超出上限 {cap} 行，请缩小筛选范围后再导出",
                    422,
                    {"limit": cap, "max_rows": int(defn.max_rows or 0), "picked": cleaned[-1]},
                )
            wanted = cleaned
            limit = cleaned[-1] + 1

    sql, params = _build_final_sql(
        defn.sql_text,
        dialect=dialect,
        where=where,
        where_params=where_params,
        order_by=order_by,
        limit=limit,
    )
    raw, names, elapsed = _execute(ds, sql, params)
    if wanted is not None:
        missing = [i for i in wanted if i >= len(raw)]
        if missing:
            raise AppError(
                "DYNAMIC_LEDGER_SELECTION_STALE",
                "选中的部分行已不存在（数据可能已变化），请刷新列表后重新选择",
                422,
                {"missing": missing},
            )
        raw = [raw[i] for i in wanted]
    elif len(raw) > cap:
        raise AppError(
            "DYNAMIC_LEDGER_EXPORT_TOO_LARGE",
            f"导出数据超过 {cap} 行上限，请缩小筛选范围后再导出"
            f"（本台账 max_rows={int(defn.max_rows or 0)}，导出生效上限 {cap}）",
            422,
            {"limit": cap, "max_rows": int(defn.max_rows or 0)},
        )
    items = rows_to_items(raw, names, cols)
    meta = {"elapsed_ms": elapsed, "limit": cap, "sort": effective_sort, "warnings": warnings, "picked": wanted}
    return defn, cols, items, meta


# ====================================================================== 试跑
def verify(db: Session, *, ds_id: int, sql_text: str, limit: int = VERIFY_LIMIT, defn: LedgerDynamicDef | None = None) -> dict[str, Any]:
    """配置页"试跑"（§7.1）：**永远返回结论，不 500**（管理员要看到错误原文才能改）。

    只有"数据源不存在/停用"照旧抛（那是配置页必须处理的硬错误）。
    返回列名 + 样例 + 耗时；`ok=False` 时 `error_code/message` 说明原因。
    """
    ds = _load_ds(db, ds_id)
    result: dict[str, Any] = {
        "ok": False,
        "elapsed_ms": 0,
        "columns": [],
        "sample": [],
        "truncated": False,
        "error_code": None,
        "message": "",
        "error_type": None,
    }
    try:
        sql_checked = cfg.assert_query_sql(sql_text)  # 静态闸门（只读 / 单语句 / 长度）
    except AppError as exc:
        result.update(error_code=exc.code, message=exc.message)
        if defn is not None:
            cfg.mark_verified(db, defn, ok=False, message=exc.message)
        return result

    take = max(1, min(int(limit or VERIFY_LIMIT), 100))
    final_sql, params = _build_final_sql(sql_checked, dialect=dialect_of(ds.type), limit=take + 1)
    try:
        raw, names, elapsed = _execute(ds, final_sql, params)
    except AppError as exc:
        result.update(elapsed_ms=0, error_code=exc.code, message=exc.message, error_type=exc.detail.get("error_type") if exc.detail else None)
        if defn is not None:
            cfg.mark_verified(db, defn, ok=False, message=exc.message)
        return result

    result.update(
        ok=True,
        elapsed_ms=elapsed,
        columns=names,
        truncated=len(raw) > take,
        sample=[{n: _plain(v) for n, v in zip(names, row)} for row in raw[:take]],
        message=f"试跑成功，返回 {len(names)} 列 / {min(len(raw), take)} 行样例，耗时 {elapsed} ms",
    )
    if defn is not None:
        cfg.mark_verified(db, defn, ok=True, message=result["message"])
    return result


def _plain(value: Any) -> Any:
    """试跑样例行值 → JSON 友好（列名/值都要给前端看，不做任何业务格式化）。"""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return f"<binary {len(value)} bytes>"
    if isinstance(value, (int, float, bool, str)) or value is None:
        return value
    return str(value)


# ====================================================================== Tab 栏
def tabs(db: Session, spec: LedgerSpec, *, user: Any = None) -> dict[str, Any]:
    """宿主页面的 Tab 栏元数据（§7.2 A 组）：`items[0]` **恒为宿主台账自身**。

    列定义一并下发：切 Tab 不再发一次元数据请求，也保证"能看到的 Tab 一定拿得到列定义"。
    `can_export` 由**宿主**的导出权限决定（A11④：有页面码但无 `xxx:export` → 前端不显示导出按钮）。
    """
    defs = cfg.defs_of_host(db, spec.code, only_enabled=True)
    colmap = cfg.columns_of(db, [int(d.id) for d in defs]) if defs else {}

    # 宿主 Tab 文案：可被「台账设置 → 内置台账」覆盖（docs/33 §5.1）；仅影响 Tab，不改 meta.title/菜单
    try:
        from app.modules.ledger_config.resolver import resolve_spec

        tab_name = resolve_spec(db, spec).tab_name
    except Exception:  # noqa: BLE001 - 配置层异常不拖垮动态台账 Tab 栏
        tab_name = spec.title

    items: list[dict[str, Any]] = [
        {
            "kind": "builtin",
            "code": spec.code,
            "name": tab_name,
            "description": "",
            "sort": 0,
            "columns": [],
        }
    ]
    for defn in defs:
        items.append(
            {
                "kind": "dynamic",
                "code": defn.code,
                "name": defn.name,
                "description": defn.description or "",
                "sort": int(defn.sort or 0),
                "default_sort": defn.default_sort,
                "max_rows": effective_max_rows(defn.max_rows),
                "last_verified_at": defn.last_verified_at,
                "last_verified_ok": (None if defn.last_verified_ok is None else bool(defn.last_verified_ok)),
                "columns": [cfg.col_payload(c) for c in sorted(colmap.get(int(defn.id), []), key=lambda c: (int(c.sort or 0), int(c.id or 0)))],
            }
        )
    can_export = True if user is None else bool(getattr(user, "has_action", lambda _k: False)(spec.action_key("export")))
    return {
        "host": {
            "code": spec.code,
            "title": tab_name,
            "base_path": spec.base_path,
            "page_key": spec.page_key,
            "can_export": can_export,
        },
        "items": items,
        "total": len(items),
    }


# ====================================================================== 权限辅助
def assert_export_allowed(user: Any, spec: LedgerSpec) -> None:
    """导出必须有**宿主台账**的导出权限（动态台账没有自己的操作码，§6.1 零新增）。"""
    if user is not None and not user.has_action(spec.action_key("export")):
        raise forbidden(
            f"无导出权限：{spec.title}",
            {"action_key": spec.action_key("export"), "code": spec.code},
        )


#: 复用给路由层：把 `filters` 的 `None`/空串统一成 `None`
def clean_filters(raw: str | None) -> str | None:
    text = (raw or "").strip()
    return text or None


#: 复用给路由层：把 `page` / `page_size` 统一校验（`page_size ≤ 200`，§7.2）
def validate_page(page: Any, page_size: Any) -> tuple[int, int]:
    try:
        p = 1 if page is None or page == "" else int(page)
        size = DEFAULT_PAGE_SIZE if page_size is None or page_size == "" else int(page_size)
    except (TypeError, ValueError):
        raise validation_error("分页参数必须是整数") from None
    if p < 1:
        raise validation_error("页码从 1 开始")
    if size < 1:
        raise validation_error("每页行数必须大于 0")
    return p, min(size, MAX_PAGE_SIZE)


__all__ = [
    "DEFAULT_TIMEOUT_SEC",
    "SUBQUERY_ALIAS",
    "assert_export_allowed",
    "build_filters",
    "clean_filters",
    "dialect_of",
    "escape_like",
    "export_data",
    "normalize_inner",
    "parse_picked",
    "parse_sort",
    "query_rows",
    "quote_ident",
    "resolve",
    "rows_to_items",
    "tabs",
    "validate_page",
    "value_out",
    "verify",
]
