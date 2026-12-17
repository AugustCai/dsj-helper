"""台账 Spec 层（docs/23a §3）：**纯声明，零业务逻辑**。

这是平台化的"唯一的变"。每张台账 = 一个 `LedgerSpec` 常量，声明：

    字段定义（FieldDef）+ 权限 key + 路由路径 + 菜单信息 + 默认排序 + 可选的任务挂接

其余一切（CRUD / 筛选 / 排序 / 分页 / 导入 / 导出 / 权限 / 审计 / 路由顺序 / Excel 文本化 /
日期零时点归一）**全部由框架提供**（`service_base` / `router_base` / `excel` / `import_adapter`）。

## 硬约束（`tests/test_ledger_spec.py` 守）

1. **只允许 7 种 `kind`**：`str/int/date/datetime/choice/bool/text`（docs/23a §13.4）。
   需要新 kind → **先扩框架 + 扩文档表格 + 扩通用测试**，再用于台账。
2. **`choice` 必须有 `hint`**（AGENTS.md §4.0 F1 术语自解释，随 spec 走，前端自动渲染 `term-hint`）。
3. **`multilink` 必为 `importable=False`**（导出是超链接公式，回读只会读到公式字符串，docs/23 §7.2）。
4. **`task_link.limit > 0`**，且挂接表名与台账 code 前缀一致。
5. `code` / `page_key` 全局唯一；`required` 字段必须可导入（除非显式 `importable=False` 的导出型列）。

## 用法（新增台账照 docs/23a §13 填空即可）

```python
# app/modules/ledger/specs/delivery.py
FAULT_SPEC = LedgerSpec(
    code="ledger_fault",
    title="报障台账",
    model=FaultLedger,
    page_key="ledger.fault",
    route_path="/ledger/fault",
    icon="Warning",
    sort=20,
    fields=(
        FieldDef("subject", "主题", "str", required=True, max_len=255, sortable=True, searchable=True),
        FieldDef("reported_at", "报障时间", "date", required=True, sortable=True, hint="按北京时间选择日期，精确到日"),
        FieldDef("level", "级别", "choice", choices=(("p1", "紧急"), ("p2", "一般")), hint="..." ),
    ),
    default_sort="-reported_at",
)
```

然后在 `specs/__init__.py` 的 `SPECS` 里加一行（`register()` 会自动填 `REGISTRY`）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

# ====================================================================== 常量
#: 允许的字段类型（docs/23a §13.4，**只允许这 7 种**）
KIND_STR = "str"
KIND_INT = "int"
KIND_DATE = "date"
KIND_DATETIME = "datetime"
KIND_CHOICE = "choice"
KIND_BOOL = "bool"
KIND_TEXT = "text"

ALLOWED_KINDS: tuple[str, ...] = (
    KIND_STR,
    KIND_INT,
    KIND_DATE,
    KIND_DATETIME,
    KIND_CHOICE,
    KIND_BOOL,
    KIND_TEXT,
)
KIND_SET = frozenset(ALLOWED_KINDS)

#: **派生类型**（不是字段类型，见 `spec.FIELD_KIND_DERIVED`）：由框架从关联表装配、
#: 只用于导出的列，如「下发任务名称」（超链接）。docs/23a §13.4 的 7 种 kind 是**可编辑字段**的封闭集，
#: 本框架在此之外**只**额外承认这两个派生类型，并且强制 `importable=False`（绝不回读）。
#: 需要新的派生列 → 扩这里 + 扩 `excel.cell_value()` + 扩通用测试。
KIND_LINK = "link"
KIND_MULTILINK = "multilink"
DERIVED_KINDS: tuple[str, ...] = (KIND_LINK, KIND_MULTILINK)
FIELD_KIND_DERIVED = frozenset(DERIVED_KINDS)

#: 时间类 kind（入参一律经 `core/timeutil.local_day_start_utc()` 归一到业务日零时点）
TIME_KINDS = frozenset({KIND_DATE, KIND_DATETIME})

#: 导出时必须强制 `str()` 的 kind（防 Excel 把 `12-3` / `0.001` / `/2026/12` 自动转换）
TEXT_EXPORT_KINDS = frozenset({KIND_STR, KIND_TEXT, KIND_CHOICE})

#: 归一器名 → 说明（实现见 `service_base.NORMALIZERS`）
NORMALIZE_NONE = "none"
NORMALIZE_STRIP = "strip"
NORMALIZE_TRAILING_SLASH = "trailing_slash"
NORMALIZE_TRAILING_SLASH_STRIP = "trailing_slash_strip"
ALLOWED_NORMALIZERS: tuple[str, ...] = (
    NORMALIZE_NONE,
    NORMALIZE_STRIP,
    NORMALIZE_TRAILING_SLASH,
    NORMALIZE_TRAILING_SLASH_STRIP,
)

#: spec.code 只允许 ASCII 标识符（表前缀 / 权限码 / biz_type 都靠它拼接）
_CODE_RE = re.compile(r"^ledger_[a-z][a-z0-9_]*$")
#: 字段 key 必须是 snake_case 标识符（ORM 属性名）
_FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")

#: 审计列（由 `LedgerBase` 提供，不在 `spec.fields` 里声明）：允许直接用于 `default_sort`。
#: 与 `app/db/base.TimestampMixin` + 台账的 created_by/updated_by 对应。
BUILTIN_SORT_COLUMNS: frozenset[str] = frozenset(
    {"id", "created_at", "updated_at", "created_by", "updated_by"}
)


# ====================================================================== FieldDef
@dataclass(frozen=True)
class FieldDef:
    """单个可编辑字段的声明。

    `label` 是**中文表头唯一来源**：导入模板 / 导出 / 导入表头匹配 / 前端列名全部取它，
    因此不可能出现"模板和导出列不一致"（docs/23a §4.5）。

    `text_export` 留 `None` 时按 `kind` 自动推导（见 `FieldDef.resolved_text_export`）：
    `str/text/choice/bool` → `True`（防 Excel 转换），`int` → `False`，时间列 → `False`（写 `date` 对象）。
    """

    key: str
    label: str
    kind: str
    required: bool = False
    max_len: int | None = None
    pattern: str | None = None
    #: choice 专属：`((码值, 中文), ...)`；码值入库，中文用于导出/前端展示
    choices: tuple[tuple[str, str], ...] = ()
    default: Any = None
    min_value: int | None = None
    max_value: int | None = None

    # ---- 行为开关（决定公式层怎么处理这一列）----
    importable: bool = True
    exportable: bool = True
    #: 只读展示列（如 `id` / 审计列 `created_at` / `updated_at`）：可展示、导出、排序、筛选，
    #: 但**不进入写接口 schema / 表单 / 导入模板**（由框架自动维护，写接口传了即 422）。
    #: 与 `kind in FIELD_KIND_DERIVED` 的区别：派生列库里没有这一列，只读列是模型真实存在的列。
    readonly: bool = False
    #: None = 按 kind 自动推导；显式 True/False 优先
    text_export: bool | None = None
    filterable: bool = True
    sortable: bool = False
    #: 进入 keyword 模糊匹配的列（`LedgerSpec.keyword_fields` 可覆盖）
    searchable: bool = False
    normalize: str | None = None
    #: F1 术语自解释文案（前端渲染成 `term-hint`）；choice 必填
    hint: str = ""
    #: 审计时不写全文（如可能含敏感路径/私密备注的列）
    audit_redact: bool = False

    # ---------------------------------------------------------------- 派生属性
    @property
    def is_time(self) -> bool:
        return self.kind in TIME_KINDS

    @property
    def is_writable(self) -> bool:
        """是否可写（写接口 / 表单 / 导入）：派生列与只读列都不可写。"""
        return self.kind not in FIELD_KIND_DERIVED and not self.readonly

    @property
    def resolved_text_export(self) -> bool:
        """导出是否强制 `str()`。

        时间列写 `date` 对象（`number_format='yyyy-mm-dd'`），int 写数值，其余一律文本化。
        """
        if self.text_export is not None:
            return bool(self.text_export)
        if self.is_time:
            return False
        if self.kind == KIND_INT:
            return False
        return True

    @property
    def choice_map(self) -> dict[str, str]:
        return {str(v): str(t) for v, t in self.choices}

    def choice_value(self, raw: Any) -> str | None:
        """把「码值或中文」归一成码值（导入/入参都用它，docs/23a §13.4 choice 行）。

        返回 `None` 表示无法识别（调用方决定报错还是忽略）。
        """
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        for value, label in self.choices:
            if text == str(value) or text == str(label):
                return str(value)
        return None


# ====================================================================== TaskLinkSpec
@dataclass(frozen=True)
class TaskLinkSpec:
    """台账 ↔ 任务 的 N:M 挂接声明（只有需要挂任务的台账才配，docs/23a §3.2）。

    - `table`：关联表的物理表名（本项目不使用物理外键，删除由服务层显式清，docs/23 §3.2）；
    - `task_category_code`：**只允许挂这一类**任务（下发台账 = `ops_delivery`）；
    - `limit`：**单条台账**最多挂几个任务（docs/23 §10 Q2 = 10）。**不是全局常量**，
      每张台账可以在自己的 spec 里取别的值，框架只负责校验。
    """

    table: str
    task_category_code: str
    limit: int
    #: 挂接校验时额外要求的任务类型（下发台账要求 `task_type='ops'`）
    task_type: str | None = "ops"

    def __post_init__(self) -> None:
        if not self.table:
            raise ValueError("TaskLinkSpec.table 不能为空")
        if not self.task_category_code:
            raise ValueError("TaskLinkSpec.task_category_code 不能为空")
        if int(self.limit) <= 0:
            raise ValueError(f"TaskLinkSpec.limit 必须 > 0，当前 {self.limit}")


# ====================================================================== LedgerSpec
@dataclass(frozen=True)
class LedgerSpec:
    """一张台账的完整声明。**只做声明**：任何 CRUD/筛选/导出逻辑都不许写在这里。

    字段顺序即**前端列顺序 / 导出列顺序 / 导入模板列顺序**（三处同源）。
    """

    #: 台账编码，形如 `ledger_delivery`；同时是表名前缀、审计 target_type、导入 biz_type
    code: str
    #: 中文名（页面标题 / 菜单名 / 导入说明）
    title: str
    #: ORM 模型类。允许"延迟绑定"：传字符串（模块路径:类名）时由 `LedgerSpec.resolve_model()` 解析，
    #: 避免 spec 与 models 互相 import 造成环。
    model: Any
    #: 三层权限的页面 key，如 `ledger.delivery`（必须与前端路由 meta.page_key 一致）
    page_key: str
    #: 接口路径前缀，如 `/ledger/delivery`
    route_path: str
    fields: tuple[FieldDef, ...]
    icon: str = "Tickets"
    #: 菜单分组 key（默认「台账管理」）
    menu_group: str = "menu.ledger"
    #: 分组内排序
    sort: int = 0
    #: 默认排序，支持 `-` 前缀（非法/不存在的字段会被框架静默忽略并退化为 `-id`）
    default_sort: str = "-id"
    #: 覆盖 `searchable` 的自动推导（关键词模糊匹配列）
    keyword_fields: tuple[str, ...] = ()
    #: 导入表头别名：英文 key / 旧表头 → 正式 label
    import_header_aliases: dict[str, str] = field(default_factory=dict)
    #: 关系：能不能挂任务（None = 不能，此时 task-options / {id}/tasks / bulk-link 全部不注册）
    task_link: TaskLinkSpec | None = None
    #: 权限点前缀，默认取 `code`（`ledger_delivery` → `ledger_delivery:read/write/delete/import/export`）。
    #: docs/23 §4.1 里写的是 `ledger:read` 这种"模块级"码，本框架按台账独立生成，见 spec.py 顶部
    #: `permission_codes()` 的说明（S2/S3 负责把这些码登记进 permission_def）。
    permission_prefix: str | None = None
    #: 列表/详情额外只读列（由 spec 声明为 JSON 结构，框架原样透传，不做业务逻辑）
    #: 例：下发台账的 `tasks` / `task_count` 由 `task_link` 自动装配，不需要在这里声明。

    # ---------------------------------------------------------------- 派生属性
    @property
    def base_path(self) -> str:
        return self.route_path.rstrip("/") or "/"

    @property
    def field_map(self) -> dict[str, FieldDef]:
        return {f.key: f for f in self.fields}

    @property
    def field_keys(self) -> tuple[str, ...]:
        return tuple(f.key for f in self.fields)

    @property
    def importable_fields(self) -> tuple[FieldDef, ...]:
        return tuple(f for f in self.fields if f.importable)

    @property
    def exportable_fields(self) -> tuple[FieldDef, ...]:
        return tuple(f for f in self.fields if f.exportable)

    @property
    def required_fields(self) -> tuple[FieldDef, ...]:
        return tuple(f for f in self.fields if f.required)

    @property
    def sortable_keys(self) -> frozenset[str]:
        """排序白名单（**只来自 spec**，`?sort=` 不可能注入任意列）。"""
        return frozenset(f.key for f in self.fields if f.sortable)

    @property
    def time_columns(self) -> frozenset[str]:
        """时间列（排序时需要特殊处理 NULL：MySQL 默认 NULL 排最前）。"""
        return frozenset(f.key for f in self.fields if f.is_time)

    @property
    def search_columns(self) -> tuple[str, ...]:
        """keyword 模糊匹配列：显式 `keyword_fields` 优先，否则取 `searchable` 字段。"""
        if self.keyword_fields:
            return tuple(self.keyword_fields)
        return tuple(f.key for f in self.fields if f.searchable)

    @property
    def perms(self) -> str:
        """权限码前缀：`ledger_delivery` → `ledger_delivery:<verb>`。"""
        return self.permission_prefix or self.code

    def action_key(self, verb: str) -> str:
        """操作 key（`require_action` 的入参），如 `ledger_delivery.write`。

        与 `ActionDef.key` 的命名习惯一致（`task.list.create`），S2/S3 在
        `permission_def.ACTIONS` 里用同样的 key 登记即可直接对接。
        """
        return f"{self.perms}.{verb}"

    def action_code(self, verb: str) -> str:
        """权限码（角色授权的最小单位），如 `ledger_delivery:write`。"""
        return f"{self.perms}:{verb}"

    def resolve_model(self) -> type:
        """解析 ORM 模型类（支持 `"app.modules.ledger.specs.delivery:FaultLedger"` 延迟写法）。"""
        model = self.model
        if isinstance(model, str):
            path, _, attr = model.partition(":")
            if not attr:
                raise ValueError(f"LedgerSpec({self.code}).model 字符串需形如 'module.path:ClassName'，当前 {model!r}")
            import importlib

            model = getattr(importlib.import_module(path), attr)
        return model

    # ---------------------------------------------------------------- 校验（spec 自检用）
    def validate(self) -> list[str]:
        """返回问题清单（空列表 = 合法）。由 `tests/test_ledger_spec.py` 对全部 SPECS 调用。

        这里做"结构性"校验；需要数据库/权限目录的交叉校验放在测试里，避免 spec 层依赖业务。
        """
        problems: list[str] = []
        if not _CODE_RE.match(self.code or ""):
            problems.append(f"code 非法（需形如 ledger_xxx 的小写标识符）：{self.code!r}")
        if not self.title:
            problems.append("title 不能为空")
        if not self.page_key:
            problems.append("page_key 不能为空")
        if not (self.route_path or "").startswith("/"):
            problems.append(f"route_path 必须以 / 开头：{self.route_path!r}")
        if not self.fields:
            problems.append("fields 不能为空")
        seen: set[str] = set()
        for f in self.fields:
            where = f"字段 {f.key!r}"
            if not _FIELD_KEY_RE.match(f.key or ""):
                problems.append(f"{where}：key 必须是 snake_case 标识符")
            if f.key in seen:
                problems.append(f"{where}：key 重复")
            seen.add(f.key)
            if not f.label:
                problems.append(f"{where}：label（中文表头）不能为空")
            if f.kind not in KIND_SET:
                # 派生列（link/multilink）也允许，但必须不可导入（下面单独校验）
                if f.kind not in FIELD_KIND_DERIVED:
                    problems.append(f"{where}：kind={f.kind!r} 不合法，只允许 {','.join(ALLOWED_KINDS)}")
                    continue
            if f.kind == KIND_CHOICE:
                if not f.choices:
                    problems.append(f"{where}：choice 必须声明 choices")
                if not f.hint:
                    problems.append(f"{where}：choice 必须写 hint（AGENTS.md §4.0 F1 术语自解释）")
                codes = [str(v) for v, _ in f.choices]
                if len(set(codes)) != len(codes):
                    problems.append(f"{where}：choices 码值重复 {codes}")
                for v, t in f.choices:
                    if not v or not t:
                        problems.append(f"{where}：choices 的码值/中文都不能为空")
            if f.kind == KIND_TEXT and f.max_len is None:
                problems.append(f"{where}：text 必须声明 max_len（docs/23a §13.4 约定 2000）")
            if f.kind == KIND_STR and f.max_len is not None and int(f.max_len) <= 0:
                problems.append(f"{where}：max_len 必须 > 0")
            if f.pattern is not None:
                import re as _re

                try:
                    _re.compile(f.pattern)
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"{where}：pattern 不是合法正则（{exc}）")
            if f.normalize is not None and f.normalize not in ALLOWED_NORMALIZERS:
                problems.append(f"{where}：normalize={f.normalize!r} 未登记，可选 {','.join(ALLOWED_NORMALIZERS)}")
            if f.kind == KIND_INT:
                if f.min_value is not None and f.max_value is not None and f.min_value > f.max_value:
                    problems.append(f"{where}：min_value > max_value")
            if f.kind not in (KIND_STR, KIND_TEXT) and (f.max_len is not None or f.pattern is not None):
                problems.append(f"{where}：max_len/pattern 仅对 str/text 有意义")
            if f.default is not None and f.kind == KIND_CHOICE and f.choice_value(f.default) is None:
                problems.append(f"{where}：default={f.default!r} 不在 choices 中")
            # multilink 是"导出型派生列"：必须不可导入（docs/23 §7.2 超链接列绝不回读）
            if f.kind in FIELD_KIND_DERIVED:
                if f.importable:
                    problems.append(f"{where}：{f.kind} 列必须 importable=False（超链接公式不能回读）")
                if not f.exportable:
                    problems.append(f"{where}：{f.kind} 列应 exportable=True（它就是导出用的）")
                if f.required:
                    problems.append(f"{where}：派生列不能 required")
                if f.filterable or f.sortable:
                    problems.append(f"{where}：派生列不能 filterable/sortable（库里没有这一列）")
            # 只读列（审计列 etc.）：不允许必填/导入/默认值（值只由框架/数据库维护）
            if f.readonly:
                if f.required:
                    problems.append(f"{where}：只读列不能 required")
                if f.importable:
                    problems.append(f"{where}：只读列必须 importable=False（不能从导入/写接口回写）")
                if f.default is not None:
                    problems.append(f"{where}：只读列不能有 default（值由框架维护）")
            if f.hint and f.kind != KIND_CHOICE and len(f.hint) > 200:
                problems.append(f"{where}：hint 过长（>200 字）")
        # 默认排序必须能在白名单里解析（否则列表排序会永远退化为 id）
        if self.default_sort:
            for part in str(self.default_sort).split(","):
                part = part.strip()
                if not part:
                    continue
                col = part.lstrip("-")
                if col not in seen and col not in BUILTIN_SORT_COLUMNS:
                    problems.append(f"default_sort 引用了不存在的字段：{col!r}")
                elif col not in self.sortable_keys and col not in BUILTIN_SORT_COLUMNS:
                    problems.append(f"default_sort 引用了不可排序字段：{col!r}（请给该字段 sortable=True）")
        for k in self.keyword_fields:
            if k not in seen:
                problems.append(f"keyword_fields 引用了不存在的字段：{k!r}")
        if self.task_link is not None:
            tl = self.task_link
            if int(tl.limit) <= 0:
                problems.append("task_link.limit 必须 > 0")
            if not tl.table.startswith(self.code):
                problems.append(f"task_link.table={tl.table!r} 应以台账 code 前缀 {self.code!r} 开头（便于识别归属）")
        return problems

    # ---------------------------------------------------------------- 序列化（/ledger/meta）
    def meta(self) -> dict[str, Any]:
        """渲染元数据（docs/23a §5.2 的 `GET /ledger/meta/{code}` 结构）。

        字段命名与文档一致：`code/title/base_path/fields[]/taskLink`，字段内用驼峰
        （`maxLen` / `textExport`），前端 `LedgerPage.vue` 直接消费。

        ⚠️ 这里**不查数据库**：`taskLink.categoryName` 由路由层补（可能为 None）。
        """
        return {
            "code": self.code,
            "title": self.title,
            "base_path": self.base_path,
            "icon": self.icon,
            "menuGroup": self.menu_group,
            "sort": self.sort,
            "defaultSort": self.default_sort,
            "pageKey": self.page_key,
            "fields": [field_meta(f) for f in self.fields],
            "taskLink": (
                {
                    "limit": int(self.task_link.limit),
                    "categoryCode": self.task_link.task_category_code,
                    "categoryName": None,  # 由 router 层按分类表补齐
                    "taskType": self.task_link.task_type,
                }
                if self.task_link is not None
                else None
            ),
            "permissions": {
                "read": self.action_code("read"),
                "write": self.action_code("write"),
                "delete": self.action_code("delete"),
                "import": self.action_code("import"),
                "export": self.action_code("export"),
            },
        }


def field_meta(f: FieldDef) -> dict[str, Any]:
    """FieldDef → 前端用的驼峰 JSON（前后端唯一列定义来源）。"""
    out: dict[str, Any] = {
        "key": f.key,
        "label": f.label,
        "kind": f.kind,
        "required": bool(f.required),
        "maxLen": f.max_len,
        "pattern": f.pattern,
        "filterable": bool(f.filterable),
        "sortable": bool(f.sortable),
        "searchable": bool(f.searchable),
        "importable": bool(f.importable),
        "exportable": bool(f.exportable),
        "readonly": bool(f.readonly),
        "textExport": f.resolved_text_export,
        "hint": f.hint,
        "default": f.default,
        "redacted": bool(f.audit_redact),
    }
    if f.kind == KIND_INT:
        out["min"] = f.min_value
        out["max"] = f.max_value
    if f.kind == KIND_CHOICE:
        # 前端 el-select 的选项；**导出/界面显示中文，码值只用于入库**
        out["choices"] = [{"value": str(v), "label": str(t)} for v, t in f.choices]
    return out


# ====================================================================== 注册表
#: code → spec（由 `register()` 填充；`specs/__init__.py` 导入即注册）
REGISTRY: dict[str, LedgerSpec] = {}

#: 已注册 spec 的列表（顺序 = `specs/__init__.py` 里的声明顺序 = 菜单排序参考）
SPECS: list[LedgerSpec] = []


def register(spec: LedgerSpec, *, source: str = "") -> LedgerSpec:
    """登记一张台账 spec（重复 code 直接报错，避免"两份声明谁生效"的玄学问题）。"""
    if spec.code in REGISTRY:
        other = REGISTRY[spec.code]
        raise ValueError(
            f"台账 code 重复注册：{spec.code!r}（已存在 {other.title!r}，本次 {spec.title!r}{'，来自 ' + source if source else ''}）"
        )
    REGISTRY[spec.code] = spec
    SPECS.append(spec)
    return spec


def register_all(specs: Iterable[LedgerSpec]) -> None:
    for s in specs:
        register(s)


def get_spec(code: str) -> LedgerSpec:
    """按 code 取 spec；不存在 → 404 `LEDGER_SPEC_NOT_FOUND`。"""
    spec = REGISTRY.get((code or "").strip())
    if spec is None:
        from app.core.errors import AppError

        raise AppError(
            "LEDGER_SPEC_NOT_FOUND",
            f"台账 {code} 不存在",
            404,
            {"code": code, "available": sorted(REGISTRY)},
        )
    return spec


def has_spec(code: str) -> bool:
    return (code or "").strip() in REGISTRY


__all__ = [
    "ALLOWED_KINDS",
    "ALLOWED_NORMALIZERS",
    "BUILTIN_SORT_COLUMNS",
    "DERIVED_KINDS",
    "FIELD_KIND_DERIVED",
    "KIND_BOOL",
    "KIND_CHOICE",
    "KIND_DATE",
    "KIND_DATETIME",
    "KIND_INT",
    "KIND_LINK",
    "KIND_MULTILINK",
    "KIND_SET",
    "KIND_STR",
    "KIND_TEXT",
    "TEXT_EXPORT_KINDS",
    "TIME_KINDS",
    "FieldDef",
    "LedgerSpec",
    "REGISTRY",
    "SPECS",
    "TaskLinkSpec",
    "field_meta",
    "get_spec",
    "has_spec",
    "register",
    "register_all",
]
