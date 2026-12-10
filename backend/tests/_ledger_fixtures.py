"""测试夹具：**在测试内构造**一张 demo 台账（spec + model + 关联表）。

为什么不用真实的 `SPECS`：
1. 框架阶段 `SPECS` 为空（S1-b 只交付骨架）；
2. 装 demo 台账进 `SPECS` 会污染生产（`create_all` 多建表、菜单多一行）；
3. 本夹具证明 **G1 闸门**：一张台账只写 spec + model 就能跑通全流程（不改框架一行）。

`tests/test_ledger_framework.py` 用它把通用能力（路由顺序 / forbid / 排序 NULL / 日期归一 /
CRUD / 审计 / 分页 / 筛选 / 权限）验一遍；将来真实台账进 `SPECS` 后，
同一套断言改成 `@pytest.mark.parametrize("spec", SPECS)` 即可自动覆盖（docs/23a §10）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.ledger.models_base import LedgerBase
from app.modules.ledger.spec import FieldDef, LedgerSpec, TaskLinkSpec

#: demo 台账的表名/关联表名（测试内建表，不进 base_import）
DEMO_TABLE = "ledger_demo"
DEMO_LINK_TABLE = "ledger_demo_task"


class DemoLedger(LedgerBase):
    """demo 台账主表：**只声明业务列**（审计列来自 LedgerBase）。"""

    __tablename__ = DEMO_TABLE
    __table_args__ = (Index("idx_ledger_demo_delivered", "demo_at"),)

    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    receiver: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: 时间列：可空，用来验证"排序 NULL 恒排最后"
    demo_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    volume: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    enabled: Mapped[bool | None] = mapped_column(BigInteger, nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    remark: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class DemoLedgerTask(Base):
    """demo 台账 ↔ 任务 关联表（列与 `LedgerTaskLinkMixin` 约定一致；**复合主键无 id**）。"""

    __tablename__ = DEMO_LINK_TABLE
    __table_args__ = (Index("idx_ledger_demo_task_task", "task_id"),)

    ledger_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    task_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc)


DEMO_FIELDS = (
    FieldDef("subject", "主题", "str", required=True, max_len=255, sortable=True, searchable=True),
    FieldDef("receiver", "接收方", "str", max_len=255, filterable=True, searchable=True),
    FieldDef(
        "demo_at",
        "下发时间",
        "date",
        required=True,
        filterable=True,
        sortable=True,
        hint="按北京时间选择日期，精确到日",
    ),
    FieldDef(
        "level",
        "级别",
        "choice",
        choices=(("p1", "紧急"), ("p2", "一般")),
        filterable=True,
        hint="紧急=当天处理；一般=3 个工作日内",
    ),
    FieldDef("volume", "数据量", "int", filterable=True, sortable=True, min_value=0, max_value=10**15),
    FieldDef("enabled", "是否启用", "bool", filterable=True),
    FieldDef(
        "file_path",
        "文件目录",
        "str",
        max_len=1024,
        normalize="trailing_slash",
        importable=True,
    ),
    FieldDef("remark", "备注", "text", max_len=2000, searchable=True, audit_redact=False),
    # ⚠️ 派生列（导出超链接），绝不回读 —— spec 校验要求 importable=False，
    #    且派生列**不能 filterable/sortable**（库里没有这一列，排序/筛选会 AttributeError）
    FieldDef(
        "tasks",
        "关联任务名称",
        "multilink",
        required=False,
        importable=False,
        exportable=True,
        filterable=False,
        sortable=False,
    ),
)

DEMO_SPEC = LedgerSpec(
    code="ledger_demo",
    title="示例台账",
    model=DemoLedger,
    page_key="ledger.demo",
    route_path="/ledger/demo",
    icon="Tickets",
    sort=900,
    fields=DEMO_FIELDS,
    default_sort="-demo_at",
    task_link=TaskLinkSpec(table=DEMO_LINK_TABLE, task_category_code="ops_demo", limit=3),
)

#: 无 task_link 的最小 spec（验证"不挂任务的台账不注册挂接路由"）
PLAIN_SPEC = LedgerSpec(
    code="ledger_plain",
    title="极简台账",
    model=DemoLedger,  # 复用模型即可（路由与 schema 生成不需要建新表）
    page_key="ledger.plain",
    route_path="/ledger/plain",
    fields=(FieldDef("subject", "主题", "str", required=True, max_len=255, sortable=True),),
    default_sort="-id",
)


__all__ = [
    "DEMO_FIELDS",
    "DEMO_LINK_TABLE",
    "DEMO_SPEC",
    "DEMO_TABLE",
    "DemoLedger",
    "DemoLedgerTask",
    "PLAIN_SPEC",
]
