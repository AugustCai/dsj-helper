"""任务分类（docs/22「任务分类改造」§3.4）：内置分类主数据 + 正文模板渲染 + 模板校验。

替代原来的 `task/templates.py`（那套「任务模板」已整体下线，`task_template` 表由迁移 0013 删除）：

- **一级 = `task_type`**（`ops` 运维任务 / `project` 专项任务，沿用 `task.task_type` 的码值）；
- **二级 = 分类 `code`**（本文件 `BUILTIN_TASK_CATEGORIES` 是 8 + 4 条内置分类的**权威来源**，
  种子 `app/db/seed_templates.seed_task_categories()` 与迁移 `0013_task_category` 都从这里取，
  库里记录可被管理员改（模板/说明/启用/排序），因此**运行期一律读库**，本常量只作默认值与「恢复默认」。

模板规范（§3.4，后端是唯一裁决）：

| 约束 | 值 | 说明 |
|---|---|---|
| 行数 | ≤ 60 行 | `MAX_TEMPLATE_LINES` |
| 字数 | ≤ 3000 字 | `MAX_TEMPLATE_CHARS` |
| 变量数 | ≤ 5 个 | `MAX_VARIABLES`，超出 → 422 `TOO_MANY_VARIABLES` |
| 变量名 | `^[a-z][a-z0-9_]{0,19}$` 且不得与系统变量重名 | 系统变量不需要声明也不需要用户填 |
| 变量类型 | 只有 `text` / `date` / `textarea` | 前端只渲染这 3 种控件 |
| 语法 | Jinja2 `{{ var }}`；**禁止** `{% ... %}` 控制语句 | 简化用户心智，同时避免注入 |

**本模块不 import `task.service` / `task.models`**（只做 ABC 级 duck typing），避免与 service 互相
循环导入；需要查库的工具函数（`get_category` 等）用**函数内 import** models。

> 本文件是新增文件（A 号交付），`task/templates.py` 的删除由 B 号负责；删掉后本文件必须自洽。
"""
from __future__ import annotations

import copy
import re
from datetime import date, datetime
from typing import Any

from jinja2 import Environment, StrictUndefined, Undefined
from jinja2.exceptions import TemplateError

from app.core.errors import validation_error
from app.core.logging import get_logger
from app.core.timeutil import today_local

logger = get_logger(__name__)

# ====================================================================== 常量
# ---- 一级分类（与 models.TASK_TYPE_* 同值；这里不 import models，留一份字面量避免循环依赖）
TYPE_PROJECT = "project"  # 专项任务（旧 6 态 + Markdown 编辑器）
TYPE_OPS = "ops"          # 运维任务（7 态工单闭环 + 问题描述）
CATEGORY_TYPES = (TYPE_PROJECT, TYPE_OPS)

# 一级分类中文名（分类路径「运维任务 / 数据接入」的第一段）
TYPE_LABELS: dict[str, str] = {TYPE_PROJECT: "专项任务", TYPE_OPS: "运维任务"}

# ---- 模板硬约束（§3.4）
MAX_VARIABLES = 5
MAX_TEMPLATE_LINES = 60
MAX_TEMPLATE_CHARS = 3000
MAX_DESCRIPTION_CHARS = 120
MAX_NAME_CHARS = 32          # 列宽 64，留余量；前端级联下拉不能太长
MAX_VARIABLE_LABEL_CHARS = 16  # 变量中文名（列在 variables_json 里，无列宽限制，仅体验约束）

# ---- 变量名规则与变量类型
VARIABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,19}$")
VARIABLE_TYPES = ("text", "date", "textarea")
VARIABLE_DEFAULT_TYPE = "text"

# ---- 系统变量（不需要声明、不需要用户填，渲染时自动带入）
SYSTEM_VARIABLES: dict[str, str] = {
    "title": "任务标题",
    "today": "今天（YYYY-MM-DD）",
    "reporter": "提出人",
    "due_date": "截止日期（未设置则空）",
}
SYSTEM_VARIABLE_NAMES: frozenset[str] = frozenset(SYSTEM_VARIABLES)

