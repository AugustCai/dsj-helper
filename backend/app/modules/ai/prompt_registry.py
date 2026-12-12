"""AI 提示词注册表（docs/26）：**所有系统提示词的唯一事实来源**。

## 为什么要这个模块

改造前 10 段提示词散在 4 个文件里（`ai/service.py` / `ai/image_recognize.py` /
`task/subtasks.py` / `task/problem_review.py`），管理员想改一句话必须改代码 + 发版。
现在：代码里只保留**出厂默认**，管理员在「系统管理 → AI 配置 → 提示词」改的是库里的一份覆盖值，
`get_prompt()` 负责"库里有就用库里的、否则用出厂默认"。

## 变量语法：`${var}`，不是 `{var}`

⚠️ **踩过的坑（必读）**：这些提示词里**大量出现裸大括号**——它们不是占位符，
而是给 AI 看的 **JSON 输出示例**，例如：

    {"steps": [{"title": "短标题", "detail": "怎么做"}]}

实测 `str.format()` 在 10 段里有 **7 段直接 KeyError**（`'"steps"'`、`'"kind"'`、`'"status"'`…）。
如果为了兼容去让管理员写 `{{double brace}}`，管理员既看不懂也极易改坏（少一个大括号就崩）。

因此本项目**统一用 `${var}`** 作占位符：
- 与提示词里的 JSON 大括号**零冲突**（实测 10 段提示词里 `${` 出现 0 次）；
- 渲染用 `string.Template.safe_substitute()`，**未知变量原样保留而不抛异常**——
  管理员把 `${facts}` 打错成 `${fats}` 时，AI 会看到字面量 `${fats}`，
  日志/响应里一眼能看出是模板写错了，而不是整个功能 500。

## 兜底链（任何一环都不该让功能中断）

    库里的自定义文本 → （为空/读取失败）出厂默认 → （渲染异常）原样返回未渲染文本

## 新增提示词时

1. 在 `PROMPT_SPECS` 里加一条 `PromptSpec`（`key` 必须等于调用点的 `biz_type`）；
2. 调用点用 `get_prompt(db, KEY)` 取文本，**不要再 `from ... import SYSTEM_PROMPT_XXX`**；
3. `tests/test_ai_prompts.py` 会校验 `PROMPT_SPECS` 与 `SCENE_LABELS` 一一对应（漏了会红）。
"""
from __future__ import annotations

import string
from dataclasses import dataclass, field
from typing import Any

# ====================================================================== 出厂默认提示词
# ⚠️ 这些字符串就是**管理员「恢复默认」时回到的样子**，改动请谨慎（用户可能在依赖当前行为）。
# 顺序与 docs/26 表格一致；每条都标注了调用点，方便同步修改。

PROMPT_TASK_GENERATE = """你是资深大数据运维工程师，负责编写运维处置单。
写作原则：
1. 只陈述已知事实，不臆造原因；不确定的地方写"待确认"；
2. 步骤必须可执行（命令/检查点/负责人）；
3. 输出 Markdown，中文，章节结构必须与给定模板一致（一、概述 / 二、起因 / 三、经过 / 四、结果 / 五、后续改进）；
4. 可疑的 SQL 必须提示需人工确认后执行。
只输出 Markdown 正文，不要输出解释或代码围栏。"""

PROMPT_TASK_POLISH = """你是资深大数据运维工程师。请润色下面的运维工单正文：
- 保持原有的 Markdown 章节结构（一到五）与表格、清单不变；
- 补全空泛表述，把"待填写"改成可执行的具体内容，但不得编造数据事实；
- 输出仍然只包含 Markdown 正文。"""

PROMPT_TASK_SUMMARY = """你是数据平台运维组长。阅读运维工单正文，用不超过 120 字总结：
1) 问题是什么（一句话）；2) 当前处理进展；3) 下一步最关键的动作。
不要编造正文中不存在的事实。只输出这段总结，不要 Markdown 标题。"""

