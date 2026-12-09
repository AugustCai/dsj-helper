"""0012：专项中心（专项本体改造 + 成员状态机 + 任务挂期）

Revision ID: 0012_project_center
Revises: 0011_task_pin_batch
Create Date: 2026-12-09

背景：docs/20 §3.1 / §3.10 / §3.11。专项从"资源分组"升级为团队协作空间，本期只做**专项本体**
（归档 / 期限 / 成员状态机 / 拉人），文档库与分期里程碑的表由同伴的迁移片段负责
（`0012a_project_docs.py` / `0012b_project_phase.py`），**本文件不建任何文档/期表**。

变更（**只增列，不删不改**；可重复执行，downgrade 只删自己加的东西）：

`project`（docs/20 §3.1）
- `duration_type` VARCHAR(16) NOT NULL DEFAULT 'ongoing' —— ongoing 长期 / fixed 有期限
- `archived_at` DATETIME NULL / `archived_by` BIGINT NULL / `archive_note` VARCHAR(255) NULL —— 归档留痕
- `leader_policy` VARCHAR(16) NOT NULL DEFAULT 'supervise' —— supervise 只读监督 / assist 可传文档
- `member_invite` INT NOT NULL DEFAULT 1 —— 成员能否拉人（0/1）

`project_member`（docs/20 §3.10）
- `status` VARCHAR(16) NOT NULL DEFAULT 'active' —— active/pending/left（left 为软移出，不删行）
- `invited_by` BIGINT NULL / `left_at` DATETIME NULL / `note` VARCHAR(128) NULL
- 索引 `idx_pm_status (project_id, status)`（可见性过滤按 status 查，见 service.visible_filter）
- 老数据回填：`status='active'`（server_default 在加列时已生效，ADD COLUMN NOT NULL DEFAULT 会
  把**已有行**也填成默认值，MySQL 8 与 SQLite 行为一致；再显式 UPDATE 一次做兜底）

`task`（docs/20 §3.11）
- `task_phase_id` BIGINT NULL + 索引 `idx_task_phase` —— 任务归属的期（里程碑）
  **只加列不建外键**（与本项目其它表一致：`task.project_id` 也没有 FK）

回填口径（`duration_type`）：
`CASE WHEN end_at IS NULL THEN 'ongoing' ELSE 'fixed' END` —— 有结束日期的老专项视为有期限，
没有的视为长期。**不会**把已有专项误判成 expired：expired 是读取时按日期派生的，
本迁移**不写** `project.status`。

⚠️ 踩坑点：
1. 先查列是否存在再 `add_column`（`0011` 同风格）。MySQL 的 `ALTER TABLE ADD COLUMN` 不支持
   `IF NOT EXISTS`，重复执行会直接报 Duplicate column；SQLite 更是在一条 ALTER 里只能加一列。
2. **不要**在 `downgrade()` 里回滚 `project.status` 的取值——旧代码只认 active/archived，
   回滚前把 expired 统一写回 active，避免旧代码把 expired 当成"未知状态"（老列表按 status 过滤会漏）。
3. `project.status` 列本身**不扩**（仍是 VARCHAR(16)），`expired` 长度 7 放得下。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, DateTime, Integer, String, inspect as sa_inspect, text

from alembic import op

revision = "0012_project_center"
down_revision = "0011_task_pin_batch"
branch_labels = None
depends_on = None

PROJECT_TABLE = "project"
MEMBER_TABLE = "project_member"
TASK_TABLE = "task"
MEMBER_STATUS_INDEX = "idx_pm_status"
TASK_PHASE_INDEX = "idx_task_phase"

# (列名, Column 定义) —— 顺序即加列顺序，便于阅读与回滚
_PROJECT_COLUMNS: list[tuple[str, Column]] = [
    ("duration_type", Column("duration_type", String(16), nullable=False, server_default="ongoing", comment="ongoing 长期 / fixed 有期限")),
    ("archived_at", Column("archived_at", DateTime(), nullable=True, comment="归档时间(UTC)")),
    ("archived_by", Column("archived_by", BigInteger(), nullable=True, comment="归档人")),
    ("archive_note", Column("archive_note", String(255), nullable=True, comment="归档原因（组长归档必填）")),
    ("leader_policy", Column("leader_policy", String(16), nullable=False, server_default="supervise", comment="组长策略 supervise/assist")),
    ("member_invite", Column("member_invite", Integer(), nullable=False, server_default="1", comment="成员是否可拉人：1 可 0 不可")),
]

_MEMBER_COLUMNS: list[tuple[str, Column]] = [
    ("status", Column("status", String(16), nullable=False, server_default="active", comment="active/pending/left")),
    ("invited_by", Column("invited_by", BigInteger(), nullable=True, comment="邀请人")),
    ("left_at", Column("left_at", DateTime(), nullable=True, comment="退出/移出时间(UTC)，不删行")),
    ("note", Column("note", String(128), nullable=True, comment="负责人备注")),
]


def _has_table(bind, table: str) -> bool:
    return table in set(sa_inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def _indexes(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {i["name"] for i in sa_inspect(bind).get_indexes(table)}


def _add_missing(bind, table: str, columns: list[tuple[str, Column]]) -> None:
    existing = _columns(bind, table)
    if not existing:  # 表不存在（全新库由 0001 用 metadata 建表，已带新列）→ 跳过
        return
    for name, column in columns:
        if name not in existing:
            op.add_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()

    # ---------------------------------------------------------------- project
    _add_missing(bind, PROJECT_TABLE, _PROJECT_COLUMNS)
    if "duration_type" in _columns(bind, PROJECT_TABLE):
        # 回填：`fixed ⇔ end_at 非空` 是业务口径（有期限必有结束日），而刚加列时
        # 所有行都被 server_default 填成 'ongoing'，会让"有结束日期的老专项"显示成长期，
        # 到期也永远不会触发。所以**每次执行都按 end_at 重算一次**——这本身是幂等的。
        # ⚠️ 不要为了"保护人工修改"而加 `WHERE duration_type='ongoing'`：升级窗口内管理员
        #    根本看不到新列（前端还没上线），这类"保护"只会让回填漏行；人工修改发生在上线之后，
        #    那时不会再跑这条迁移。
        op.execute(
            text(
                f"UPDATE {PROJECT_TABLE} SET duration_type = "
                f"CASE WHEN end_at IS NULL THEN 'ongoing' ELSE 'fixed' END"
            )
        )

    # ---------------------------------------------------------------- project_member
    _add_missing(bind, MEMBER_TABLE, _MEMBER_COLUMNS)
    if "status" in _columns(bind, MEMBER_TABLE):
        op.execute(text(f"UPDATE {MEMBER_TABLE} SET status = 'active' WHERE status IS NULL OR status = ''"))
    if MEMBER_TABLE in sa_inspect(bind).get_table_names() and MEMBER_STATUS_INDEX not in _indexes(bind, MEMBER_TABLE):
        op.create_index(MEMBER_STATUS_INDEX, MEMBER_TABLE, ["project_id", "status"])

    # ---------------------------------------------------------------- task.task_phase_id
    _add_missing(bind, TASK_TABLE, [("task_phase_id", Column("task_phase_id", BigInteger(), nullable=True, comment="所属期（里程碑）id"))])
    if TASK_TABLE in sa_inspect(bind).get_table_names() and TASK_PHASE_INDEX not in _indexes(bind, TASK_TABLE):
        op.create_index(TASK_PHASE_INDEX, TASK_TABLE, ["task_phase_id"])


def downgrade() -> None:
    """只删本迁移加的东西。**不回滚业务数据语义**（归档留痕等），也不删同伴的表。

    - `project.status` 里派生的 `expired` 统一收回 `active`：旧代码只认 active/archived，
      留着 expired 会让老列表/老筛选把专项当成"未知状态"而漏掉。
    - `duration_type` 等列删除后，老代码回到"end_at 决定一切"的行为，无需回填。
    """
    bind = op.get_bind()

    task_cols = _columns(bind, TASK_TABLE)
    if TASK_PHASE_INDEX in _indexes(bind, TASK_TABLE):
        op.drop_index(TASK_PHASE_INDEX, table_name=TASK_TABLE)
    if "task_phase_id" in task_cols:
        op.drop_column(TASK_TABLE, "task_phase_id")

    member_cols = _columns(bind, MEMBER_TABLE)
    if MEMBER_STATUS_INDEX in _indexes(bind, MEMBER_TABLE):
        op.drop_index(MEMBER_STATUS_INDEX, table_name=MEMBER_TABLE)
    for name in ("note", "left_at", "invited_by", "status"):
        if name in member_cols:
            op.drop_column(MEMBER_TABLE, name)

    project_cols = _columns(bind, PROJECT_TABLE)
    if "status" in project_cols:
        op.execute(text(f"UPDATE {PROJECT_TABLE} SET status = 'active' WHERE status = 'expired'"))
    for name in ("member_invite", "leader_policy", "archive_note", "archived_by", "archived_at", "duration_type"):
        if name in project_cols:
            op.drop_column(PROJECT_TABLE, name)
