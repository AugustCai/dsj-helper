"""天算台账 spec + model + 关联表（docs/23a §13 新增台账 SOP）。

业务字段 11 个：
涉及单位 / 工作内容 / 涉及资源（多行文本）/ 资源数量 / 退回数量 /
申请时间 / 授权时间 / 状态（未开始 / 进行中 / 已完成）/ 申请人 / 审核人 / 备注。

- 一条台账可挂 **0..N** 个「数据授权」（`ops_auth`）分类的运维任务，**上限 10**、**不分主次**；
- 「申请时间」「授权时间」**只到日**（`kind="date"`，框架统一 `local_day_start_utc()` 归零时点；
  授权时间未授权时可为空）；
- 「状态」为 `choice`（默认 `not_started` 未开始），导出写中文不写码值；
- 「关联任务名称」是**派生列**（`multilink`，导出写 HYPERLINK），**不参与导入**。

约定（见 `models_base.LedgerTaskLinkMixin`）：关联表与主表**放在同一模块**，框架按
`spec.task_link.table` 在本模块里找 `__tablename__` 匹配的类，所以两张表必须同文件。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String, Text
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.ledger.models_base import LedgerBase
from app.modules.ledger.spec import FieldDef, LedgerSpec, TaskLinkSpec
from app.modules.task.categories import CODE_OPS_AUTH

#: 主表 / 关联表名
TIANSUAN_TABLE = "ledger_tiansuan"
TIANSUAN_LINK_TABLE = "ledger_tiansuan_task"

#: 单条台账最多挂几个任务（与下发台账同口径 = 10；属于 spec 不属于全局常量）
TIANSUAN_TASK_LIMIT = 10

#: 长文本列类型：MySQL 用 LONGTEXT（4GB），SQLite（测试）落 TEXT
_LONG_TEXT = Text().with_variant(LONGTEXT(), "mysql")
#: 长文本应用层上限：按 utf8mb4 最坏 4 字节/字估算约 4MB，远低于 MySQL LONGTEXT 与
#: 默认 max_allowed_packet（64MB），同时足以承接 Excel 单元格上限（32767 字）与长文本粘贴
_LONG_TEXT_MAX_LEN = 1_000_000


class TiansuanLedger(LedgerBase):
    """天算台账主表：**只声明业务列**（id + 4 个审计列来自 `LedgerBase`）。"""

    __tablename__ = TIANSUAN_TABLE
    __table_args__ = (
        Index("idx_ledger_tiansuan_applied", "applied_at"),
        Index("idx_ledger_tiansuan_unit", "involved_unit"),
        Index("idx_ledger_tiansuan_status", "status"),
        Index("idx_ledger_tiansuan_updated", "updated_at"),
    )

    #: 涉及单位（自由文本）
    involved_unit: Mapped[str] = mapped_column(String(255), nullable=False)
    #: 工作内容（多行文本）
    work_content: Mapped[str] = mapped_column(String(2000), nullable=False)
    #: 涉及资源（多行文本内容，LONGTEXT；迁移 0031）
    involved_resources: Mapped[str] = mapped_column(_LONG_TEXT, nullable=False)
    #: 资源数量
    resource_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: 退回数量
    returned_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: 申请时间（存 UTC；**只到日**，框架按北京时间当日 00:00 归零时点）
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    #: 授权时间（存 UTC；**只到日**，未授权可为空）
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: 状态：not_started(未开始，默认) / in_progress(进行中) / completed(已完成)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_started", server_default="not_started")
    #: 申请人
    applicant: Mapped[str] = mapped_column(String(128), nullable=False)
    #: 审核人
    reviewer: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: 备注（LONGTEXT；迁移 0031）
    remark: Mapped[str | None] = mapped_column(_LONG_TEXT, nullable=True)


class TiansuanLedgerTask(Base):
    """天算台账 ↔ 任务 关联表（1 : N；**复合主键，无 id 列**；不建物理外键）。

    列名严格遵循 `models_base.LedgerTaskLinkMixin` 的约定：
    `ledger_id` / `task_id` / `created_by` / `created_at`。
    `created_at` 即挂接时间，导出与展示**按它升序**（不分主次）。
    """

    __tablename__ = TIANSUAN_LINK_TABLE
    __table_args__ = (
        Index("idx_ledger_tiansuan_task_task", "task_id"),  # 反查「这个任务挂在哪些台账」
    )

    ledger_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    task_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc)


TIANSUAN_FIELDS = (
    # ---------------------------------------------------------------- 必填业务列
    FieldDef(
        "involved_unit",
        "涉及单位",
        "str",
        required=True,
        max_len=255,
        filterable=True,
        sortable=True,
        searchable=True,
        hint="涉及的外部单位或内部部门名称",
    ),
    FieldDef(
        "work_content",
        "工作内容",
        "text",
        required=True,
        max_len=2000,
        filterable=False,
        searchable=True,
        hint="本次天算工作的具体内容",
    ),
    FieldDef(
        "involved_resources",
        "涉及资源",
        "text",
        required=True,
        max_len=_LONG_TEXT_MAX_LEN,
        filterable=False,
        searchable=True,
        hint="多行填写涉及的数据资源（库表 / 接口 / 看板等），每行一项",
    ),
    # ---------------------------------------------------------------- 数量
    FieldDef(
        "resource_count",
        "资源数量",
        "int",
        min_value=0,
        max_value=10**15,
        filterable=True,
        sortable=True,
        text_export=False,
        hint="本次涉及的资源数量",
    ),
    FieldDef(
        "returned_count",
        "退回数量",
        "int",
        min_value=0,
        max_value=10**15,
        filterable=True,
        sortable=True,
        text_export=False,
        hint="被退回的资源数量",
    ),
    # ---------------------------------------------------------------- 时间（只到日）
    FieldDef(
        "applied_at",
        "申请时间",
        "date",
        required=True,
        filterable=True,
        sortable=True,
        hint="按北京时间选择日期，**精确到日**（不记时分）",
    ),
    FieldDef(
        "authorized_at",
        "授权时间",
        "date",
        filterable=True,
        sortable=True,
        hint="按北京时间选择日期，**精确到日**；尚未授权可留空",
    ),
    # ---------------------------------------------------------------- 状态
    FieldDef(
        "status",
        "状态",
        "choice",
        choices=(("not_started", "未开始"), ("in_progress", "进行中"), ("completed", "已完成")),
        default="not_started",
        filterable=True,
        hint="未开始=尚未办理；进行中=已申请待授权/办理中；已完成=已授权或办结",
    ),
    # ---------------------------------------------------------------- 人员 / 备注
    FieldDef(
        "applicant",
        "申请人",
        "str",
        required=True,
        max_len=128,
        filterable=True,
        searchable=True,
        hint="提交申请的人员姓名",
    ),
    FieldDef(
        "reviewer",
        "审核人",
        "str",
        max_len=128,
        filterable=True,
        searchable=True,
        hint="审核本次申请的人员姓名",
    ),
    FieldDef("remark", "备注", "text", max_len=_LONG_TEXT_MAX_LEN, filterable=False, searchable=True),
    # ⚠️ 派生列：导出写 =HYPERLINK(...) 多行，导入时显式忽略
    FieldDef(
        "tasks",
        "关联任务名称",
        "multilink",
        required=False,
        importable=False,
        exportable=True,
        filterable=False,
        sortable=False,
        hint="挂接的运维任务；导出为超链接，**不参与导入**",
    ),
)

TIANSUAN_SPEC = LedgerSpec(
    code=TIANSUAN_TABLE,  # 表名 = spec.code = 导入 biz_type = 权限码前缀
    title="天算台账",
    model=TiansuanLedger,
    page_key="ledger.tiansuan",
    route_path="/ledger/tiansuan",
    icon="Tickets",
    sort=20,  # 「台账管理」分组内排序（下发台账 = 10）
    fields=TIANSUAN_FIELDS,
    default_sort="-applied_at",  # 默认按申请时间倒序
    task_link=TaskLinkSpec(
        table=TIANSUAN_LINK_TABLE,
        task_category_code=CODE_OPS_AUTH,  # 只允许挂「数据授权」类任务
        limit=TIANSUAN_TASK_LIMIT,
    ),
)


__all__ = [
    "TIANSUAN_FIELDS",
    "TIANSUAN_LINK_TABLE",
    "TIANSUAN_SPEC",
    "TIANSUAN_TABLE",
    "TIANSUAN_TASK_LIMIT",
    "TiansuanLedger",
    "TiansuanLedgerTask",
]