# 内置分类 code（迁移/种子/预警映射共用，避免各处写字面量写错）
CODE_PROJECT_GOVERNANCE = "project_governance"
CODE_PROJECT_ADVANCE = "project_advance"
CODE_PROJECT_DATA_ACCESS = "project_data_access"
CODE_PROJECT_OTHER = "project_other"
CODE_OPS_INGEST = "ops_ingest"
CODE_OPS_GOVERNANCE = "ops_governance"
CODE_OPS_SERVICE = "ops_service"
CODE_OPS_INSPECTION = "ops_inspection"
CODE_OPS_PLATFORM = "ops_platform"
CODE_OPS_DELIVERY = "ops_delivery"
CODE_OPS_AUTH = "ops_auth"
CODE_OPS_ERRATA = "ops_errata"        # 数据勘误（勘误台账挂接分类）
CODE_OPS_OTHER = "ops_other"          # 存量任务回填的兜底分类（运维任务）
CODE_PROJECT_OTHER_FALLBACK = CODE_PROJECT_OTHER  # 存量专项任务的兜底分类

DEFAULT_CATEGORY_CODE = CODE_OPS_OTHER   # 无分类时的兜底（运维任务 / 其他工作）
DEFAULT_PROJECT_CATEGORY_CODE = CODE_PROJECT_OTHER  # 专项任务的兜底

# 预警类别（`alert.category`，docs/06）→ 默认任务分类 code（`create_task_from_alert` 使用）。
# 预警是运维口径，一律落到 ops 分类；只有 SPECIAL（专项预警）落到专项任务。
CATEGORY_FOR_ALERT_CATEGORY: dict[str, str] = {
    "NO_UPDATE": CODE_OPS_INSPECTION,
    "VOLUME_ABNORMAL": CODE_OPS_GOVERNANCE,
    "CHECK_FAILED": CODE_OPS_INSPECTION,
    "STATE_RECOVERED": CODE_OPS_OTHER,
    "SPECIAL": CODE_PROJECT_OTHER,
}


# ====================================================================== 渲染器（迁自 templates.py）
class _EmptyUndefined(Undefined):
    """未定义的变量渲染为空串（而不是抛错 / 渲染 'Undefined'）。

    这是**刻意保留的语义**：模板里没声明的变量、用户没填的变量一律渲染成空，
    保证「变量留空占位」的正文可以直接铺进问题描述，用户填空即可。
    """

    def __str__(self) -> str:  # pragma: no cover - trivial
        return ""

    def __iter__(self):  # pragma: no cover - trivial
        return iter([])

    def __bool__(self) -> bool:  # pragma: no cover - trivial
        return False


_env = Environment(
    autoescape=False,  # 输出的是 Markdown 源，不是 HTML
    undefined=_EmptyUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)

# 校验用环境：严格模式，用来发现「模板里写了 {% ... %} 等控制语句」这类不允许的语法
_strict_env = Environment(autoescape=False, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)


