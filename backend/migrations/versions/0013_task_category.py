"""0013：任务分类改造（docs/22「任务分类改造方案」§7）

Revision ID: 0013_task_category
Revises: 0012b_project_phase
Create Date: 2026-12-09

背景：把只有管理员看得懂、只服务「专项任务 Markdown 正文」的**任务模板**，改造成
**所有任务必选的两级分类**（任务分类 = 一级 `task_type` + 二级 `code`），新建任务时按分类自动铺
正文模板；存量任务统一回填「其他工作」，旧模板全部删除。方案见 `docs/22`。

升级步骤（§7.1，本文件按此顺序实现，**每一步都先检查再改**，可重复执行）：

| # | 动作 |
|---|------|
| 1 | `CREATE TABLE task_category`（含 `uk_task_category_type_code` / `idx_task_category_type_sort`） |
| 2 | 写入内置分类（运维 9 + 专项 4；`is_system=1`，正文模板与变量来自 `task.categories`） |
| 3 | `task` 加列 `category_id BIGINT NULL` |
| 4 | 回填：`project` → `project_other`；其余（含 `task_type` 空值）→ `ops_other` |
| 5 | `task.template_code` 同步为分类 `code`（审计快照，不重渲染正文） |
| 6 | `category_id` 改 `NOT NULL` + 建外键 `fk_task_category` + 索引 `idx_task_category(category_id,status)` |
| 7 | `DROP TABLE task_template`（§7.3） |
| 8 | `ALTER TABLE task DROP COLUMN category`（旧 4 值，§7.2） |
| 9 | 权限/菜单改名 + 授权继承（§5.1 / §5.5） |

⚠️ 实现口径与踩坑（**改本文件前必读**）：

1. **不用 `op.batch_alter_table`**：它的表复制会丢掉 MySQL 的列 `COMMENT`（本项目 DDL 都带中文注释，
   属可读性资产），且 SQLite 下会重建整表。改为按方言分支：MySQL 用 `ALTER TABLE ... MODIFY / ADD CONSTRAINT`，
   SQLite 走 alembic 原生 `batch_alter_table`（SQLite 不能 MODIFY 列 / ADD/DROP CONSTRAINT）。
2. **MySQL 的 DDL 是隐式提交的**，`op.execute`（DML）会被“提前提交”。所以**先做全部 DDL，再统一做 DML**
   （回填、权限改名、授权继承），让数据部分尽量成批生效；§8.2 要求升级前 `mysqldump`，本结构更利于回滚。
3. **外键 `ondelete` 不设级联**（§3.3）：分类不允许物理删除，从根上避免 `task.category_id` 孤儿。
4. **只回填分类**（评审 Q6）：本迁移**不读取、不改写**任何 `content_md` / 问题描述 / `task_progress`；
   `template_code` 只做 `= 分类 code` 的同步。
5. `task_template` 删除前**先把旧模板转成自定义分类**（`custom_<code>`，`task_type` 取旧模板的
   `task_type`，默认 project）：否则「已存在的专项任务用过的模板」会连同正文口径一起永久丢失，
   而 §7.1 第 7 步原本只写“DROP TABLE”。转出的分类 `enabled=0`（不打乱新建任务下拉），
   正文快照进 `content_template`，管理员可在「任务分类」页确认后启用。
   `downgrade` 会把它们还原回 `task_template`。**这是唯一一处对方案的有意补充**，不影响 12 条内置分类。
6. 权限改名（步骤 9）的**分工**（与 C 号「权限负责人」对齐）：
   - **本迁移只改 `sys_menu` / `sys_page`**（`menu.task.template → menu.task.category`、
     `task.template → task.category`，保留标题/排序，路由同步为 `/task/categories`）；
   - **不改 `sys_action` / `sys_permission`**：这些目录行由 `access_service.sync_catalog` 自愈
     （新 key 在库且老行 `source=code` → 删老行；管理员改过的 → 就地改名），迁移再改一遍会与它打架；
   - **授权继承由本迁移做**：持有老码 `task_template:write` 的角色一次性补授
     `task_category:write/delete/ai_draft`（用 permission code 查 id，INSERT 幂等）；
   - 老码 `task_template:write` 本身保留在 `sys_permission`（`ALIASES` 兜底），不删、不改名。
7. **不在迁移里 import 应用代码**（`app.modules.task.categories`）：迁移必须能独立执行，
   内置分类的数据在本文件里是一份**字面量快照**，`tests/test_task_migration_category.py`
   会断言它与 `BUILTIN_TASK_CATEGORIES` 一致（防止两处漂移）。
8. 离线 `alembic upgrade --sql` 只做“建表语句 + 方言语法”冒烟：Alembic 离线模式不支持本迁移的存在性
   反射（`MockConnection`），真正验证请对 MySQL 跑在线迁移（`DB_NAME=dsj_t_xxx`）。
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0013_task_category"
down_revision = "0012b_project_phase"
branch_labels = None
depends_on = None

TASK_TABLE = "task"
CATEGORY_TABLE = "task_category"
TEMPLATE_TABLE = "task_template"
CATEGORY_INDEX = "idx_task_category"
CATEGORY_FK = "fk_task_category"
CATEGORY_UK = "uk_task_category_type_code"
CATEGORY_SORT_INDEX = "idx_task_category_type_sort"

TASK_TYPE_OPS = "ops"
TASK_TYPE_PROJECT = "project"

CODE_PROJECT_OTHER = "project_other"
CODE_OPS_OTHER = "ops_other"
CODE_LEGACY_TEMPLATE_PREFIX = "custom_"

# 菜单/页面改名（§5.1）。分工：本迁移只改 `sys_menu` / `sys_page`；
# `sys_action` / `sys_permission` 的目录行交给 `access_service.sync_catalog` 自愈；
# 老动作码 `task_template:write` 保留（`permission_def.ALIASES` 兜底），只是**授权继承**的取值锚点。
LEGACY_ACTION_CODE = "task_template:write"
LEGACY_MENU_KEY = "menu.task.template"
NEW_MENU_KEY = "menu.task.category"
LEGACY_PAGE_KEY = "task.template"
NEW_PAGE_KEY = "task.category"
LEGACY_MENU_CODE = "menu:menu.task.template"
NEW_MENU_CODE = "menu:menu.task.category"

# 授权继承：持有老码的角色 → 一次性补授这 3 个新动作码（§5.5；之后完全按权限配置走）
INHERITED_ACTION_CODES = ("task_category:write", "task_category:delete", "task_category:ai_draft")


# ====================================================================== 内置分类快照（§3.2，12 条）
# ⚠️ 与 `app/modules/task/categories.BUILTIN_TASK_CATEGORIES` 必须逐字一致（有测试守）。
#    迁移不 import 应用代码，所以这里是字面量副本；改内置分类要**同时改两处**。
_OPS_INGEST_TPL = """接入对象：{{target}}
期望上线时间：{{expect_date}}
影响范围：（下游报表 / 接口 / 看板 / 使用方）
对接方：（业务方 / 供应商 / 联系人）
核对标准：（数据量 / 字段 / 分区一致性）
备注："""

_OPS_GOVERNANCE_TPL = """问题现象：{{issue}}
影响范围：（涉及表 / 分区 / 日期 / 下游）
处理方式：（排查步骤、修复 SQL、补数口径）
验证结果：（核对行数 / 校验 SQL 结论）
备注："""

_OPS_SERVICE_TPL = """服务名称：{{service}}
调用方：（业务系统 / 报表 / 外部合作方）
现象：（报错信息 / 超时 / 数据不一致）
响应时间：（期望多久内解决）
备注："""

_OPS_INSPECTION_TPL = """巡检项：{{item}}
异常情况：（哪一步不正常、错误日志）
处理过程：（已做的排查/处置动作）
巡检结论：（正常 / 已恢复 / 待跟进）
"""

_OPS_PLATFORM_TPL = """涉及组件：{{component}}
现象：（报错信息 / 操作步骤）
期望结果：（希望它怎么表现）
备注："""

_OPS_DELIVERY_TPL = """下发对象：（业务方 / 监管部门 / 内部团队）
数据范围：（表 / 分区 / 日期区间 / 字段）
时间要求：（期望什么时间拿到）
交付方式：（文件 / 接口 / 共享目录 / 邮件）
备注："""

_OPS_AUTH_TPL = """申请人：{{applicant}}
账号或角色：（ERP 账号 / 系统角色 / 接口账号）
所需权限：（库表 / 接口 / 操作范围）
生效时间：{{effective_date}}
回收要求：（临时权限到期是否回收）
"""

_OPS_ERRATA_TPL = """涉及地市：{{city_name}}
数据来源：{{data_source}}
勘误证件号码：{{cert_no}}
问题说明：（原数据 / 勘误后数据 / 影响范围）
备注："""

_PROJECT_GOVERNANCE_TPL = """# {{title}}