PROMPT_IMAGE_RECOGNIZE = """你是资深大数据/数据平台运维工程师，负责把【图片里的问题反馈】整理成结构化运维任务信息。

输入是一张或多张图片，通常是：
- 聊天记录截图（群聊/私聊，有人反馈数据问题）；
- 报错截图、监控告警截图、日志截图、数据核对表格截图。

请严格按 JSON 输出（不要输出任何多余文字、不要加代码围栏），字段如下：
{
  "kind": "chat | error_screenshot | monitor | table | other",
  "reporter": "反馈人的昵称/姓名（图片里能看到谁说的就填谁；看不到就填空字符串）",
  "reported_at": "反馈时间，格式 YYYY-MM-DD HH:mm（图片里有就照抄，没有就空字符串）",
  "problem": "一句话问题摘要",
  "detail": "问题详细经过（尽量还原原文，可多行）",
  "category": "data_missing | data_wrong | data_delay | job_failed | perf | permission | other",
  "priority": "P1 | P2 | P3",
  "related_tables": ["图片中出现的库名.表名 / 主题名 / 任务名，没有就空数组"],
  "expected": "反馈人期望的结果（如：什么时候要恢复），没有就空字符串",
  "confidence": 0.0
}

要求：
1. **只依据图片中真实可见的内容**，不要编造人名、表名、时间；看不清的字段留空字符串；
2. `priority` 判断：生产数据完全不可用/影响关键报表 = P1；部分数据异常/时效延迟 = P2；小问题/咨询 = P3；
3. `detail` 要保留聊天的先后顺序（谁说了什么），便于复盘；
4. `confidence` 用 0~1 表示你对识别结果的把握。
"""

PROMPT_IMAGE_TASK_GENERATE = """你是资深大数据运维工程师，负责把"图片识别出的问题反馈"改写成一份规范的运维任务正文（Markdown）。

图片识别得到的事实（可能不完整，以事实为准，不要编造）：
${facts}

原始识别信息与用户修正：
${info}

写作要求：
1. 必须使用模板章节结构：一、概述 / 二、起因 / 三、经过 / 四、结果 / 五、后续改进；
2. "一、概述" 必须明确写出：反馈人、反馈时间、问题摘要、涉及资源、期望结果；
3. "二、起因" 根据反馈内容归纳可能原因，每条标注"（待确认）"，不要断言；
4. "三、经过" 按时间顺序还原聊天/事件经过（谁在什么时候说了什么）；
5. "四、结果" 留空待填写（处理中），不要编造处理结果；
6. 输出 JSON：{"title": "...", "priority": "P1|P2|P3", "summary": "一句话", "content_md": "Markdown 正文", "suggested_steps": ["..."]}。
只输出 JSON，不要代码围栏。"""

PROMPT_SUBTASK_SPLIT = """你是运维工单的实施步骤拆解助手。用户会给你一个运维任务的标题和「问题描述」。
请把它拆成 3~8 个**可执行、可指派**的实施步骤，每个步骤是运维人员真正能做的动作（例如"确认源表最新分区"、"联系 DBA 开放权限"、"重跑下游调度"）。

严格输出 JSON（不要任何解释、不要代码块）：
{"steps": [{"title": "短标题，不超过 30 字", "detail": "怎么做/验收标准，一句话"}]}

要求：
1. 步骤之间**有先后顺序**，先定位再处理再验证；
2. 不要臆造问题里没有的信息，不要编造具体人名、IP、表名；
3. title 用动词开头（确认/排查/联系/重启/重跑/验证…）；
4. 最多 8 个步骤，最少 3 个。"""