def _stringify(value: Any) -> str:
    """变量值 → 字符串（日期统一 `YYYY-MM-DD`，None → 空串）。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return str(value)


def render_template(content: str, variables: dict[str, Any] | None = None) -> str:
    """渲染 Jinja2 模板；任何异常都退回「变量替换后的原始模板」，保证永远有初稿。

    - `variables` 里的 `None` / `''` 渲染成空串（`_EmptyUndefined` 语义）；
    - 模板语法错误时按 `{{ name }}` / `{{name}}` 直接字符串替换，**绝不抛错**——
      建单链路不能因为管理员写坏了一个模板就建不了任务。
    """
    variables = {k: _stringify(v) for k, v in (variables or {}).items()}
    try:
        tmpl = _env.from_string(content or "")
        return tmpl.render(**variables)
    except TemplateError as exc:  # pragma: no cover - 模板语法错误时
        logger.warning("task category template render failed: %s", exc)
        out = content or ""
        for k, v in variables.items():
            out = out.replace("{{ " + k + " }}", v).replace("{{" + k + "}}", v)
            out = out.replace("{{ " + k + "|e }}", v)  # 极少见写法，兜一下
        return out


def system_variable_values(
    *,
    title: str = "",
    reporter_name: str = "",
    due_at: datetime | date | str | None = None,
) -> dict[str, str]:
    """系统变量的取值（`{{title}} {{today}} {{reporter}} {{due_date}}`）。"""
    if isinstance(due_at, datetime):
        due_date = due_at.strftime("%Y-%m-%d")
    elif isinstance(due_at, date):
        due_date = due_at.strftime("%Y-%m-%d")
    else:
        due_date = (due_at or "")[:10] if due_at else ""
    return {
        "title": title or "",
        "today": today_local().strftime("%Y-%m-%d"),
        "reporter": reporter_name or "",
        "due_date": due_date,
    }


def variable_placeholders(variables: list[dict[str, Any]] | None) -> dict[str, str]:
    """业务变量的空占位（渲染时留空，前端按填空实时替换）。"""
    return {str(v.get("name") or ""): "" for v in (variables or []) if v.get("name")}


def normalize_variables(variables: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """变量定义归一化：只留白名单字段、补齐默认值，供接口出入参使用（不校验）。"""
    out: list[dict[str, Any]] = []
    for raw in variables or []:
        if not isinstance(raw, dict):
            continue
        item = {
            "name": str(raw.get("name") or "").strip(),
            "label": str(raw.get("label") or "").strip() or str(raw.get("name") or "").strip(),
            "type": str(raw.get("type") or VARIABLE_DEFAULT_TYPE).strip() or VARIABLE_DEFAULT_TYPE,
            "required": bool(raw.get("required", False)),
        }
        if raw.get("placeholder") is not None:
            item["placeholder"] = str(raw.get("placeholder") or "")
        out.append(item)
    return out


def render_for_task(
    category: Any,
    *,
    title: str = "",
    reporter_name: str = "",
    due_at: datetime | date | str | None = None,
    values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把某个分类的正文模板渲染成「系统变量已填、业务变量留空（或按 values 填）」的正文。

    入参 `category` 可以是 ORM 行（`TaskCategory`）或 dict（内置分类常量 / 接口回显），
    只读取 `content_template` 与 `variables_json` 两个属性。

    返回::

        {
          "content": "...",                    # 渲染后的正文（业务变量留空占位）
          "variables": [{name,label,type,required}, ...],  # 变量表单定义
          "system_values": {title,today,reporter,due_date},# 系统变量实际值（便于前端调试）
          "plain": True/False,                 # 是否摘要式（非 Markdown）正文，前端按此选编辑器
        }
    """
    content = _attr(category, "content_template") or ""
    variables = normalize_variables(_attr(category, "variables_json") or [])
    ctx: dict[str, Any] = dict(system_variable_values(title=title, reporter_name=reporter_name, due_at=due_at))
    ctx.update(variable_placeholders(variables))
    for key, val in (values or {}).items():
        if key in SYSTEM_VARIABLE_NAMES:  # 系统变量不允许被覆盖
            continue
        ctx[str(key)] = _stringify(val)
    return {
        "content": render_template(content, ctx),
        "variables": variables,
        "system_values": {k: ctx.get(k, "") for k in SYSTEM_VARIABLES},
        "plain": not is_markdown(content),
    }


def is_markdown(content: str | None) -> bool:
    """粗判正文是不是 Markdown（模板里有标题/列表/表格/代码块/粗体）。"""
    text = content or ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith("- ") or stripped.startswith("* ") or stripped.startswith(">"):
            return True
        if stripped.startswith("|") or stripped.startswith("```"):
            return True
    return "**" in text


# ====================================================================== 模板校验
def template_stats(content: str) -> dict[str, int]:
    """正文模板的统计量（行数/字数），供校验与前端预校验展示。"""
    text = content or ""
    return {
        "lines": len(text.rstrip("\n").splitlines()) if text.strip() else 0,
        "chars": len(text),
    }