#### 背景
- 专项：（选择所属专项后由系统补齐）
- 提出人：{{reporter}}　提出日期：{{today}}

#### 治理范围
- 涉及表/资源：
- 治理口径：

#### 推进计划
- [ ] 现状盘点　- [ ] 口径确认　- [ ] 整改执行　- [ ] 复核验收

#### 风险与结论
（治理完成后填写）
"""

_PROJECT_ADVANCE_TPL = """# {{title}}

#### 目标
- 专项：（选择所属专项后由系统补齐）
- 提出人：{{reporter}}　提出日期：{{today}}

#### 当前进度
-

#### 卡点
-

#### 下一步
- [ ] 责任人：　　时间：
"""

_PROJECT_DATA_ACCESS_TPL = """# {{title}}

#### 数据源与范围
- 专项：（选择所属专项后由系统补齐）
- 库/Schema/表：
- 数据量级：

#### 接入方式
- [ ] 全量　- [ ] 增量　- [ ] 实时
- 调度/频率：

#### 依赖方
- 提供方：　　需求方：

#### 验收时间
- 期望上线：　　验收人：
"""


def _v(name, label, type_="text", required=False, placeholder=""):
    item = {"name": name, "label": label, "type": type_, "required": required}
    if placeholder:
        item["placeholder"] = placeholder
    return item


BUILTIN_CATEGORIES: list[dict] = [
    # ---- 专项任务（project）
    dict(task_type=TASK_TYPE_PROJECT, code="project_governance", name="专项治理",
         description="数据质量/口径/规范类专项治理", content_template=_PROJECT_GOVERNANCE_TPL, variables=[], sort=1),
    dict(task_type=TASK_TYPE_PROJECT, code="project_advance", name="专项推进",
         description="专项计划推进、节点跟踪", content_template=_PROJECT_ADVANCE_TPL, variables=[], sort=2),
    dict(task_type=TASK_TYPE_PROJECT, code="project_data_access", name="专项数据接入",
         description="专项口径下的大批量数据接入", content_template=_PROJECT_DATA_ACCESS_TPL, variables=[], sort=3),
    dict(task_type=TASK_TYPE_PROJECT, code=CODE_PROJECT_OTHER, name="其他工作",
         description="未归入上述专项的其他工作", content_template="", variables=[], sort=4),
    # ---- 运维任务（ops）
    dict(task_type=TASK_TYPE_OPS, code="ops_ingest", name="数据接入",
         description="新建/变更数据接入与上线", content_template=_OPS_INGEST_TPL,
         variables=[_v("target", "接入对象", "textarea", True, "如：交易库 trade.order_main 接入数仓 ODS"),
                    _v("expect_date", "期望上线时间", "date")], sort=1),
    dict(task_type=TASK_TYPE_OPS, code="ops_governance", name="数据治理",
         description="数据质量问题排查与修复", content_template=_OPS_GOVERNANCE_TPL,
         variables=[_v("issue", "问题现象", "textarea", True, "如：某分区数据量为 0，下游报表缺失")], sort=2),
    dict(task_type=TASK_TYPE_OPS, code="ops_service", name="数据服务",
         description="数据服务/接口/看板相关问题", content_template=_OPS_SERVICE_TPL,
         variables=[_v("service", "服务名称", "text", True, "如：客群标签查询接口 /api/tag/query")], sort=3),
    dict(task_type=TASK_TYPE_OPS, code="ops_inspection", name="运维巡检",
         description="日常巡检、定时巡检异常处置", content_template=_OPS_INSPECTION_TPL,
         variables=[_v("item", "巡检项", "text", True, "如：昨日 T+1 全量调度任务")], sort=4),
    dict(task_type=TASK_TYPE_OPS, code="ops_platform", name="平台功能",
         description="平台组件/工具功能异常或需求", content_template=_OPS_PLATFORM_TPL,
         variables=[_v("component", "涉及组件", "text", True, "如：告警中心 / 任务列表 / 数据源采集")], sort=5),
    dict(task_type=TASK_TYPE_OPS, code="ops_delivery", name="数据下发",
         description="对外/对内数据下发、导出", content_template=_OPS_DELIVERY_TPL, variables=[], sort=6),
    dict(task_type=TASK_TYPE_OPS, code="ops_auth", name="数据授权",
         description="授权申请、权限变更、回收", content_template=_OPS_AUTH_TPL,
         variables=[_v("applicant", "申请人", "text", True, "如：张伟（交易组）"),
                    _v("effective_date", "生效时间", "date")], sort=7),
    dict(task_type=TASK_TYPE_OPS, code="ops_errata", name="数据勘误",
         description="数据勘误处理、证件信息更正", content_template=_OPS_ERRATA_TPL,
         variables=[_v("city_name", "地市名称", "text", True, "如：某某市"),
                    _v("data_source", "数据来源", "text", False),
                    _v("cert_no", "勘误证件号码", "text", False)], sort=8),
    dict(task_type=TASK_TYPE_OPS, code=CODE_OPS_OTHER, name="其他工作",
         description="未归入上述运维分类的其他工作（存量任务默认归入本分类）",
         content_template="", variables=[], sort=9),
]


# ====================================================================== 通用小工具
def _is_mysql(bind) -> bool:
    return bind.dialect.name == "mysql"


def _offline() -> bool:
    """是否在 `alembic upgrade --sql` 离线模式（此时 bind 是 MockConnection，不能反射查表）。

    离线模式只用于“生成 SQL 冒烟检查方言语法”，**不能**做存在性判断与 DML 取值：
    迁移里的 DML 依赖 `.bindparams()` + `op.execute()` 才能正确带上字面量渲染。
    """
    try:
        from alembic import context

        return bool(context.is_offline_mode())
    except Exception:  # noqa: BLE001 - 非 alembic 环境（单测直接 import）按在线处理
        return False


def _table_names(bind) -> set[str]:
    if _offline():
        return set()
    return set(sa_inspect(bind).get_table_names())


def _has_table(bind, table: str) -> bool:
    return table in _table_names(bind)


def _columns(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def _indexes(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {i["name"] for i in sa_inspect(bind).get_indexes(table)}


def _foreign_keys(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {fk["name"] for fk in sa_inspect(bind).get_foreign_keys(table) if fk.get("name")}


def _has_unique(bind, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    for uc in sa_inspect(bind).get_unique_constraints(table):
        if uc.get("name") == name:
            return True
    return False


def _json_type():
    """JSON 列：MySQL 用原生 JSON，其余（SQLite）用通用 JSON。"""
    from sqlalchemy.dialects.mysql import JSON as MySQLJSON

    if _is_mysql(op.get_bind()):
        return MySQLJSON()
    return sa.JSON()


def _json_text(value) -> str | None:
    """`variables_json` 落库取值：空列表 → NULL（与模型 `variables_json: Mapped[list | None]` 一致）。"""
    if not value:
        return None
    return json.dumps(value, ensure_ascii=False)


def _q(name: str) -> str:
    """表/列名引用（本项目表名都是安全标识符，做一次反引号包裹便于阅读 MySQL SQL）。"""
    return f"`{name}`"


def _scalar(bind, sql: str, **params):
    return bind.execute(sa.text(sql), params).scalar()


def _exec(bind, sql: str, **params) -> None:
    """执行参数化 DML。

    用 `.bindparams()` + `op.execute()`（而不是 `bind.execute`）：这样**离线 `--sql` 模式**也能把字面量
    正确渲染进 SQL，可用于方言语法冒烟检查。
    """
    op.execute(sa.text(sql).bindparams(**params))


# ====================================================================== 1) + 2) 建表 + 内置分类
def _create_category_table(bind) -> None:
    if _has_table(bind, CATEGORY_TABLE):
        return
    op.create_table(
        CATEGORY_TABLE,
        # 与项目约定一致：主键用 PkMixin 的类型（MySQL BIGINT / SQLite INTEGER 才能自增）
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True, comment="主键"),
        sa.Column("task_type", sa.String(16), nullable=False, server_default=TASK_TYPE_OPS, comment="一级分类 project 专项 / ops 运维"),
        sa.Column("code", sa.String(32), nullable=False, comment="二级分类编码（内置项固定；自定义 c_<uuid8>）"),
        sa.Column("name", sa.String(64), nullable=False, comment="二级分类名称（如“数据接入”）"),
        sa.Column("description", sa.String(255), nullable=False, server_default="", comment="一句话说明（≤120 字，新建任务下拉副标题）"),
        sa.Column("content_template", sa.Text(), nullable=False, comment="正文模板（Jinja2 {{变量}}，≤60 行 / ≤3000 字，可空）"),
        sa.Column("variables_json", _json_type(), nullable=True, comment="业务变量 [{name,label,type,required,placeholder}]，≤5 个"),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default="0", comment="内置分类：可改模板/说明，不可删除，code 不可改"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1", comment="停用后不在新建任务下拉出现，存量任务照常显示"),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0", comment="同 task_type 内排序"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
        sa.UniqueConstraint("task_type", "code", name=CATEGORY_UK),
        sa.Index(CATEGORY_SORT_INDEX, "task_type", "sort"),
        # 表注释在 MySQL 才有意义；SQLite 不接受 comment 关键字语义，但 SQLAlchemy 会忽略，传了也不报错
        comment="任务分类（docs/22：原「任务模板」升级为两级分类）",
    )


def _insert_categories(bind) -> None:
    """写入内置分类（幂等：按 `(task_type, code)` 缺哪条补哪条，**不覆盖**已存在的记录）。"""
    if not _has_table(bind, CATEGORY_TABLE):
        return
    for item in BUILTIN_CATEGORIES:
        exists = _scalar(
            bind,
            f"SELECT id FROM {CATEGORY_TABLE} WHERE task_type = :tt AND code = :code",
            tt=item["task_type"],
            code=item["code"],
        )
        if exists:
            continue
        _exec(
            bind,
            f"INSERT INTO {CATEGORY_TABLE} "
            "(task_type, code, name, description, content_template, variables_json, is_system, enabled, sort) "
            "VALUES (:tt, :code, :name, :desc, :tpl, :vars, 1, 1, :sort)",
            tt=item["task_type"],
            code=item["code"],
            name=item["name"],
            desc=item["description"],
            tpl=item["content_template"],
            vars=_json_text(item["variables"]),
            sort=item["sort"],
        )


# ====================================================================== 3) task.category_id
def _add_category_id_column(bind) -> None:
    if "category_id" in _columns(bind, TASK_TABLE):
        return
    op.add_column(
        TASK_TABLE,
        sa.Column("category_id", sa.BigInteger(), nullable=True, comment="任务分类（必填，迁移时回填）"),
    )


# ====================================================================== 4) + 5) 回填
def _category_id_of(bind, task_type: str, code: str):
    return _scalar(bind, f"SELECT id FROM {CATEGORY_TABLE} WHERE task_type = :tt AND code = :code", tt=task_type, code=code)


def _backfill_task_category(bind) -> None:
    """回填（§7.1 第 4/5 步，R6）：project → 专项/其他工作；其余（含 task_type 空）→ 运维/其他工作。

    - 只写 `category_id` 与 `template_code`（审计快照），**不动任何正文**；
    - `WHERE category_id IS NULL` 保证可重复执行，且不会覆盖上线后新建任务的分类。
    """
    task_cols = _columns(bind, TASK_TABLE)
    if "category_id" not in task_cols or not _has_table(bind, CATEGORY_TABLE):
        return
    project_other_id = _category_id_of(bind, TASK_TYPE_PROJECT, CODE_PROJECT_OTHER)
    ops_other_id = _category_id_of(bind, TASK_TYPE_OPS, CODE_OPS_OTHER)
    if not project_other_id or not ops_other_id:
        # 内置分类缺失（被人工删了）时不回填，留给 6) 的 NOT NULL 报错暴露问题
        return
    if "task_type" in task_cols:
        _exec(
            bind,
            f"UPDATE {TASK_TABLE} SET category_id = :cid WHERE category_id IS NULL AND task_type = :tt",
            cid=project_other_id,
            tt=TASK_TYPE_PROJECT,
        )
        _exec(
            bind,
            f"UPDATE {TASK_TABLE} SET category_id = :cid WHERE category_id IS NULL AND (task_type IS NULL OR task_type <> :tt)",
            cid=ops_other_id,
            tt=TASK_TYPE_PROJECT,
        )
    else:  # pragma: no cover - 0005 之后 task_type 必然存在
        _exec(bind, f"UPDATE {TASK_TABLE} SET category_id = :cid WHERE category_id IS NULL", cid=ops_other_id)

    # 5) template_code 同步为分类 code（便于回溯；**不重渲染任何正文**）
    if _is_mysql(bind):
        _exec(
            bind,
            f"UPDATE {TASK_TABLE} t JOIN {CATEGORY_TABLE} c ON c.id = t.category_id SET t.template_code = c.code",
        )
    else:
        # SQLite 不支持 UPDATE ... JOIN：用子查询等价表达
        _exec(
            bind,
            f"UPDATE {TASK_TABLE} SET template_code = "
            f"(SELECT c.code FROM {CATEGORY_TABLE} c WHERE c.id = {TASK_TABLE}.category_id) "
            f"WHERE category_id IS NOT NULL",
        )


# ====================================================================== 6) NOT NULL + FK + 索引
def _enforce_not_null(bind) -> None:
    """`category_id` 改 NOT NULL（DB 层兜住「分类必填」，§4.4 必填校验第 3 处）。"""
    cols = sa_inspect(bind).get_columns(TASK_TABLE) if _has_table(bind, TASK_TABLE) else []
    if not cols:
        return
    current = next((c for c in cols if c["name"] == "category_id"), None)
    if current is None or not current.get("nullable", True):
        return

    if _is_mysql(bind):
        # 先兜一次底：万一有人手工插了 category_id 为空的脏行，直接 MODIFY 会失败
        ops_other_id = _category_id_of(bind, TASK_TYPE_OPS, CODE_OPS_OTHER)
        if ops_other_id:
            _exec(bind, f"UPDATE {TASK_TABLE} SET category_id = :cid WHERE category_id IS NULL", cid=ops_other_id)
        _exec(
            bind,
            f"ALTER TABLE {TASK_TABLE} MODIFY COLUMN category_id BIGINT NOT NULL COMMENT '任务分类（必填，迁移时回填）'",
        )
        return

    # SQLite：MODIFY 列不存在，只能重建表。batch_alter_table 会保留列定义（含 server_default），
    # 但不会保留列 COMMENT（SQLite 本来也不存注释）。
    with op.batch_alter_table(TASK_TABLE) as batch:
        batch.alter_column("category_id", existing_type=sa.BigInteger(), nullable=False)


def _add_category_fk_and_index(bind) -> None:
    """外键 `fk_task_category`（不级联删除）+ 索引 `idx_task_category(category_id, status)`。"""
    if not _has_table(bind, TASK_TABLE):
        return
    # SQLite 的 ALTER TABLE 不支持 ADD CONSTRAINT：单测库由 create_all 建表（模型不声明 FK），
    # 这里**只跳过外键**，索引照建；外键兜底数据只在 MySQL（生产/开发库）上生效。
    if _is_mysql(bind) and CATEGORY_FK not in _foreign_keys(bind, TASK_TABLE):
        op.create_foreign_key(CATEGORY_FK, TASK_TABLE, CATEGORY_TABLE, ["category_id"], ["id"])
    if CATEGORY_INDEX not in _indexes(bind, TASK_TABLE):
        op.create_index(CATEGORY_INDEX, TASK_TABLE, ["category_id", "status"])


# ====================================================================== 7) 旧模板 → 自定义分类 + DROP
def _migrate_legacy_templates(bind) -> None:
    """删除 `task_template` 前，把「仍被任务用到 / 被管理员改过」的旧模板**转成已停用的自定义分类**。

    方案 §7.1 第 7 步只写 DROP，但那样「专项任务已经用到的模板」会连同正文口径一起永久丢失。
    转出的分类：`task_type` 取旧模板的（默认 project）、`code = custom_<旧code>`、`is_system=0`、
    **`enabled=0`**（不打乱新建任务下拉，管理员在「任务分类」页确认后可启用）。

    **只转「仍被任务使用」或「被管理员改过」的模板**：出厂内置模板（3 套）若从未被使用、也没改过，
    直接丢弃即可（它们是旧方案的长模板，新版内置分类已用短模板替代）。判断“改过”的口径：
    名称/正文长度与 `0001_initial` 写入的内置值不同（见 `_LEGACY_BUILTIN_FINGERPRINTS`）。
    """
    if not _has_table(bind, TEMPLATE_TABLE) or not _has_table(bind, CATEGORY_TABLE):
        return
    tcols = _columns(bind, TEMPLATE_TABLE)
    if "code" not in tcols:
        return
    has_task_type = "task_type" in tcols
    # ⚠️ 必须给 `columns=` 显式声明类型：`sa.text()` 里未声明的列会被推断成 **NULL 类型**，
    #    驱动返回的字符串会被 SQLAlchemy 当成「由字符组成的序列」→ 变成 **list[str]**
    #    （踩过：`row["content_md"]` 拿到 `['# ...']` 而不是字符串，导致指纹判断永远“已修改”）。
    select_cols = [
        sa.column("code", sa.String),
        sa.column("name", sa.String),
        sa.column("content_md", sa.Text),
        sa.column("variables_json", sa.Text),
        sa.column("sort", sa.Integer),
    ]
    if has_task_type:
        select_cols.append(sa.column("task_type", sa.String))
    rows = bind.execute(
        sa.select(*select_cols)
        .select_from(sa.table(TEMPLATE_TABLE, *select_cols))
    ).mappings().all()
    # ⚠️ 「是否仍被任务引用」必须在 _backfill_task_category() **之前**取值（那时 template_code 还是旧码）；
    #    本函数由 upgrade() 在回填之前调用，见 upgrade() 注释。
    used_codes: set[str] = set()
    if _has_table(bind, TASK_TABLE) and "template_code" in _columns(bind, TASK_TABLE):
        used_codes = {
            (r[0] or "").strip()
            for r in bind.execute(sa.text(f"SELECT DISTINCT template_code FROM {TASK_TABLE}")).all()
        }
    for row in rows:
        legacy_code = (row["code"] or "").strip()
        if not legacy_code:
            continue
        task_type = (row.get("task_type") if has_task_type else None) or TASK_TYPE_PROJECT
        if task_type not in (TASK_TYPE_OPS, TASK_TYPE_PROJECT):
            task_type = TASK_TYPE_PROJECT
        new_code = f"{CODE_LEGACY_TEMPLATE_PREFIX}{legacy_code}"[:32]
        if not (legacy_code in used_codes or _legacy_template_modified(row)):
            # 出厂内置模板、且从未被任何任务用过、也没被管理员改过 → 直接丢弃（新版内置分类已替代）
            continue
        exists = _scalar(
            bind,
            f"SELECT id FROM {CATEGORY_TABLE} WHERE task_type = :tt AND code = :code",
            tt=task_type,
            code=new_code,
        )
        if exists:  # 幂等：已转过就不再插
            continue
        variables = row["variables_json"]
        if isinstance(variables, (bytes, bytearray)):
            variables = variables.decode("utf-8", "ignore")
        if isinstance(variables, (list, tuple)):  # 驱动/类型推断异常时的兜底（见上方 ⚠️）
            variables = None
        if isinstance(variables, str):
            try:
                variables = json.loads(variables)
            except (TypeError, ValueError):
                variables = None
        name = (row["name"] or legacy_code)[:64]
        tpl = row["content_md"] or ""
        if isinstance(tpl, (list, tuple)):
            tpl = "".join(str(x) for x in tpl)
        _exec(
            bind,
            f"INSERT INTO {CATEGORY_TABLE} "
            "(task_type, code, name, description, content_template, variables_json, is_system, enabled, sort) "
            "VALUES (:tt, :code, :name, :desc, :tpl, :vars, 0, 0, :sort)",
            tt=task_type,
            code=new_code,
            name=f"{name}（原任务模板）"[:64],
            desc="由旧「任务模板」自动转成的自定义分类（已停用，请确认后启用）",
            tpl=tpl,
            vars=json.dumps(variables, ensure_ascii=False) if variables else None,
            sort=100 + (row["sort"] or 0),
        )


def _legacy_template_modified(row) -> bool:
    """旧模板是否被管理员改过（内容与 `0001_initial` 写入的内置值不同）。

    粗判即可：内置 3 套模板的 code 固定，code 不在内置集合里 → 管理员自建（保留）；
    在内置集合里的，比 `名称 + 正文长度`（正文长度已按 char 计算，UTF-8 与库内 CHAR_LENGTH 一致）。
    """
    code = (row["code"] or "").strip()
    fp = _LEGACY_BUILTIN_FINGERPRINTS.get(code)
    if fp is None:
        return True  # 非内置 → 管理员自建
    name = row["name"] or ""
    if isinstance(name, (list, tuple)):
        name = "".join(str(x) for x in name)
    tpl = row["content_md"] or ""
    if isinstance(tpl, (list, tuple)):
        tpl = "".join(str(x) for x in tpl)
    return name != fp[0] or len(tpl) != fp[1]


# `0001_initial` 写入的 3 套内置模板（名称, **正文字符数**）——只用于判断“是否被改过”，正文本身不再保留。
# ⚠️ 长度口径必须是**字符数**（`len(str)`，与 MySQL `CHAR_LENGTH` 一致），不是字节数（`LENGTH`）：
#    这些模板正文以中文为主，字节数 1235 / 1121 / 964 对应字符数 821 / 751 / 604（踩过）。
_LEGACY_BUILTIN_FINGERPRINTS: dict[str, tuple[str, int]] = {
    "inspect_handling": ("巡检处置单", 821),
    "data_repair": ("数据修复单", 751),
    "special_check": ("专项排查单", 604),
}


def _drop_template_table(bind) -> None:
    if _has_table(bind, TEMPLATE_TABLE):
        op.drop_table(TEMPLATE_TABLE)


# ====================================================================== 8) 删除旧 category 列
def _drop_legacy_category_column(bind) -> None:
    if "category" not in _columns(bind, TASK_TABLE):
        return
    if _is_mysql(bind):
        _exec(bind, f"ALTER TABLE {TASK_TABLE} DROP COLUMN category")
        return
    with op.batch_alter_table(TASK_TABLE) as batch:
        batch.drop_column("category")


# ====================================================================== 9) 菜单/页面改名 + 授权继承
def _rename_menu_and_page(bind) -> None:
    """`sys_menu` / `sys_page` 里的「任务模板」改成「任务分类」（保住管理员改过的标题/排序）。

    **只改菜单与页面，不碰 `sys_action` / `sys_permission`**（分工见文件头「实现口径」第 8 点）：

    - 菜单行改名而不是新增：管理员可能改过标题/图标/排序（`is_dirty=1`），新增一行会把他的配置丢掉；
    - 页面行的 `path/route_name` 同步为 `/task/categories`、`task-categories`，否则菜单点进去 404；
    - 幂等保护：**目标 key 已存在则跳过**（重复执行 / 管理员已手工建过分类菜单都不会撞唯一键）。
    - 动作目录（`sys_action`）与权限码（`sys_permission`）的改名/下线**交给 `access_service.sync_catalog`**
      自愈（它已实现：新 key 在库且老行 `source=code` → 删老行；管理员改过的 → 就地改名），
      这里再把它们改一遍会与自愈逻辑打架。
    """
    if not _has_table(bind, "sys_menu"):
        return

    # ---- sys_menu：`menu.task.template` → `menu.task.category`
    legacy_menu = _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=LEGACY_MENU_KEY)
    new_menu = _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=NEW_MENU_KEY)
    if legacy_menu and not new_menu:
        _exec(
            bind,
            "UPDATE sys_menu SET menu_key = :new_key, title = :title, page_key = :page_key, perm_code = :perm "
            "WHERE id = :id",
            new_key=NEW_MENU_KEY,
            title="任务分类",
            page_key=NEW_PAGE_KEY,
            perm=NEW_MENU_CODE,
            id=legacy_menu,
        )

    # ---- sys_page：`task.template` → `task.category`（路由路径/名称一起改，否则菜单点进去 404）
    if _has_table(bind, "sys_page"):
        legacy_page = _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=LEGACY_PAGE_KEY)
        new_page = _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=NEW_PAGE_KEY)
        if legacy_page and not new_page:
            _exec(
                bind,
                "UPDATE sys_page SET page_key = :new_key, menu_key = :menu_key, path = :path, route_name = :route_name, "
                "name = :name WHERE id = :id",
                new_key=NEW_PAGE_KEY,
                menu_key=NEW_MENU_KEY,
                path="/task/categories",
                route_name="task-categories",
                name="任务分类",
                id=legacy_page,
            )


def _inherit_template_write_grants(bind) -> None:
    """授权继承（§5.5 / C 号约定）：持有 `task_template:write` 的角色一次性补授 3 个 `task_category:*` 动作码。

    - **只从「老码的持有者」复制**：没有老码的角色不会凭空获得（§5.5 测试 5）；
    - 老码 `task_template:write` 的权限行/授权**不动**：它继续作为别名兜底
      （`permission_def.ALIASES` 里有 `task_category:write → task_template:write`），
      目录行的清理由 `sync_catalog` 负责；
    - `task_category:read` **不复制**（默认授予人人可用，C 号的 `ROLE_DEFAULT_CODES` 里已有口径）；
    - 目标码行可能还没被 seed 写进 `sys_permission`（老库升级后 seed 才跑）：这时**直接跳过**，
      升级后的 `seed` 会按 `ROLE_DEFAULT_CODES` 补上默认（admin 全有、leader/operator 不授），
      管理员可在「权限配置」页勾选；
    - INSERT 幂等：按 `(role_id, permission_id)` 判重，可重复执行。
    """
    if not (_has_table(bind, "sys_permission") and _has_table(bind, "sys_role_permission")):
        return
    holders = [
        r[0]
        for r in bind.execute(
            sa.text(
                "SELECT DISTINCT rp.role_id FROM sys_role_permission rp "
                "JOIN sys_permission p ON p.id = rp.permission_id "
                "WHERE p.code = :c"
            ),
            {"c": "task_category:write"},
        ).all()
    ]
    if not holders:
        return
    for code in INHERITED_ACTION_CODES:
        pid = _scalar(bind, "SELECT id FROM sys_permission WHERE code = :c", c=code)
        if not pid:
            continue  # 目标权限点尚未落库（seed 在升级后跑）→ 跳过
        for role_id in holders:
            _exec(
                bind,
                "INSERT INTO sys_role_permission (role_id, permission_id) "
                "SELECT :rid, :pid WHERE NOT EXISTS ("
                "SELECT 1 FROM sys_role_permission x WHERE x.role_id = :rid AND x.permission_id = :pid)",
                rid=role_id,
                pid=pid,
            )


# ====================================================================== upgrade
def upgrade() -> None:
    """按 §7.1 的 9 步执行（DDL → DML 分段，理由见文件头「实现口径」第 2 点）。"""
    bind = op.get_bind()

    # --- ① DDL 段：建表 + 内置分类 + 新列（每步都幂等，重复执行安全）
    _create_category_table(bind)          # 1) CREATE TABLE task_category
    _insert_categories(bind)              # 2) 13 条内置分类（含后增的「数据勘误」）
    _add_category_id_column(bind)         # 3) task.category_id（先可空）

    # --- ② 数据前置：把「仍被用到 / 被改过」的旧模板转成已停用的自定义分类（必须在回填之前，
    #    因为回填第 5 步会把 task.template_code 改写成分类 code，之后就再也判断不出旧模板是否被用过）
    _migrate_legacy_templates(bind)       # 7) 的语义前置

    # --- ③ DML 段：回填（§7.1 第 4/5 步）
    _backfill_task_category(bind)         # 4) 分类回填 + 5) template_code 同步

    # --- ④ DML 段：菜单/页面改名 + 授权继承（§7.1 第 9 步）
    _rename_menu_and_page(bind)           # 9a) sys_menu / sys_page 改名（动作目录交给 sync_catalog 自愈）
    _inherit_template_write_grants(bind)  # 9b) 持有老码的角色补授 3 个新动作码

    # --- ⑤ DDL 段：约束与删除（数据就绪后才敢加 NOT NULL / 删旧表旧列）
    _enforce_not_null(bind)               # 6) category_id NOT NULL
    _add_category_fk_and_index(bind)      # 6) FK + idx_task_category(category_id, status)
    _drop_template_table(bind)            # 7) DROP TABLE task_template
    _drop_legacy_category_column(bind)    # 8) DROP COLUMN task.category


# ====================================================================== downgrade
def downgrade() -> None:
    """回滚到 0012b。**已知不可还原**（§8.2）：迁移后新建的自定义分类/模板、以及旧 `category` 列的取值
    （无业务含义，统一回填 `'incident'`）。

    顺序与 upgrade 相反：先补回旧表/旧列，再删新列/新表，最后反向改权限码。
    """
    bind = op.get_bind()

    # ---- 1) 重建 task_template（空结构 + 把迁移期转出来的自定义分类还原成模板）
    _recreate_template_table(bind)
    _restore_legacy_templates(bind)

    # ---- 2) 删外键 / 索引 / category_id
    if TASK_TABLE in _table_names(bind):
        if CATEGORY_FK in _foreign_keys(bind, TASK_TABLE):
            op.drop_constraint(CATEGORY_FK, TASK_TABLE, type_="foreignkey")
        if CATEGORY_INDEX in _indexes(bind, TASK_TABLE):
            op.drop_index(CATEGORY_INDEX, table_name=TASK_TABLE)
        if "category_id" in _columns(bind, TASK_TABLE):
            if _is_mysql(bind):
                _exec(bind, f"ALTER TABLE {TASK_TABLE} DROP COLUMN category_id")
            else:
                with op.batch_alter_table(TASK_TABLE) as batch:
                    batch.drop_column("category_id")

        # ---- 3) 重建旧 category 列（值无业务含义，统一 'incident'）
        if "category" not in _columns(bind, TASK_TABLE):
            op.add_column(
                TASK_TABLE,
                sa.Column("category", sa.String(24), nullable=False, server_default="incident", comment="incident/inspect/optimize/special"),
            )
        if "template_code" in _columns(bind, TASK_TABLE):
            # 还原 template_code：`custom_<code>` → 旧模板码 `<code>`；其余（新内置分类 code）→ 内置默认模板
            if _is_mysql(bind):
                _exec(
                    bind,
                    f"UPDATE {TASK_TABLE} SET template_code = "
                    f"CASE WHEN template_code LIKE 'custom\\_%' THEN SUBSTRING(template_code, 8) "
                    f"ELSE 'inspect_handling' END",
                )
            else:
                _exec(
                    bind,
                    f"UPDATE {TASK_TABLE} SET template_code = "
                    f"CASE WHEN template_code LIKE 'custom\\_%' THEN substr(template_code, 8) "
                    f"ELSE 'inspect_handling' END",
                )

    # ---- 4) 菜单/页面反向改名
    _revert_menu_and_page(bind)

    # ---- 5) DROP TABLE task_category
    if _has_table(bind, CATEGORY_TABLE):
        # 显式先删索引/唯一键所在的表即可（MySQL 删表会一并删索引）
        op.drop_table(CATEGORY_TABLE)


def _recreate_template_table(bind) -> None:
    if _has_table(bind, TEMPLATE_TABLE):
        return
    op.create_table(
        TEMPLATE_TABLE,
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True, comment="主键"),
        sa.Column("code", sa.String(32), nullable=False, comment="模板编码 inspect_handling/data_repair/special_check"),
        sa.Column("name", sa.String(64), nullable=False, comment="模板名称"),
        sa.Column("content_md", sa.Text(), nullable=False, comment="Jinja2 变量模板"),
        sa.Column("variables_json", _json_type(), nullable=True, comment="变量说明 [{name,label,type,required}]"),
        sa.Column("task_type", sa.String(16), nullable=False, server_default=TASK_TYPE_PROJECT, comment="适用类型 ops/project"),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default="0", comment="内置模板"),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0", comment="排序"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1", comment="启用"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
        sa.UniqueConstraint("code", name="uk_task_template_code"),
    )


def _restore_legacy_templates(bind) -> None:
    """把 upgrade 转出来的「原任务模板」自定义分类还原为 `task_template` 行（尽力而为）。"""
    if not (_has_table(bind, TEMPLATE_TABLE) and _has_table(bind, CATEGORY_TABLE)):
        return
    rows = bind.execute(
        sa.text(
            f"SELECT code, name, content_template, variables_json, task_type, sort FROM {CATEGORY_TABLE} "
            f"WHERE code LIKE :prefix AND is_system = 0"
        ),
        {"prefix": f"{CODE_LEGACY_TEMPLATE_PREFIX}%"},
    ).mappings().all()
    for row in rows:
        legacy_code = (row["code"] or "")[len(CODE_LEGACY_TEMPLATE_PREFIX):]
        if not legacy_code:
            continue
        exists = _scalar(bind, f"SELECT id FROM {TEMPLATE_TABLE} WHERE code = :c", c=legacy_code)
        if exists:
            continue
        name = (row["name"] or legacy_code).replace("（原任务模板）", "")[:64]
        _exec(
            bind,
            f"INSERT INTO {TEMPLATE_TABLE} (code, name, content_md, variables_json, task_type, is_system, sort, enabled) "
            "VALUES (:code, :name, :content, :vars, :tt, 0, :sort, 1)",
            code=legacy_code,
            name=name,
            content=row["content_template"] or "",
            vars=row["variables_json"],
            tt=row["task_type"] or TASK_TYPE_PROJECT,
            sort=max(0, (row["sort"] or 100) - 100),
        )


def _revert_menu_and_page(bind) -> None:
    """菜单/页面反向改名：`menu.task.category` → `menu.task.template`、`task.category` → `task.template`。

    与 upgrade 对称：**只回滚本迁移改过的菜单与页面**；`sys_action` / `sys_permission` 的目录行
    本迁移从未改动（由 `sync_catalog` 维护），回滚后旧版代码再跑一次 `seed` 即会按老定义重建。
    """
    if not _has_table(bind, "sys_menu"):
        return
    new_menu = _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=NEW_MENU_KEY)
    legacy_menu = _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=LEGACY_MENU_KEY)
    if new_menu and not legacy_menu:
        _exec(
            bind,
            "UPDATE sys_menu SET menu_key = :old_key, title = :title, page_key = :page_key, perm_code = :perm "
            "WHERE id = :id",
            old_key=LEGACY_MENU_KEY,
            title="任务模板",
            page_key=LEGACY_PAGE_KEY,
            perm=LEGACY_MENU_CODE,
            id=new_menu,
        )
    if _has_table(bind, "sys_page"):
        new_page = _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=NEW_PAGE_KEY)
        legacy_page = _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=LEGACY_PAGE_KEY)
        if new_page and not legacy_page:
            _exec(
                bind,
                "UPDATE sys_page SET page_key = :old_key, menu_key = :menu_key, path = :path, route_name = :route_name, "
                "name = :name WHERE id = :id",
                old_key=LEGACY_PAGE_KEY,
                menu_key=LEGACY_MENU_KEY,
                path="/task/templates",
                route_name="task-templates",
                name="任务模板",
                id=new_page,
            )
