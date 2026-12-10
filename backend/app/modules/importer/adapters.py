"""导入适配器（ImportAdapter 协议）——docs/23a §4.4。

**为什么要这一层**：`importer` 模块只该负责**调度**（认领 / 进度 flush / 取消 / 失败明细 / 文件清理），
不该知道"某一行 Excel 该落成哪张表"。改造前 `service._run_claimed()` 直接 `from app.modules.resource
import service as resource_service` 并写死 `open_import_rows / iter_import_rows / parse_row_safe`
四个函数，新增一种台账（如"交付台账""故障台账"）必须先改 importer 的调度代码。
现在改为：业务模块各自实现一个 `ImportAdapter`，注册进 `ADAPTERS`，`importer` 按 `job.biz_type` 分派。

**协议**（`ImportAdapter`）::

    biz_type: str        # 与 import_job.biz_type 一致（注册表 key）
    action_code: str     # 鉴权码（必须存在于 user.permission_def.PERMISSION_CODE_SET）
    open(stream) -> tuple[worksheet, col_index, workbook]
    iter_rows(ws, col_index) -> Iterator[tuple[int, tuple]]
    parse_row(db, row, col_index, user) -> dict   # {"ok": bool, "error": str | None}

**兼容承诺**：`ResourceAdapter` 只做**原样转发**，不复制、不改写 `resource_service` 的任何逻辑——
`resource/service.py` 一行未动，台账导入行为零变化（`tests/test_importer_async.py` 32 例守回归）。

**新增一种台账**：写一个 adapter 类 → 在 `ADAPTERS` 里加一行 → 完。白名单 / 鉴权码 / worker 调度
三处都由注册表驱动，不需要再改 `service.py`。
"""
from __future__ import annotations

from typing import Any, Iterator, Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.permissions import CurrentUser
from app.modules.importer.models import BIZ_RESOURCE

__all__ = [
    "ImportAdapter",
    "ResourceAdapter",
    "UnknownBizTypeError",
    "ADAPTERS",
    "BIZ_ACTION",
    "SUPPORTED_BIZ_TYPES",
    "get_adapter",
    "register_adapter",
    "action_code_for",
]


class UnknownBizTypeError(AppError):
    """未知的导入类型（未注册 adapter）——422，附带 `biz_type` 与支持的取值。"""

    def __init__(self, biz_type: str) -> None:
        super().__init__(
            "NOT_SUPPORTED",
            f"暂不支持的导入类型：{biz_type}",
            422,
            {"biz_type": biz_type, "supported": sorted(ADAPTERS)},
        )

@runtime_checkable
class ImportAdapter(Protocol):
    """一种导入的类型契约。实现者只需提供 5 个成员，`importer` 负责其余调度。"""

    biz_type: str
    action_code: str

    def open(self, stream: Any) -> tuple[Any, dict[str, int], Any]:
        """打开文件 → `(worksheet, col_index, workbook)`；**不得在此读取数据行**（大文件流式）。"""
        ...

    def iter_rows(self, ws: Any, col_index: dict[str, int]) -> Iterator[tuple[int, tuple]]:
        """逐行产出 `(Excel 行号, 行元组)`；**禁止 `list(iter_rows())`**（500MB 台账会 OOM）。"""
        ...

    def parse_row(self, db: Session, row: tuple, col_index: dict[str, int], user: CurrentUser) -> dict[str, Any]:
        """解析并落库一行，返回 `{"ok": bool, "error": str | None}`；单行失败不得抛出。"""
        ...