def validate_template(content: str, variables: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """校验并**归一化**正文模板与变量定义（§3.4）。

    通过则返回归一化后的变量列表（可能把超限变量截断到 5 个）；不通过抛 422 `AppError`。
    错误码：`TOO_MANY_VARIABLES` / `TOO_MANY_TEMPLATE_LINES` / `TEMPLATE_TOO_LONG` /
    `TEMPLATE_SYNTAX` / `INVALID_VARIABLE_NAME` / `INVALID_VARIABLE_TYPE` /
    `DUPLICATE_VARIABLE` / `UNDECLARED_VARIABLE` / `UNUSED_VARIABLE`（并列提示，见 `warnings`）。

    即使用 `strict=True` 的 AI 生成结果，也走同一个函数（超出变量的截断由调用方决定，
    这里**宁可报错也不静默丢弃**，前端据此提示用户）。
    """
    text = content or ""
    if "{%" in text or "%}" in text or "{#" in text or "#}" in text:
        raise validation_error(
            "正文模板不支持 {% %} 之类的高级语法，只能用 {{变量}} 占位，请简化模板",
            {"error": "TEMPLATE_SYNTAX"},
        )
    stats = template_stats(text)
    if stats["lines"] > MAX_TEMPLATE_LINES:
        raise validation_error(
            f"正文模板最多 {MAX_TEMPLATE_LINES} 行，当前 {stats['lines']} 行，请精简",
            {"error": "TOO_MANY_TEMPLATE_LINES", "lines": stats["lines"], "max": MAX_TEMPLATE_LINES},
        )
    if stats["chars"] > MAX_TEMPLATE_CHARS:
        raise validation_error(
            f"正文模板最多 {MAX_TEMPLATE_CHARS} 字，当前 {stats['chars']} 字，请精简",
            {"error": "TEMPLATE_TOO_LONG", "chars": stats["chars"], "max": MAX_TEMPLATE_CHARS},
        )

    normalized = normalize_variables(variables)
    if len(normalized) > MAX_VARIABLES:
        raise validation_error(
            f"变量最多 {MAX_VARIABLES} 个，当前 {len(normalized)} 个，请删减（标题/日期/提出人请直接用系统变量）",
            {"error": "TOO_MANY_VARIABLES", "count": len(normalized), "max": MAX_VARIABLES},
        )

    seen: set[str] = set()
    for item in normalized:
        name = item["name"]
        if not VARIABLE_NAME_RE.match(name):
            raise validation_error(
                f"变量名「{name}」不合法：只能用**小写字母开头**的英文字母/数字/下划线，长度 1~20（如 issue、expect_date）",
                {"error": "INVALID_VARIABLE_NAME", "name": name},
            )
        if name in SYSTEM_VARIABLE_NAMES:
            raise validation_error(
                f"变量名「{name}」是系统变量（{SYSTEM_VARIABLES[name]}），不需要声明，直接用 {{% raw %}}{{{{ {name} }}}}{{% endraw %}} 即可",
                {"error": "INVALID_VARIABLE_NAME", "name": name, "reason": "system_variable"},
            )
        if name in seen:
            raise validation_error(f"变量名「{name}」重复了", {"error": "DUPLICATE_VARIABLE", "name": name})
        seen.add(name)
        if item["type"] not in VARIABLE_TYPES:
            raise validation_error(
                f"变量「{name}」的类型只能是 text / date / textarea，当前是 {item['type']}",
                {"error": "INVALID_VARIABLE_TYPE", "name": name, "type": item["type"]},
            )
        if len(item["label"]) > MAX_VARIABLE_LABEL_CHARS:
            raise validation_error(
                f"变量「{name}」的名称最多 {MAX_VARIABLE_LABEL_CHARS} 个字",
                {"error": "INVALID_VARIABLE_LABEL", "name": name},
            )

    # 正文里引用的变量必须都已声明（系统变量除外）——否则渲染出来是一段空白，用户永远填不上
    used = _extract_variable_names(text)
    undeclared = sorted(used - seen - SYSTEM_VARIABLE_NAMES)
    if undeclared:
        raise validation_error(
            "正文模板里用到的变量没有在变量列表中声明：" + "、".join(f"{{{{ {n} }}}}" for n in undeclared),
            {"error": "UNDECLARED_VARIABLE", "names": undeclared},
        )

    # 语法正确性（严格模式下不会再有 Undefined，但语法错误仍会抛）
    try:
        _strict_env.parse(text)
    except TemplateError as exc:
        raise validation_error(
            f"正文模板语法有误：{exc}", {"error": "TEMPLATE_SYNTAX", "reason": str(exc)}
        ) from exc

    return normalized


def validate_collection(
    content: str, variables: list[dict[str, Any]] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """同 `validate_template`，但额外返回**不影响保存的提示**（如声明了但没用到）。

    用于 `ai-draft` 这类「AI 生成结果」——不能让「某个变量没被用到」直接 422 掉用户的草稿。
    """
    normalized = validate_template(content, variables)
    used = _extract_variable_names(content or "")
    warnings: list[str] = []
    unused = [v["name"] for v in normalized if v["name"] not in used]
    if unused:
        warnings.append("以下变量在正文里没有用到：" + "、".join(unused))
    return normalized, warnings


def truncate_to_variable_limit(
    content: str, variables: list[dict[str, Any]] | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """把（AI 生成的）结果**规整**到 ≤5 个变量：超出取前 5 个，并把正文里多余变量的占位删掉。

    §8.1 风险表要求「后端二次规整」而不是把 422 甩给用户。
    """
    normalized = normalize_variables(variables)
    if len(normalized) <= MAX_VARIABLES:
        return content or "", normalized
    keep = normalized[:MAX_VARIABLES]
    kept_names = {v["name"] for v in keep}
    dropped = {v["name"] for v in normalized} - kept_names
    text = content or ""
    for name in dropped:
        for pat in (f"{{{{ {name} }}}}", f"{{{{{name}}}}}"):
            text = text.replace(pat, "")
    return text, keep


_DECL_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)")


def _extract_variable_names(content: str) -> set[str]:
    """从正文里抽取 `{{ var }}` 的变量名（忽略过滤器/属性访问等高级写法）。"""
    return set(_DECL_RE.findall(content or ""))


# ====================================================================== 处理结果章节（迁自 templates.py）
# 专项任务「标记已解决」时把处理结果追加到「## 处理结果」章节末尾。
RESULT_SECTION = "## 处理结果"
_LEGACY_RESULT_SECTION = "## 四、结果"  # 旧内置模板的章节名，存量正文里还有，追加时继续认


def has_result_section(content_md: str) -> bool:
    """正文里是否已有「处理结果」章节（新名 `## 处理结果` 或历史名 `## 四、结果`）。"""
    md = content_md or ""
    return RESULT_SECTION in md or _LEGACY_RESULT_SECTION in md


def append_to_result_section(content_md: str, note: str, when: str = "") -> str:
    """把处理结论追加到「## 处理结果」章节末尾；章节不存在则在文末新建。

    **这是业务逻辑**（docs/22 §4.8），不能跟着旧模板常量一起删：专项任务标记已解决时靠它留痕。
    兼容历史正文的 `## 四、结果`（旧内置模板的章节名）。
    """
    note = (note or "").strip()
    if not note:
        return content_md or ""
    bullet = f"- [{when}] {note}" if when else f"- {note}"
    md = content_md or ""

    heading = RESULT_SECTION if RESULT_SECTION in md else (_LEGACY_RESULT_SECTION if _LEGACY_RESULT_SECTION in md else "")
    if not heading:
        return md.rstrip() + f"\n\n{RESULT_SECTION}\n{bullet}\n"

    lines = md.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(heading))
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("## ") or lines[i].startswith("# "):
            end = i
            break
    # 去掉章节尾部的空行再插 bullet（保持段落紧凑）
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, bullet)
    return "\n".join(lines) + ("\n" if not md.endswith("\n") else "")


