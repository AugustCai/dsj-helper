"""0018：运行日志表 sys_log（docs/25 P3）

Revision ID: 0018_sys_log
Revises: 0017_weekly_report
Create Date: 2026-12-12

> **为什么是 0018 而不是 0017（踩过的坑，必读）**：
> 本迁移最初编号 `0017_sys_log`、`down_revision="0016_task_stop_suspend"`；
> 与此同时 `report-center-weekly-redesign` 分支的 `0017_weekly_report` **也**挂在 `0016` 下。
> 两条线各自把 0017 应用到开发库 `dsj_helper` 后，`alembic_version = 0017_weekly_report`，
> 而本分支的 versions 目录里没有那个文件 → `alembic` 直接报
> `Can't locate revision identified by '0017_weekly_report'`，**整条迁移链不可用**。
> 现在改为接在 `0017_weekly_report` 之后，两条线可同时存在（`0017_weekly_report.py`
> 在合并前以副本形式放在本分支 versions 目录，只为让链路可解析）。
> **新增迁移时务必先 `alembic heads` 确认当前 head，不要按"下一个数字"硬猜。**

背景（docs/25）：正式环境排查问题困难——日志只写容器 stdout，应用自己回读不了；
且未捕获异常（500）连 trace_id 都不返回，用户报错时无法定位。

本迁移只建**一张新表**，不改任何既有表（零回归风险）。

设计要点：
- 只存 **WARNING 及以上**（INFO 量极大，不压库）；
- `trace_id` 是主检索键；**NULL 表示非请求来源**（worker / 定时任务，它们没有 HTTP 中间件）；
- `message` / `exc_text` 在**写入前已脱敏**（`core/log_db` 负责），DB 里不应出现明文密钥；
- 保留 7 天，由 worker 的 retention 清理（与 audit_log 同一机制）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_sys_log"
down_revision = "0017_weekly_report"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sys_log",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False, comment="主键"),
        sa.Column("trace_id", sa.String(32), nullable=True, comment="请求链路 id；worker 为空"),
        sa.Column("level", sa.String(16), nullable=False, comment="WARNING/ERROR/CRITICAL"),
        sa.Column("logger", sa.String(128), nullable=False, comment="模块名"),
        sa.Column("message", sa.Text(), nullable=False, comment="消息（已脱敏）"),
        sa.Column("exc_text", sa.Text(), nullable=True, comment="异常堆栈（已脱敏）"),
        sa.Column("path", sa.String(255), nullable=True, comment="请求路径"),
        sa.Column("method", sa.String(8), nullable=True, comment="HTTP 方法"),
        sa.Column("status_code", sa.Integer(), nullable=True, comment="HTTP 状态码"),
        sa.Column("duration_ms", sa.Integer(), nullable=True, comment="请求耗时(ms)"),
        sa.Column("user_id", sa.BigInteger(), nullable=True, comment="触发用户"),
        sa.Column("created_at", sa.DateTime(), nullable=False, comment="发生时间(UTC)"),
        sa.PrimaryKeyConstraint("id"),
    )
    # 索引与模型 __table_args__ 保持一致（trace 检索 / 时间区间 / 级别+时间）
    op.create_index("idx_sys_log_trace", "sys_log", ["trace_id"])
    op.create_index("idx_sys_log_created", "sys_log", ["created_at"])
    op.create_index("idx_sys_log_level_created", "sys_log", ["level", "created_at"])


def downgrade() -> None:
    op.drop_index("idx_sys_log_level_created", table_name="sys_log")
    op.drop_index("idx_sys_log_created", table_name="sys_log")
    op.drop_index("idx_sys_log_trace", table_name="sys_log")
    op.drop_table("sys_log")
