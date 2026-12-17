"""内置台账生效字段解析层（docs/33 §4，P1 + P2 自定义字段）。

`ResolvedLedger` 是"spec + 台账设置配置（内置字段覆盖 + 自定义字段）"的**运行期生效视图**，
对框架**鸭子类型兼容 `LedgerSpec`**：现有 `service_base` / `excel` / `import_adapter` /
`schemas_base` 里按 `spec.fields` 等属性访问的代码可以直接接收它；未传 db 或未配置时，
解析结果与 `spec` 完全一致（零配置零差异）。

约定：
- `fields`      = **可见**生效字段（内置 + 自定义，已应用显示名/顺序/排序筛选搜索开关；隐藏字段不在其中）；
- `all_fields`  = 全部生效字段（含隐藏；隐藏字段的 sortable/filterable/searchable 强制为 False）；
- `custom_defs` = `{field_key: LedgerCustomField}` 自定义字段定义（P2；无则空 dict）；
- `visible_keys`= 可见字段 key 集合；
- `tab_name`    = 仅 `/tabs` 宿主项使用的 Tab 文案（空/无配置 = `spec.title`）；
- `default_sort`= 配置覆盖或 `spec.default_sort`；
- `orig_spec`   = 原始 `LedgerSpec`（导入表头兼容别名、权限码、title 等仍以它为准）。

解析**不缓存**：每次请求按 `ledger_code` 查小表实时组装（配置保存即生效）；`config_fingerprint`
只用于 Pydantic 入参 schema 的缓存 key。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.ledger.spec import (
    BUILTIN_SORT_COLUMNS,
    FIELD_KIND_DERIVED,
    KIND_BOOL,
    KIND_CHOICE,
    KIND_DATE,
    KIND_DATETIME,
    KIND_INT,
    KIND_STR,
    KIND_TEXT,
    FieldDef,
    LedgerSpec,
    field_meta,
)
from app.modules.ledger_config.models import LedgerCustomField, LedgerFieldCfg, LedgerViewCfg

_OVERRIDE_KEYS = ("label", "visible", "sort", "sortable", "filterable", "searchable")

#: 自定义字段快照列（参与 fingerprint，防新增/修改字段后仍用旧解析）
_CUSTOM_FP_COLS = (
    "id",
    "field_key",
    "label",
    "kind",
    "required",
    "visible",
    "sort",
    "sortable",
    "filterable",
    "searchable",
    "max_len",
    "min_value",
    "max_value",
    "pattern",
    "choices_json",
    "hint",
    "default_value",
)


def base_searchable(spec: LedgerSpec, f: FieldDef) -> bool:
    if spec.keyword_fields:
        return f.key in spec.keyword_fields
    return bool(f.searchable)


def base_flags(spec: LedgerSpec, f: FieldDef) -> dict[str, bool]:
    """内置字段无配置时的默认开关（含派生列 / text 的硬约束）。"""
    is_derived = f.kind in FIELD_KIND_DERIVED
    return {
        "sortable": bool(f.sortable) and not is_derived,
        "filterable": bool(f.filterable) and not is_derived and f.kind != KIND_TEXT,
        "searchable": base_searchable(spec, f) and not is_derived,
    }


def parse_custom_choices(raw_json: str | None) -> tuple[tuple[str, str], ...]:
    """`choices_json` → `((码值, 中文), ...)`；损坏/空返回 ()。"""
    if not raw_json:
        return ()
    try:
        data = json.loads(raw_json)
    except Exception:  # noqa: BLE001
        return ()
    out: list[tuple[str, str]] = []
    for item in data or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out.append((str(item[0]), str(item[1])))
    return tuple(out)


def parse_custom_default(kind: str, raw: str | None):
    """自定义字段 `default_value`（规范化文本）→ `FieldDef.default` 类型值。"""
    if raw is None or raw == "":
        return None
    text = str(raw)
    if kind in (KIND_STR, KIND_TEXT, KIND_CHOICE, KIND_DATE, KIND_DATETIME):
        return text
    if kind == KIND_INT:
        try:
            return int(text)
        except ValueError:
            return None
    if kind == KIND_BOOL:
        return text.strip().lower() in ("1", "true", "yes", "y", "是")
    return text


def custom_field_def(defn: LedgerCustomField) -> FieldDef:
    """`LedgerCustomField` ORM → 框架可直接用的 `FieldDef`（自定义字段无派生类型）。"""
    kind = str(defn.kind or KIND_STR)
    choices = parse_custom_choices(defn.choices_json) if kind == KIND_CHOICE else ()
    return FieldDef(
        key=str(defn.field_key),
        label=str(defn.label or defn.field_key),
        kind=kind,
        required=bool(defn.required),
        max_len=int(defn.max_len) if defn.max_len is not None else None,
        pattern=defn.pattern or None,
        choices=choices,
        default=parse_custom_default(kind, defn.default_value),
        min_value=int(defn.min_value) if defn.min_value is not None else None,
        max_value=int(defn.max_value) if defn.max_value is not None else None,
        importable=True,
        exportable=True,
        filterable=bool(defn.filterable) and kind != KIND_TEXT,
        sortable=bool(defn.sortable),
        searchable=bool(defn.searchable) and kind in (KIND_STR, KIND_TEXT),
        normalize=None,
        hint=defn.hint or "",
    )


class ResolvedLedger:
    """`LedgerSpec` 的生效视图（见模块文档）。"""

    def __init__(
        self,
        spec: LedgerSpec,
        *,
        all_fields: list[FieldDef],
        visible_keys: set[str],
        tab_name: str,
        default_sort: str,
        view_cfg: LedgerViewCfg | None = None,
        field_cfgs: dict[str, LedgerFieldCfg] | None = None,
        custom_defs: dict[str, LedgerCustomField] | None = None,
        overrides_meta: dict[str, Any] | None = None,
    ) -> None:
        self.spec = spec
        self.orig_spec = spec
        self.all_fields: tuple[FieldDef, ...] = tuple(all_fields)
        self.visible_keys: frozenset[str] = frozenset(visible_keys)
        self.fields: tuple[FieldDef, ...] = tuple(f for f in self.all_fields if f.key in self.visible_keys)
        self.tab_name = tab_name
        self.default_sort = default_sort
        self.view_cfg = view_cfg
        self.field_cfgs = field_cfgs or {}
        self.custom_defs: dict[str, LedgerCustomField] = custom_defs or {}
        self.meta_info: dict[str, Any] = overrides_meta or {}
        self.config_fingerprint = self._fingerprint()

    # ---------------------------------------------------------------- 指纹
    def _fingerprint(self) -> str:
        part_keys = ("field_key", "label", "visible", "sort", "sortable", "filterable", "searchable")
        rows = [tuple(getattr(row, k, None) for k in part_keys) for _k, row in sorted(self.field_cfgs.items())]
        custom_rows = [
            tuple(getattr(d, k, None) for k in _CUSTOM_FP_COLS) for _k, d in sorted(self.custom_defs.items())
        ]
        view_state = (
            getattr(self.view_cfg, "tab_name", None) if self.view_cfg is not None else None,
            getattr(self.view_cfg, "default_sort", None) if self.view_cfg is not None else None,
        )
        raw = repr((self.spec.code, view_state, rows, custom_rows))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]

    # ---------------------------------------------------------------- 委托 spec
    def __getattr__(self, name: str) -> Any:
        return getattr(self.spec, name)

    def resolve_model(self) -> type:
        return self.spec.resolve_model()

    def action_key(self, verb: str) -> str:
        return self.spec.action_key(verb)

    def action_code(self, verb: str) -> str:
        return self.spec.action_code(verb)

    # ---------------------------------------------------------------- 字段视图
    @property
    def field_map(self) -> dict[str, FieldDef]:
        return {f.key: f for f in self.all_fields}

    @property
    def field_keys(self) -> tuple[str, ...]:
        return tuple(f.key for f in self.all_fields)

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
        return frozenset(f.key for f in self.fields if f.sortable)

    @property
    def time_columns(self) -> frozenset[str]:
        return frozenset(f.key for f in self.fields if f.is_time)

    @property
    def search_columns(self) -> tuple[str, ...]:
        return tuple(f.key for f in self.fields if f.searchable)

    def is_visible(self, field_key: str) -> bool:
        return field_key in self.visible_keys

    def is_custom(self, field_key: str) -> bool:
        return field_key in self.custom_defs

    # ---------------------------------------------------------------- meta
    def meta(self) -> dict[str, Any]:
        out = self.spec.meta()
        out["fields"] = [field_meta(f) for f in self.fields]
        out["defaultSort"] = self.default_sort
        return out


# ====================================================================== 组装
def _normalize_overrides(rows: list[LedgerFieldCfg]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out[r.field_key] = {k: getattr(r, k) for k in _OVERRIDE_KEYS}
    return out


def build_resolved(
    spec: LedgerSpec,
    *,
    tab_name: str | None = None,
    default_sort_override: str | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
    view_cfg: LedgerViewCfg | None = None,
    field_cfgs: dict[str, LedgerFieldCfg] | None = None,
    custom_defs: dict[str, Any] | None = None,
    meta_info: dict[str, Any] | None = None,
) -> ResolvedLedger:
    """纯函数：按配置覆盖 + 自定义字段组装 `ResolvedLedger`（不查 DB，方便 service 做假想校验）。"""
    overrides = overrides or {}
    custom_defs = custom_defs or {}
    visible_keys: set[str] = set()
    entries: list[tuple[int, int, int, FieldDef, bool]] = []
    by_key: dict[str, FieldDef] = {}

    # ---- 内置字段（spec）
    for idx, f in enumerate(spec.fields):
        is_derived = f.kind in FIELD_KIND_DERIVED
        base = base_flags(spec, f)
        ov = overrides.get(f.key) or {}
        default_sort = idx * 10
        label = ov.get("label") if ov.get("label") is not None else f.label
        visible = bool(ov.get("visible", True)) if ov else True
        sort_val = int(ov["sort"]) if ov.get("sort") is not None else default_sort
        sortable = bool(ov["sortable"]) if ov.get("sortable") is not None else base["sortable"]
        filterable = bool(ov["filterable"]) if ov.get("filterable") is not None else base["filterable"]
        searchable = bool(ov["searchable"]) if ov.get("searchable") is not None else base["searchable"]
        if is_derived:
            sortable = filterable = searchable = False
        if f.kind == KIND_TEXT:
            filterable = False
        if not visible:
            sortable = filterable = searchable = False
        else:
            visible_keys.add(f.key)
        eff = replace(f, label=label, sortable=sortable, filterable=filterable, searchable=searchable)
        by_key[f.key] = eff
        entries.append((sort_val, 0, idx, eff, visible))

    # ---- 自定义字段（P2）
    for order_idx, (key, defn) in enumerate(custom_defs.items()):
        f = custom_field_def(defn)
        visible = bool(getattr(defn, "visible", True))
        sortable = bool(getattr(defn, "sortable", True))
        filterable = bool(getattr(defn, "filterable", True)) and f.kind != KIND_TEXT
        searchable = bool(getattr(defn, "searchable", False)) and f.kind in (KIND_STR, KIND_TEXT)
        if not visible:
            sortable = filterable = searchable = False
        else:
            visible_keys.add(f.key)
        eff = replace(f, sortable=sortable, filterable=filterable, searchable=searchable)
        by_key[f.key] = eff
        sort_val = int(getattr(defn, "sort", 0) or 0)
        tie = int(getattr(defn, "id", 0) or order_idx)
        entries.append((sort_val, 1, tie, eff, visible))

    entries.sort(key=lambda item: (item[0], item[1], item[2]))
    effective = [item[3] for item in entries]

    tab = (tab_name or "").strip() or spec.title
    resolved_default_sort = (default_sort_override or "").strip() or spec.default_sort
    return ResolvedLedger(
        spec,
        all_fields=effective,
        visible_keys=visible_keys,
        tab_name=tab,
        default_sort=resolved_default_sort,
        view_cfg=view_cfg,
        field_cfgs=field_cfgs or {},
        custom_defs=dict(custom_defs),
        overrides_meta=meta_info,
    )


def resolve_spec(db: Session | None, spec_or_resolved: Any) -> ResolvedLedger:
    """按库里的配置解析生效视图（db=None 或未配置 → 默认视图，与 spec 一致）。"""
    if isinstance(spec_or_resolved, ResolvedLedger):
        if db is None:
            return spec_or_resolved
        spec_or_resolved = spec_or_resolved.orig_spec
    spec: LedgerSpec = spec_or_resolved
    if db is None:
        return build_resolved(spec)

    try:
        view = db.execute(select(LedgerViewCfg).where(LedgerViewCfg.ledger_code == spec.code)).scalars().first()
        rows = (
            db.execute(select(LedgerFieldCfg).where(LedgerFieldCfg.ledger_code == spec.code)).scalars().all()
        )
        custom_rows = (
            db.execute(
                select(LedgerCustomField)
                .where(LedgerCustomField.ledger_code == spec.code)
                .order_by(LedgerCustomField.sort, LedgerCustomField.id)
            )
            .scalars()
            .all()
        )
        field_cfgs = {r.field_key: r for r in rows}
        overrides = _normalize_overrides(rows)
        custom_defs = {r.field_key: r for r in custom_rows}
    except Exception:  # noqa: BLE001 - 表未建/旧库降级为 spec 默认（不因配置层拖垮台账）
        return build_resolved(spec)

    return build_resolved(
        spec,
        tab_name=view.tab_name if view is not None else None,
        default_sort_override=view.default_sort if view is not None else None,
        overrides=overrides,
        view_cfg=view,
        field_cfgs=field_cfgs,
        custom_defs=custom_defs,
    )


# ====================================================================== default_sort 校验
_PART_RE = re.compile(r"^-?[A-Za-z_][A-Za-z0-9_]*$")


def default_sort_is_valid(resolved: ResolvedLedger, sort_text: str | None) -> bool:
    """`default_sort` 是否合法：每段 `[-]key`；key 属于可见可排序字段（含自定义）或审计内置列。"""
    text = (sort_text or "").strip()
    if not text:
        return False
    seen = False
    for raw in text.split(","):
        part = raw.strip()
        if not part:
            continue
        if not _PART_RE.match(part):
            return False
        col = part.lstrip("-")
        if col in BUILTIN_SORT_COLUMNS:
            seen = True
            continue
        if col not in resolved.sortable_keys:
            return False
        seen = True
    return seen


__all__ = [
    "ResolvedLedger",
    "base_flags",
    "base_searchable",
    "build_resolved",
    "custom_field_def",
    "default_sort_is_valid",
    "parse_custom_choices",
    "parse_custom_default",
    "resolve_spec",
]