# ====================================================================== 内置分类（§3.2：8 + 4 = 12 条；后增「数据勘误」→ 9 + 4 = 13 条）
def _var(name: str, label: str, type_: str = "text", required: bool = False, placeholder: str = "") -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "label": label, "type": type_, "required": required}
    if placeholder:
        item["placeholder"] = placeholder
    return item


# 运维任务（ops）的 7 个业务分类：都是**摘要式**正文（纯文本几行），直接铺进「问题描述」，
# 不写 Markdown 标题 —— 运维任务的详情页用结构化字段 + 处理记录展示，不渲染 Markdown。
_OPS_INGEST_TPL = """接入对象：{{target}}
期望上线时间：{{expect_date}}
影响范围：（下游报表 / 接口 / 看板 / 使用方）
对接方：（业务方 / 供应商 / 联系人）
核对标准：（数据量 / 字段 / 分区一致性）
备注："""
_OPS_INGEST_VARS = [
    _var("target", "接入对象", "textarea", True, "如：交易库 trade.order_main 接入数仓 ODS"),
    _var("expect_date", "期望上线时间", "date", False),
]

_OPS_GOVERNANCE_TPL = """问题现象：{{issue}}
影响范围：（涉及表 / 分区 / 日期 / 下游）
处理方式：（排查步骤、修复 SQL、补数口径）
验证结果：（核对行数 / 校验 SQL 结论）
备注："""
_OPS_GOVERNANCE_VARS = [
    _var("issue", "问题现象", "textarea", True, "如：某分区数据量为 0，下游报表缺失"),
]

