"""0014：专项任务流程与运维任务统一（v1.17）

Revision ID: 0014_unify_task_flow
Revises: 0013_task_category
Create Date: 2026-12-10

## 背景

历史上两类任务**共用同一张 `task` 表**（同一个 `Task` 模型），但流程口径不同：

| | ops（运维任务） | project（专项任务） |
|---|---|---|
| 状态机 | 7 态闭环 `pending_receive→received→assigned→processing→resolved→closed` | 旧 6 态 `draft/open/in_progress/pending/resolved/closed` |
| 详情页 | 结构化：问题描述 + 处理记录 + 实施步骤 | Markdown 正文 + 编辑锁 + 版本记录 |
| 实施步骤 / AI 评审 / 问题描述编辑 | 支持 | **不支持**（后端 `NOT_OPS_TASK` 显式拒绝） |

产品口径调整（v1.17）：**两类任务流程完全一致**，`task_type` 只保留「语义归属」含义
（是否算专项、走哪个分类模板），不再影响流程。专项任务详情页改为与运维任务一致，
额外显示「归属专项」。

## 本迁移做什么

**只迁移存量数据，不改表结构**（字段本来就共用），因此风险很低：

1. `project` 任务的旧 6 态 → 7 态（映射规则与 `0005` 迁移 ops 时**完全一致**）：
   - `open` → `pending_receive`
   - `in_progress` / `pending` → `processing`
   - `draft` → `pending_receive`（新流程无草稿态；历史 `draft` 视为"待接单"更贴近语义）
   - `resolved` / `closed` 保持不变（两者在 7 态里同名同义）
2. 尽量补全专项任务的处理人链路字段，**取不到就留空、不伪造**（与 `0005` 同口径）：
   - `received_by`：优先 `created_by`（"谁创建谁负责" D5），其次 `owner_id`
   - `assignee_id = owner_id`、`assigned_at = updated_at`（历史上 `owner_id` 即主责）
   - `reporter_name` 为空时填 `owner` 的展示名（**仅当能解析到用户**，否则保持空串）

## 幂等性

每一步都只作用于「仍处于旧状态」或「字段仍为空」的行，重复执行不会重复改写。

## downgrade

把本迁移映射过的状态**反向**映射回旧 6 态（`pending_receive→open`、`processing→in_progress`），
让降级后的前端仍能渲染。注意：降级**不会**回滚 `received_by/assignee_id` 等回填（这些列在 0005 已存在，
留着无害），也不会撤销"流程统一"这一口径变更（那是代码行为，不在数据结构里）。
"""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0014_unify_task_flow"
down_revision = "0013_task_category"
branch_labels = None
depends_on = None

TASK_TABLE = "task"
TASK_TYPE_PROJECT = "project"

# 旧 6 态 → 新 7 态（与 0005 迁移 ops 时同一套规则）
STATUS_MAP_FORWARD = {
    "draft": "pending_receive",
    "open": "pending_receive",
    "in_progress": "processing",
    "pending": "processing",
}

# 反向映射（downgrade 用）：7 态新状态 → 旧 6 态
STATUS_MAP_BACKWARD = {
    "pending_receive": "open",
    "received": "open",
    "assigned": "in_progress",
    "processing": "in_progress",
}


def _bind():
    return op.get_bind()


def upgrade() -> None:
    bind = _bind()

    # ---- 1. 状态映射（只动 project 任务，且只动仍是旧状态的行）----
    for old, new in STATUS_MAP_FORWARD.items():
        bind.execute(
            text(
                f"UPDATE {TASK_TABLE} SET status = :new "
                "WHERE task_type = :tt AND status = :old"
            ),
            {"new": new, "old": old, "tt": TASK_TYPE_PROJECT},
        )

    # ---- 2. 处理人链路回填（只填空值，不覆盖已有数据）----
    # received_by：优先 created_by（D5「谁创建谁负责」），其次 owner_id
    bind.execute(
        text(
            f"UPDATE {TASK_TABLE} SET received_by = COALESCE(created_by, owner_id) "
            "WHERE task_type = :tt AND received_by IS NULL "
            "AND COALESCE(created_by, owner_id) IS NOT NULL"
        ),
        {"tt": TASK_TYPE_PROJECT},
    )

    # received_at：用 created_at 近似（真实接收时间历史上未记录，这里只为让"已接收"有据可依）
    bind.execute(
        text(
            f"UPDATE {TASK_TABLE} SET received_at = created_at "
            "WHERE task_type = :tt AND received_at IS NULL AND received_by IS NOT NULL"
        ),
        {"tt": TASK_TYPE_PROJECT},
    )

    # assignee_id / assigned_at：历史 owner_id 即主责处理人
    bind.execute(
        text(
            f"UPDATE {TASK_TABLE} SET assignee_id = owner_id, assigned_at = updated_at "
            "WHERE task_type = :tt AND assignee_id IS NULL AND owner_id IS NOT NULL"
        ),
        {"tt": TASK_TYPE_PROJECT},
    )

    # reporter_name 为空串（列 NOT NULL）时，用 owner 的展示名兜底；
    # 解析不到用户就保持空串——**不伪造**（与 0005 同口径）
    try:
        bind.execute(
            text(
                f"UPDATE {TASK_TABLE} t SET t.reporter_name = ("
                "  SELECT u.display_name FROM sys_user u WHERE u.id = t.owner_id"
                ") WHERE t.task_type = :tt AND (t.reporter_name IS NULL OR t.reporter_name = '') "
                "AND t.owner_id IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM sys_user u2 WHERE u2.id = t.owner_id "
                "            AND u2.display_name IS NOT NULL AND u2.display_name <> '')"
            ),
            {"tt": TASK_TYPE_PROJECT},
        )
    except Exception:  # noqa: BLE001 - 表结构差异（如 sys_user 列名变化）不应阻断迁移
        pass


def downgrade() -> None:
    bind = _bind()
    # 反向映射状态，让降级后的旧前端仍能渲染
    for new, old in STATUS_MAP_BACKWARD.items():
        bind.execute(
            text(
                f"UPDATE {TASK_TABLE} SET status = :old "
                "WHERE task_type = :tt AND status = :new"
            ),
            {"new": new, "old": old, "tt": TASK_TYPE_PROJECT},
        )
