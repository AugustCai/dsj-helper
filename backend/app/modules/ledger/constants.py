"""台账框架常量（docs/23a §4.3 / docs/23 §10 常量化要求）。

**禁止散落魔法数字**：所有上限值集中在本文件，框架与各台账 spec 都从这里取。

> ⚠️ 单条台账「最多挂几个任务」**不在本文件写死**：它是**每张台账自己的配置**
> （`spec.task_link.limit`，下发台账取 10，见 docs/23 §10 Q2）。
> 早期草案写过一个全局 `LEDGER_TASK_LIMIT`，那会让"报障台账想挂 3 个"变成改全局常量
> 才能实现，违背"spec 是唯一的变"这一核心设计（docs/23a §2）。
"""
from __future__ import annotations

# ---------------------------------------------------------------- 导出
# 单次导出最多行数；超出 → 422 `EXPORT_TOO_LARGE`（docs/23 §5.5）
EXPORT_MAX_ROWS = 50000

# ---------------------------------------------------------------- 导入
# 导入文件体积上限：500MB（与 `settings.MAX_IMPORT_BYTES` 同一口径，docs/10 §14 / AGENTS.md §5.15）
# 真正的拦截用 `app.core.storage.upload_limit(KIND_IMPORT)`；本常量供路由前置校验与错误文案使用。
IMPORT_MAX_BYTES = 500 * 1024 * 1024

# ---------------------------------------------------------------- 批量
# 批量操作（bulk-link / 批量删除等）单次最多 id 数；超出 → 422
BULK_MAX_IDS = 500

# ---------------------------------------------------------------- 默认分页
DEFAULT_PAGE_SIZE = 20

# ---------------------------------------------------------------- 审计动作前缀
# 审计 `action` 统一形如 `ledger.create` / `ledger.update` / `ledger.delete`（target_type = spec.code）
AUDIT_ACTION_PREFIX = "ledger"

# ---------------------------------------------------------------- 导入 biz_type 前缀
# 台账导入的 `import_job.biz_type` 直接取 spec.code（如 `ledger_delivery`），
# 与 `importer/adapters.py` 的 ADAPTERS key 一致（docs/23a §4.4）。
BIZ_TYPE_PREFIX = "ledger_"


def biz_type_of(code: str) -> str:
    """spec.code → 导入 `biz_type`。已是 `ledger_` 前缀的幂等返回。"""
    return code if code.startswith(BIZ_TYPE_PREFIX) else f"{BIZ_TYPE_PREFIX}{code}"


__all__ = [
    "EXPORT_MAX_ROWS",
    "IMPORT_MAX_BYTES",
    "BULK_MAX_IDS",
    "DEFAULT_PAGE_SIZE",
    "AUDIT_ACTION_PREFIX",
    "BIZ_TYPE_PREFIX",
    "biz_type_of",
]
