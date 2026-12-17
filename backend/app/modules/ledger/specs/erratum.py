"""勘误台账 spec + model + 关联表（docs/23a §13 新增台账 SOP 2.0 / 业务需求 2026-12-17）。

业务字段（用户给定 17 项，顺序即列表/导出列顺序）：
Id（自动生成、导入不填）/ 地市名称 / 数据来源 / 勘误证件号码 /
JS人员编号 / JS系统内姓名 / JS证件号码 /
JZ人员编号 / JZ案件编号 / JZ系统内姓名 / JZ证件号码 /
DZ人员编号 / DZ案件编号 / DZ系统内姓名 / DZ证件号码 /
创建时间 / 更新时间；另挂派生列「关联任务名称」（导出 HYPERLINK，不参与导入）。

- `id` / `created_at` / `updated_at` 是**只读列**（`FieldDef.readonly=True`）：可展示、导出、排序、
  筛选，但不进写接口 schema / 表单 / 导入模板（值由数据库 / 框架自动维护）；
- 业务字段全部 `str`，均可筛选、排序、参与关键词搜索；未指定必填 → 默认全部非必填；
- 一条台账可挂 **0..N** 个「数据勘误」（`ops_errata`）分类的运维任务，**上限 10**、**不分主次**；
- 关联表与主表**放在同一模块**（框架按 `spec.task_link.table` 在本模块里找对应 ORM 类）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.ledger.models_base import LedgerBase
from app.modules.ledger.spec import FieldDef, LedgerSpec, TaskLinkSpec
from app.modules.task.categories import CODE_OPS_ERRATA

#: 主表 / 关联表名
ERRATUM_TABLE = "ledger_erratum"
ERRATUM_LINK_TABLE = "ledger_erratum_task"

#: 单条台账最多挂几个任务（与下发/天算台账同口径 = 10；属于 spec 不属于全局常量）
ERRATUM_TASK_LIMIT = 10

#: 业务文本列长度上限（统一 255，避免证件号/案件号被过短列宽误截断）
_STR_MAX_LEN = 255
#: 长文本列：人员编号 / 案件编号 5 列（JS/JZ/DZ 人员编号 + JZ/DZ 案件编号）
#: 实际数据存在 1800+ 字符（多值拼接），列类型 TEXT（迁移 0029 改 JZ案件编号，0030 改其余 4 列）；
#: 应用层上限按 utf8mb4 下 TEXT 64KB 保守换算 16000 字符，与数据库类型对齐
_LONG_TEXT_MAX_LEN = 16000


class ErratumLedger(LedgerBase):
    """勘误台账主表：**只声明业务列**（id + 4 个审计列来自 `LedgerBase`）。"""

    __tablename__ = ERRATUM_TABLE
    __table_args__ = (
        Index("idx_ledger_erratum_city", "city_name"),
        Index("idx_ledger_erratum_cert", "erratum_cert_no"),
        Index("idx_ledger_erratum_created", "created_at"),
        Index("idx_ledger_erratum_updated", "updated_at"),
    )

    #: 地市名称
    city_name: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    #: 数据来源
    data_source: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    #: 勘误证件号码
    erratum_cert_no: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    #: JS 人员编号（TEXT）/ 系统内姓名 / 证件号码
    js_person_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    js_sys_name: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    js_cert_no: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    #: JZ 人员编号 / 案件编号（TEXT）/ 系统内姓名 / 证件号码
    jz_person_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    jz_case_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    jz_sys_name: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    jz_cert_no: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    #: DZ 人员编号 / 案件编号（TEXT）/ 系统内姓名 / 证件号码
    dz_person_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    dz_case_no: Mapped[str | None] = mapped_column(Text, nullable=True)
    dz_sys_name: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)
    dz_cert_no: Mapped[str | None] = mapped_column(String(_STR_MAX_LEN), nullable=True)


class ErratumLedgerTask(Base):
    """勘误台账 ↔ 任务 关联表（1 : N；**复合主键，无 id 列**；不建物理外键）。

    列名严格遵循 `models_base.LedgerTaskLinkMixin` 的约定：
    `ledger_id` / `task_id` / `created_by` / `created_at`。
    """

    __tablename__ = ERRATUM_LINK_TABLE
    __table_args__ = (
        Index("idx_ledger_erratum_task_task", "task_id"),  # 反查「这个任务挂在哪些台账」
    )

    ledger_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    task_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc)


def _code_field(key: str, label: str, *, max_len: int = _STR_MAX_LEN) -> FieldDef:
    """业务文本列（str）：可筛选/排序/搜索，默认非必填（用户未指定必填）。"""
    return FieldDef(
        key,
        label,
        "str",
        max_len=max_len,
        filterable=True,
        sortable=True,
        searchable=True,
    )


ERRATUM_FIELDS = (
    # ---------------------------------------------------------------- 只读列（自动维护）
    FieldDef(
        "id",
        "Id",
        "int",
        readonly=True,
        importable=False,
        exportable=True,
        filterable=False,
        sortable=True,
        searchable=False,
        hint="系统自动生成的主键，导入时不填",
    ),
    # ---------------------------------------------------------------- 业务字段
    _code_field("city_name", "地市名称"),
    _code_field("data_source", "数据来源"),
    _code_field("erratum_cert_no", "勘误证件号码"),
    _code_field("js_person_no", "JS人员编号", max_len=_LONG_TEXT_MAX_LEN),
    _code_field("js_sys_name", "JS系统内姓名"),
    _code_field("js_cert_no", "JS证件号码"),
    _code_field("jz_person_no", "JZ人员编号", max_len=_LONG_TEXT_MAX_LEN),
    _code_field("jz_case_no", "JZ案件编号", max_len=_LONG_TEXT_MAX_LEN),
    _code_field("jz_sys_name", "JZ系统内姓名"),
    _code_field("jz_cert_no", "JZ证件号码"),
    _code_field("dz_person_no", "DZ人员编号", max_len=_LONG_TEXT_MAX_LEN),
    _code_field("dz_case_no", "DZ案件编号", max_len=_LONG_TEXT_MAX_LEN),
    _code_field("dz_sys_name", "DZ系统内姓名"),
    _code_field("dz_cert_no", "DZ证件号码"),
    # ---------------------------------------------------------------- 只读时间列（自动维护）
    FieldDef(
        "created_at",
        "创建时间",
        "datetime",
        readonly=True,
        importable=False,
        exportable=True,
        filterable=True,
        sortable=True,
        searchable=False,
        hint="系统自动记录的创建时间（北京时间展示），导入时不填",
    ),
    FieldDef(
        "updated_at",
        "更新时间",
        "datetime",
        readonly=True,
        importable=False,
        exportable=True,
        filterable=True,
        sortable=True,
        searchable=False,
        hint="系统自动记录的最后更新时间（北京时间展示），导入时不填",
    ),
    # ---------------------------------------------------------------- 派生列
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

ERRATUM_SPEC = LedgerSpec(
    code=ERRATUM_TABLE,  # 表名 = spec.code = 导入 biz_type = 权限码前缀
    title="勘误台账",
    model=ErratumLedger,
    page_key="ledger.erratum",
    route_path="/ledger/erratum",
    icon="EditPen",
    sort=30,  # 「台账管理」分组内排序（下发台账 = 10，天算台账 = 20）
    fields=ERRATUM_FIELDS,
    default_sort="-created_at",  # 默认按创建时间倒序
    task_link=TaskLinkSpec(
        table=ERRATUM_LINK_TABLE,
        task_category_code=CODE_OPS_ERRATA,  # 只允许挂「数据勘误」类任务
        limit=ERRATUM_TASK_LIMIT,
    ),
)


__all__ = [
    "ERRATUM_FIELDS",
    "ERRATUM_LINK_TABLE",
    "ERRATUM_SPEC",
    "ERRATUM_TABLE",
    "ERRATUM_TASK_LIMIT",
    "ErratumLedger",
    "ErratumLedgerTask",
]
