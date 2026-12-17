"""下发台账 spec + model + 关联表（docs/23 业务口径 / docs/23a §13 SOP 第 1–2 步）。

**本文件是一张台账的全部"变"**：字段声明、校验、列行为、ORM 模型。框架代码一行不用动。

业务口径来源 `docs/23-台账管理功能方案.md`：
- 业务字段 9 个：主题 / 接收方 / 接收方联系人 / 推送数据源中文名称 / 英文名称 / 文件目录 /
  数据量 + 数据量单位 / 下发时间 / 备注；
- 一条台账可挂 **0..N** 个「数据下发」（`ops_delivery`）分类的运维任务，**上限 10**、**不分主次**；
- 「下发时间」**只到日**（`kind="date"`，框架统一 `local_day_start_utc()` 归零时点）；
- 「数据量」为 `int` + `volume_unit`（`choice`，默认 `count`=条）；
- 「下发任务名称」是**派生列**（`multilink`，导出写 HYPERLINK），**不参与导入**。

约定（见 `models_base.LedgerTaskLinkMixin`）：关联表与主表**放在同一模块**，框架按
`spec.task_link.table` 在本模块里找 `__tablename__` 匹配的类，所以两张表必须同文件。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.ledger.models_base import LedgerBase
from app.modules.ledger.spec import FieldDef, LedgerSpec, TaskLinkSpec
from app.modules.task.categories import CODE_OPS_DELIVERY

#: 主表 / 关联表名（换个台账只改这两个常量 + 字段）
DELIVERY_TABLE = "ledger_delivery"
DELIVERY_LINK_TABLE = "ledger_delivery_task"

#: 单条台账最多挂几个任务（docs/23 §10 Q2 定案 = 10；**属于 spec 不属于全局常量**）
DELIVERY_TASK_LIMIT = 10


class DeliveryLedger(LedgerBase):
    """下发台账主表：**只声明业务列**（id + 4 个审计列来自 `LedgerBase`）。"""

    __tablename__ = DELIVERY_TABLE
    __table_args__ = (
        Index("idx_ledger_delivery_delivered", "delivered_at"),
        Index("idx_ledger_delivery_subject", "subject"),
        Index("idx_ledger_delivery_receiver", "receiver"),
        Index("idx_ledger_delivery_updated", "updated_at"),
    )

    #: 主题（台账行标题，列表首列 / 搜索主字段）
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    #: 接收方 = **外部单位名称**（自由文本，不绑系统组织/用户）
    receiver: Mapped[str] = mapped_column(String(255), nullable=False)
    #: 接收方联系人（姓名/电话/群名，**自由文本不校验格式**，docs/23 §10 Q1 定案 = 加）
    receiver_contact: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: 推送数据源中文名称
    source_cn_name: Mapped[str] = mapped_column(String(255), nullable=False)
    #: 英文名称（库表/接口标识，如 dwd_order_detail）
    source_en_name: Mapped[str] = mapped_column(String(128), nullable=False)
    #: 文件目录（下发落盘目录）
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    #: 数据量（数值）
    volume: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: 数据量单位：count(条，默认) / wan(万条) / mb / gb / other
    volume_unit: Mapped[str] = mapped_column(String(8), nullable=False, default="count", server_default="count")
    #: 下发时间（存 UTC；**只到日**，框架按北京时间当日 00:00 归零时点）
    delivered_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    #: 备注
    remark: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class DeliveryLedgerTask(Base):
    """下发台账 ↔ 任务 关联表（1 : N；**复合主键，无 id 列**；不建物理外键）。

    列名严格遵循 `models_base.LedgerTaskLinkMixin` 的约定：
    `ledger_id` / `task_id` / `created_by` / `created_at`。
    `created_at` 即挂接时间，导出与展示**按它升序**（docs/23 §1 D8：不分主次）。
    """

    __tablename__ = DELIVERY_LINK_TABLE
    __table_args__ = (
        Index("idx_ledger_delivery_task_task", "task_id"),  # 反查「这个任务挂在哪些台账」
    )

    ledger_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    task_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc)


DELIVERY_FIELDS = (
    # ---------------------------------------------------------------- 必填业务列
    FieldDef(
        "subject",
        "主题",
        "str",
        required=True,
        max_len=255,
        sortable=True,
        searchable=True,
        hint="台账行标题，列表首列与搜索主字段",
    ),
    FieldDef(
        "receiver",
        "接收方",
        "str",
        required=True,
        max_len=255,
        filterable=True,
        searchable=True,
        hint="外部单位名称，自由填写（不校验是否为系统内组织）",
    ),
    FieldDef(
        "receiver_contact",
        "接收方联系人",
        "str",
        max_len=128,
        searchable=True,
        hint="姓名 / 电话 / 群名，自由填写，不校验格式",
    ),
    FieldDef(
        "source_cn_name",
        "推送数据源中文名称",
        "str",
        required=True,
        max_len=255,
        searchable=True,
    ),
    FieldDef(
        "source_en_name",
        "英文名称",
        "str",
        required=True,
        max_len=128,
        pattern=r"^[A-Za-z0-9_.\-]+$",
        filterable=True,
        searchable=True,
        hint="库表 / 接口标识，如 dwd_order_detail（字母、数字、下划线、点、连字符）",
    ),
    FieldDef(
        "file_path",
        "文件目录",
        "str",
        required=True,
        max_len=1024,
        normalize="trailing_slash",
        searchable=True,
        hint="下发落盘目录，如 /data/delivery/2026/12/dwd_order_detail/（末尾斜杠自动补齐）",
    ),
    # ---------------------------------------------------------------- 数据量 + 单位
    FieldDef(
        "volume",
        "数据量",
        "int",
        min_value=0,
        max_value=10**15,
        filterable=True,
        sortable=True,
        text_export=False,
        hint="数值；单位在下一列选择（默认「条」）",
    ),
    FieldDef(
        "volume_unit",
        "数据量单位",
        "choice",
        choices=(("count", "条"), ("wan", "万条"), ("mb", "MB"), ("gb", "GB"), ("other", "其他")),
        default="count",
        filterable=True,
        hint="默认「条」；导出时写中文，不写码值",
    ),
    # ---------------------------------------------------------------- 下发时间（只到日）
    FieldDef(
        "delivered_at",
        "下发时间",
        "date",
        required=True,
        filterable=True,
        sortable=True,
        hint="按北京时间选择日期，**精确到日**（不记时分）",
    ),
    # ---------------------------------------------------------------- 备选/派生
    FieldDef("remark", "备注", "text", max_len=2000, filterable=False, searchable=True),
    # ⚠️ 派生列：导出写 =HYPERLINK(...) 多行，导入时显式忽略（docs/23 §1 R6 / §7.2）
    FieldDef(
        "tasks",
        "下发任务名称",
        "multilink",
        required=False,
        importable=False,
        exportable=True,
        filterable=False,
        sortable=False,
        hint="挂接的运维任务；导出为超链接，**不参与导入**",
    ),
)

DELIVERY_SPEC = LedgerSpec(
    code=DELIVERY_TABLE,  # 表名 = spec.code = 导入 biz_type = 权限码前缀
    title="下发台账",
    model=DeliveryLedger,
    page_key="ledger.delivery",
    route_path="/ledger/delivery",
    icon="Tickets",
    sort=10,  # 「台账管理」分组内排序
    fields=DELIVERY_FIELDS,
    default_sort="-delivered_at",  # docs/23 §5.1：默认按下发时间倒序
    task_link=TaskLinkSpec(
        table=DELIVERY_LINK_TABLE,
        task_category_code=CODE_OPS_DELIVERY,  # 只允许挂「数据下发」类任务
        limit=DELIVERY_TASK_LIMIT,
    ),
)


__all__ = [
    "DELIVERY_FIELDS",
    "DELIVERY_LINK_TABLE",
    "DELIVERY_SPEC",
    "DELIVERY_TABLE",
    "DELIVERY_TASK_LIMIT",
    "DeliveryLedger",
    "DeliveryLedgerTask",
]
