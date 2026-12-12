"""运行日志落库（docs/25 P3）：脱敏 + `DBLogHandler`。

职责**只有两件**：
1. `redact()` —— 把消息/堆栈里的敏感信息替换掉（**安全红线**）；
2. `DBLogHandler` —— 把 WARNING+ 的 record 写进 `sys_log` 表。

为什么单独一个模块而不是塞进 `core/logging.py`：
`core/logging.py` 被几乎所有模块导入（含早期启动流程），
这里要 import model / session，放进去会造成"配日志时就要连数据库"的耦合。

三条硬约束（每条都对应真实风险）：
- **绝不阻塞业务**：emit 内所有异常吞掉并计数，写日志失败不能影响请求；
- **绝不递归**：失败时用 `print(..., file=sys.stderr)`，**不能走 logger**（会无限循环）；
- **自己开 session**：不复用请求的 db session（它可能已回滚/关闭，写入会连带回滚）。
"""
from __future__ import annotations

import logging
import re
import sys
import traceback
from typing import Any

from app.core.logging import trace_id_var

#: 连续失败多少次后自动禁用（避免每次请求都撞库、越写越慢）
MAX_CONSECUTIVE_FAILURES = 20

#: 单个进程禁用前的**总**失败上限（含并发线程同时失败）。
#: 与 `MAX_CONSECUTIVE_FAILURES` 一起用：并发场景下 `_failures` 不是一个可靠的计数器
#: （多线程各自 ++，成功时会归零），所以再加一个"只要表不存在就立刻永久禁用"的硬闸门。
MAX_TOTAL_FAILURES = 50

#: 表不存在 / 连不上库这类**结构性**错误：遇到就永久禁用，不再重试。
#: 典型的是 pytest 的 SQLite 内存库（不建 sys_log）和"忘了跑迁移"的生产环境——
#: 这两种情况每写一次都会打印一大段 SQL 与参数，把真正的日志淹掉。
_STRUCTURAL_ERROR_HINTS = (
    "doesn't exist",            # MySQL 1146 / SQLite "no such table"
    "no such table",
    "does not exist",
    "1146",
    "42S02",
)

# ---------------------------------------------------------------- 脱敏
#: `key=value` / `"key": "value"` 形式的敏感键（值替换为 ***）
#
# ⚠️ 两个曾经漏掉的真实格式（都有断言守）：
# 1. **JSON 形式** `"password": "xxx"` —— 键和值**各自带引号**、冒号后有空格，
#    老正则只认 `password=xxx`，于是 JSON 里的密码原样留在日志里；
# 2. **`Authorization: Bearer xxx`** —— 先被"敏感键"规则吃掉 `Authorization` 前缀、
#    留下令牌本体（值里含空格时 `[^\s]` 只匹配到 `Bearer`）。
#    因此 `authorization` 单独用一条"整行吞到行尾"的规则处理，且**顺序要在通用规则之前**。
_AUTH_HEADER_RE = re.compile(
    r"""(?ix)
    ( authorization )
    \s*[:=]\s*
    [^\r\n]*                      # 值可能含空格（Bearer <token>），整段吃掉
    """,
)

_SECRET_KEY_RE = re.compile(
    r"""(?ix)
    (  password | passwd | pwd | token | access_token | refresh_token
     | secret | api[_-]?key | apikey | credential | master[_-]?key
     | private[_-]?key | session[_-]?id
    )
    ( ["']? )                     # 键后可能带引号（JSON）
    \s*[:=]\s*
    ( ["']? )                     # 值前也可能带引号
    ( [^\s"',;&}\]]+ )            # 值本体
    """,
)

#: `Bearer xxx` 形式的令牌
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._\-+/=]{8,}")

#: 连接串里的密码：`scheme://user:pass@host`
_URL_CRED_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^:/\s@]+):([^@/\s]+)@")