_OPS_SERVICE_TPL = """服务名称：{{service}}
调用方：（业务系统 / 报表 / 外部合作方）
现象：（报错信息 / 超时 / 数据不一致）
响应时间：（期望多久内解决）
备注："""
_OPS_SERVICE_VARS = [
    _var("service", "服务名称", "text", True, "如：客群标签查询接口 /api/tag/query"),
]

_OPS_INSPECTION_TPL = """巡检项：{{item}}
异常情况：（哪一步不正常、错误日志）
处理过程：（已做的排查/处置动作）
巡检结论：（正常 / 已恢复 / 待跟进）
"""
_OPS_INSPECTION_VARS = [
    _var("item", "巡检项", "text", True, "如：昨日 T+1 全量调度任务"),
]

_OPS_PLATFORM_TPL = """涉及组件：{{component}}
现象：（报错信息 / 操作步骤）
期望结果：（希望它怎么表现）
备注："""
_OPS_PLATFORM_VARS = [
    _var("component", "涉及组件", "text", True, "如：告警中心 / 任务列表 / 数据源采集"),
]

_OPS_DELIVERY_TPL = """下发对象：（业务方 / 监管部门 / 内部团队）
数据范围：（表 / 分区 / 日期区间 / 字段）
时间要求：（期望什么时间拿到）
交付方式：（文件 / 接口 / 共享目录 / 邮件）
备注："""
_OPS_DELIVERY_TPL_NO_VAR = _OPS_DELIVERY_TPL  # 0 变量：全部留空待填

_OPS_AUTH_TPL = """申请人：{{applicant}}
账号或角色：（ERP 账号 / 系统角色 / 接口账号）
所需权限：（库表 / 接口 / 操作范围）
生效时间：{{effective_date}}
回收要求：（临时权限到期是否回收）
"""
_OPS_AUTH_VARS = [
    _var("applicant", "申请人", "text", True, "如：张伟（交易组）"),
    _var("effective_date", "生效时间", "date", False),
]

_OPS_ERRATA_TPL = """涉及地市：{{city_name}}
数据来源：{{data_source}}
勘误证件号码：{{cert_no}}
问题说明：（原数据 / 勘误后数据 / 影响范围）
备注："""
_OPS_ERRATA_VARS = [
    _var("city_name", "地市名称", "text", True, "如：某某市"),
    _var("data_source", "数据来源", "text", False),
    _var("cert_no", "勘误证件号码", "text", False),
]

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


BUILTIN_TASK_CATEGORIES: list[dict[str, Any]] = [
    # ---------------------------------------------------------------- 专项任务（project）4 条
    {
        "task_type": TYPE_PROJECT,
        "code": CODE_PROJECT_GOVERNANCE,
        "name": "专项治理",
        "description": "数据质量/口径/规范类专项治理",
        "content_template": _PROJECT_GOVERNANCE_TPL,
        "variables": [],
        "sort": 1,
    },
    {
        "task_type": TYPE_PROJECT,
        "code": CODE_PROJECT_ADVANCE,
        "name": "专项推进",
        "description": "专项计划推进、节点跟踪",
        "content_template": _PROJECT_ADVANCE_TPL,
        "variables": [],
        "sort": 2,
    },
    {
        "task_type": TYPE_PROJECT,
        "code": CODE_PROJECT_DATA_ACCESS,
        "name": "专项数据接入",
        "description": "专项口径下的大批量数据接入",
        "content_template": _PROJECT_DATA_ACCESS_TPL,
        "variables": [],
        "sort": 3,
    },
    {
        "task_type": TYPE_PROJECT,
        "code": CODE_PROJECT_OTHER,
        "name": "其他工作",
        "description": "未归入上述专项的其他工作",
        # 兜底分类**故意不预填正文**：硬套模板反而要用户删字（§3.2 末注）
        "content_template": "",
        "variables": [],
        "sort": 4,
    },
    # ---------------------------------------------------------------- 运维任务（ops）9 条
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_INGEST,
        "name": "数据接入",
        "description": "新建/变更数据接入与上线",
        "content_template": _OPS_INGEST_TPL,
        "variables": _OPS_INGEST_VARS,
        "sort": 1,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_GOVERNANCE,
        "name": "数据治理",
        "description": "数据质量问题排查与修复",
        "content_template": _OPS_GOVERNANCE_TPL,
        "variables": _OPS_GOVERNANCE_VARS,
        "sort": 2,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_SERVICE,
        "name": "数据服务",
        "description": "数据服务/接口/看板相关问题",
        "content_template": _OPS_SERVICE_TPL,
        "variables": _OPS_SERVICE_VARS,
        "sort": 3,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_INSPECTION,
        "name": "运维巡检",
        "description": "日常巡检、定时巡检异常处置",
        "content_template": _OPS_INSPECTION_TPL,
        "variables": _OPS_INSPECTION_VARS,
        "sort": 4,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_PLATFORM,
        "name": "平台功能",
        "description": "平台组件/工具功能异常或需求",
        "content_template": _OPS_PLATFORM_TPL,
        "variables": _OPS_PLATFORM_VARS,
        "sort": 5,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_DELIVERY,
        "name": "数据下发",
        "description": "对外/对内数据下发、导出",
        "content_template": _OPS_DELIVERY_TPL,
        "variables": [],
        "sort": 6,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_AUTH,
        "name": "数据授权",
        "description": "授权申请、权限变更、回收",
        "content_template": _OPS_AUTH_TPL,
        "variables": _OPS_AUTH_VARS,
        "sort": 7,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_ERRATA,
        "name": "数据勘误",
        "description": "数据勘误处理、证件信息更正",
        "content_template": _OPS_ERRATA_TPL,
        "variables": _OPS_ERRATA_VARS,
        "sort": 8,
    },
    {
        "task_type": TYPE_OPS,
        "code": CODE_OPS_OTHER,
        "name": "其他工作",
        "description": "未归入上述运维分类的其他工作（存量任务默认归入本分类）",
        "content_template": "",
        "variables": [],
        "sort": 9,
    },
]