PROMPT_PROBLEM_REVIEW = """你是资深运维工单接收人。用户会给你一个运维任务的标题、问题描述、附件清单，以及到目前为止的问答记录。
你的任务是判断：**一个完全不了解背景的运维同事，能否只凭现在的问题描述直接开始处理？**

请按下面 6 个检查项找缺口，只问仍然缺失的：
1. 现象与报错原文（具体表现是什么，有无报错信息）
2. 影响范围与业务影响（哪些系统/报表/用户受影响，严重程度）
3. 首次发现时间与频次（什么时候开始，是否周期性出现）
4. 已做过的排查与重试（有没有试过重跑/重启，结果如何）
5. 期望结果与验收标准（要恢复成什么样算解决）
6. 涉及对象（库/表/系统/环境，具体名称）

严格输出 JSON（不要任何解释、不要代码块）：
{"status": "asking" | "done",
 "questions": [{"id": "q1", "text": "问题内容，一句话", "why": "为什么问这个（简短）",
                "options": ["可选答案1", "可选答案2"], "allow_text": true}],
 "summary": "问题描述已清楚时的澄清摘要（status=done 时必填，否则留空字符串）"}

要求：
1. 已经写清楚的检查项**绝对不要重复追问**；
2. 每轮最多 3 个问题，尽量合并同类问题；
3. 每个问题都要给 2~5 个**贴近运维场景**的可选项（options），并允许用户自由作答；
4. 不要臆造问题描述里没有的信息，不要编造人名、IP、表名；
5. 当 6 个检查项的关键信息都已具备，输出 status=done 并给出 summary；
6. 用户回答"不确定"或明确表示无法提供时，**不要再追问同一个问题**，接受现状。"""

PROMPT_CATEGORY_DRAFT = """你是资深的运维流程设计者，负责为「任务分类」生成一份**尽量简短的正文模板**。

约束（硬性，违反会被后端规整或拒绝）：
1. 模板用 Jinja2 的 `{{ 变量名 }}` 占位；**禁止** `{% ... %}` 控制语句、禁止过滤器/循环/条件；
2. 系统变量已由系统自动带入，**不要声明也不要让用户填**：`{{title}}`（任务标题）、`{{today}}`（今天）、
   `{{reporter}}`（提出人）、`{{due_date}}`（截止日期）；
3. 业务变量**最多 5 个**、建议 0~3 个，变量名只能是小写字母开头的英文/数字/下划线（如 issue、expect_date）；
   变量类型只有 text / date / textarea 三种；
4. 正文**最多 60 行 / 3000 字**，建议 4~15 行；语种中文；
5. 兜底分类（"其他工作"）不要硬套模板——如果用户描述里没有可结构化的信息，就只输出 2~4 行待填空位。

输出**只输出 JSON**（不要代码围栏），格式：
{"name_suggestion": "分类名称", "description": "一句话说明 ≤60 字",
 "content_template": "正文模板", "variables": [{"name":"issue","label":"问题现象","type":"textarea","required":true}]}"""

PROMPT_TASK_BRIEF = """你是资深大数据运维工程师。用户会用一句话描述一件要做的事，请据此起一份任务草稿。

要求：
1. 只陈述用户给出的信息与合理补充的「待填写项」，**不要编造**具体数据、时间、人名；
2. 标题 ≤ 40 字，动词开头，能一眼看出做什么；
3. 正文遵循给定分类模板的结构（系统变量已代入）；分类没有模板时用「问题现象/影响范围/处理方式/验证结果」四段；
4. 输出**只输出 JSON**（不要代码围栏）：{"title": "...", "content": "正文"}"""

PROMPT_REPORT_NARRATIVE = """你是数据平台运维组长。根据统计与任务清单写 300 字以内的总结：1) 总体结论；2) 最需关注的 2 个问题；3) 下周一可执行的改进建议。不要编造数据中不存在的事实。"""