#: 手机号（中国大陆）
_PHONE_RE = re.compile(r"\b(1[3-9]\d)\d{4}(\d{4})\b")

#: 邮箱
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+\-]{1,64})@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")

#: 18 位身份证
_IDCARD_RE = re.compile(r"\b(\d{6})\d{8}(\d{4})\b")

#: 单条消息/堆栈上限（超长堆栈会把表撑爆；截断比丢整条好）
MAX_MESSAGE_LEN = 8000
MAX_EXC_LEN = 20000


def redact(text: str | None) -> str:
    """脱敏：把敏感信息替换为掩码。

    ⚠️ **宁可多脱，不可漏脱**。日志页面只给管理员看，但管理员也**不该**在日志里看到
    生产数据库密码。任何新增的敏感字段都要同步加到这里，并有单测覆盖。
    """
    if not text:
        return ""
    out = str(text)
    # 顺序有讲究（顺序错了会漏脱敏，都有断言守）：
    # ① **先**整段吃掉 Authorization 头 —— 它的值含空格（`Bearer <token>`），
    #    若先跑通用规则，只会把 `Authorization` 换成 ***、令牌本体留在后面（实测漏过）；
    # ② 再处理通用 key=value（含 JSON 的 `"password": "xxx"` 形式）；
    # ③ 最后处理形状匹配（连接串 / Bearer / 手机 / 邮箱 / 身份证）。
    out = _AUTH_HEADER_RE.sub(lambda m: f"{m.group(1)}: ***", out)
    out = _SECRET_KEY_RE.sub(lambda m: f"{m.group(1)}{m.group(2)} ***", out)
    out = _BEARER_RE.sub(lambda m: f"{m.group(1)} ***", out)
    out = _URL_CRED_RE.sub(lambda m: f"{m.group(1)}:***@", out)
    out = _PHONE_RE.sub(lambda m: f"{m.group(1)}****{m.group(2)}", out)
    out = _EMAIL_RE.sub(lambda m: f"{m.group(1)[:2]}***@{m.group(2)}", out)
    out = _IDCARD_RE.sub(lambda m: f"{m.group(1)}********{m.group(2)}", out)
    return out


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，原长 {len(text)} 字符）"