BUILTIN_CATEGORY_BY_CODE: dict[str, dict[str, Any]] = {c["code"]: c for c in BUILTIN_TASK_CATEGORIES}


def builtin_categories(task_type: str | None = None) -> list[dict[str, Any]]:
    """内置分类（可按一级过滤），返回**深拷贝**，调用方可随意修改。"""
    items = BUILTIN_TASK_CATEGORIES
    if task_type:
        items = [c for c in items if c["task_type"] == task_type]
    return copy.deepcopy(list(items))


def get_builtin_category(code: str | None) -> dict[str, Any] | None:
    """按 code 取内置分类（深拷贝）；不存在返回 None。"""
    item = BUILTIN_CATEGORY_BY_CODE.get(code or "")
    return copy.deepcopy(item) if item else None


def builtin_template(code: str | None) -> str:
    """内置分类的默认正文模板（用于「恢复默认」）；code 不存在返回空串。"""
    item = BUILTIN_CATEGORY_BY_CODE.get(code or "")
    return item["content_template"] if item else ""


def builtin_variables(code: str | None) -> list[dict[str, Any]]:
    """内置分类的默认变量定义（用于「恢复默认」）；code 不存在返回空列表。"""
    item = BUILTIN_CATEGORY_BY_CODE.get(code or "")
    return copy.deepcopy(item["variables"]) if item else []


def default_category_code(task_type: str | None) -> str:
    """某个一级分类的兜底分类 code（专项 → project_other，其余 → ops_other）。"""
    return DEFAULT_PROJECT_CATEGORY_CODE if task_type == TYPE_PROJECT else DEFAULT_CATEGORY_CODE


