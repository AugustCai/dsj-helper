"""0028：勘误台账（docs/23a §13 新增台账 SOP 2.0）+ 任务分类「数据勘误」

Revision ID: 0028_ledger_erratum
Revises: 0027_ledger_custom_fields
Create Date: 2026-12-17

## 本迁移做什么（全部幂等）

1. `ledger_erratum`（主表）
   - 业务列 14 个：地市名称 / 数据来源 / 勘误证件号码 / JS人员编号 / JS系统内姓名 / JS证件号码 /
     JZ人员编号 / JZ案件编号 / JZ系统内姓名 / JZ证件号码 /
     DZ人员编号 / DZ案件编号 / DZ系统内姓名 / DZ证件号码
   - 审计列 4 个：`created_by` / `created_at` / `updated_by` / `updated_at`（`id` 主键在 schema 中只读展示）
   - 索引：`city_name`、`erratum_cert_no`、`created_at`、`updated_at`
2. `ledger_erratum_task`（关联表，1 : N，只允许挂「数据勘误」`ops_errata` 分类任务）
   - `PRIMARY KEY (ledger_id, task_id)`；`idx_ledger_erratum_task_task` 反查任务；**不建物理外键**
3. `task_category`：补「数据勘误」分类（`task_type='ops'`、`code='ops_errata'`、`sort=8`），
   **若库里已存在同 code 或同名的运维分类则不新增**（幂等 / 尊重管理员已建数据）；
   新增后把 `ops_other` 的 sort 从 8 顺延到 9（仅当它仍 ≤ 8，不覆盖管理员自定义排序）。

不 import 应用代码：分类模板/变量在文件内是字面量快照，`tests/test_ledger_erratum.py` 会与
`app.modules.task.categories.BUILTIN_CATEGORY_BY_CODE["ops_errata"]` 比对防漂移。

downgrade：删关联表 → 删主表 → 删除「数据勘误」分类（仅未被任务引用时）。
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0028_ledger_erratum"
down_revision = "0027_ledger_custom_fields"
branch_labels = None
depends_on = None

MAIN_TABLE = "ledger_erratum"
LINK_TABLE = "ledger_erratum_task"
CATEGORY_TABLE = "task_category"
TASK_TABLE = "task"

IDX_CITY = "idx_ledger_erratum_city"
IDX_CERT = "idx_ledger_erratum_cert"
IDX_CREATED = "idx_ledger_erratum_created"
IDX_UPDATED = "idx_ledger_erratum_updated"
IDX_LINK_TASK = "idx_ledger_erratum_task_task"

# ---- 「数据勘误」任务分类快照（与 BUILTIN_CATEGORY_BY_CODE["ops_errata"] 逐字一致）
CODE_OPS_ERRATA = "ops_errata"
CATEGORY_NAME = "数据勘误"
CATEGORY_DESC = "数据勘误处理、证件信息更正"
CATEGORY_SORT = 8
OPS_OTHER_CODE = "ops_other"
OPS_OTHER_SORT_AFTER = 9
CATEGORY_TPL = """涉及地市：{{city_name}}
数据来源：{{data_source}}
勘误证件号码：{{cert_no}}
问题说明：（原数据 / 勘误后数据 / 影响范围）
备注："""
CATEGORY_VARS = [
    {"name": "city_name", "label": "地市名称", "type": "text", "required": True, "placeholder": "如：某某市"},
    {"name": "data_source", "label": "数据来源", "type": "text", "required": False},
    {"name": "cert_no", "label": "勘误证件号码", "type": "text", "required": False},
]


# ====================================================================== 通用小工具
def _offline() -> bool:
    try:
        from alembic import context

        return context.is_offline_mode()
    except Exception:  # noqa: BLE001
        return False


def _table_names(bind) -> set[str]:
    if _offline():
        return set()
    try:
        return set(sa_inspect(bind).get_table_names())
    except Exception:  # noqa: BLE001
        return set()


def _has_table(bind, table: str) -> bool:
    return table in _table_names(bind)


def _columns(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def _scalar(bind, sql: str, **params):
    return bind.execute(sa.text(sql), params).scalar()


def _exec(bind, sql: str, **params) -> None:
    op.execute(sa.text(sql).bindparams(**params))


def _insert(bind, table: str, fields: dict) -> None:
    cols = _columns(bind, table)
    usable = {k: v for k, v in fields.items() if k in cols}
    if not usable:
        return
    placeholders = ", ".join(f":{k}" for k in usable)
    _exec(bind, f"INSERT INTO {table} ({', '.join(usable)}) VALUES ({placeholders})", **usable)


def _pk_type(bind):
    """主键类型：MySQL BIGINT / SQLite INTEGER（SQLite 下 BIGINT 主键不会自增）。"""
    return sa.BigInteger().with_variant(sa.Integer, "sqlite")


# ====================================================================== 1) 主表
def _create_main_table(bind) -> None:
    if _has_table(bind, MAIN_TABLE):
        return
    op.create_table(
        MAIN_TABLE,
        sa.Column("id", _pk_type(bind), primary_key=True, autoincrement=True, comment="主键"),
        # ---- 业务列（顺序与 ERRATUM_SPEC.fields 保持一致，便于对照）----
        sa.Column("city_name", sa.String(255), nullable=True, comment="地市名称"),
        sa.Column("data_source", sa.String(255), nullable=True, comment="数据来源"),
        sa.Column("erratum_cert_no", sa.String(255), nullable=True, comment="勘误证件号码"),
        sa.Column("js_person_no", sa.String(255), nullable=True, comment="JS人员编号"),
        sa.Column("js_sys_name", sa.String(255), nullable=True, comment="JS系统内姓名"),
        sa.Column("js_cert_no", sa.String(255), nullable=True, comment="JS证件号码"),
        sa.Column("jz_person_no", sa.String(255), nullable=True, comment="JZ人员编号"),
        sa.Column("jz_case_no", sa.String(255), nullable=True, comment="JZ案件编号"),
        sa.Column("jz_sys_name", sa.String(255), nullable=True, comment="JZ系统内姓名"),
        sa.Column("jz_cert_no", sa.String(255), nullable=True, comment="JZ证件号码"),
        sa.Column("dz_person_no", sa.String(255), nullable=True, comment="DZ人员编号"),
        sa.Column("dz_case_no", sa.String(255), nullable=True, comment="DZ案件编号"),
        sa.Column("dz_sys_name", sa.String(255), nullable=True, comment="DZ系统内姓名"),
        sa.Column("dz_cert_no", sa.String(255), nullable=True, comment="DZ证件号码"),
        # ---- 审计列（LedgerBase；id / 创建时间 / 更新时间在前端只读展示）----
        sa.Column("created_by", sa.BigInteger(), nullable=True, comment="创建人"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
        sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后更新人"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="最后更新时间(UTC)"),
        comment="勘误台账",
    )
    op.create_index(IDX_CITY, MAIN_TABLE, ["city_name"])
    op.create_index(IDX_CERT, MAIN_TABLE, ["erratum_cert_no"])
    op.create_index(IDX_CREATED, MAIN_TABLE, ["created_at"])
    op.create_index(IDX_UPDATED, MAIN_TABLE, ["updated_at"])


# ====================================================================== 2) 关联表
def _create_link_table(bind) -> None:
    if _has_table(bind, LINK_TABLE):
        return
    op.create_table(
        LINK_TABLE,
        sa.Column("ledger_id", sa.BigInteger(), primary_key=True, autoincrement=False, comment="台账 id"),
        sa.Column("task_id", sa.BigInteger(), primary_key=True, autoincrement=False, comment="挂接的 task.id"),
        sa.Column("created_by", sa.BigInteger(), nullable=True, comment="挂接人"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="挂接时间(UTC)"),
        comment="勘误台账 ↔ 任务关联表（1:N，不分主次，不建物理外键）",
    )
    op.create_index(IDX_LINK_TASK, LINK_TABLE, ["task_id"])


# ====================================================================== 3) 任务分类「数据勘误」
def _ensure_category(bind) -> None:
    if not _has_table(bind, CATEGORY_TABLE):
        return
    # 幂等 + 尊重库内已有数据：同 code 或同名的运维分类已存在则不再新增
    exists = _scalar(
        bind,
        f"SELECT id FROM {CATEGORY_TABLE} WHERE task_type = 'ops' AND (code = :code OR name = :name) LIMIT 1",
        code=CODE_OPS_ERRATA,
        name=CATEGORY_NAME,
    )
    if exists:
        return
    _insert(
        bind,
        CATEGORY_TABLE,
        {
            "task_type": "ops",
            "code": CODE_OPS_ERRATA,
            "name": CATEGORY_NAME,
            "description": CATEGORY_DESC,
            "content_template": CATEGORY_TPL,
            "variables_json": json.dumps(CATEGORY_VARS, ensure_ascii=False),
            "is_system": 1,
            "enabled": 1,
            "sort": CATEGORY_SORT,
        },
    )
    # 若「其他工作」仍是默认 sort=8，顺延到 9，保证「数据勘误」排在它前面
    _exec(
        bind,
        f"UPDATE {CATEGORY_TABLE} SET sort = :after "
        f"WHERE task_type = 'ops' AND code = :code AND sort <= :cur",
        code=OPS_OTHER_CODE,
        after=OPS_OTHER_SORT_AFTER,
        cur=CATEGORY_SORT,
    )


# ====================================================================== upgrade
def upgrade() -> None:
    bind = op.get_bind()
    _create_main_table(bind)
    _create_link_table(bind)
    _ensure_category(bind)


# ====================================================================== downgrade
def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, LINK_TABLE):
        op.drop_table(LINK_TABLE)
    if _has_table(bind, MAIN_TABLE):
        op.drop_table(MAIN_TABLE)
    if _has_table(bind, CATEGORY_TABLE):
        # 仅在被任务引用前才删除该内置分类（有引用保留，避免破坏历史任务分类）
        referenced = False
        if _has_table(bind, TASK_TABLE) and "category_id" in _columns(bind, TASK_TABLE):
            referenced = bool(
                _scalar(
                    bind,
                    f"SELECT COUNT(*) FROM {TASK_TABLE} t JOIN {CATEGORY_TABLE} c ON c.id = t.category_id "
                    "WHERE c.task_type = 'ops' AND c.code = :code",
                    code=CODE_OPS_ERRATA,
                )
            )
        if not referenced:
            _exec(
                bind,
                f"DELETE FROM {CATEGORY_TABLE} WHERE task_type = 'ops' AND code = :code",
                code=CODE_OPS_ERRATA,
            )
            _exec(
                bind,
                f"UPDATE {CATEGORY_TABLE} SET sort = :prev WHERE task_type = 'ops' AND code = :code AND sort = :cur",
                code=OPS_OTHER_CODE,
                prev=CATEGORY_SORT,
                cur=OPS_OTHER_SORT_AFTER,
            )