# ---------------------------------------------------------------- Handler
class DBLogHandler(logging.Handler):
    """把 WARNING 及以上的日志写入 `sys_log` 表（docs/25 P3）。

    与 `StreamHandler` / `WatchedFileHandler` **并存**，不是替代关系：
    - 文件 = 兜底（DB 挂了也能查、可 grep）；
    - 表 = 界面按 trace_id 查、可跟随保留期清理。

    ⚠️ 只写 **WARNING+**：INFO 走内存环形缓冲（`core/log_buffer`），不进库。
    否则每天几十万条访问日志会把表撑爆、把接口拖慢。
    """

    def __init__(self, level: int = logging.WARNING, *, source: str = "api") -> None:
        super().__init__(level=level)
        self._failures = 0
        self._disabled_reason: str | None = None
        #: 日志来源标记（`api` / `worker`）。**worker 默认不写表**，见 `core.logging._db_handler()`。
        self.source = source

    # -------------------------------------------------- 内部
    def _record_to_row(self, record: logging.LogRecord) -> dict[str, Any] | None:
        try:
            from app.core.timeutil import now_utc
            from app.modules.audit.models import SysLog  # noqa: F401 - 仅为确认模型可用
        except Exception as exc:  # noqa: BLE001 - 模型不可用时放弃写库
            # ⚠️ 静默地把每条日志都丢掉会让"为什么日志页面是空的"变成新的排查难题，
            #    所以这里把原因写进 disabled_reason，并让 emit 永久停写（不再每条都试）。
            self._disable(f"模型不可用：{type(exc).__name__}: {exc}")
            return None

        msg = _truncate(redact(record.getMessage()), MAX_MESSAGE_LEN)
        exc_text = None
        if record.exc_info:
            exc_text = _truncate(redact("".join(traceback.format_exception(*record.exc_info))), MAX_EXC_LEN)

        # trace_id：优先 record 上的（errors handler 会 extra 传），否则 ContextVar
        trace = getattr(record, "trace_id", None) or trace_id_var.get()
        if trace == "-":
            trace = None

        def _int(name: str) -> int | None:
            v = getattr(record, name, None)
            try:
                return int(v) if v is not None else None
            except (TypeError, ValueError):
                return None

        return {
            "trace_id": (trace or None) and str(trace)[:32],
            "level": record.levelname,
            "logger": (record.name or "-")[:128],
            "message": msg,
            "exc_text": exc_text,
            "path": (str(getattr(record, "path", "")) or None) and str(record.path)[:255],
            "method": (str(getattr(record, "method", "")) or None) and str(record.method)[:8],
            "status_code": _int("status_code"),
            "duration_ms": _int("duration_ms"),
            "user_id": _int("user_id"),
            "created_at": now_utc(),
        }

    def emit(self, record: logging.LogRecord) -> None:
        if self._disabled_reason:
            return None
        # ⚠️ `_record_to_row` 也在 try 之内：它虽然自己吞了模型导入失败，
        #    但 `record.getMessage()` / `record.exc_info` 的格式化在异常状态下仍可能抛
        #    （`getMessage` 里 `%`-格式不匹配、自定义 `__str__` 抛错等）。
        #    日志 handler 向外抛异常会变成"打日志导致业务失败"，比丢一条日志严重得多。
        try:
            row = self._record_to_row(record)
            if row is None:
                return None
            from app.db.session import SessionLocal
            from app.modules.audit.models import SysLog

            # 独立 session：请求的 db session 可能已回滚/关闭，复用它会把日志一起回滚
            with SessionLocal() as db:
                db.add(SysLog(**row))
                db.commit()
            self._failures = 0
        except Exception as exc:  # noqa: BLE001 - **绝不让日志阻塞业务**
            self._on_write_error(exc)
        return None

    def _on_write_error(self, exc: BaseException) -> None:
        """写库失败的处理：结构性错误立刻永久禁用，其它按次数熔断。

        为什么区分两种：
        - **结构性**（表不存在 / 库连不上）：重试一万次也一样失败，只会在 stderr 刷满 SQL 与参数、
          把真正的错误日志淹掉，实测 pytest 每个用例都会刷一大段。遇到就停。
        - **偶发**（死锁/超时/连接被回收）：`pool_pre_ping` 多数能自愈，值得重试几次；
          但连续太多次说明库有问题，也要停 —— 否则每个请求都要等一次数据库超时。
        """
        self._failures += 1
        text = f"{type(exc).__name__}: {exc}"
        lowered = text.lower()
        structural = any(h.lower() in lowered for h in _STRUCTURAL_ERROR_HINTS)
        # ⚠️ 必须 print 到 stderr：走 logger 会再次触发本 handler → 无限递归
        print(f"[DBLogHandler] 写日志失败(#{self._failures})：{text}", file=sys.stderr)
        if structural:
            self._disable(f"未建表或库不可用（{type(exc).__name__}），已停止写库；请确认已执行 alembic 0017")
        elif self._failures >= MAX_CONSECUTIVE_FAILURES:
            self._disable(f"连续失败 {self._failures} 次")

    def _disable(self, reason: str) -> None:
        if self._disabled_reason:
            return
        self._disabled_reason = reason
        print(f"[DBLogHandler] 已自动禁用：{reason}（日志仍写入 stdout / 文件）", file=sys.stderr)

    # -------------------------------------------------- 状态
    @property
    def disabled_reason(self) -> str | None:
        return self._disabled_reason


__all__ = ["DBLogHandler", "redact", "MAX_CONSECUTIVE_FAILURES"]