# ====================================================================== 查库工具（函数内 import，避免循环依赖）
def _attr(obj: Any, name: str, default: Any = None) -> Any:
    """ORM 行 / dict 通用取属性。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def category_path(category: Any) -> str:
    """分类路径「运维任务 / 数据接入」（用于详情、列表、统计与审计）。

    入参可以是 ORM 行 / dict；`task_type` 缺失时按运维任务兜底（历史任务）。
    """
    if category is None:
        return ""
    task_type = _attr(category, "task_type") or TYPE_OPS
    name = _attr(category, "name") or ""
    label = TYPE_LABELS.get(task_type, TYPE_LABELS[TYPE_OPS])
    return f"{label} / {name}" if name else label


def get_category(db: Any, category_id: int | None) -> Any:
    """按 id 取分类行；不存在返回 None（**不抛错**，由调用方决定报什么错）。"""
    if not category_id:
        return None
    from app.modules.task.models import TaskCategory

    return db.get(TaskCategory, int(category_id))


def get_category_by_code(db: Any, task_type: str, code: str) -> Any:
    """按 (一级, code) 取分类行；不存在返回 None。"""
    from sqlalchemy import select

    from app.modules.task.models import TaskCategory

    return (
        db.execute(select(TaskCategory).where(TaskCategory.task_type == task_type, TaskCategory.code == code))
        .scalars()
        .first()
    )


def get_category_by_code_any(db: Any, code: str) -> Any:
    """按 code 取分类行（内置 code 全局唯一）；不存在返回 None。"""
    from sqlalchemy import select

    from app.modules.task.models import TaskCategory

    return db.execute(select(TaskCategory).where(TaskCategory.code == code)).scalars().first()


def get_default_category(db: Any, task_type: str | None = None) -> Any:
    """取兜底分类行（运维 → ops_other，专项 → project_other）。

    顺序：先按 (一级, code) 精确找；找不到就按 code 全局找（防御 code 被人工改过的情况）；
    再找不到就返回该一级下 sort 最小的一条；最后返回 None（调用方应报 422 `CATEGORY_NOT_FOUND`）。
    """
    from sqlalchemy import select

    from app.modules.task.models import TaskCategory

    task_type = task_type or TYPE_OPS
    code = default_category_code(task_type)
    row = get_category_by_code(db, task_type, code) or get_category_by_code_any(db, code)
    if row is not None:
        return row
    return (
        db.execute(
            select(TaskCategory)
            .where(TaskCategory.task_type == task_type)
            .order_by(TaskCategory.sort.asc(), TaskCategory.id.asc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def alert_default_category_code(alert_category: str | None) -> str:
    """预警类别（`alert.category`）→ 默认任务分类 code（未命中按运维「其他工作」兜底）。"""
    return CATEGORY_FOR_ALERT_CATEGORY.get((alert_category or "").upper(), DEFAULT_CATEGORY_CODE)


__all__ = [
    # 常量
    "TYPE_PROJECT",
    "TYPE_OPS",
    "CATEGORY_TYPES",
    "TYPE_LABELS",
    "MAX_VARIABLES",
    "MAX_TEMPLATE_LINES",
    "MAX_TEMPLATE_CHARS",
    "MAX_DESCRIPTION_CHARS",
    "MAX_NAME_CHARS",
    "MAX_VARIABLE_LABEL_CHARS",
    "VARIABLE_NAME_RE",
    "VARIABLE_TYPES",
    "SYSTEM_VARIABLES",
    "SYSTEM_VARIABLE_NAMES",
    "CODE_PROJECT_GOVERNANCE",
    "CODE_PROJECT_ADVANCE",
    "CODE_PROJECT_DATA_ACCESS",
    "CODE_PROJECT_OTHER",
    "CODE_OPS_INGEST",
    "CODE_OPS_GOVERNANCE",
    "CODE_OPS_SERVICE",
    "CODE_OPS_INSPECTION",
    "CODE_OPS_PLATFORM",
    "CODE_OPS_DELIVERY",
    "CODE_OPS_AUTH",
    "CODE_OPS_ERRATA",
    "CODE_OPS_OTHER",
    "CODE_PROJECT_OTHER_FALLBACK",
    "DEFAULT_CATEGORY_CODE",
    "DEFAULT_PROJECT_CATEGORY_CODE",
    "CATEGORY_FOR_ALERT_CATEGORY",
    "RESULT_SECTION",
    # 内置分类
    "BUILTIN_TASK_CATEGORIES",
    "BUILTIN_CATEGORY_BY_CODE",
    "builtin_categories",
    "get_builtin_category",
    "builtin_template",
    "builtin_variables",
    "default_category_code",
    # 渲染 / 校验
    "render_template",
    "render_for_task",
    "system_variable_values",
    "variable_placeholders",
    "normalize_variables",
    "is_markdown",
    "template_stats",
    "validate_template",
    "validate_collection",
    "truncate_to_variable_limit",
    # 处理结果章节
    "has_result_section",
    "append_to_result_section",
    # 查库 / 路径
    "category_path",
    "get_category",
    "get_category_by_code",
    "get_category_by_code_any",
    "get_default_category",
    "alert_default_category_code",
]