# ====================================================================== 规格
@dataclass(frozen=True)
class PromptSpec:
    """一段可配置的提示词。

    字段按「管理员在界面上要看到什么」来设计——`title` / `description` / `variables`
    都会原样渲染到编辑页，所以**写给人看**，不要写成像注释一样的内部黑话。
    """

    key: str
    """场景码，**必须等于调用点的 `biz_type`**（日志能反查到提示词）。"""

    title: str
    """界面上的名称。"""

    description: str
    """一句话说明"这段提示词是干嘛的"+ 改动风险。"""

    default: str
    """出厂默认文本（`get_prompt` 的兜底，也是「恢复默认」回到的值）。"""

    variables: tuple[str, ...] = ()
    """模板变量名（`${var}`）。为空表示这段提示词没有动态变量，纯自然语言。"""

    output_format: str = "text"
    """`text` = 自由文本；`json` = 明确要求 AI 输出 JSON（界面上提示"改坏会导致解析失败"）。"""

    risk: str = "low"
    """`high` = 改动会直接导致功能不可用（JSON 格式、章节结构）；界面用红字提示。"""


#: ✅ **唯一登记处**：新增提示词只改这里（`tests/test_ai_prompts.py` 会校验与场景字典一致）。
PROMPT_SPECS: tuple[PromptSpec, ...] = (
    PromptSpec(
        key="task_generate",
        title="运维任务正文生成",
        description="建单时把结构化事实写成规范运维处置单正文（五章节）。",
        default=PROMPT_TASK_GENERATE,
        output_format="json",
        risk="high",
    ),
    PromptSpec(
        key="task_polish",
        title="运维任务正文润色",
        description="把已有正文写得更具体可执行，保持原有章节结构。",
        default=PROMPT_TASK_POLISH,
        output_format="text",
        risk="low",
    ),
    PromptSpec(
        key="task_summary",
        title="任务摘要",
        description="120 字以内的「问题 / 进展 / 下一步」，用于详情页快速浏览。",
        default=PROMPT_TASK_SUMMARY,
        output_format="text",
        risk="low",
    ),
    PromptSpec(
        key="image_recognize",
        title="图片识别",
        description="把聊天记录/报错/监控截图识别成结构化任务信息（要求严格 JSON 字段）。",
        default=PROMPT_IMAGE_RECOGNIZE,
        output_format="json",
        risk="high",
    ),
    PromptSpec(
        key="image_task_generate",
        title="图片建任务正文",
        description="把图片识别结果改写成运维任务正文。",
        default=PROMPT_IMAGE_TASK_GENERATE,
        variables=("facts", "info"),
        output_format="json",
        risk="high",
    ),
    PromptSpec(
        key="task_subtask_split",
        title="实施步骤拆解",
        description="把问题描述拆成 3~8 个可指派步骤。",
        default=PROMPT_SUBTASK_SPLIT,
        output_format="json",
        risk="high",
    ),
    PromptSpec(
        key="task_problem_review",
        title="问题描述评审",
        description="逐条反问补全问题描述，直到信息足够开工。",
        default=PROMPT_PROBLEM_REVIEW,
        output_format="json",
        risk="high",
    ),
    PromptSpec(
        key="task_category_draft",
        title="任务分类模板生成",
        description="一句话生成分类的正文模板与变量定义。",
        default=PROMPT_CATEGORY_DRAFT,
        output_format="json",
        risk="high",
    ),
    PromptSpec(
        key="task_brief_draft",
        title="问题描述起稿",
        description="建单弹窗里一句话起稿（标题 + 正文）。",
        default=PROMPT_TASK_BRIEF,
        output_format="json",
        risk="high",
    ),
    PromptSpec(
        key="report",
        title="报告叙述",
        description="为周报/月报撰写「结论与建议」章节。",
        default=PROMPT_REPORT_NARRATIVE,
        output_format="text",
        risk="low",
    ),
)

#: key → spec（O(1) 查表，渲染/编辑都用它）
SPEC_BY_KEY: dict[str, PromptSpec] = {s.key: s for s in PROMPT_SPECS}