# ====================================================================== 资源台账（包装现有 resource_service，行为零变化）
class ResourceAdapter:
    """台账导入适配器：**严格转发** `resource_service` 的 4 个导入函数。

    `_ImportCtx` 的语义保持不变——原来由 `_run_claimed` 在每次任务开始时构造一次、整个任务复用
    （缓存数据源/用户字典与分类/标签字典）；这里同样在 `open()` 后构造一次并**在整个任务内缓存**，
    由 `reset()` 在每个任务开始时清空，避免跨任务泄漏（含 db session 引用与字典缓存）。
    """

    biz_type: str = BIZ_RESOURCE
    # 与改造前 `service._check_perm` 硬编码的 `resource:import` 完全一致
    action_code: str = "resource:import"

    def __init__(self) -> None:
        # 当前任务的导入上下文（每个 job 构造一次）；`_ctx_owner` 用于识别 db/col_index 是否复用
        self._ctx: Any = None
        self._ctx_owner: tuple[int, int] | None = None

    # ------------------------------------------------------------------ 生命周期
    def reset(self) -> None:
        """丢弃上一个任务的上下文（每次 `_run_claimed` 开头调用）。"""
        self._ctx = None
        self._ctx_owner = None

    # ------------------------------------------------------------------ 协议方法
    def open(self, stream: Any) -> tuple[Any, dict[str, int], Any]:
        from app.modules.resource import service as resource_service

        return resource_service.open_import_rows(stream=stream)

    def iter_rows(self, ws: Any, col_index: dict[str, int]) -> Iterator[tuple[int, tuple]]:
        from app.modules.resource import service as resource_service

        return resource_service.iter_import_rows(ws, col_index)

    def parse_row(self, db: Session, row: tuple, col_index: dict[str, int], user: CurrentUser) -> dict[str, Any]:
        from app.modules.resource import service as resource_service

        ctx = self._ensure_ctx(db, col_index)
        return resource_service.parse_row_safe(db, row, ctx, user)

    # ------------------------------------------------------------------ 内部
    def _ensure_ctx(self, db: Session, col_index: dict[str, int]) -> Any:
        """任务级复用：同一个 (db, col_index) 只构造一次 `_ImportCtx`（与改造前语义一致）。"""
        from app.modules.resource import service as resource_service

        owner = (id(db), id(col_index))
        if self._ctx is None or self._ctx_owner != owner:
            self._ctx = resource_service._ImportCtx(db, col_index)  # noqa: SLF001 - 同仓复用导入上下文
            self._ctx_owner = owner
        return self._ctx


# ====================================================================== 注册表
ADAPTERS: dict[str, ImportAdapter] = {
    BIZ_RESOURCE: ResourceAdapter(),
}
"""`biz_type` → adapter。**新增台账只加一行注册**（docs/23a §4.4）。"""

BIZ_ACTION: dict[str, str] = {biz_type: adapter.action_code for biz_type, adapter in ADAPTERS.items()}
"""`biz_type` → 鉴权码（`_check_perm` / `_job_user` 用）。"""

SUPPORTED_BIZ_TYPES: tuple[str, ...] = tuple(sorted(ADAPTERS))


def register_adapter(adapter: ImportAdapter) -> ImportAdapter:
    """注册（或替换）adapter。重复注册**抛异常**而不是静默覆盖——避免两个业务模块抢同一个 biz_type。"""
    if not getattr(adapter, "biz_type", ""):
        raise ValueError("adapter 必须声明 biz_type")
    existing = ADAPTERS.get(adapter.biz_type)
    if existing is not None and existing is not adapter:
        raise ValueError(f"导入类型 {adapter.biz_type} 已被 {type(existing).__name__} 注册")
    ADAPTERS[adapter.biz_type] = adapter
    BIZ_ACTION[adapter.biz_type] = adapter.action_code
    global SUPPORTED_BIZ_TYPES
    SUPPORTED_BIZ_TYPES = tuple(sorted(ADAPTERS))
    return adapter


def get_adapter(biz_type: str | None) -> ImportAdapter:
    """按 biz_type 取 adapter；未注册（含 None/空）抛 `UnknownBizTypeError`（422，含支持的取值）。"""
    raw = biz_type or ""
    adapter = ADAPTERS.get(raw)
    if adapter is None:
        raise UnknownBizTypeError(raw)
    return adapter


def action_code_for(biz_type: str | None) -> str:
    """取该 biz_type 的鉴权码；未注册同样抛 `UnknownBizTypeError`（与提交侧白名单口径一致）。"""
    return get_adapter(biz_type).action_code
