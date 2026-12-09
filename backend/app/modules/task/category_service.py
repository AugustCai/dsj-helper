"""任务分类业务层（docs/22 §4：CRUD / render / 统计 / 单向变更 / AI 草稿）。

替代已删除的 `task/templates.py` 与 `service.py` 里的「模板 CRUD」段。分三层：

| 层 | 文件 | 职责 |
|---|---|---|
| 主数据 + 渲染 + 校验 | `task/categories.py`（A 交付） | 12 条内置分类常量、Jinja2 渲染器、模板规范校验、查库工具 |
| 业务 + 接口 | **本文件** | CRUD、正文渲染给前端、统计口径（§4.5）、单向变更（§4.6）、AI 草稿落库与降级 |
| 路由 | `task/router.py` | `/task-categories*`、`/tasks/{id}/category`、`/tasks/ai-draft` |

## 关键口径（改代码前必读）

1. **错误码必须带 `error` 子码**：`categories.validate_template()` 抛的是「422 + detail.error」，
   但前端/测试按 `code` 判定（本项目的 `AppError` 全局 handler 输出 `{code,message,detail,trace_id}`，
   `code` 恒为 `VALIDATION_ERROR`）。本文件的 `_as_category_error()` 把 `detail.error` **提升为顶层 code**
   （`TOO_MANY_VARIABLES` / `TEMPLATE_SYNTAX` / …），前端不用再钻进 detail 里判。
2. **不物理删除有引用的分类**：内置 → 409 `SYSTEM_CATEGORY`；被任务引用 → 409 `CATEGORY_IN_USE`。
3. **分类一级（`task_type`）有引用后锁定** → 409 `CATEGORY_TYPE_LOCKED`（§4.6.3）：否则历史任务会
   "一夜之间被改成另一个口径"，统计失真。
4. **统计必须走 `scope_clause`**：否则运维人员能看到全量分类分布（越权）。
5. **单向变更**（§4.6）：`ops → project` 允许、`project → ops` 409 `CATEGORY_TYPE_DOWNGRADE`，
   唯一例外是「`project_id IS NULL` 且从未产生过 7 态处理记录」的历史专项任务（§4.6.2）。
   **不重排正文**（评审 Q6）——只改分类与（跨一级时的）状态枚举。
6. **停用分类照常显示/统计**（历史数据要能看见），只是不能新建任务时选中。
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, conflict, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.modules.task import categories as cat
from app.modules.task import service as task_service
from app.modules.task.models import (
    ACT_RECEIVE,
    TASK_STATUS_CLOSED,
    TASK_STATUS_DRAFT,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_OPEN,
    TASK_STATUS_PENDING,
    TASK_STATUS_PENDING_RECEIVE,
    TASK_STATUS_PROCESSING,
    TASK_STATUS_RECEIVED,
    TASK_STATUS_RESOLVED,
    TASK_TYPE_OPS,
    TASK_TYPE_PROJECT,
    TASK_TYPES,
    Task,
    TaskCategory,
    TaskProgress,
)

logger = get_logger(__name__)

# ====================================================================== 常量
#: 「从未产生过 7 态处理记录」的判定集合（§4.6.2 例外规则）。
#: 注意与 `FLOW_ACTIONS` 的区别：`process`（纯补记，不改状态）**不算**——它不推进流程，
#: 历史专项任务被补记过一条说明，并不代表它进过工单闭环。
SEVEN_STATE_ACTIONS: tuple[str, ...] = (
    "receive",
    "assign",
    "start",
    "submit",
    "confirm",
    "reject",
    "reopen",
    "cancel",
)

#: 一级分类中文名（`categories.TYPE_LABELS` 的同口径副本，避免前端另写一份）
TYPE_LABELS: dict[str, str] = dict(cat.TYPE_LABELS)

#: ops → project 的状态映射（§4.6.1）：7 态工单 → 旧 6 态 Markdown。
#: `closed` 在入口就被拦了（409 TASK_CLOSED_IMMUTABLE），这里仍列出来是为了穷举可读。
OPS_TO_PROJECT_STATUS: dict[str, str] = {
    TASK_STATUS_PENDING_RECEIVE: TASK_STATUS_DRAFT,
    TASK_STATUS_RECEIVED: TASK_STATUS_OPEN,
    "assigned": TASK_STATUS_OPEN,
    TASK_STATUS_PROCESSING: TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_RESOLVED: TASK_STATUS_RESOLVED,
    TASK_STATUS_CLOSED: TASK_STATUS_CLOSED,
}

#: project → ops 的状态映射（§4.6.2 例外）：**只对「无专项归属 + 未进过 7 态」的历史任务**生效。
#: `open → received` 需同时补 `received_by = created_by`（谁创建谁负责，D5）。
PROJECT_TO_OPS_STATUS: dict[str, str] = {
    TASK_STATUS_OPEN: TASK_STATUS_RECEIVED,
    TASK_STATUS_IN_PROGRESS: TASK_STATUS_PROCESSING,
    TASK_STATUS_PENDING: TASK_STATUS_RECEIVED,
    TASK_STATUS_RESOLVED: TASK_STATUS_RESOLVED,
    TASK_STATUS_CLOSED: TASK_STATUS_CLOSED,
    TASK_STATUS_DRAFT: TASK_STATUS_PENDING_RECEIVE,
}

#: 分类名称/说明长度（与列宽 & 前端表单一致）
MAX_NAME_CHARS = cat.MAX_NAME_CHARS
MAX_DESCRIPTION_CHARS = cat.MAX_DESCRIPTION_CHARS


# ====================================================================== 错误码兼容层
def _as_category_error(exc: AppError) -> AppError:
    """把 `categories.validate_template()` 的 422（`detail.error` 子码）提升成**顶层 code**。

    A 的 `validate_template()` 抛的是 `validation_error(msg, {"error": "TOO_MANY_VARIABLES"})`，
    全局 handler 输出 `{code: "VALIDATION_ERROR", detail: {"error": "TOO_MANY_VARIABLES"}}`。
    分类接口的调用方（前端提示、测试断言）需要直接看到 `TOO_MANY_VARIABLES` 这类**具体码**，
    否则"变量太多"和"正文太长"在前端无法区分。这里只在本模块的入口做一次转换，
    不去改 `categories.py`（那是 A 的可写范围）。
    """
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict):
        code = detail.get("error")
        if code:
            return AppError(str(code), exc.message, exc.status_code, detail)
    return exc


def _validate(content: str, variables: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """校验 + 归一化变量定义；错误码提升到顶层（见 `_as_category_error`）。"""
    try:
        return cat.validate_template(content or "", variables or [])
    except AppError as exc:
        raise _as_category_error(exc) from exc


def _validate_collection(content: str, variables: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], list[str]]:
    """同 `_validate`，但额外返回**不阻断保存**的提示（AI 草稿用）。"""
    try:
        return cat.validate_collection(content or "", variables or [])
    except AppError as exc:
        raise _as_category_error(exc) from exc


def _normalize_type(task_type: str | None, *, default: str = TASK_TYPE_OPS) -> str:
    value = (task_type or "").strip()
    if not value:
        return default
    if value not in TASK_TYPES:
        raise validation_error(f"一级分类只能是 ops（运维任务）或 project（专项任务），当前是 {value}")
    return value


def _hit_jinja_control(content: str | None) -> bool:
    """AI 生成的正文里是否夹带了 `{% %}` 控制语句（§3.4 禁止；渲染前必须剔除）。"""
    text = content or ""
    return "{%" in text or "%}" in text or "{#" in text or "#}" in text


def strip_jinja_control(content: str | None) -> str:
    """剔除 `{% ... %}` / `{# ... #}` 控制语句（AI 结果规整用，§8.1 风险表「后端二次规整」）。

    只删语句本身、保留其余文字：模板规范禁止控制语句（简化用户心智 + 避免注入），
    但 AI 偶尔仍会输出，直接 422 让用户改一排大括号体验很差——先清理再让用户确认。
    """
    import re

    text = content or ""
    text = re.sub(r"\{%-?.*?-?%\}", "", text, flags=re.S)
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    return text


def _clip_template(text: str) -> tuple[str, bool]:
    """把正文截断到 `MAX_TEMPLATE_CHARS` / `MAX_TEMPLATE_LINES`（AI 结果用），返回 (text, truncated)。"""
    truncated = False
    lines = (text or "").splitlines()
    if len(lines) > cat.MAX_TEMPLATE_LINES:
        lines = lines[: cat.MAX_TEMPLATE_LINES]
        truncated = True
    out = "\n".join(lines)
    if len(out) > cat.MAX_TEMPLATE_CHARS:
        out = out[: cat.MAX_TEMPLATE_CHARS]
        truncated = True
    return out, truncated


# ====================================================================== 序列化
def serialize_category(row: Any, *, task_count: int | None = None, with_content: bool = True) -> dict[str, Any]:
    """分类出参（**所有**分类接口的统一形状，前端只认这一份）。

    字段口径（前端 `api/taskCategory.ts` 与 `docs/22 §4.3` 对齐）：

    | 字段 | 说明 |
    |---|---|
    | `id` / `task_type` / `code` / `name` / `description` | 主数据 |
    | `path_label` | 「运维任务 / 数据接入」（下拉与列表的分类列直接显示） |
    | `is_system` | 内置分类：可改模板/说明，**不可删除**，code 不可改 |
    | `enabled` | 停用后不在新建任务下拉出现，存量任务照常显示（老库迁移转出的 `custom_*` 是停用自定义项） |
    | `content_template` / `variables` | 正文模板与业务变量（变量数 ≤5） |
    | `system_variables` | 系统变量字典（前端填空区上方展示"标题/日期自动带入"） |
    | `has_template` / `template_lines` / `template_chars` / `variable_count` | 维护页列表列 |
    | `task_count` | 引用该分类的任务数（列表接口一次 GROUP BY 出来，不逐行查） |
    | `type_locked` | 有任务引用 → 一级锁定（前端据此禁用"所属一级"单选框） |
    """
    variables = cat.normalize_variables(getattr(row, "variables_json", None) or [])
    content = getattr(row, "content_template", "") or ""
    stats = cat.template_stats(content)
    task_type = getattr(row, "task_type", None) or TASK_TYPE_OPS
    out: dict[str, Any] = {
        "id": int(getattr(row, "id", 0) or 0),
        "task_type": task_type,
        "task_type_label": TYPE_LABELS.get(task_type, task_type),
        "code": getattr(row, "code", "") or "",
        "name": getattr(row, "name", "") or "",
        "description": getattr(row, "description", "") or "",
        "path_label": cat.category_path(row),
        "is_system": bool(getattr(row, "is_system", False)),
        "enabled": bool(getattr(row, "enabled", True)),
        "sort": int(getattr(row, "sort", 0) or 0),
        "content_template": content if with_content else None,
        "variables": variables,
        "variable_count": len(variables),
        "system_variables": dict(cat.SYSTEM_VARIABLES),
        "has_template": bool(content.strip()),
        "template_lines": stats["lines"],
        "template_chars": stats["chars"],
        "created_at": as_iso(getattr(row, "created_at", None)),
        "updated_at": as_iso(getattr(row, "updated_at", None)),
    }
    if task_count is not None:
        out["task_count"] = int(task_count)
        out["type_locked"] = int(task_count) > 0
    else:
        out["task_count"] = None
        out["type_locked"] = False
    return out


def _task_count_map(db: Session, category_ids: list[int] | None = None) -> dict[int, int]:
    """一次 GROUP BY 取每个分类的任务数（§4.5.3：禁止 N+1）。"""
    stmt = select(Task.category_id, func.count()).group_by(Task.category_id)
    if category_ids:
        stmt = stmt.where(Task.category_id.in_([int(i) for i in category_ids]))
    try:
        rows = db.execute(stmt).all()
    except Exception as exc:  # noqa: BLE001 - task 表缺失（极端情况）时不影响分类列表
        logger.debug("task count by category failed: %s", exc)
        return {}
    return {int(r[0]): int(r[1]) for r in rows if r[0] is not None}


def _total_task_count(db: Session) -> int:
    try:
        return int(db.execute(select(func.count()).select_from(Task)).scalar() or 0)
    except Exception:  # noqa: BLE001
        return 0


def _get_or_404(db: Session, category_id: int) -> TaskCategory:
    row = cat.get_category(db, category_id)
    if row is None:
        raise not_found("任务分类")
    return row


def get_category_row(db: Session, category_id: int) -> TaskCategory:
    """取分类行（不存在 → 404），供别的模块（如 service.create_task）复用。"""
    return _get_or_404(db, category_id)


# ====================================================================== 查询（下拉 / 维护页）
def list_categories(
    db: Session,
    *,
    task_type: str | None = None,
    include_disabled: bool = False,
    keyword: str | None = None,
) -> dict[str, Any]:
    """分类列表（`GET /task-categories`）：按一级 + 排序返回，**带一次 GROUP BY 的 task_count**。

    - `include_disabled=False`（默认）只返回启用项 —— 新建任务下拉不能选停用的；
    - 默认**按 `task_type` 分组顺序**（project 在前、ops 在后）+ `sort` + `id`：
      前端 `el-cascader` 直接按顺序渲染两级，不需要再排；
    - **一次** `SELECT ... GROUP BY category_id` 拿任务数（§4.5.3 禁止 N+1），
      不逐条查；空分类也返回（用户配了就应看见）。
    """
    stmt = select(TaskCategory)
    tt = (task_type or "").strip()
    if tt and tt not in ("all", ""):
        stmt = stmt.where(TaskCategory.task_type == _normalize_type(tt))
    if not include_disabled:
        stmt = stmt.where(TaskCategory.enabled.is_(True))
    if keyword and keyword.strip():
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(TaskCategory.name.like(like), TaskCategory.code.like(like), TaskCategory.description.like(like)))
    stmt = stmt.order_by(
        # project 在前（专项任务是一级里的"第一个 tab"），再按 sort / id
        (TaskCategory.task_type == TASK_TYPE_PROJECT).desc(),
        TaskCategory.sort.asc(),
        TaskCategory.id.asc(),
    )
    rows = list(db.execute(stmt).scalars().all())
    counts = _task_count_map(db)
    items = [serialize_category(r, task_count=counts.get(int(r.id), 0)) for r in rows]
    return {"items": items, "total": len(items)}


def grouped_categories(db: Session, *, include_disabled: bool = False) -> list[dict[str, Any]]:
    """按一级分组的下拉数据（`[{task_type, label, items:[...]}]`），前端级联选择器直接使用。"""
    data = list_categories(db, include_disabled=include_disabled)
    groups: dict[str, list[dict[str, Any]]] = {TASK_TYPE_PROJECT: [], TASK_TYPE_OPS: []}
    for item in data["items"]:
        groups.setdefault(item["task_type"], []).append(item)
    return [
        {"task_type": tt, "label": TYPE_LABELS.get(tt, tt), "items": items}
        for tt, items in groups.items()
        if items or tt == TASK_TYPE_OPS  # 运维任务恒显示（兜底分类一定在）
    ]


def get_category(db: Session, category_id: int) -> dict[str, Any]:
    """分类详情（`GET /task-categories/{id}`），带 `task_count` 与 `type_locked`。"""
    row = _get_or_404(db, category_id)
    counts = _task_count_map(db, [int(row.id)])
    return serialize_category(row, task_count=counts.get(int(row.id), 0))


def render_for_task(
    db: Session,
    category_id: int,
    *,
    title: str = "",
    reporter_name: str = "",
    due_at: datetime | str | None = None,
) -> dict[str, Any]:
    """`GET /task-categories/{id}/render`：把分类正文渲染成「系统变量已填、业务变量留空」的初稿。

    返回（§4.3）::

        {
          "task_type": "ops", "code": "ops_auth", "name": "数据授权",
          "path_label": "运维任务 / 数据授权",
          "variables": [{name,label,type,required,placeholder}],
          "system_values": {title,today,reporter,due_date},
          "content": "申请人：\\n所需权限：\\n..."   # 业务变量留空占位
        }

    渲染永不抛错（`categories.render_template` 的兜底语义）：管理员写坏一个模板，
    也不能让建单弹窗打不开。
    """
    row = _get_or_404(db, category_id)
    rendered = cat.render_for_task(row, title=title, reporter_name=reporter_name, due_at=due_at)
    out = serialize_category(row, with_content=True)
    out.update(
        {
            "variables": rendered["variables"],
            "variable_count": len(rendered["variables"]),
            "system_values": rendered["system_values"],
            "content": rendered["content"],
            "plain": rendered["plain"],
        }
    )
    return out


# ====================================================================== 写入（建 / 改 / 删 / 恢复默认）
def _auto_code(db: Session) -> str:
    """自定义分类 code：`c_<uuid8>`（用户不填编码，§3.1 注）。撞号重试 5 次。"""
    for _ in range(5):
        code = f"c_{uuid.uuid4().hex[:8]}"
        exists = db.execute(select(TaskCategory.id).where(TaskCategory.code == code)).scalar()
        if exists is None:
            return code
    return f"c_{uuid.uuid4().hex[:12]}"  # pragma: no cover - 概率可忽略


def _assert_code_unique(db: Session, code: str, task_type: str, *, exclude_id: int | None = None) -> None:
    stmt = select(TaskCategory.id).where(TaskCategory.code == code)
    if exclude_id:
        stmt = stmt.where(TaskCategory.id != int(exclude_id))
    if db.execute(stmt.limit(1)).scalar() is not None:
        raise conflict("CATEGORY_CODE_EXISTS", f"分类编码「{code}」已被占用，请换一个")


def _clean_name(name: str | None) -> str:
    text = (name or "").strip()
    if not text:
        raise validation_error("分类名称不能为空")
    if len(text) > MAX_NAME_CHARS:
        raise validation_error(f"分类名称最多 {MAX_NAME_CHARS} 个字，当前 {len(text)} 个")
    return text


def _clean_description(description: str | None) -> str:
    text = (description or "").strip()
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise validation_error(f"一句话说明最多 {MAX_DESCRIPTION_CHARS} 个字，当前 {len(text)} 个")
    return text


def create_category(
    db: Session,
    user: Any,
    *,
    name: str,
    task_type: str = TASK_TYPE_OPS,
    description: str = "",
    content_template: str = "",
    variables: list[dict[str, Any]] | None = None,
    code: str | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    """新建分类（`POST /task-categories`）：**不填 code**（自动 `c_<uuid8>`），模板走统一校验。

    - 名称必填、≤32 字；说明 ≤120 字；
    - 正文模板校验（行数/字数/变量数 ≤5/变量名/禁止 `{% %}`/引用必须声明），失败 422 带具体子码；
    - 排序默认排在同级最后（`max(sort)+1`），管理员可在维护页拖/改。
    """
    tt = _normalize_type(task_type)
    clean_name = _clean_name(name)
    clean_desc = _clean_description(description)
    template = content_template or ""
    normalized = _validate(template, variables)
    final_code = (code or "").strip() or _auto_code(db)
    if not cat.VARIABLE_NAME_RE.match(final_code) and not final_code.isalnum() and "_" not in final_code:
        # 编码只用于迁移/审计/对外稳定引用，宽松校验但禁止明显非法字符
        raise validation_error(f"分类编码「{final_code}」不合法（只允许小写字母/数字/下划线）")
    _assert_code_unique(db, final_code, tt)
    max_sort = db.execute(
        select(func.max(TaskCategory.sort)).where(TaskCategory.task_type == tt)
    ).scalar()
    row = TaskCategory(
        task_type=tt,
        code=final_code[:32],
        name=clean_name[:64],
        description=clean_desc,
        content_template=template,
        variables_json=normalized or None,
        is_system=False,
        enabled=bool(enabled),
        sort=int(max_sort or 0) + 1,
    )
    db.add(row)
    db.flush()
    _audit(db, user, "task_category.create", "task_category", row.id, after={"code": row.code, "name": row.name, "task_type": tt})
    db.flush()
    return serialize_category(row, task_count=0)


def update_category(
    db: Session,
    user: Any,
    category_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
    content_template: str | None = None,
    variables: list[dict[str, Any]] | None = None,
    task_type: str | None = None,
    code: str | None = None,
    enabled: bool | None = None,
    sort: int | None = None,
) -> dict[str, Any]:
    """更新分类（`PUT /task-categories/{id}`，PATCH 也走这里）。

    三条硬约束（§4.6.3 / §5.3）：

    1. **内置分类 code 不可改** → 409 `SYSTEM_CATEGORY_CODE_IMMUTABLE`；
    2. **有任务引用时一级（task_type）不可改** → 409 `CATEGORY_TYPE_LOCKED`；
    3. 模板要过统一校验（与新建同口径）。
    """
    row = _get_or_404(db, category_id)
    counts = _task_count_map(db, [int(row.id)])
    in_use = int(counts.get(int(row.id), 0))
    before: dict[str, Any] = {}
    changed: dict[str, Any] = {}

    if task_type is not None:
        tt = _normalize_type(task_type)
        if tt != row.task_type:
            if bool(row.is_system):
                raise conflict("SYSTEM_CATEGORY", "内置分类不允许修改所属一级（请新建一个自定义分类）")
            if in_use > 0:
                raise conflict(
                    "CATEGORY_TYPE_LOCKED",
                    f"该分类下已有 {in_use} 个任务，所属一级已被锁定（改了会让历史任务口径突变）；如需换一级请新建分类",
                    {"task_count": in_use, "task_type": row.task_type},
                )
            before["task_type"] = row.task_type
            changed["task_type"] = tt
            row.task_type = tt

    if code is not None:
        new_code = (code or "").strip()
        if new_code and new_code != row.code:
            if bool(row.is_system):
                raise conflict("SYSTEM_CATEGORY_CODE_IMMUTABLE", "内置分类的编码不可修改")
            _assert_code_unique(db, new_code, row.task_type, exclude_id=int(row.id))
            before["code"] = row.code
            changed["code"] = new_code
            row.code = new_code[:32]

    if name is not None:
        clean_name = _clean_name(name)
        if clean_name != row.name:
            before["name"] = row.name
            changed["name"] = clean_name
            row.name = clean_name[:64]

    if description is not None:
        clean_desc = _clean_description(description)
        if clean_desc != (row.description or ""):
            before["description"] = row.description
            changed["description"] = clean_desc
            row.description = clean_desc

    # 模板与变量：任一变就整体重新校验（模板引用变量 + 变量定义必须自洽）
    if content_template is not None or variables is not None:
        template = content_template if content_template is not None else (row.content_template or "")
        var_defs = variables if variables is not None else (row.variables_json or [])
        normalized = _validate(template, var_defs)
        if template != (row.content_template or ""):
            before["content_template"] = bool(row.content_template)
            changed["content_template"] = True
            row.content_template = template
        if normalized != cat.normalize_variables(row.variables_json or []):
            before["variables"] = len(row.variables_json or [])
            changed["variables"] = len(normalized)
            row.variables_json = normalized or None

    if enabled is not None and bool(enabled) != bool(row.enabled):
        before["enabled"] = bool(row.enabled)
        changed["enabled"] = bool(enabled)
        row.enabled = bool(enabled)

    if sort is not None and int(sort) != int(row.sort or 0):
        before["sort"] = row.sort
        changed["sort"] = int(sort)
        row.sort = int(sort)

    row.updated_at = now_utc()
    db.flush()
    if changed:
        _audit(db, user, "task_category.update", "task_category", row.id, after=changed, extra={"before": before})
        db.flush()
    return serialize_category(row, task_count=in_use)


def set_enabled(db: Session, user: Any, category_id: int, *, enabled: bool) -> dict[str, Any]:
    """启用 / 停用（`PATCH /task-categories/{id}` 的按钮语义）。

    停用**不影响存量任务**（`serialize_brief` 走 join 实时取名，停用分类照常显示），
    只是不再出现在新建任务下拉里。
    """
    row = _get_or_404(db, category_id)
    if bool(row.enabled) == bool(enabled):
        return serialize_category(row, task_count=_task_count_map(db, [int(row.id)]).get(int(row.id), 0))
    row.enabled = bool(enabled)
    row.updated_at = now_utc()
    db.flush()
    _audit(db, user, "task_category.update", "task_category", row.id, after={"enabled": bool(enabled)})
    db.flush()
    return serialize_category(row, task_count=_task_count_map(db, [int(row.id)]).get(int(row.id), 0))


def delete_category(db: Session, user: Any, category_id: int) -> dict[str, Any]:
    """删除分类（`DELETE /task-categories/{id}`）。

    - 内置分类 → 409 `SYSTEM_CATEGORY`（只能停用，§4.2）；
    - 有任务引用 → 409 `CATEGORY_IN_USE`，提示「先改为其他分类或停用」（§5.3）；
    - 删除是**物理删除**，但只对"没被任何任务用过"的自定义分类生效 ——
      `task.category_id` 是 NOT NULL 列且分类不允许孤儿，所以存在引用时根本删不掉。
    """
    row = _get_or_404(db, category_id)
    if bool(row.is_system):
        raise conflict("SYSTEM_CATEGORY", "内置分类不能删除，可停用")
    in_use = int(_task_count_map(db, [int(row.id)]).get(int(row.id), 0))
    if in_use > 0:
        raise conflict(
            "CATEGORY_IN_USE",
            f"该分类下已有 {in_use} 个任务，不能删除；请先把这些任务改为其他分类，或直接停用该分类",
            {"task_count": in_use},
        )
    payload = {"id": int(row.id), "code": row.code, "name": row.name}
    db.delete(row)
    db.flush()
    _audit(db, user, "task_category.delete", "task_category", payload["id"], after=payload)
    db.flush()
    return {"ok": True, **payload}


def reset_category(db: Session, user: Any, category_id: int) -> dict[str, Any]:
    """恢复默认（`POST /task-categories/{id}/reset`）：仅内置分类，按 `BUILTIN_TASK_CATEGORIES` 还原。

    **只还原内容类字段**（名称/说明/正文模板/变量），不碰 `enabled` / `sort` ——
    管理员把某个内置分类停用/拖到后面是"分类管理"的决策，不该被「恢复默认模板」一并清掉。
    自定义分类没有"默认值"可言 → 422。
    """
    row = _get_or_404(db, category_id)
    if not bool(row.is_system):
        raise validation_error("只有内置分类支持「恢复默认」；自定义分类请直接编辑")
    builtin = cat.get_builtin_category(row.code)
    if builtin is None:
        # 内置标记但 code 不在常量里（人工改过 code）→ 不能瞎猜默认值
        raise validation_error(f"内置分类「{row.code}」没有默认内容可恢复")
    row.name = builtin["name"]
    row.description = builtin["description"]
    row.content_template = builtin["content_template"]
    row.variables_json = builtin["variables"] or None
    row.task_type = builtin["task_type"]
    row.updated_at = now_utc()
    db.flush()
    _audit(db, user, "task_category.reset", "task_category", row.id, after={"reset": True, "code": row.code})
    db.flush()
    return serialize_category(row, task_count=_task_count_map(db, [int(row.id)]).get(int(row.id), 0))


# ====================================================================== 统计（§4.5）
def category_stats(
    db: Session,
    user: Any,
    *,
    status: str | None = None,
    task_type: str | None = None,
    keyword: str | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
) -> dict[str, Any]:
    """按分类统计（`GET /task-categories/stats`，§4.5.1 口径）。

    | 指标 | 口径 |
    |---|---|
    | `total` | `COUNT(*)`（受数据范围 `scope_clause` 过滤） |
    | `active` | 未闭环 = `status != 'closed'`（`resolved` 待确认也算未闭环，与工作台待办一致） |
    | `closed` | `status = 'closed'` |
    | `overdue` | `closed_at IS NULL AND due_at < now`（沿用列表 `overdue()` 口径） |
    | `avg_hours` | 已关闭任务的 `AVG(closed_at - created_at)`，单位小时、保留 1 位；无已关闭任务时 null |

    **实现约束（§4.5.3，有测试守）**：

    - 最多 **2 条 SQL**：① 分类主表 `LEFT JOIN` 任务一次分组聚合；② 兜底（极端方言不支持
      `timediff` 时）单独算平均时长；
    - `LEFT JOIN` 保证 12 条都在（含 0 任务）—— 否则用户以为没配；
    - 停用分类照常统计（历史数据要能看见），额外返回 `enabled=false` 供前端灰显；
    - **必须** `scope_clause(db, user)`，否则运维人员能看到全量分类分布（越权）。

    `from_/to` 是任务 `created_at` 的时间窗（列表 KPI 用当前筛选条件），不传 = 全部。
    """
    enabled_only = True  # 统计要含停用分类（历史数据可见），这里显式写出来便于阅读
    from sqlalchemy import case

    from app.modules.task.service import scope_clause

    now = now_utc()

    # ---- 分类主表 + 范围过滤后的任务：一次分组聚合 ----
    task_clause = scope_clause(db, user)
    join_on = Task.category_id == TaskCategory.id
    conditions = []
    if task_clause is not None:
        conditions.append(task_clause)
    statuses = [s.strip() for s in (status or "").split(",") if s.strip()]
    if statuses:
        conditions.append(Task.status.in_(statuses))
    if from_ is not None:
        conditions.append(Task.created_at >= from_)
    if to is not None:
        conditions.append(Task.created_at <= to)

    # 用 SQL 条件聚合一次算 total / active / closed / overdue（§4.5.3：最多 2 条 SQL）
    total_expr = func.count(Task.id)
    active_expr = func.sum(case((Task.status != TASK_STATUS_CLOSED, 1), else_=0))
    closed_expr = func.sum(case((Task.status == TASK_STATUS_CLOSED, 1), else_=0))
    overdue_expr = func.sum(case((Task.closed_at.is_(None) & (Task.due_at.isnot(None)) & (Task.due_at < now), 1), else_=0))

    stmt = (
        select(
            TaskCategory.id,
            total_expr.label("total"),
            active_expr.label("active"),
            closed_expr.label("closed"),
            overdue_expr.label("overdue"),
        )
        .select_from(TaskCategory)
        .outerjoin(Task, and_join(join_on, *conditions))
        .group_by(TaskCategory.id)
    )

    cat_clause = []
    tt = (task_type or "").strip()
    if tt and tt not in ("all", ""):
        cat_clause.append(TaskCategory.task_type == _normalize_type(tt))
    if keyword and keyword.strip():
        like = f"%{keyword.strip()}%"
        cat_clause.append(or_(TaskCategory.name.like(like), TaskCategory.code.like(like)))
    if cat_clause:
        stmt = stmt.where(*cat_clause)

    rows = db.execute(stmt).all()
    buckets = {int(r[0]): {"total": int(r[1] or 0), "active": int(r[2] or 0), "closed": int(r[3] or 0), "overdue": int(r[4] or 0)} for r in rows}

    # ---- 平均处理时长：单独一条 SQL（聚合已关闭任务的 closed_at - created_at 不好用同一表达式跨方言表达） ----
    avg_map: dict[int, float | None] = {}
    try:
        dur_stmt = select(Task.category_id, Task.created_at, Task.closed_at).where(
            Task.status == TASK_STATUS_CLOSED, Task.closed_at.isnot(None), Task.created_at.isnot(None)
        )
        if task_clause is not None:
            dur_stmt = dur_stmt.where(task_clause)
        if from_ is not None:
            dur_stmt = dur_stmt.where(Task.created_at >= from_)
        if to is not None:
            dur_stmt = dur_stmt.where(Task.created_at <= to)
        acc: dict[int, list[float]] = {}
        for cid, created_at, closed_at in db.execute(dur_stmt).all():
            if cid is None or created_at is None or closed_at is None:
                continue
            hours = (closed_at - created_at).total_seconds() / 3600.0
            acc.setdefault(int(cid), []).append(hours)
        avg_map = {cid: round(sum(v) / len(v), 1) for cid, v in acc.items() if v}
    except Exception as exc:  # noqa: BLE001 - 平均时长算不出来不应让统计接口 500
        logger.debug("category avg duration failed: %s", exc)
        avg_map = {}

    # ---- 补全分类信息（含 0 任务、停用分类） ----
    cat_rows = list(db.execute(select(TaskCategory).order_by(TaskCategory.task_type.desc(), TaskCategory.sort.asc(), TaskCategory.id.asc())).scalars().all())
    cat_rows = [
        r
        for r in cat_rows
        if (not tt or tt in ("all", "") or r.task_type == tt) and (not keyword or keyword.strip() == "" or keyword.strip() in (r.name or ""))
    ]
    items: list[dict[str, Any]] = []
    totals = {"total": 0, "active": 0, "closed": 0, "overdue": 0}
    for row in cat_rows:
        bucket = buckets.get(int(row.id), {"total": 0, "active": 0, "closed": 0, "overdue": 0})
        for k in totals:
            totals[k] += bucket[k]
        items.append(
            {
                "category_id": int(row.id),
                "category_code": row.code,
                "category_name": row.name,
                "category_path": cat.category_path(row),
                "task_type": row.task_type,
                "task_type_label": TYPE_LABELS.get(row.task_type, row.task_type),
                "enabled": bool(row.enabled),
                "is_system": bool(row.is_system),
                "sort": int(row.sort or 0),
                "total": bucket["total"],
                "active": bucket["active"],
                "closed": bucket["closed"],
                "overdue": bucket["overdue"],
                "avg_hours": avg_map.get(int(row.id)),
            }
        )
    # ---- 未归类兜底：历史脏数据（category_id 指向不存在分类）也要能被看见 ----
    known = {int(r.id) for r in cat_rows}
    stray = {cid: b for cid, b in buckets.items() if cid not in known}
    if stray:
        stray_total = {k: sum(b[k] for b in stray.values()) for k in ("total", "active", "closed", "overdue")}
        if stray_total["total"]:
            for k in totals:
                totals[k] += stray_total[k]
            items.append(
                {
                    "category_id": None,
                    "category_code": None,
                    "category_name": "未归类",
                    "category_path": "未归类（历史数据）",
                    "task_type": None,
                    "task_type_label": "",
                    "enabled": False,
                    "is_system": False,
                    "sort": 9999,
                    "total": stray_total["total"],
                    "active": stray_total["active"],
                    "closed": stray_total["closed"],
                    "overdue": stray_total["overdue"],
                    "avg_hours": None,
                }
            )
    return {"items": items, "total": totals["total"], "totals": totals}


def and_join(join_on: Any, *conditions: Any) -> Any:
    """`LEFT JOIN ... ON (join_on AND cond1 AND cond2 ...)`。

    范围/筛选条件必须写在 **ON** 里（而不是 WHERE）：写进 WHERE 会先过滤掉 `Task.id IS NULL`
    的行，`LEFT JOIN` 就退化成 `INNER JOIN`，0 任务的分类会整条消失（§4.5.3 明确要求它们也要返回）。
    """
    expr = join_on
    for cond in conditions:
        if cond is not None:
            expr = expr & cond
    return expr


# ====================================================================== 单向变更（§4.6）
def _has_seven_state_progress(db: Session, task_id: int) -> bool:
    """任务是否产生过 7 态处理记录（`receive/assign/start/submit/confirm/reject/reopen/cancel`）。"""
    found = db.execute(
        select(TaskProgress.id).where(TaskProgress.task_id == int(task_id), TaskProgress.action.in_(SEVEN_STATE_ACTIONS)).limit(1)
    ).scalar()
    return found is not None


def _has_active_subtasks(db: Session, task_id: int) -> bool:
    """是否存在**未取消**的实施步骤（取消 = 视同没有步骤，与 AGENTS.md §5.19 / v2.4 同口径）。"""
    try:
        from app.modules.task.models import TaskSubtask
    except ImportError:  # pragma: no cover
        return False
    found = db.execute(
        select(TaskSubtask.id).where(TaskSubtask.task_id == int(task_id), TaskSubtask.status != "canceled").limit(1)
    ).scalar()
    return found is not None


def change_task_category(
    db: Session,
    user: Any,
    task_id: int,
    category_id: int,
    *,
    note: str | None = None,
    request: Any | None = None,
    skip_permission: bool = False,
) -> dict[str, Any]:
    """变更任务分类（`POST /tasks/{id}/category`，docs/22 §4.6）。

    逐条实现 §4.6 的规则与副作用（**缺一项都算 bug**）：

    1. 已关闭 → 409 `TASK_CLOSED_IMMUTABLE`（闭环不可改，沿用现有口径）；
    2. 权限：沿用 `_assert_can_edit`（创建人/接收人/负责人/协作者/管理员）；
    3. 目标分类不存在 → 404；**停用** → 422 `CATEGORY_DISABLED`；
    4. 同 `task_type` → 直接换 `category_id`；
    5. `ops → project`：`project_id` 非空 → 409；有未取消子任务 → 409 `HAS_SUBTASKS_CANNOT_CONVERT`；
       否则 `task_type=project` 并按 `OPS_TO_PROJECT_STATUS` 映射状态；
    6. `project → ops`：仅当 `project_id IS NULL` 且从未产生 7 态处理记录才允许
       （否则 409 `CATEGORY_TYPE_DOWNGRADE`），允许时按 `PROJECT_TO_OPS_STATUS` 映射；
    7. **不重排正文**（评审 Q6）：`content_md` / 问题描述一字不动；
    8. 写 `task_activity(action=change_category)` + 审计 `task.category.change` + 通知相关人（排除操作人）；
    9. 同步 `template_code = 新分类 code`（审计快照）。

    返回 `{task_id, task_no, status, task_type, category_id, category_code, category_name, category_path,
    from_category, to_category, status_changed, task_type_changed}`。
    """
    row = task_service.get_task_or_404(db, task_id, user)
    if str(row.status) == TASK_STATUS_CLOSED:
        raise conflict(
            "TASK_CLOSED_IMMUTABLE",
            "任务已关闭，不能变更分类（闭环任务不可改）",
            {"task_no": row.task_no, "status": row.status},
        )
    if not skip_permission:
        task_service._assert_can_edit(db, row, user)  # noqa: SLF001 - 同模块复用编辑权限口径

    target = cat.get_category(db, category_id)
    if target is None:
        # detail 与建单链路保持同形（都带 category_id），前端可复用同一处错误处理
        raise validation_error(f"任务分类不存在：{category_id}", {"error": "CATEGORY_NOT_FOUND", "category_id": int(category_id)})
    if not bool(target.enabled):
        raise validation_error(
            f"分类「{target.name}」已停用，不能用于变更", {"error": "CATEGORY_DISABLED", "category_id": int(target.id)}
        )

    old = cat.get_category(db, int(row.category_id))
    from_tt = getattr(row, "task_type", None) or TASK_TYPE_OPS
    to_tt = target.task_type or TASK_TYPE_OPS
    if old is not None and int(old.id) == int(target.id) and from_tt == to_tt:
        # 幂等：目标就是当前分类 → 不改任何东西（不写活动/审计，避免刷日志）
        return {
            "task_id": int(row.id),
            "task_no": row.task_no,
            "status": row.status,
            "task_type": from_tt,
            "category_id": int(target.id),
            "category_code": target.code,
            "category_name": target.name,
            "category_path": cat.category_path(target),
            "from_category": _brief_category(old),
            "to_category": _brief_category(target),
            "status_changed": False,
            "task_type_changed": False,
            "unchanged": True,
        }

    old_status = row.status
    status_changed = False

    if to_tt == from_tt:
        # ---- 同 task_type：直接换（§4.6.1 第一行）
        pass
    elif from_tt == TASK_TYPE_OPS and to_tt == TASK_TYPE_PROJECT:
        # ---- ops → project（§4.6.1 第二行，允许）
        if getattr(row, "project_id", None):
            raise conflict(
                "TASK_IN_PROJECT",
                "该任务已归入某个专项，不能再改为专项任务分类（请先移出专项）",
                {"project_id": int(row.project_id)},
            )
        if _has_active_subtasks(db, row.id):
            raise conflict(
                "HAS_SUBTASKS_CANNOT_CONVERT",
                "该任务还有实施步骤，不能改为专项任务；请先取消或删除这些步骤",
                {"task_id": int(row.id)},
            )
        row.task_type = TASK_TYPE_PROJECT
        new_status = OPS_TO_PROJECT_STATUS.get(old_status)
        if new_status and new_status != old_status:
            row.status = new_status
            status_changed = True
    else:
        # ---- project → ops（§4.6.2 唯一例外）
        if getattr(row, "project_id", None):
            raise conflict(
                "CATEGORY_TYPE_DOWNGRADE",
                "专项任务不能改回运维任务（请先把任务移出专项，并在新建时选择运维分类）",
                {"category_id": int(category_id), "project_id": int(row.project_id), "reason": "in_project"},
            )
        if _has_seven_state_progress(db, row.id):
            raise conflict(
                "CATEGORY_TYPE_DOWNGRADE",
                "专项任务不能改回运维任务（该任务已产生运维处理记录）",
                {"category_id": int(category_id), "reason": "has_flow_progress"},
            )
        row.task_type = TASK_TYPE_OPS
        new_status = PROJECT_TO_OPS_STATUS.get(old_status)
        if new_status and new_status != old_status:
            row.status = new_status
            status_changed = True
            # open/pending → received 需要补「谁接收的」：谁创建谁负责（D5）
            if new_status == TASK_STATUS_RECEIVED and not getattr(row, "received_by", None):
                if getattr(row, "created_by", None):
                    row.received_by = int(row.created_by)
                row.received_at = now_utc()
        # 状态映射里 resolved/closed 保持不动；已关闭在上面被拦，这里只剩 resolved
        if row.status == TASK_STATUS_RESOLVED and getattr(row, "resolved_at", None) is None:
            row.resolved_at = now_utc()

    row.category_id = int(target.id)
    # `template_code` 是审计快照（§3.3）：跟着新分类走，便于历史回溯与回滚
    row.template_code = (target.code or "")[:32]
    row.updated_at = now_utc()
    db.flush()

    from_category = _brief_category(old)
    to_category = _brief_category(target)
    detail = {
        "from": from_category,
        "to": to_category,
        "from_status": old_status,
        "to_status": row.status,
        "task_type_changed": from_tt != to_tt,
        "from_task_type": from_tt,
        "to_task_type": row.task_type,
    }
    if note:
        detail["note"] = (note or "").strip()[:500]
    task_service.add_activity(db, row.id, user.id, "change_category", detail)
    task_service._audit(  # noqa: SLF001 - 同模块复用审计写入
        db,
        user,
        "task.category.change",
        "task",
        row.id,
        after={
            "from_category_id": from_category.get("category_id"),
            "to_category_id": to_category.get("category_id"),
            "from_path": from_category.get("category_path"),
            "to_path": to_category.get("category_path"),
            "task_type_changed": from_tt != to_tt,
            "from_task_type": from_tt,
            "to_task_type": row.task_type,
        },
    )
    db.flush()
    _notify_category_changed(db, row, user, from_category, to_category, from_tt, row.task_type)
    return {
        "task_id": int(row.id),
        "task_no": row.task_no,
        "status": row.status,
        "task_type": row.task_type,
        "category_id": int(target.id),
        "category_code": target.code,
        "category_name": target.name,
        "category_path": cat.category_path(target),
        "from_category": from_category,
        "to_category": to_category,
        "status_changed": status_changed,
        "task_type_changed": from_tt != to_tt,
        "unchanged": False,
    }


def _brief_category(category: Any) -> dict[str, Any] | None:
    """活动流/通知里用的分类摘要（id + code + 名称 + 路径）。"""
    if category is None:
        return None
    return {
        "category_id": int(getattr(category, "id", 0) or 0),
        "category_code": getattr(category, "code", "") or "",
        "category_name": getattr(category, "name", "") or "",
        "category_path": cat.category_path(category),
        "task_type": getattr(category, "task_type", None) or TASK_TYPE_OPS,
    }


def _notify_category_changed(
    db: Session,
    row: Task,
    user: Any,
    from_category: dict[str, Any] | None,
    to_category: dict[str, Any] | None,
    from_tt: str,
    to_tt: str,
) -> None:
    """通知相关人（§4.6.4 第 7 条）：创建人 / 接收人 / 负责人 / 协作者，**排除操作人本人**。"""
    targets: set[int] = set()
    for uid in (
        getattr(row, "created_by", None),
        getattr(row, "received_by", None),
        getattr(row, "assignee_id", None),
        getattr(row, "owner_id", None),
        getattr(row, "reporter_user_id", None),
    ):
        if uid:
            targets.add(int(uid))
    try:
        targets |= task_service.member_ids_of(db, row.id)
    except Exception:  # noqa: BLE001 - 成员表异常不影响变更
        pass
    targets.discard(int(user.id))
    targets.discard(0)
    if not targets:
        return
    from_path = (from_category or {}).get("category_path") or "未分类"
    to_path = (to_category or {}).get("category_path") or "未分类"
    extra = ""
    if from_tt != to_tt:
        extra = "；任务类型已变更，正文编辑器与流程随之切换"
    task_service._notify(  # noqa: SLF001 - 同模块复用站内通知
        db,
        user_ids=sorted(targets),
        title=f"任务分类变更：{row.task_no}",
        content=f"{user.display_name} 将任务「{row.title}」分类由『{from_path}』改为『{to_path}』{extra}。",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )


# ====================================================================== AI 草稿（§4.7）
def _rule_draft(task_type: str, brief: str, category_name: str | None) -> dict[str, Any]:
    """AI 不可用时的**规则骨架**（degraded=True）：按一级给通用正文 + 从 brief 抽 0~3 个变量。

    骨架刻意短（3~5 行），只做"提醒该写什么"，不硬套长模板——
    用户的原始描述（brief）追加在末尾，AI 恢复后可以再点一次生成。
    """
    text = (brief or "").strip()
    if task_type == TASK_TYPE_PROJECT:
        template = (
            "# {{title}}\n\n"
            "#### 背景\n- 专项：\n- 提出人：{{reporter}}　提出日期：{{today}}\n\n"
            "#### 范围\n- \n\n"
            "#### 推进计划\n- [ ] \n\n"
            "#### 风险与结论\n（完成后填写）\n"
        )
    else:
        template = (
            "问题现象：{{issue}}\n"
            "影响范围：\n"
            "处理方式：\n"
            "验证结果：\n"
        )
    variables: list[dict[str, Any]] = []
    if text:
        template = template + "\n备注：" + text[:200]
        variables = _rule_variables(task_type, text)
    return {
        "name_suggestion": (category_name or "").strip() or (text[:16] if text else ("专项工作" if task_type == TASK_TYPE_PROJECT else "运维工作")),
        "description": text[:120] if text else "AI 不可用，已按内置骨架生成，请手工调整",
        "content_template": template,
        "variables": variables,
        "degraded": True,
        "warnings": ["AI 不可用，已用内置骨架生成，请手工调整"],
        "model": None,
    }


def _rule_extract(brief: str, task_type: str) -> list[str]:
    """从一句话描述里抽取可能的变量名（规则降级用）：识别「需要填写 X、Y、Z」这类枚举。"""
    import re

    text = brief or ""
    names: list[str] = []
    m = re.search(r"(?:需要|包含|填写|补充)([^。；;\n]{2,80})", text)
    if m:
        for part in re.split(r"[、,，/和及]", m.group(1)):
            part = part.strip()
            if not part:
                continue
            # 只保留 2~6 个汉字的名词，避免把整句塞成变量名
            if 2 <= len(part) <= 6 and re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9()（） ]+", part):
                names.append(part)
    return names[:3]


def _rule_variables(task_type: str, brief: str) -> list[dict[str, Any]]:
    """规则降级时的变量定义：从 brief 抽 0~3 个，转成合法变量名（`field_1..3` + 中文 label）。"""
    names = _rule_extract(brief, task_type)
    if not names:
        # 兜底：运维 → 问题现象；专项 → 不声明变量（模板全是待填空位）
        return [{"name": "issue", "label": "问题现象", "type": "textarea", "required": True}] if task_type != TASK_TYPE_PROJECT else []
    out: list[dict[str, Any]] = []
    for i, label in enumerate(names[:3]):
        out.append({"name": f"field_{i + 1}", "label": label[:16], "type": "text", "required": False})
    return out


def _rule_task_draft(brief: str, task_type: str, category: Any | None) -> dict[str, Any]:
    """`POST /tasks/ai-draft` 的规则降级：标题 = 一句话的前半段，正文 = 分类模板（有）或通用骨架。"""
    text = (brief or "").strip()
    title = text[:60] or "新任务"
    # 去掉句首的"请帮我/麻烦"之类客套，留下的更像标题
    for prefix in ("请帮我", "帮我", "麻烦", "需要", "能否"):
        if title.startswith(prefix):
            title = title[len(prefix):].lstrip("，,：: ")
            break
    template = getattr(category, "content_template", "") or ""
    variables = cat.normalize_variables(getattr(category, "variables_json", None) or [])
    if template:
        content = cat.render_template(template, {**cat.variable_placeholders(variables), **cat.system_variable_values(title=title)})
    else:
        content = f"问题描述：{text}" if task_type != TASK_TYPE_PROJECT else f"# {title}\n\n{text}"
    return {
        "title": title,
        "content": content,
        "degraded": True,
        "warnings": [],
        "model": None,
    }


async def ai_draft(
    db: Session,
    user: Any,
    *,
    brief: str,
    task_type: str = TASK_TYPE_OPS,
    category_name: str | None = None,
    current_template: str | None = None,
    max_variables: int | None = None,
) -> dict[str, Any]:
    """`POST /task-categories/ai-draft`（§4.7）：生成分类正文模板草稿，**不自动保存**。

    规整口径（§8.1 风险表"后端二次规整"）：

    1. AI 输出要求 JSON → `parse_json_content` 解析；解析失败 → 降级；
    2. `{% %}` 控制语句**剔除**（模板规范禁止，见 `strip_jinja_control`）；
    3. 变量超过 5 个 → **取前 5 个**并删掉正文里多余变量的占位（`truncate_to_variable_limit`）；
    4. 非法变量名 → 自动改名（`field_1..N`），并给 `warnings`；
    5. 正文超过 60 行 / 3000 字 → 截断，并给 `warnings`；
    6. 最终**再过一遍 `validate_template`**：还有问题就把具体错误放进 `warnings` 返回给前端，
       而不是 422 把用户的草稿丢掉（草稿页允许用户手工修正后再保存）。
    """
    from app.modules.ai import service as ai_service

    tt = _normalize_type(task_type)
    limit = cat.MAX_VARIABLES if max_variables is None else max(0, min(int(max_variables), cat.MAX_VARIABLES))
    warnings: list[str] = []

    result: dict[str, Any]
    try:
        result = await ai_service.generate_category_draft(
            db,
            brief=brief,
            task_type=tt,
            category_name=category_name,
            current_template=current_template,
            user_id=getattr(user, "id", None),
        )
    except Exception as exc:  # noqa: BLE001 - AI 接口任何异常都必须降级，不能 500
        logger.warning("分类模板 AI 生成失败，走规则骨架：%s", exc)
        result = _rule_draft(tt, brief, category_name)
        warnings.append(f"AI 调用异常（{type(exc).__name__}），已用内置骨架生成")

    content = strip_jinja_control(str(result.get("content_template") or ""))
    variables = result.get("variables") or []
    if not isinstance(variables, list):
        variables = []
    # 非法变量名改名（AI 常见：中文名、"1st"、带空格）
    fixed: list[dict[str, Any]] = []
    for idx, item in enumerate(variables, start=1):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not cat.VARIABLE_NAME_RE.match(name) or name in cat.SYSTEM_VARIABLE_NAMES:
            old = name or f"#{idx}"
            name = f"field_{idx}"
            while any(v["name"] == name for v in fixed):
                name = f"field_{idx}_{len(fixed)}"
            warnings.append(f"变量名「{old}」不合法，已改名为「{name}」")
            content = _rename_variable_placeholder(content, old, name)
        fixed.append(
            {
                "name": name,
                "label": str(item.get("label") or name)[: cat.MAX_VARIABLE_LABEL_CHARS],
                "type": str(item.get("type") or "text") if str(item.get("type") or "text") in cat.VARIABLE_TYPES else "text",
                "required": bool(item.get("required", False)),
            }
        )
    content, variables = cat.truncate_to_variable_limit(content, fixed)
    if len(fixed) > limit:
        variables = variables[:limit]
        keep = {v["name"] for v in variables}
        for item in fixed[limit:]:
            for pat in (f"{{{{ {item['name']} }}}}", f"{{{{{item['name']}}}}}"):
                content = content.replace(pat, "")
        warnings.append(f"变量超过上限（{limit} 个），已保留前 {limit} 个：{'、'.join(sorted(keep))}")
    content, truncated = _clip_template(content)
    if truncated:
        warnings.append(f"正文超过 {cat.MAX_TEMPLATE_LINES} 行 / {cat.MAX_TEMPLATE_CHARS} 字，已自动截断")

    # 最后过一遍规范校验：**不抛错**，把问题作为 warnings 返回（草稿页允许用户手工改）
    try:
        normalized = cat.validate_template(content, variables)
    except AppError as exc:
        warnings.append(exc.message)
        normalized = variables
    else:
        unused = [v["name"] for v in normalized if v["name"] not in cat._extract_variable_names(content)]  # noqa: SLF001 - 同包工具
        if unused:
            warnings.append("以下变量在正文里没有用到：" + "、".join(unused))

    warnings = list(dict.fromkeys(warnings + list(result.get("warnings") or [])))
    return {
        "task_type": tt,
        "name_suggestion": str(result.get("name_suggestion") or category_name or "").strip()[:32],
        "description": str(result.get("description") or "").strip()[:120],
        "content_template": content,
        "variables": normalized,
        "degraded": bool(result.get("degraded")),
        "warnings": warnings,
        "model": result.get("model"),
    }


def _rename_variable_placeholder(content: str, old: str, new: str) -> str:
    """把正文里 `{{ old }}` 换成 `{{ new }}`（非法变量名改名时用）。"""
    if not old:
        return content
    import re

    return re.sub(r"\{\{\s*" + re.escape(old) + r"\s*\}\}", "{{ " + new + " }}", content)


async def ai_task_draft(
    db: Session,
    user: Any,
    *,
    brief: str,
    category_id: int | None = None,
    task_type: str | None = None,
) -> dict[str, Any]:
    """`POST /tasks/ai-draft`（§4.7）：一句话 → `{title, content}`，**不落库**。

    有分类时按该分类模板生成（系统变量已填、业务变量留空），没有则用通用骨架。
    AI 不可用时 `degraded=True` + 规则骨架，**绝不报错阻塞**建单。
    """
    from app.modules.ai import service as ai_service

    category = cat.get_category(db, category_id) if category_id else None
    if category_id and category is None:
        raise validation_error(f"任务分类不存在：{category_id}", {"error": "CATEGORY_NOT_FOUND"})
    tt = _normalize_type(task_type or (getattr(category, "task_type", None) if category is not None else None) or TASK_TYPE_OPS)
    try:
        result = await ai_service.generate_task_from_brief(
            db,
            brief=brief,
            category_id=int(category.id) if category is not None else None,
            task_type=tt,
            user_id=getattr(user, "id", None),
        )
    except Exception as exc:  # noqa: BLE001 - AI 异常一律降级
        logger.warning("任务 ai-draft 失败，走规则骨架：%s", exc)
        result = _rule_task_draft(brief, tt, category)
    title = str(result.get("title") or "").strip()[:255] or (brief or "").strip()[:255]
    content = str(result.get("content") or result.get("content_md") or "").strip()
    if not content:
        content = _rule_task_draft(brief, tt, category)["content"]
    return {
        "title": title,
        "content": content,
        "category_id": int(category.id) if category is not None else None,
        "task_type": tt,
        "degraded": bool(result.get("degraded")),
        "warnings": list(result.get("warnings") or []),
        "model": result.get("model"),
    }


# ====================================================================== 内部
def _audit(db: Session, user: Any, action: str, target_type: str, target_id: Any, after: Any = None, extra: Any = None) -> None:
    """审计双写（分类主数据变更）。失败不影响业务（与 `task/service._audit` 同口径）。"""
    try:
        from app.modules.audit.service import record as audit_record
    except ImportError:  # pragma: no cover
        return
    try:
        audit_record(db, user=user, action=action, target_type=target_type, target_id=target_id, after=after, extra=extra)
    except Exception as exc:  # noqa: BLE001
        logger.debug("audit record failed: %s", exc)


def resolve_category_for_create(
    db: Session,
    *,
    category_id: int | None,
    task_type: str,
    allow_default: bool = False,
) -> TaskCategory:
    """建单链路取分类并做三项校验（§4.4 R5 第 2 处）。

    - `category_id` 为空：`allow_default=True` 时落到该一级的兜底分类（`ops_other` / `project_other`），
      否则 422 `CATEGORY_REQUIRED`（P1 灰度期内部调用方如 alert/图片识别走默认兜底）；
    - 不存在 → 422 `CATEGORY_NOT_FOUND`；
    - 停用 → 422 `CATEGORY_DISABLED`；
    - `category.task_type != task_type` → 422 `CATEGORY_TYPE_MISMATCH`。

    返回 ORM 行（调用方直接拿 `code` / `content_template` / `variables_json`）。
    """
    if not category_id:
        if not allow_default:
            raise AppError("CATEGORY_REQUIRED", "请选择任务分类（category_id 必填）", 422, {"error": "CATEGORY_REQUIRED"})
        row = cat.get_default_category(db, task_type)
        if row is None:  # pragma: no cover - 种子必然写入兜底分类
            raise AppError(
                "CATEGORY_NOT_FOUND", "系统默认任务分类不存在，请先在「任务分类」里配置", 422, {"error": "CATEGORY_NOT_FOUND"}
            )
        return row
    row = cat.get_category(db, int(category_id))
    if row is None:
        raise AppError(
            "CATEGORY_NOT_FOUND",
            f"任务分类不存在：{category_id}",
            422,
            {"error": "CATEGORY_NOT_FOUND", "category_id": category_id},
        )
    if not bool(row.enabled):
        raise AppError(
            "CATEGORY_DISABLED",
            f"任务分类「{row.name}」已停用，请换一个分类",
            422,
            {"error": "CATEGORY_DISABLED", "category_id": int(row.id)},
        )
    if (row.task_type or TASK_TYPE_OPS) != task_type:
        raise AppError(
            "CATEGORY_TYPE_MISMATCH",
            f"任务分类「{row.name}」属于「{TYPE_LABELS.get(row.task_type, row.task_type)}」，"
            f"与任务类型「{TYPE_LABELS.get(task_type, task_type)}」不一致",
            422,
            {
                "error": "CATEGORY_TYPE_MISMATCH",
                "category_id": int(row.id),
                "category_task_type": row.task_type,
                "task_type": task_type,
            },
        )
    return row


__all__ = [
    "SEVEN_STATE_ACTIONS",
    "TYPE_LABELS",
    "OPS_TO_PROJECT_STATUS",
    "PROJECT_TO_OPS_STATUS",
    "serialize_category",
    "list_categories",
    "grouped_categories",
    "get_category",
    "get_category_row",
    "create_category",
    "update_category",
    "set_enabled",
    "delete_category",
    "reset_category",
    "render_for_task",
    "category_stats",
    "change_task_category",
    "resolve_category_for_create",
    "ai_draft",
    "ai_task_draft",
    "strip_jinja_control",
]