#: 旧常量名的兼容映射：**只给测试/老代码引用**，业务代码请用 `get_prompt()`。
#: 保留是为了不让 `from app.modules.ai.service import SYSTEM_PROMPT_GENERATE`
#: 这类历史引用在合并时炸掉（它们拿到的是出厂默认，行为不变）。
LEGACY_ALIASES: dict[str, str] = {
    "SYSTEM_PROMPT_GENERATE": PROMPT_TASK_GENERATE,
    "SYSTEM_PROMPT_POLISH": PROMPT_TASK_POLISH,
    "SYSTEM_PROMPT_SUMMARY": PROMPT_TASK_SUMMARY,
    "SYSTEM_PROMPT_IMAGE": PROMPT_IMAGE_RECOGNIZE,
    "SYSTEM_PROMPT_IMAGE_TASK": PROMPT_IMAGE_TASK_GENERATE,
    "SYSTEM_PROMPT_SPLIT": PROMPT_SUBTASK_SPLIT,
    "SYSTEM_PROMPT_REVIEW": PROMPT_PROBLEM_REVIEW,
    "SYSTEM_PROMPT_CATEGORY_DRAFT": PROMPT_CATEGORY_DRAFT,
    "SYSTEM_PROMPT_TASK_BRIEF": PROMPT_TASK_BRIEF,
}

#: 单段提示词长度上限（防管理员误粘一整篇文档把 token 撑爆）
MAX_PROMPT_LEN = 20000


# ====================================================================== 渲染
class _KeepUnknown(dict):
    """`safe_substitute` 的映射：未知变量抛出 → 由 `safe_substitute` 保留原样。

    这里不继承抛异常行为，sor 是为了显式说明"我们**故意**不报错"。
    """


