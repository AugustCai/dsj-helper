"""0017：报告中心改版 —— 个人周报（docs/25）

Revision ID: 0017_weekly_report
Revises: 0016_task_stop_suspend
Create Date: 2026-12-12

> **revision 号说明**：接在 `0016_task_stop_suspend`（第 13 轮，停止/挂起/附件化）之后，
> 与方案 §11 Q9 一致；本迁移对该分支的 `task.stop_reason` 列做**软依赖**（`getattr` 取值，
> 见 `report/item_service._outcome_of`），因此即便 0016 未执行也不会报错。

## 背景

docs/25 把「报告中心」从「周报 + 月报 / 个人·团队·专项·全体 / 同步生成」改造为
**「每个运维人员 × 每周一份」的异步排队周报**，正文由管理员可维护的模板渲染，
AI 只写「本周工作总结」一段。

## 本迁移做什么

1. **`report` 加列**（v1 → v2）：
   - 归属：`user_id`
   - 正文：`period_label` / `content_edited_md` / `next_plan` / `pain_points` / `missing_sections` / `done_count`
   - 队列：`queue_status` / `stage` / `job_id` / `attempt` / `regen_count` / `rerun_requested` /
     `worker_id` / `queued_at` / `started_at` / `finished_at` / `duration_ms`
   - 出错：`error_code` / `error_msg`
   - AI/模板快照：`ai_status` / `ai_model` / `ai_degraded` / `template_id` / `template_version` / `prompt_snapshot`
   - 编辑留痕：`edited_by` / `edited_at` / `edit_count`
2. **存量数据处理**（§4.4）：
   - 月报（`report_type='monthly'`）、团队/专项/全体（`scope_type<>'user'`）、`period_start` 为空的行
     → `status='archived'`、`user_id=NULL`（**只读保留，不删数据**）；
   - 个人周报 → `user_id = scope_id`；`generating → running`、`draft → queued`、
     其他成功态 → `queue_status='success'`、`stage='done'`。
3. **唯一键替换**：删 v1 的 `uk_report_period_scope(report_type, period_start, scope_type, scope_id)`，
   建 `uk_report_user_week(report_type, period_start, user_id)`。
   MySQL 下 `user_id IS NULL` 的行**不参与唯一约束冲突**（多条 NULL 互不相等），
   所以所有 `archived` 副本可以安全并存。
4. **新建 4 张表**：`report_item` / `report_job` / `report_template` / `report_version`
   + 各自索引。
5. **出厂模板种子**：`report_template(weekly_personal, version=1)`，
   按用户 2026-12-12 给定的 5 章节模板写入（正文 / 提示词 / 变量白名单）。
6. **生成设置不预写**：`report.schedule.*` 由代码默认值兜底（`report/config_service.load_schedule`），
   管理员改过后不会被种子覆盖。

## 幂等性

先判列/表/索引是否存在再操作（与 `0013` / `0015` 同口径），重复执行不报错。

## downgrade

删 4 张新表 → 删 v2 列 → 恢复 v1 唯一键。**不还原 archived 状态**（数据已按新口径落库，
回滚只保证结构可回退，业务数据语义以备份为准）。
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0017_weekly_report"
down_revision = "0016_task_stop_suspend"
branch_labels = None
depends_on = None

REPORT = "report"
ITEM = "report_item"
JOB = "report_job"
TEMPLATE = "report_template"
VERSION = "report_version"

UK_V1 = "uk_report_period_scope"
UK_V2 = "uk_report_user_week"
IDX_USER_PERIOD = "idx_report_user_period"
IDX_QUEUE = "idx_report_queue"
IDX_JOB = "idx_report_job"

# 新增列：(列名, 类型, 注释, 是否带 server_default)  —— 顺序与 models.py 保持一致
_NEW_COLUMNS: list[tuple[str, sa.types.TypeEngine, str]] = [
    ("user_id", sa.BigInteger(), "报告归属人（v2 核心列；archived 副本为 NULL）"),
    ("period_label", sa.String(64), "「十二月第二周」快照"),
    ("content_edited_md", sa.Text(), "人工编辑版；非空时优先展示，重生成不覆盖"),
    ("next_plan", sa.Text(), "下周工作计划"),
    ("pain_points", sa.Text(), "本周难题与痛点"),
    ("missing_sections", sa.JSON(), "必填章节(*)未填清单"),
    ("queue_status", sa.String(16), "queued/running/success/failed/cancelled"),
    ("stage", sa.String(24), "waiting/collecting/ai_generating/rendering/done"),
    ("job_id", sa.BigInteger(), "所属批次"),
    ("worker_id", sa.String(64), "认领的 worker 实例"),
    ("queued_at", sa.DateTime(), "入队时间(UTC)"),
    ("started_at", sa.DateTime(), "开始生成(UTC)"),
    ("finished_at", sa.DateTime(), "生成结束(UTC)"),
    ("error_code", sa.String(32), "失败原因码"),
    ("error_msg", sa.String(2000), "失败原因"),
    ("ai_status", sa.String(16), "success/degraded/failed/skipped"),
    ("ai_model", sa.String(128), "实际使用的模型"),
    ("template_id", sa.BigInteger(), "生成时的模板 id"),
    ("template_version", sa.Integer(), "生成时的模板版本"),
    ("prompt_snapshot", sa.JSON(), "实际下发的提示词快照"),
    ("edited_by", sa.BigInteger(), "最后编辑人"),
    ("edited_at", sa.DateTime(), "最后编辑时间(UTC)"),
]

# NOT NULL + 默认值的列单独处理（老行需要回填）
_NEW_COLUMNS_NOT_NULL: list[tuple[str, sa.types.TypeEngine, str, str]] = [
    ("done_count", sa.Integer(), "本周完成工作条数", "0"),
    ("attempt", sa.Integer(), "已尝试次数", "0"),
    ("regen_count", sa.Integer(), "累计重新生成次数", "0"),
    ("rerun_requested", sa.Boolean(), "生成中被点重生成", "0"),
    ("ai_degraded", sa.Boolean(), "AI 未产出（占位段）", "0"),
    ("edit_count", sa.Integer(), "编辑次数", "0"),
    ("duration_ms", sa.Integer(), "耗时(毫秒)", None),  # 可空
]

DEFAULT_TEMPLATE = {
    "code": "weekly_personal",
    "name": "个人周报模板",
    # v1.6（2026-12-12 用户定案）：三段正文均为**规则生成的中文叙述**，不再输出任务明细表格
    "body_md": (
        "# 周报\n"
        "\n"
        "**工作周报日期：** {{period_label}}\n"
        "\n"
        "## 本周完成工作\n"
        "\n"
        "{{done_summary}}\n"
        "\n"
        "## 下周工作计划\n"
        "\n"
        "{{next_plan}}\n"
        "\n"
        "## 本周工作总结\n"
        "\n"
        "{{weekly_summary}}\n"
        "\n"
        "## *本周工作中遇到的难题与痛点\n"
        "\n"
        "{{pain_points}}\n"
    ),
    "prompt_system": (
        "你是大数据平台运维团队的成员，正在润色自己周报中的三段文字。\n"
        "用户会给出**已经按事实生成好的三段文本**（完成工作 / 下周计划 / 本周总结）。\n"
        "你的任务只有一个：在不改动任何数字、任务名称和进度百分比的前提下，让文字更通顺、更像人写的。\n"
        "严禁：编造未发生的工作、删改数字、增加任务清单式罗列、输出 Markdown 标题。\n"
        "只在原文确实不通顺时改写，能不改就不改；直接输出最终要放进正文的纯文本。"
    ),
    "prompt_user": (
        "以下是 {{user_name}} 在 {{period_label}}（{{period_range}}）的周报草稿：\n"
        "\n"
        "【本周完成工作】\n{{done_summary}}\n"
        "\n"
        "【下周工作计划】\n{{next_plan}}\n"
        "\n"
        "【本周工作总结】\n{{weekly_summary}}\n"
        "\n"
        "请润色以上三段，保持结构与数字不变，输出纯文本（不要加标题）。"
    ),
    "ai_enabled": True,
}


# ====================================================================== 工具
def _offline() -> bool:
    try:
        from alembic import context

        return context.is_offline_mode()
    except Exception:  # pragma: no cover
        return False


def _inspector(bind):
    return sa.inspect(bind)


def _has_table(bind, name: str) -> bool:
    if _offline():
        return False
    return name in _inspector(bind).get_table_names()


def _columns(bind, table: str) -> set[str]:
    if _offline():
        return set()
    try:
        return {c["name"] for c in _inspector(bind).get_columns(table)}
    except Exception:  # pragma: no cover - 表不存在
        return set()


def _indexes(bind, table: str) -> set[str]:
    if _offline():
        return set()
    try:
        return {i["name"] for i in _inspector(bind).get_indexes(table)}
    except Exception:  # pragma: no cover
        return set()


def _unique_constraints(bind, table: str) -> set[str]:
    if _offline():
        return set()
    try:
        return {u["name"] for u in _inspector(bind).get_unique_constraints(table) if u.get("name")}
    except Exception:  # pragma: no cover
        return set()


def _pk_type(bind):
    """主键类型：MySQL BIGINT / SQLite INTEGER（与 `PkMixin` 的 `PK_TYPE` 口径一致）。"""
    return sa.BigInteger().with_variant(sa.Integer, "sqlite")


def _is_sqlite(bind) -> bool:
    try:
        return bind.dialect.name == "sqlite"
    except Exception:  # pragma: no cover
        return False


# ====================================================================== upgrade
def upgrade() -> None:
    bind = op.get_bind()

    # ---------------------------------------------------------------- 1) report 加列
    if _has_table(bind, REPORT):
        existing = _columns(bind, REPORT)
        for name, typ, comment in _NEW_COLUMNS:
            if name in existing:
                continue
            op.add_column(REPORT, sa.Column(name, typ, nullable=True, comment=comment))
        for name, typ, comment, default in _NEW_COLUMNS_NOT_NULL:
            if name in existing:
                continue
            op.add_column(
                REPORT,
                sa.Column(name, typ, nullable=True, server_default=default, comment=comment),
            )
        # status 列的 server_default 从 success 改 queued（老行已显式写值，不受影响）
        if not _is_sqlite(bind):
            try:
                op.alter_column(REPORT, "status", server_default="queued")
            except Exception:  # pragma: no cover - 方言不支持时忽略
                pass

        # ---- 存量数据（docs/25 §4.4）----
        op.execute(
            "UPDATE report SET status='archived', user_id=NULL, queue_status=NULL "
            "WHERE report_type <> 'weekly' OR scope_type <> 'user' OR period_start IS NULL"
        )
        op.execute(
            "UPDATE report SET user_id=scope_id WHERE user_id IS NULL AND scope_type='user' "
            "AND report_type='weekly' AND period_start IS NOT NULL"
        )
        # 状态映射：generating→running、draft→queued、success→success、failed→failed
        op.execute("UPDATE report SET queue_status='running', status='running' WHERE status='generating' AND queue_status IS NULL")
        op.execute("UPDATE report SET queue_status='queued', status='queued' WHERE status='draft' AND queue_status IS NULL")
        op.execute("UPDATE report SET queue_status='success', status='success', stage='done' WHERE status='success' AND queue_status IS NULL")
        op.execute("UPDATE report SET queue_status='failed', status='failed' WHERE status='failed' AND queue_status IS NULL")
        # period_label 历史值不回填：详情页对无 period_label 的老报告走"日期区间"展示
        op.execute("UPDATE report SET done_count=0 WHERE done_count IS NULL")
        op.execute("UPDATE report SET attempt=0 WHERE attempt IS NULL")
        op.execute("UPDATE report SET regen_count=0 WHERE regen_count IS NULL")
        op.execute("UPDATE report SET rerun_requested=0 WHERE rerun_requested IS NULL")
        op.execute("UPDATE report SET ai_degraded=0 WHERE ai_degraded IS NULL")
        op.execute("UPDATE report SET edit_count=0 WHERE edit_count IS NULL")

        # ---- 唯一键替换 ----
        uks = _unique_constraints(bind, REPORT)
        if UK_V1 in uks:
            op.drop_constraint(UK_V1, REPORT, type_="unique")
        if UK_V2 not in _unique_constraints(bind, REPORT):
            op.create_unique_constraint(UK_V2, REPORT, ["report_type", "period_start", "user_id"])

        idxs = _indexes(bind, REPORT)
        if IDX_USER_PERIOD not in idxs:
            op.create_index(IDX_USER_PERIOD, REPORT, ["user_id", "period_start"])
        if IDX_QUEUE not in idxs:
            op.create_index(IDX_QUEUE, REPORT, ["queue_status", "queued_at"])
        if IDX_JOB not in idxs:
            op.create_index(IDX_JOB, REPORT, ["job_id"])

    # ---------------------------------------------------------------- 2) report_item
    if not _has_table(bind, ITEM):
        op.create_table(
            ITEM,
            sa.Column("id", _pk_type(bind), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("report_id", sa.BigInteger(), nullable=False, comment="所属周报"),
            sa.Column("task_id", sa.BigInteger(), nullable=False, comment="task.id"),
            sa.Column("task_no", sa.String(32), nullable=True, comment="任务单号快照"),
            sa.Column("title", sa.String(255), nullable=True, comment="任务标题快照"),
            sa.Column("category_id", sa.BigInteger(), nullable=True, comment="任务分类 id"),
            sa.Column("category_path", sa.String(255), nullable=True, comment="分类路径快照"),
            sa.Column("status", sa.String(24), nullable=True, comment="生成时任务状态"),
            sa.Column("priority", sa.String(8), nullable=True, comment="P1/P2/P3"),
            sa.Column("closed_this_week", sa.Boolean(), nullable=False, server_default="0", comment="是否本周闭环"),
            sa.Column("outcome", sa.String(24), nullable=True, comment="done/stopped/cancelled/pending_confirm"),
            sa.Column("result_at", sa.DateTime(), nullable=True, comment="完成/提交时间(UTC)"),
            sa.Column("hours", sa.Numeric(6, 1), nullable=True, comment="估算工时"),
            sa.Column("progress_summary", sa.Text(), nullable=True, comment="本人本周处理记录摘要"),
            sa.Column("display_order", sa.Integer(), nullable=False, server_default="0", comment="排序"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            comment="周报明细（一个任务一行）",
        )
        op.create_unique_constraint("uk_report_item_task", ITEM, ["report_id", "task_id"])
        op.create_index("idx_report_item_task", ITEM, ["task_id"])

    # ---------------------------------------------------------------- 3) report_job
    if not _has_table(bind, JOB):
        op.create_table(
            JOB,
            sa.Column("id", _pk_type(bind), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("job_type", sa.String(24), nullable=False, server_default="weekly_batch", comment="weekly_batch/single"),
            sa.Column("period_start", sa.Date(), nullable=False, comment="周次开始（周一）"),
            sa.Column("period_end", sa.Date(), nullable=False, comment="周次结束（周日）"),
            sa.Column("trigger", sa.String(16), nullable=False, server_default="cron", comment="cron/manual/cli"),
            sa.Column("schedule_snapshot", sa.JSON(), nullable=True, comment="触发时的生成设置"),
            sa.Column("total", sa.Integer(), nullable=False, server_default="0", comment="计划份数"),
            sa.Column("succeeded", sa.Integer(), nullable=False, server_default="0", comment="成功份数"),
            sa.Column("failed", sa.Integer(), nullable=False, server_default="0", comment="失败份数"),
            sa.Column("skipped", sa.Integer(), nullable=False, server_default="0", comment="跳过份数"),
            sa.Column("status", sa.String(16), nullable=False, server_default="queued", comment="queued/running/success/partial/failed/cancelled"),
            sa.Column("message", sa.String(500), nullable=True, comment="整批提示"),
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="触发人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            sa.Column("started_at", sa.DateTime(), nullable=True, comment="开始(UTC)"),
            sa.Column("finished_at", sa.DateTime(), nullable=True, comment="结束(UTC)"),
            comment="周报生成批次",
        )
        op.create_index("idx_report_job_status", JOB, ["status", "created_at"])
        op.create_index("idx_report_job_period", JOB, ["period_start"])

    # ---------------------------------------------------------------- 4) report_template
    if not _has_table(bind, TEMPLATE):
        op.create_table(
            TEMPLATE,
            sa.Column("id", _pk_type(bind), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("code", sa.String(32), nullable=False, comment="weekly_personal"),
            sa.Column("name", sa.String(64), nullable=False, comment="模板名称"),
            sa.Column("body_md", sa.Text(), nullable=False, comment="正文模板"),
            sa.Column("prompt_system", sa.Text(), nullable=False, comment="AI 系统提示词"),
            sa.Column("prompt_user", sa.Text(), nullable=False, comment="AI 用户提示词"),
            sa.Column("ai_enabled", sa.Boolean(), nullable=False, server_default="1", comment="是否调用 AI"),
            sa.Column("ai_temperature", sa.Numeric(3, 2), nullable=True, comment="留空=沿用全局温度"),
            sa.Column("ai_max_tokens", sa.Integer(), nullable=True, comment="留空=沿用全局"),
            sa.Column("sections_json", sa.JSON(), nullable=True, comment="章节清单"),
            sa.Column("variables_json", sa.JSON(), nullable=True, comment="变量白名单"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1", comment="版本"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1", comment="是否生效"),
            sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后修改人"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            comment="周报模板（正文 + AI 提示词）",
        )
        op.create_unique_constraint("uk_report_template_code", TEMPLATE, ["code"])

    # ---------------------------------------------------------------- 5) report_version
    if not _has_table(bind, VERSION):
        op.create_table(
            VERSION,
            sa.Column("id", _pk_type(bind), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("report_id", sa.BigInteger(), nullable=False, comment="所属周报"),
            sa.Column("version_no", sa.Integer(), nullable=False, comment="版本号"),
            sa.Column("content_md", sa.Text(), nullable=False, comment="该版全文"),
            sa.Column("save_type", sa.String(16), nullable=False, server_default="manual", comment="manual/ai_generate/restore"),
            sa.Column("summary", sa.String(255), nullable=True, comment="变更摘要"),
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="编辑人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            comment="周报正文版本",
        )
        op.create_index("idx_report_version_report", VERSION, ["report_id", "version_no"])

    # ---------------------------------------------------------------- 6) 出厂模板种子
    _seed_default_template(bind)


def _seed_default_template(bind) -> None:
    """写入出厂模板（已存在则跳过，**不覆盖管理员改过的内容**）。"""
    if not _has_table(bind, TEMPLATE):
        return
    row = bind.execute(sa.text("SELECT id FROM report_template WHERE code=:c"), {"c": DEFAULT_TEMPLATE["code"]}).first()
    if row is not None:
        return
    import json

    bind.execute(
        sa.text(
            "INSERT INTO report_template (code, name, body_md, prompt_system, prompt_user, ai_enabled, "
            "version, is_active, variables_json, sections_json, created_at, updated_at) VALUES "
            "(:code, :name, :body, :ps, :pu, 1, 1, 1, :vars, :sections, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ),
        {
            "code": DEFAULT_TEMPLATE["code"],
            "name": DEFAULT_TEMPLATE["name"],
            "body": DEFAULT_TEMPLATE["body_md"],
            "ps": DEFAULT_TEMPLATE["prompt_system"],
            "pu": DEFAULT_TEMPLATE["prompt_user"],
            "vars": json.dumps(_DEFAULT_VARIABLES, ensure_ascii=False),
            "sections": json.dumps(_DEFAULT_SECTIONS, ensure_ascii=False),
        },
    )


# 与 `report/template_service.VARIABLES` 同源；此处内联一份，避免迁移依赖业务模块（迁移必须可独立执行）
_DEFAULT_VARIABLES = {
    "allowed": [
        "user_name", "period_label", "period_range", "period_start", "period_end",
        "report_id", "generated_at",
        "done_summary", "next_plan", "weekly_summary", "pain_points",
        "done_tasks", "ai_summary",
        "task_total", "task_done", "task_carry", "category_table", "alert_summary", "facts_json",
    ],
    "required_sections": ["本周工作中遇到的难题与痛点"],
}

_DEFAULT_SECTIONS = [
    {"key": "period", "title": "工作周报日期", "source": "system", "variable": "period_label", "required": False},
    {"key": "done_summary", "title": "本周完成工作", "source": "system", "variable": "done_summary", "required": False},
    {"key": "next_plan", "title": "下周工作计划", "source": "system", "variable": "next_plan", "required": False},
    {"key": "weekly_summary", "title": "本周工作总结", "source": "system", "variable": "weekly_summary", "required": False},
    {"key": "pain_points", "title": "本周工作中遇到的难题与痛点", "source": "user", "variable": "pain_points", "required": True},
]


# ====================================================================== downgrade
def downgrade() -> None:
    bind = op.get_bind()
    # 先子后父
    for table in (VERSION, TEMPLATE, JOB, ITEM):
        if _has_table(bind, table):
            op.drop_table(table)

    if not _has_table(bind, REPORT):
        return
    uks = _unique_constraints(bind, REPORT)
    if UK_V2 in uks:
        op.drop_constraint(UK_V2, REPORT, type_="unique")
    if UK_V1 not in uks:
        op.create_unique_constraint(UK_V1, REPORT, ["report_type", "period_start", "scope_type", "scope_id"])
    idxs = _indexes(bind, REPORT)
    for idx in (IDX_USER_PERIOD, IDX_QUEUE, IDX_JOB):
        if idx in idxs:
            op.drop_index(idx, table_name=REPORT)
    cols = _columns(bind, REPORT)
    for name, _typ, _comment in _NEW_COLUMNS:
        if name in cols:
            op.drop_column(REPORT, name)
    for name, _typ, _comment, _default in _NEW_COLUMNS_NOT_NULL:
        if name in cols:
            op.drop_column(REPORT, name)
