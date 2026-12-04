"""任务 Markdown 定式模板（docs/07 §3）：Jinja2 变量 + 变量说明。

- 3 套内置模板：`inspect_handling`（巡检处置单）/ `data_repair`（数据修复单）/ `special_check`（专项排查单）。
- 模板正文由 `app/db/seed_templates.py` 写入 `task_template` 表；本模块的 `BUILTIN_TEMPLATES`
  是**权威来源**（种子与"AI 降级模板渲染"都从这里取），库里的记录可被管理员覆盖。
- 渲染使用 Jinja2 `Environment(undefined=...)`：未传变量渲染成空串，保证永远能出初稿。
"""
from __future__ import annotations

from typing import Any

from jinja2 import Environment, StrictUndefined, Undefined
from jinja2.exceptions import TemplateError

from app.core.logging import get_logger

logger = get_logger(__name__)


class _EmptyUndefined(Undefined):
    """未定义的变量渲染为空串（而不是抛错 / 渲染 'Undefined'）。"""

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

_default_env = Environment(autoescape=False, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)


# ------------------------------------------------------------------ 模板变量说明
COMMON_VARIABLES: list[dict[str, Any]] = [
    {"name": "task_no", "label": "任务单号", "type": "string", "required": False},
    {"name": "title", "label": "标题", "type": "string", "required": True},
    {"name": "alert_no", "label": "预警单号", "type": "string", "required": False},
    {"name": "alert_category", "label": "预警类型", "type": "string", "required": False},
    {"name": "alert_sub_type", "label": "预警子类型", "type": "string", "required": False},
    {"name": "severity", "label": "严重级别", "type": "string", "required": False},
    {"name": "ds_name", "label": "数据源名称", "type": "string", "required": False},
    {"name": "schema", "label": "库/Schema", "type": "string", "required": False},
    {"name": "table", "label": "表名/对象名", "type": "string", "required": False},
    {"name": "resource", "label": "资源全名", "type": "string", "required": False},
    {"name": "owner", "label": "负责人", "type": "string", "required": False},
    {"name": "created_by", "label": "创建人", "type": "string", "required": False},
    {"name": "fired_at", "label": "触发时间", "type": "string", "required": False},
    {"name": "observed", "label": "观测值", "type": "string", "required": False},
    {"name": "baseline", "label": "基线值", "type": "string", "required": False},
    {"name": "threshold", "label": "阈值", "type": "string", "required": False},
    {"name": "message", "label": "预警描述", "type": "string", "required": False},
    {"name": "now", "label": "生成时间", "type": "string", "required": False},
    {"name": "project_name", "label": "专项名称", "type": "string", "required": False},
    {"name": "description", "label": "补充说明", "type": "string", "required": False},
    {"name": "suggested_steps", "label": "建议步骤（列表）", "type": "list", "required": False},
]


# ------------------------------------------------------------------ 模板 1：巡检处置单（docs/07 §3.1 全文）
INSPECT_HANDLING = """---
task_no: {{ task_no }}
alert_no: {{ alert_no }}
resource: {{ schema }}.{{ table }}
owner: {{ owner }}
severity: {{ severity }}
created_at: {{ now }}
---

# {{ title }}

## 一、概述
- **资源**：`{{ schema }}.{{ table }}`（{{ ds_name }}）
- **预警类型**：{{ alert_category }} / {{ alert_sub_type }}
- **告警时间**：{{ fired_at }}
- **观测值**：{{ observed }}　|　**基线**：{{ baseline }}　|　**阈值**：{{ threshold }}
- **影响面**：（待填写：下游报表/接口/看板）

## 二、起因（Incident Cause）
> 由 AI 根据事实生成初步推测，请核实。

- [ ] 上游调度未成功
- [ ] 源端数据缺失
- [ ] 任务逻辑/参数变更
- [ ] 结论：待确认

## 三、经过（Process）
| 时间 | 操作人 | 操作/观察 | 结果 |
|------|--------|-----------|------|
| {{ fired_at }} | 系统 | 触发预警 | 已通知负责人 |
|  |  |  |  |

（截图/日志粘贴区）

## 四、结果（Result）
- 修复方式：
- 数据补数情况：
- 验证：`SELECT count(*) ...` 已恢复至基线范围
- 恢复时间：

## 五、后续改进（Follow-up）
- [ ] 补充/调整预警规则阈值
- [ ] 增加上游任务依赖监控
- [ ] 更新巡检与 SOP 文档
"""

