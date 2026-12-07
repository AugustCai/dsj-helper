"""0004：`ai_call_log` 补齐调用详情字段（温度 / 提示词 / 响应 / token 估算 / 发起人名称）

Revision ID: 0004_ai_call_log_detail
Revises: 0003_ds_readonly
Create Date: 2026-12-07

背景：前端「AI 配置 → 调用日志 → AI 调用详情」的提示词、响应、场景耗时全是空数据：

- 后端 `ai_call_log` 从来没存过 prompt/response（前端去读 `logDetail.prompt` 自然只有 `-`）；
- token 用量写死 0（网关没返回 usage 时无从得知，也没做估算）;
- 列表里「用户」列为空（只存了 `user_id`，前端读的是 `user_name`），「场景」列读的是 `scene`，
  而后端字段叫 `biz_type`；
- 温度从未落库，改了也不知道到底用没用上。

变更（**只增列**，全部可空/带默认值，向后兼容）：
- `temperature` FLOAT NULL —— 本次调用实际使用的温度
- `max_tokens` INT NULL —— 本次调用的最大输出 tokens
- `prompt` MEDIUMTEXT NULL —— 提示词快照（截断 20000 字符）
- `response` MEDIUMTEXT NULL —— 响应快照（截断 12000 字符）
- `tokens_estimated` BOOLEAN NOT NULL DEFAULT 0 —— token 是否为估算值
- `user_name` VARCHAR(64) NULL —— 发起人名称（冗余，删人不丢审计）

另把 `biz_type` 从 VARCHAR(24) 放宽到 VARCHAR(32)；`model` 从 64 放宽到 128；
`provider` 默认值由 `openai_compat` 改为 `openai`（历史值读取时由 `normalize_provider` 归一）。

`0001` 用模型 metadata `create(checkfirst=True)` 建表，新装库会自动带上这些列；本迁移只服务已存在的库。
"""
from sqlalchemy import Boolean, Column, Float, Integer, String, Text

from alembic import op

revision = "0004_ai_call_log_detail"
down_revision = "0003_ds_readonly"
branch_labels = None
depends_on = None

TABLE = "ai_call_log"

# (列名, 类型, 是否允许为空)
NEW_COLUMNS = [
    ("temperature", Float(), True),
    ("max_tokens", Integer(), True),
    ("prompt", Text(), True),
    ("response", Text(), True),
    ("user_name", String(64), True),
]


def _columns(bind) -> set[str]:
    from sqlalchemy import inspect as sa_inspect

    return {c["name"] for c in sa_inspect(bind).get_columns(TABLE)}


def _has_table(bind) -> bool:
    from sqlalchemy import inspect as sa_inspect

    return TABLE in sa_inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        return
    existing = _columns(bind)
    for name, type_, nullable in NEW_COLUMNS:
        if name in existing:
            continue
        op.add_column(TABLE, Column(name, type_, nullable=nullable))
    if "tokens_estimated" not in existing:
        op.add_column(TABLE, Column("tokens_estimated", Boolean(), nullable=False, server_default="0"))
    # 放宽长度（MySQL 允许 VARCHAR 增长；SQLite 本身不校验长度）
    if bind.dialect.name != "sqlite":
        with op.batch_alter_table(TABLE) as batch:  # pragma: no cover - 仅 MySQL 生效
            batch.alter_column("biz_type", type_=String(32), existing_type=String(24), nullable=False)
            batch.alter_column("model", type_=String(128), existing_type=String(64), nullable=True)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        return
    existing = _columns(bind)
    for name in [c[0] for c in NEW_COLUMNS] + ["tokens_estimated"]:
        if name in existing:
            op.drop_column(TABLE, name)
    if bind.dialect.name != "sqlite":  # pragma: no cover
        with op.batch_alter_table(TABLE) as batch:
            batch.alter_column("biz_type", type_=String(24), existing_type=String(32), nullable=False)
            batch.alter_column("model", type_=String(64), existing_type=String(128), nullable=True)
