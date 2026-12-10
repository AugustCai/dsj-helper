"""台账 ORM 基类与通用关联表（docs/23a §4.1 / docs/23 §3.2）。

**每张台账一张独立表**（不是宽表）：`class XxxLedger(LedgerBase): __tablename__ = "ledger_xxx"`
只声明业务列，审计列由基类提供。

约定（与全项目一致）：
- 主键用 `PkMixin`（`app/core/dbtypes.PK_TYPE`：MySQL `BIGINT` / SQLite `INTEGER` 才能自增）；
- **不使用物理外键**：任务被业务删除时关联行保留，渲染时 join 不到 → 显示"任务已删除"；
  台账删除时由 `service_base.delete_one()` **服务层显式清关联**（docs/23 §7.9）；
- 时间列存 UTC naive（`app/core/timeutil.now_utc`）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, PkMixin
from app.core.timeutil import now_utc


class LedgerBase(PkMixin, Base):
    """所有台账表的公共基类：`id` + 4 个审计列。

    子类只写业务列，例如：

        class DeliveryLedger(LedgerBase):
            __tablename__ = "ledger_delivery"
            subject: Mapped[str] = mapped_column(String(255), nullable=False)
    """

    __abstract__ = True

    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)"
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后更新人")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="最后更新时间(UTC)"
    )


class LedgerTaskLinkMixin:
    """台账 ↔ 任务关联行的公共列（README 级说明，**不单独建表**）。

    每张需要挂任务的台账**自建一张关联表**（下发台账 = `ledger_delivery_task`），
    表名写在 `TaskLinkSpec.table` 里。框架按 `spec.task_link.table` 找到对应的模型：
    在 `spec.model` 所在模块里找 `__tablename__ == spec.task_link.table` 的类
    （见 `service_base.resolve_link_model`）。

    关联表**必须**具备下列列（`test_ledger_spec.py` 会校验）：
        ledger_id (BIGINT, PK 部分)
        task_id   (BIGINT, PK 部分)
        created_by (BIGINT, 可空)
        created_at (DATETIME, 挂接时间；导出/展示按它升序，不分主次)
    """


# 关联表常用的索引命名（避免各台账各写一套）
def link_index_names(code: str) -> tuple[str, str]:
    """台账关联表的索引名：`idx_<code>_task_task`（反查任务）/ `idx_<code>_task_ledger`。"""
    return f"idx_{code}_task_task", f"idx_{code}_task_ledger"


def build_link_columns() -> dict[str, object]:
    """关联表标准列（返回可 `**` 展开到 `mapped_column` 的参数）。

    仅供文档/脚手架参考：SQLAlchemy 的 `Mapped` 注解无法用字典动态生成类体，
    新台账请照 `specs/delivery.py` 的关联表写法抄。
    """
    return {
        "ledger_id": BigInteger,
        "task_id": BigInteger,
        "created_by": BigInteger,
        "created_at": DateTime,
    }


__all__ = [
    "LedgerBase",
    "LedgerTaskLinkMixin",
    "String",
    "Index",
    "build_link_columns",
    "link_index_names",
]