# ------------------------------------------------------------------ 模板 2：数据修复单
DATA_REPAIR = """---
task_no: {{ task_no }}
resource: {{ schema }}.{{ table }}
owner: {{ owner }}
severity: {{ severity }}
created_at: {{ now }}
---

# {{ title }}

## 一、问题描述
- **资源**：`{{ schema }}.{{ table }}`（{{ ds_name }}）
- **发现时间**：{{ fired_at }}
- **现象**：{{ message }}
- **观测值**：{{ observed }}　|　**基线**：{{ baseline }}
- **影响范围**：（待填写：受影响分区/日期/下游表）

## 二、影响范围评估
| 维度 | 范围 | 说明 |
|------|------|------|
| 分区/日期 |  |  |
| 下游表/报表 |  |  |
| 影响时长 |  |  |

## 三、修复方案
```sql
-- 修复脚本（执行前请备份目标分区）
-- 1) 核对源表数据
SELECT count(*) FROM {{ schema }}.{{ table }};
```

- [ ] 修复脚本已评审
- [ ] 影响范围已圈定
- [ ] 回滚方案已准备

## 四、回滚方案
```sql
-- 回滚脚本（恢复备份分区）
```

## 五、校验 SQL
```sql
-- 校验：修复后数据量与业务预期一致
SELECT count(*) FROM {{ schema }}.{{ table }};
```

## 六、结果
- 审批人：
- 执行人：
- 执行时间：
- 校验结果：
"""

# ------------------------------------------------------------------ 模板 3：专项排查单
SPECIAL_CHECK = """---
task_no: {{ task_no }}
project: {{ project_name }}
owner: {{ owner }}
created_at: {{ now }}
---

# {{ title }}

## 一、专项信息
- **专项名称**：{{ project_name }}
- **负责人**：{{ owner }}
- **排查范围**：{{ description }}
- **开始时间**：{{ now }}

## 二、纳管表范围
| 序号 | 库/Schema | 表名 | 更新模式 | 负责人 | 状态 |
|------|-----------|------|----------|--------|------|
| 1 | {{ schema }} | {{ table }} |  |  |  |

## 三、排查项清单
- [ ] 更新及时性（最近更新时间 vs 期望时间）
- [ ] 数据量波动（同比/环比是否超阈值）
- [ ] 分区完整性（分区是否缺失/空分区）
- [ ] 采集可用性（连接/权限/超时）
- [ ] 表结构变更（字段新增/删除/类型变化）

## 四、结论汇总
- 总体结论：
- 需整改项：
- 责任人与期限：

## 五、后续跟踪
- [ ] 整改项纳入常规巡检
- [ ] 规则阈值调整
- [ ] 复盘会议
"""


BUILTIN_TEMPLATES: list[dict[str, Any]] = [
    {
        "code": "inspect_handling",
        "name": "巡检处置单",
        "content_md": INSPECT_HANDLING,
        "variables_json": COMMON_VARIABLES,
        "is_system": True,
        "sort": 1,
    },
    {
        "code": "data_repair",
        "name": "数据修复单",
        "content_md": DATA_REPAIR,
        "variables_json": COMMON_VARIABLES,
        "is_system": True,
        "sort": 2,
    },
    {
        "code": "special_check",
        "name": "专项排查单",
        "content_md": SPECIAL_CHECK,
        "variables_json": COMMON_VARIABLES,
        "is_system": True,
        "sort": 3,
    },
]

TEMPLATE_BY_CODE: dict[str, dict[str, Any]] = {t["code"]: t for t in BUILTIN_TEMPLATES}
DEFAULT_TEMPLATE_CODE = "inspect_handling"