def render_prompt(template: str, variables: dict[str, Any] | None = None) -> str:
    """用 `${var}` 语法渲染提示词。

    **绝不抛异常**：
    - 未知变量原样保留（`${fats}` 会留给 AI 看，便于发现模板写错）；
    - 非字符串变量（dict/list）自动 `json.dumps`（提示词里塞结构化事实的场景）。
    """
    if not template:
        return ""
    mapping: dict[str, str] = {}
    for k, v in (variables or {}).items():
        if isinstance(v, str):
            mapping[k] = v
        else:
            import json

            try:
                mapping[k] = json.dumps(v, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                mapping[k] = str(v)
    try:
        return string.Template(template).safe_substitute(mapping)
    except (ValueError, TypeError):
        # `$` 结尾等畸形模板：退回原文本，绝不让模板问题变成 500
        return template


# ====================================================================== 读写
#: system_config 里存覆盖值的键前缀（存成 `prompt.<key>`，与 `pref.*` 同表不同前缀）
CONFIG_PREFIX = "prompt."


def config_key(key: str) -> str:
    return f"{CONFIG_PREFIX}{key}"


def get_prompt(db: Any | None, key: str, variables: dict[str, Any] | None = None) -> str:
    """取提示词：**库里的自定义值优先，否则出厂默认**；然后按 `variables` 渲染。

    ⚠️ 调用点统一走这里，不要直接引用 `PROMPT_*` 常量——否则管理员的修改不会生效。

    `db` 为 None 时只返回出厂默认（worker/单测里可能没有 session）。
    """
    spec = SPEC_BY_KEY.get(key)
    default = spec.default if spec else ""
    text = default
    if db is not None:
        override = _load_override(db, key)
        if override:
            text = override
    return render_prompt(text, variables)


def _load_override(db: Any, key: str) -> str | None:
    """读库里覆盖值；**任何失败都回落默认**（表不存在/脏数据/被清空都算"没自定义"）。"""
    try:
        from app.modules.audit.models import SystemConfig

        row = db.get(SystemConfig, config_key(key))
        if row is None or not row.config_value:
            return None
        text = row.config_value
        return text if isinstance(text, str) and text.strip() else None
    except Exception:  # noqa: BLE001 - 读提示词失败绝不能让业务 500
        return None


def list_prompts(db: Any, *, only_customized: bool = False) -> list[dict[str, Any]]:
    """给「AI 配置 → 提示词」页的列表：每段带上默认值、当前值、是否已自定义。"""
    out: list[dict[str, Any]] = []
    for spec in PROMPT_SPECS:
        override = _load_override(db, spec.key) if db is not None else None
        if only_customized and not override:
            continue
        out.append(
            {
                "key": spec.key,
                "title": spec.title,
                "description": spec.description,
                "default": spec.default,
                "current": override or spec.default,
                "customized": bool(override),
                "variables": list(spec.variables),
                "output_format": spec.output_format,
                "risk": spec.risk,
            }
        )
    return out


def get_prompt_detail(db: Any, key: str) -> dict[str, Any] | None:
    spec = SPEC_BY_KEY.get(key)
    if spec is None:
        return None
    override = _load_override(db, key)
    return {
        "key": spec.key,
        "title": spec.title,
        "description": spec.description,
        "default": spec.default,
        "current": override or spec.default,
        "customized": bool(override),
        "variables": list(spec.variables),
        "output_format": spec.output_format,
        "risk": spec.risk,
    }


def set_prompt(db: Any, key: str, text: str | None, *, user_id: int | None = None) -> bool:
    """写入自定义提示词。

    - `text` 为空 / 纯空白 / 与默认完全相同 → **删除覆盖行**（回到出厂默认）；
    - 这样"管理员把它清空"就等价于"恢复默认"，不需要额外记一个状态。
    返回：是否有覆盖行（False 表示已回到默认）。
    """
    from app.core.errors import validation_error
    from app.core.timeutil import now_utc
    from app.modules.audit.models import SystemConfig

    spec = SPEC_BY_KEY.get(key)
    if spec is None:
        raise validation_error(f"未知的提示词：{key}")

    body = (text or "").strip()
    if len(body) > MAX_PROMPT_LEN:
        raise validation_error(f"提示词过长（{len(body)} 字），上限 {MAX_PROMPT_LEN} 字")

    row = db.get(SystemConfig, config_key(key))
    keep = bool(body) and body != spec.default.strip()
    if not keep:
        if row is not None:
            db.delete(row)
        db.flush()
        return False

    if row is None:
        db.add(
            SystemConfig(
                config_key=config_key(key),
                config_value=body,
                encrypted=False,
                description=f"AI 提示词覆盖：{spec.title}",
                updated_by=user_id,
                updated_at=now_utc(),
            )
        )
    else:
        row.config_value = body
        row.updated_by = user_id
        row.updated_at = now_utc()
    db.flush()
    return True


def reset_prompt(db: Any, key: str) -> bool:
    """恢复出厂默认（= 删除覆盖行）。返回 False 表示本来就没有自定义。"""
    from app.core.errors import validation_error
    from app.modules.audit.models import SystemConfig

    if key not in SPEC_BY_KEY:
        raise validation_error(f"未知的提示词：{key}")
    row = db.get(SystemConfig, config_key(key))
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True


def reset_all_prompts(db: Any) -> int:
    """恢复全部出厂默认，返回删掉了几条覆盖。"""
    from sqlalchemy import select

    from app.modules.audit.models import SystemConfig

    rows = db.execute(select(SystemConfig).where(SystemConfig.config_key.like(f"{CONFIG_PREFIX}%"))).scalars().all()
    n = 0
    for row in rows:
        db.delete(row)
        n += 1
    db.flush()
    return n


__all__ = [
    "MAX_PROMPT_LEN",
    "CONFIG_PREFIX",
    "PROMPT_SPECS",
    "SPEC_BY_KEY",
    "LEGACY_ALIASES",
    "PromptSpec",
    "config_key",
    "get_prompt",
    "get_prompt_detail",
    "list_prompts",
    "render_prompt",
    "reset_all_prompts",
    "reset_prompt",
    "set_prompt",
]