# 预警类别（alert.category，docs/06）→ 默认任务模板（`create_task_from_alert` 使用）
TEMPLATE_FOR_ALERT_CATEGORY: dict[str, str] = {
    "NO_UPDATE": "inspect_handling",
    "VOLUME_ABNORMAL": "data_repair",
    "CHECK_FAILED": "inspect_handling",
    "STATE_RECOVERED": "inspect_handling",
    "SPECIAL": "special_check",
}

# 定式模板的必需章节（AI 生成结果缺少时用模板补齐，不阻断保存）
REQUIRED_SECTIONS = {
    "inspect_handling": ["## 一、概述", "## 二、起因", "## 三、经过", "## 四、结果"],
    "data_repair": ["## 一、问题描述", "## 三、修复方案", "## 六、结果"],
    "special_check": ["## 一、专项信息", "## 三、排查项清单", "## 四、结论汇总"],
}

RESULT_SECTION = "## 四、结果"


def get_template(code: str | None) -> dict[str, Any]:
    return TEMPLATE_BY_CODE.get(code or DEFAULT_TEMPLATE_CODE) or TEMPLATE_BY_CODE[DEFAULT_TEMPLATE_CODE]


def render_template(content_md: str, variables: dict[str, Any] | None = None) -> str:
    """渲染 Jinja2 模板；任何异常都退回"变量替换后的原始模板"，保证永远有初稿。"""
    variables = {k: ("" if v is None else v) for k, v in (variables or {}).items()}
    try:
        tmpl = _env.from_string(content_md or "")
        return tmpl.render(**variables)
    except TemplateError as exc:  # pragma: no cover - 模板语法错误时
        logger.warning("task template render failed: %s", exc)
        out = content_md or ""
        for k, v in variables.items():
            out = out.replace("{{ " + k + " }}", str(v)).replace("{{" + k + "}}", str(v))
        return out


def render_builtin(code: str, variables: dict[str, Any] | None = None) -> str:
    return render_template(get_template(code)["content_md"], variables)


def fill_missing_sections(content_md: str, code: str, variables: dict[str, Any] | None = None) -> str:
    """校验 AI 生成正文的章节完整性：缺失的章节从模板补齐追加到末尾（不阻断）。"""
    required = REQUIRED_SECTIONS.get(code or DEFAULT_TEMPLATE_CODE, [])
    if not required:
        return content_md
    template_md = render_builtin(code, variables)
    missing = [sec for sec in required if sec not in (content_md or "")]
    if not missing:
        return content_md
    additions: list[str] = []
    for sec in missing:
        block = _extract_section(template_md, sec)
        if block:
            additions.append(block)
    if not additions:
        return content_md
    return (content_md or "").rstrip() + "\n\n" + "\n\n".join(additions) + "\n"


def _extract_section(md: str, heading: str) -> str:
    lines = md.splitlines()
    out: list[str] = []
    capturing = False
    level = heading.split(" ")[0]
    for line in lines:
        if line.startswith(heading):
            capturing = True
            out.append(line)
            continue
        if capturing:
            if line.startswith(level + " ") and not line.startswith(heading):
                break
            if line.startswith("#") and line.split(" ")[0] < level:
                break
            out.append(line)
    return "\n".join(out).strip()


def append_to_result_section(content_md: str, note: str, when: str = "") -> str:
    """把处理结果追加到"## 四、结果"章节末尾；章节不存在则新建。"""
    note = (note or "").strip()
    if not note:
        return content_md or ""
    bullet = f"- [{when}] {note}" if when else f"- {note}"
    md = content_md or ""
    if RESULT_SECTION in md:
        lines = md.splitlines()
        start = next(i for i, ln in enumerate(lines) if ln.startswith(RESULT_SECTION))
        end = len(lines)
        for i in range(start + 1, len(lines)):
            if lines[i].startswith("## ") or lines[i].startswith("# "):
                end = i
                break
        # 去掉章节尾部的空行，追加 bullet
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, bullet)
        return "\n".join(lines) + ("\n" if not md.endswith("\n") else "")
    return md.rstrip() + f"\n\n{RESULT_SECTION}\n{bullet}\n"


def has_result_section(content_md: str) -> bool:
    return RESULT_SECTION in (content_md or "")
