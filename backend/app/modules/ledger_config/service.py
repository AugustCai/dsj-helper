"""内置台账配置服务（docs/33 §5/§6/§7/§9，P1 + P2 自定义字段）：CRUD + 校验 + 审计。

P1（已实施）：
- 内置字段覆盖：显示名 / 显隐 / 顺序 / 可排序 / 可筛选 / 可搜索；
- 台账级显示：Tab 文案（仅 Tab）/ 默认排序覆盖；
- 只存"与 spec 默认不同"的覆盖（全部默认 → 删除行），零配置零差异。

P2（已实施）：
- 自定义字段定义 CRUD：自动生成不可变 `cf_*` key；7 种可编辑 kind；
  不可变 `kind` / `field_key`；上限 `CUSTOM_FIELD_LIMIT`；
- 约束校验：str/text 长度与 str 正则、int 范围、choice 选项与必填 hint、默认值合法性；
- 数据冲突校验：修改选项/长度/正则/范围前检查现有 `ledger_custom_value`；必填启用前检查历史空值行；
- 删除保护：有值 409 `LEDGER_CUSTOM_FIELD_HAS_DATA`（提示改为隐藏）；
- 所有写操作审计 `ledger_builtin_cfg`。
"""
from __future__ import annotations

import json
import re
import secrets
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, validation_error
from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.core.permissions import CurrentUser
from app.modules.audit import service as audit_service
from app.modules.ledger.spec import (
    FIELD_KIND_DERIVED,
    KIND_BOOL,
    KIND_CHOICE,
    KIND_DATE,
    KIND_DATETIME,
    KIND_INT,
    KIND_STR,
    KIND_TEXT,
    REGISTRY,
    SPECS,
    FieldDef,
    LedgerSpec,
    get_spec,
)
from app.modules.ledger_config.constants import (
    AUDIT_ACTION_CREATE,
    AUDIT_ACTION_DELETE,
    AUDIT_ACTION_UPDATE,
    AUDIT_TARGET_TYPE,
    CUSTOM_FIELD_LIMIT,
    CUSTOM_KEY_PREFIX,
    CUSTOM_KINDS,
    STR_MAX_LEN_DEFAULT,
    STR_MAX_LEN_LIMIT,
    TEXT_MAX_LEN_DEFAULT,
    TEXT_MAX_LEN_LIMIT,
)
from app.modules.ledger_config.models import (
    LedgerCustomField,
    LedgerCustomValue,
    LedgerFieldCfg,
    LedgerViewCfg,
)
from app.modules.ledger_config.resolver import (
    ResolvedLedger,
    base_flags,
    build_resolved,
    default_sort_is_valid,
    parse_custom_choices,
    resolve_spec,
)
from app.modules.ledger_config.schemas import (
    BuiltinFieldsUpdateIn,
    BuiltinViewUpdateIn,
    CustomFieldCreateIn,
    CustomFieldUpdateIn,
)

logger = get_logger(__name__)

AUDIT_ACTION_VIEW = "ledger_builtin.view.update"
AUDIT_ACTION_FIELDS = "ledger_builtin.fields.update"
AUDIT_ACTION_RESET = "ledger_builtin.fields.reset"

#: 字段覆盖列（存量比较用）
_OVERRIDE_KEYS = ("label", "visible", "sort", "sortable", "filterable", "searchable")


# ====================================================================== 查询辅助
def _spec_of(code: str) -> LedgerSpec:
    spec = REGISTRY.get((code or "").strip())
    if spec is None:
        raise get_spec(code)  # 404 LEDGER_SPEC_NOT_FOUND（统一错误码/结构）
    return spec


def _view_of(db: Session, code: str) -> LedgerViewCfg | None:
    return db.execute(select(LedgerViewCfg).where(LedgerViewCfg.ledger_code == code)).scalars().first()


def _field_rows(db: Session, code: str) -> list[LedgerFieldCfg]:
    return list(
        db.execute(
            select(LedgerFieldCfg).where(LedgerFieldCfg.ledger_code == code).order_by(LedgerFieldCfg.id)
        ).scalars().all()
    )


def _custom_rows(db: Session, code: str) -> list[LedgerCustomField]:
    return list(
        db.execute(
            select(LedgerCustomField)
            .where(LedgerCustomField.ledger_code == code)
            .order_by(LedgerCustomField.sort, LedgerCustomField.id)
        ).scalars().all()
    )


def _custom_map(rows: list[LedgerCustomField]) -> dict[str, LedgerCustomField]:
    return {r.field_key: r for r in rows}


def _overrides_of(rows: list[LedgerFieldCfg]) -> dict[str, dict[str, Any]]:
    return {r.field_key: {k: getattr(r, k) for k in _OVERRIDE_KEYS} for r in rows}


def _updated_at_of(
    view: LedgerViewCfg | None,
    rows: list[LedgerFieldCfg],
    custom_rows: list[LedgerCustomField] | None = None,
) -> str | None:
    times = []
    if view is not None and getattr(view, "updated_at", None) is not None:
        times.append(view.updated_at)
    times.extend(r.updated_at for r in rows if getattr(r, "updated_at", None) is not None)
    times.extend(r.updated_at for r in (custom_rows or []) if getattr(r, "updated_at", None) is not None)
    if not times:
        return None
    return as_iso(max(times))


def _audit(
    db: Session,
    user: CurrentUser | None,
    action: str,
    code: str,
    before: Any,
    after: Any,
    extra: dict[str, Any] | None = None,
) -> None:
    try:
        audit_service.record(
            db,
            user=user,
            action=action,
            target_type=AUDIT_TARGET_TYPE,
            target_id=code,
            before=before,
            after=after,
            extra=extra,
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败不影响已完成的业务保存
        logger.debug("内置台账配置审计写入失败（已忽略）：%s %s", action, exc)


# ====================================================================== 出参
def _custom_def_payload(row: LedgerCustomField) -> dict[str, Any]:
    """自定义字段定义快照（审计 / before-after 用）。"""
    choices = [{"value": v, "label": t} for v, t in parse_custom_choices(row.choices_json)]
    return {
        "field_key": row.field_key,
        "label": row.label,
        "kind": row.kind,
        "required": bool(row.required),
        "visible": bool(row.visible),
        "sort": int(row.sort or 0),
        "sortable": bool(row.sortable),
        "filterable": bool(row.filterable),
        "searchable": bool(row.searchable),
        "max_len": row.max_len,
        "min_value": row.min_value,
        "max_value": row.max_value,
        "pattern": row.pattern,
        "choices": choices if row.kind == KIND_CHOICE else [],
        "hint": row.hint or "",
        "default_value": row.default_value,
    }


def _field_state(resolved: ResolvedLedger, spec: LedgerSpec, db: Session | None = None) -> list[dict[str, Any]]:
    """当前生效字段状态（内置 + 自定义，用于详情返回 & 审计 before/after）。"""
    spec_keys = list(spec.field_keys)
    custom_defs = resolved.custom_defs or {}
    counts: dict[str, int] = {}
    if db is not None and custom_defs:
        try:
            rows = db.execute(
                select(LedgerCustomValue.field_key, func.count(func.distinct(LedgerCustomValue.row_id)))
                .where(LedgerCustomValue.ledger_code == spec.code)
                .group_by(LedgerCustomValue.field_key)
            ).all()
            counts = {str(k): int(c or 0) for k, c in rows}
        except Exception:  # noqa: BLE001 - 统计失败不影响详情展示
            counts = {}

    out: list[dict[str, Any]] = []
    for idx, f in enumerate(resolved.all_fields):
        visible = resolved.is_visible(f.key)
        if f.key in custom_defs:
            d = custom_defs[f.key]
            choices = [{"value": v, "label": t} for v, t in parse_custom_choices(d.choices_json)]
            out.append(
                {
                    "key": f.key,
                    "label": f.label,
                    "kind": f.kind,
                    "required": bool(f.required),
                    "hint": f.hint or "",
                    "is_derived": False,
                    "is_custom": True,
                    "custom_id": int(d.id),
                    "visible": visible,
                    "sort": idx,
                    "sort_value": int(d.sort or 0),
                    "sortable": bool(f.sortable),
                    "filterable": bool(f.filterable),
                    "searchable": bool(f.searchable),
                    "defaults": {
                        "label": f.label,
                        "sort": idx,
                        "sortable": bool(f.sortable),
                        "filterable": bool(f.filterable),
                        "searchable": bool(f.searchable),
                    },
                    "allowed": {
                        "hide": True,
                        "sortable": True,
                        "filterable": f.kind != KIND_TEXT,
                        "searchable": f.kind in (KIND_STR, KIND_TEXT),
                    },
                    "overridden": True,
                    "max_len": d.max_len,
                    "min_value": d.min_value,
                    "max_value": d.max_value,
                    "pattern": d.pattern,
                    "choices": choices if f.kind == KIND_CHOICE else [],
                    "default_value": d.default_value,
                    "has_data": bool(counts.get(f.key, 0)),
                }
            )
            continue

        spec_f = spec.field_map[f.key]
        is_derived = spec_f.kind in FIELD_KIND_DERIVED
        defaults = base_flags(spec, spec_f)
        out.append(
            {
                "key": f.key,
                "label": f.label,
                "kind": f.kind,
                "required": bool(spec_f.required),
                "hint": f.hint,
                "is_derived": is_derived,
                "is_custom": False,
                "custom_id": None,
                "visible": visible,
                "sort": idx,
                "sort_value": None,
                "sortable": bool(f.sortable),
                "filterable": bool(f.filterable),
                "searchable": bool(f.searchable),
                "defaults": {
                    "label": spec_f.label,
                    "sort": spec_keys.index(f.key),
                    "sortable": defaults["sortable"],
                    "filterable": defaults["filterable"],
                    "searchable": defaults["searchable"],
                },
                "allowed": {
                    "hide": not bool(spec_f.required),
                    "sortable": not is_derived,
                    "filterable": (not is_derived) and spec_f.kind != KIND_TEXT,
                    "searchable": spec_f.kind in (KIND_STR, KIND_TEXT),
                },
                "overridden": f.key in (resolved.field_cfgs or {}),
                "max_len": None,
                "min_value": None,
                "max_value": None,
                "pattern": None,
                "choices": [],
                "default_value": None,
                "has_data": False,
            }
        )
    return out


def _detail_payload(db: Session, spec: LedgerSpec) -> dict[str, Any]:
    view = _view_of(db, spec.code)
    rows = _field_rows(db, spec.code)
    custom_rows = _custom_rows(db, spec.code)
    resolved = resolve_spec(db, spec)
    tab_override = view.tab_name if view is not None else None
    sort_override = view.default_sort if view is not None else None
    return {
        "code": spec.code,
        "title": spec.title,
        "page_key": spec.page_key,
        "base_path": spec.base_path,
        "icon": spec.icon,
        "sort": spec.sort,
        "tab_name": resolved.tab_name,
        "tab_name_override": tab_override,
        "default_sort": resolved.default_sort,
        "default_sort_override": sort_override,
        "spec_default_sort": spec.default_sort,
        "updated_at": _updated_at_of(view, rows, custom_rows),
        "fields": _field_state(resolved, spec, db),
    }


def list_settings(db: Session) -> dict[str, Any]:
    """台账设置左树「内置台账」列表（按 SPECS 登记顺序）。"""
    items: list[dict[str, Any]] = []
    for spec in SPECS:
        view = _view_of(db, spec.code)
        rows = _field_rows(db, spec.code)
        custom_rows = _custom_rows(db, spec.code)
        resolved = resolve_spec(db, spec)
        items.append(
            {
                "code": spec.code,
                "title": spec.title,
                "icon": spec.icon,
                "sort": spec.sort,
                "page_key": spec.page_key,
                "tab_name": resolved.tab_name,
                "tab_name_override": view.tab_name if view is not None else None,
                "default_sort": resolved.default_sort,
                "default_sort_override": view.default_sort if view is not None else None,
                "spec_default_sort": spec.default_sort,
                "fields_total": len(spec.fields) + len(custom_rows),
                "overridden_fields": len(rows),
                "custom_fields_total": len(custom_rows),
                "updated_at": _updated_at_of(view, rows, custom_rows),
            }
        )
    return {"items": items, "total": len(items)}


def get_detail(db: Session, code: str) -> dict[str, Any]:
    return _detail_payload(db, _spec_of(code))


# ====================================================================== 校验辅助
def _raise_422(code: str, message: str, detail: dict[str, Any] | None = None) -> None:
    raise AppError(code, message, 422, detail or {})


def _normalize_optional_text(v: str | None, *, field_name: str, max_len: int) -> str | None:
    if v is None:
        return None
    text = str(v).strip()
    if not text:
        return None
    if len(text) > max_len:
        raise validation_error(f"{field_name}最长 {max_len} 字（当前 {len(text)} 字）")
    return text


def _validate_default_sort(resolved: ResolvedLedger, sort_text: str | None, *, action_hint: str = "") -> None:
    """默认排序必须合法（可见且可排序字段，或审计内置列）。"""
    if not default_sort_is_valid(resolved, sort_text):
        suffix = f"；{action_hint}" if action_hint else ""
        _raise_422(
            "LEDGER_DEFAULT_SORT_INVALID",
            f"默认排序「{sort_text or ''}」引用了不存在、已隐藏或不可排序的字段{suffix}",
            {"default_sort": sort_text, "valid_columns": sorted(resolved.sortable_keys)},
        )


def _effective_default_sort(spec: LedgerSpec, default_sort_override: str | None) -> str:
    return (default_sort_override or "").strip() or spec.default_sort


# ====================================================================== 保存台账级配置
def update_view(db: Session, code: str, payload: BuiltinViewUpdateIn, user: CurrentUser | None) -> dict[str, Any]:
    """保存 Tab 文案 / 默认排序覆盖（空 = 恢复默认）。"""
    spec = _spec_of(code)
    tab_name = _normalize_optional_text(payload.tab_name, field_name="Tab 文案", max_len=64)
    default_sort = _normalize_optional_text(payload.default_sort, field_name="默认排序", max_len=128)
    # 与 spec 默认完全一致视为"无覆盖"（少留无意义的配置行）
    if tab_name == spec.title:
        tab_name = None
    if default_sort == spec.default_sort:
        default_sort = None

    view = _view_of(db, code)
    rows = _field_rows(db, code)
    custom_rows = _custom_rows(db, code)
    before = {
        "tab_name": view.tab_name if view is not None else None,
        "default_sort": view.default_sort if view is not None else None,
    }

    hypothetical = build_resolved(
        spec,
        tab_name=tab_name,
        default_sort_override=default_sort,
        overrides=_overrides_of(rows),
        custom_defs=_custom_map(custom_rows),
    )
    _validate_default_sort(
        hypothetical,
        _effective_default_sort(spec, default_sort),
        action_hint="请先在字段设置中启用该字段的排序或调整默认排序",
    )

    if view is None:
        if tab_name is None and default_sort is None:
            return _detail_payload(db, spec)
        view = LedgerViewCfg(
            ledger_code=code,
            tab_name=tab_name,
            default_sort=default_sort,
            updated_by=getattr(user, "id", None),
            updated_at=now_utc(),
        )
        db.add(view)
    elif tab_name is None and default_sort is None:
        db.delete(view)
        view = None
    else:
        view.tab_name = tab_name
        view.default_sort = default_sort
        view.updated_by = getattr(user, "id", None)
        view.updated_at = now_utc()
    db.flush()

    after = {"tab_name": tab_name, "default_sort": default_sort}
    _audit(
        db,
        user,
        AUDIT_ACTION_VIEW,
        code,
        before,
        after,
        extra={"spec_default_sort": spec.default_sort, "spec_title": spec.title},
    )
    return _detail_payload(db, spec)


# ====================================================================== 保存内置字段覆盖
def _field_rows_for_audit(states: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ("key", "label", "visible", "sortable", "filterable", "searchable", "sort", "is_custom")
    return [{k: s.get(k) for k in keys} for s in states]


def replace_fields(
    db: Session, code: str, payload: BuiltinFieldsUpdateIn, user: CurrentUser | None
) -> dict[str, Any]:
    """整体保存内置字段覆盖（仅内置字段；自定义字段不在此接口修改）。"""
    spec = _spec_of(code)
    view = _view_of(db, code)
    old_rows = _field_rows(db, code)
    custom_rows = _custom_rows(db, code)
    custom_defs = _custom_map(custom_rows)
    old_resolved = resolve_spec(db, spec)
    before = _field_rows_for_audit(_field_state(old_resolved, spec, db))

    items = list(payload.fields)
    spec_keys = [f.key for f in spec.fields]
    seen: set[str] = set()
    for it in items:
        if it.field_key in seen:
            _raise_422(
                "LEDGER_FIELDS_INVALID",
                f"字段 {it.field_key!r} 重复提交",
                {"field_key": it.field_key},
            )
        seen.add(it.field_key)
    missing = [k for k in spec_keys if k not in seen]
    extra = [k for k in seen if k not in set(spec_keys)]
    if missing or extra:
        _raise_422(
            "LEDGER_FIELDS_INVALID",
            "字段覆盖必须包含该台账全部内置字段，且不能包含未知字段"
            + (f"（缺少：{', '.join(missing)}）" if missing else "")
            + (f"（多余：{', '.join(extra)}）" if extra else ""),
            {"missing": missing, "extra": extra, "expected": spec_keys},
        )

    indexed = list(enumerate(items))
    indexed.sort(key=lambda pair: (int(pair[1].sort), pair[0]))
    rank_of: dict[str, int] = {it.field_key: rank for rank, (_i, it) in enumerate(indexed)}

    new_overrides: dict[str, dict[str, Any]] = {}
    visible_labels: list[str] = []
    for it in items:
        spec_f = spec.field_map[it.field_key]
        kind = spec_f.kind
        is_derived = kind in FIELD_KIND_DERIVED
        label = (it.label or "").strip()
        if not label:
            raise validation_error(f"字段 {it.field_key!r} 的显示名不能为空")
        if len(label) > 64:
            raise validation_error(f"字段 {it.field_key!r} 的显示名最长 64 字")

        visible = bool(it.visible)
        if not visible and spec_f.required:
            _raise_422(
                "LEDGER_FIELD_REQUIRED_HIDE_FORBIDDEN",
                f"必填字段「{label}」不能隐藏（隐藏后无法新建记录）",
                {"field_key": it.field_key, "label": spec_f.label},
            )
        flags = {
            "sortable": bool(it.sortable),
            "filterable": bool(it.filterable),
            "searchable": bool(it.searchable),
        }
        if not visible:
            flags = {"sortable": False, "filterable": False, "searchable": False}
        if is_derived and any(flags.values()):
            _raise_422(
                "LEDGER_FIELD_FLAG_NOT_ALLOWED",
                f"「{label}」是派生列，不能配置排序/筛选/搜索",
                {"field_key": it.field_key},
            )
        if kind == KIND_TEXT and flags["filterable"]:
            _raise_422(
                "LEDGER_FIELD_FLAG_NOT_ALLOWED",
                f"「{label}」是长文本（text），不支持筛选（可用关键词搜索）",
                {"field_key": it.field_key},
            )
        if flags["searchable"] and kind not in (KIND_STR, KIND_TEXT):
            _raise_422(
                "LEDGER_FIELD_FLAG_NOT_ALLOWED",
                f"「{label}」类型为 {kind}，不支持关键词搜索（仅文本/长文本可配置）",
                {"field_key": it.field_key},
            )
        if visible:
            visible_labels.append(label)

        base = base_flags(spec, spec_f)
        orig_idx = spec_keys.index(it.field_key)
        label_override = label if label != spec_f.label else None
        sort_value = rank_of[it.field_key] * 10
        is_default = (
            label_override is None
            and visible is True
            and sort_value == orig_idx * 10
            and flags["sortable"] == base["sortable"]
            and flags["filterable"] == base["filterable"]
            and flags["searchable"] == base["searchable"]
        )
        if not is_default:
            new_overrides[it.field_key] = {
                "label": label_override,
                "visible": visible,
                "sort": sort_value,
                "sortable": flags["sortable"],
                "filterable": flags["filterable"],
                "searchable": flags["searchable"],
            }

    # V1：可见字段显示名唯一（内置重命名后不能与可见的自定义字段重名）
    for key, d in custom_defs.items():
        if bool(d.visible):
            visible_labels.append(str(d.label))
    dups = sorted({lab for lab in visible_labels if visible_labels.count(lab) > 1})
    if dups:
        _raise_422(
            "LEDGER_FIELD_LABEL_DUPLICATE",
            f"字段显示名不能重复：{'、'.join(dups)}（导入/导出按显示名匹配表头）",
            {"labels": dups},
        )

    view_default_sort = view.default_sort if view is not None else None
    after_resolved = build_resolved(
        spec,
        tab_name=view.tab_name if view is not None else None,
        default_sort_override=view_default_sort,
        overrides={**new_overrides},
        custom_defs=custom_defs,
    )
    _validate_default_sort(
        after_resolved,
        _effective_default_sort(spec, view_default_sort),
        action_hint="请先把默认排序改为其他可排序字段，再隐藏/关闭该字段排序",
    )

    db.execute(delete(LedgerFieldCfg).where(LedgerFieldCfg.ledger_code == code))
    now = now_utc()
    for field_key in spec_keys:
        ov = new_overrides.get(field_key)
        if ov is None:
            continue
        db.add(
            LedgerFieldCfg(
                ledger_code=code,
                field_key=field_key,
                label=ov["label"],
                visible=bool(ov["visible"]),
                sort=int(ov["sort"]),
                sortable=bool(ov["sortable"]),
                filterable=bool(ov["filterable"]),
                searchable=bool(ov["searchable"]),
                updated_by=getattr(user, "id", None),
                updated_at=now,
            )
        )
    db.flush()

    after = _field_rows_for_audit(_field_state(resolve_spec(db, spec), spec, db))
    _audit(db, user, AUDIT_ACTION_FIELDS, code, before, after, extra={"spec_fields": spec_keys})
    return _detail_payload(db, spec)


def reset_fields(db: Session, code: str, user: CurrentUser | None) -> dict[str, Any]:
    """清空内置字段覆盖（恢复 spec 默认；不影响台账级显示配置与自定义字段）。"""
    spec = _spec_of(code)
    view = _view_of(db, code)
    old_rows = _field_rows(db, code)
    custom_rows = _custom_rows(db, code)
    custom_defs = _custom_map(custom_rows)
    old_resolved = resolve_spec(db, spec)
    before = _field_rows_for_audit(_field_state(old_resolved, spec, db))

    view_default_sort = view.default_sort if view is not None else None
    after_resolved = build_resolved(
        spec,
        tab_name=view.tab_name if view is not None else None,
        default_sort_override=view_default_sort,
        overrides={},
        custom_defs=custom_defs,
    )
    _validate_default_sort(
        after_resolved,
        _effective_default_sort(spec, view_default_sort),
        action_hint="请先调整默认排序，再恢复字段默认配置",
    )

    if old_rows:
        db.execute(delete(LedgerFieldCfg).where(LedgerFieldCfg.ledger_code == code))
        db.flush()

    after = _field_rows_for_audit(_field_state(resolve_spec(db, spec), spec, db))
    _audit(db, user, AUDIT_ACTION_RESET, code, before, after)
    return _detail_payload(db, spec)


# ====================================================================== P2 自定义字段：校验工具
def _main_row_count(db: Session, spec: LedgerSpec) -> int:
    model = spec.resolve_model()
    return int(db.execute(select(func.count()).select_from(model)).scalar() or 0)


def _distinct_value_rows(db: Session, spec: LedgerSpec, field_key: str) -> int:
    return int(
        db.execute(
            select(func.count(func.distinct(LedgerCustomValue.row_id))).where(
                LedgerCustomValue.ledger_code == spec.code,
                LedgerCustomValue.field_key == field_key,
            )
        ).scalar()
        or 0
    )


def _check_required_enable(db: Session, spec: LedgerSpec, field_key: str | None) -> None:
    """V8：启用 required=true 前，历史空值行数必须为 0。"""
    total = _main_row_count(db, spec)
    filled = 0 if field_key is None else _distinct_value_rows(db, spec, field_key)
    empty = max(0, total - filled)
    if empty > 0:
        _raise_422(
            "LEDGER_CUSTOM_FIELD_REQUIRED_NOT_EMPTY",
            f"仍有 {empty} 条历史记录未填写该字段，不能设为必填；请先补录数据或保持非必填",
            {"empty_rows": empty, "total_rows": total, "filled_rows": filled},
        )


def _next_sort(db: Session, spec: LedgerSpec) -> int:
    """新自定义字段默认顺序：当前最大 sort + 10（排在最后）。"""
    max_builtin_default = max(0, (len(spec.fields) - 1) * 10)
    cfg_max = db.execute(
        select(func.max(LedgerFieldCfg.sort)).where(LedgerFieldCfg.ledger_code == spec.code)
    ).scalar()
    custom_max = db.execute(
        select(func.max(LedgerCustomField.sort)).where(LedgerCustomField.ledger_code == spec.code)
    ).scalar()
    current = max(max_builtin_default, int(cfg_max or 0), int(custom_max or 0))
    return current + 10


def _generate_custom_key(db: Session, code: str) -> str:
    for _ in range(20):
        candidate = f"{CUSTOM_KEY_PREFIX}{secrets.token_hex(4)}"
        exists = db.execute(
            select(LedgerCustomField.id).where(
                LedgerCustomField.ledger_code == code, LedgerCustomField.field_key == candidate
            )
        ).scalar()
        if not exists:
            return candidate
    raise AppError("LEDGER_CUSTOM_FIELD_KEY_INVALID", "自定义字段标识生成失败，请重试", 500)


def _choices_from_data(raw: Any) -> list[dict[str, str]]:
    """提交体 choices（Pydantic model / dict）→ `[{value,label}]`。"""
    out: list[dict[str, str]] = []
    for item in raw or []:
        if isinstance(item, dict):
            out.append({"value": item.get("value", ""), "label": item.get("label", "")})
        else:
            out.append({"value": getattr(item, "value", ""), "label": getattr(item, "label", "")})
    return out


def _normalize_custom_default(
    kind: str,
    label: str,
    *,
    max_len: int | None,
    pattern: str | None,
    choices: list[dict[str, str]],
    min_value: int | None,
    max_value: int | None,
    raw: Any,
) -> str | None:
    """校验并规范化自定义字段默认值（落库为文本；解析时按 kind 还原）。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if text == "":
        return None
    from app.modules.ledger import service_base as svc

    choice_tuples = tuple((c["value"], c["label"]) for c in choices) if kind == KIND_CHOICE else ()
    tmp = FieldDef(
        key="cf_default",
        label=label,
        kind=kind,
        max_len=max_len,
        pattern=pattern,
        choices=choice_tuples,
        min_value=min_value,
        max_value=max_value,
    )
    try:
        if kind == KIND_DATE:
            d = svc.coerce_date(text)
            if d is None:
                raise validation_error(f"{label}的默认值不是合法日期：{raw}")
            return d.isoformat()
        if kind == KIND_DATETIME:
            val = svc.coerce_datetime_utc(text)
            if val is None:
                raise validation_error(f"{label}的默认值不是合法日期时间：{raw}")
            return val.strftime("%Y-%m-%dT%H:%M:%S")
        val = svc.coerce_value(tmp, text)
    except AppError as exc:
        raise validation_error(f"{label}的默认值不合法：{exc.message}") from exc

    if kind in (KIND_STR, KIND_TEXT):
        out = str(val)
        if max_len is not None and len(out) > int(max_len):
            raise validation_error(f"{label}的默认值超过长度上限 {max_len}")
        if kind == KIND_STR and pattern and not re.fullmatch(pattern, out):
            raise validation_error(f"{label}的默认值不符合正则规则")
        return out
    if kind == KIND_INT:
        num = int(val)
        if min_value is not None and num < int(min_value):
            raise validation_error(f"{label}的默认值不能小于 {min_value}")
        if max_value is not None and num > int(max_value):
            raise validation_error(f"{label}的默认值不能大于 {max_value}")
        return str(num)
    if kind == KIND_BOOL:
        return "true" if bool(val) else "false"
    if kind == KIND_CHOICE:
        return str(val)
    return str(val)


def _normalize_custom_config(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """校验并归一化一个自定义字段定义（创建/编辑共用）。返回可直接落库的列值。"""
    kind = str(kind or "").strip().lower()
    if kind not in CUSTOM_KINDS:
        raise validation_error(
            f"自定义字段类型只能是 {'/'.join(CUSTOM_KINDS)} 之一，当前 {kind!r}（不支持衍生/派生类型）"
        )

    label = str(data.get("label") or "").strip()
    if not label:
        raise validation_error("字段显示名不能为空")
    if len(label) > 64:
        raise validation_error(f"字段显示名最长 64 字（当前 {len(label)} 字）")

    required = bool(data.get("required", False))
    visible = bool(data.get("visible", True))
    sortable = bool(data.get("sortable", True))
    filterable = bool(data.get("filterable", True))
    searchable = bool(data.get("searchable", False))

    # ---- 类型专属约束
    max_len = data.get("max_len")
    pattern = data.get("pattern")
    min_value = data.get("min_value")
    max_value = data.get("max_value")
    raw_choices = data.get("choices")

    if kind == KIND_STR:
        max_len = STR_MAX_LEN_DEFAULT if max_len is None else int(max_len)
        if not (1 <= max_len <= STR_MAX_LEN_LIMIT):
            raise validation_error(f"文本长度上限必须在 1~{STR_MAX_LEN_LIMIT} 之间")
    elif kind == KIND_TEXT:
        max_len = TEXT_MAX_LEN_DEFAULT if max_len is None else int(max_len)
        if not (1 <= max_len <= TEXT_MAX_LEN_LIMIT):
            raise validation_error(f"长文本长度上限必须在 1~{TEXT_MAX_LEN_LIMIT} 之间")
    else:
        if max_len is not None:
            raise validation_error("只有文本(str)/长文本(text)字段可以设置最大长度")
        max_len = None

    if pattern is not None:
        pattern = str(pattern).strip() or None
    if pattern is not None:
        if kind != KIND_STR:
            raise validation_error("只有文本(str)字段可以设置正则校验")
        if len(pattern) > 255:
            raise validation_error("正则表达式最长 255 字符")
        try:
            re.compile(pattern)
        except Exception as exc:  # noqa: BLE001
            raise validation_error(f"正则表达式不合法：{exc}") from exc

    if kind == KIND_INT:
        min_value = None if min_value is None else int(min_value)
        max_value = None if max_value is None else int(max_value)
        if min_value is not None and max_value is not None and min_value > max_value:
            raise validation_error("最小值不能大于最大值")
    else:
        if min_value is not None or max_value is not None:
            raise validation_error("只有整数字段可以设置最小值/最大值")
        min_value = max_value = None

    choices_list: list[dict[str, str]] = []
    if kind == KIND_CHOICE:
        choices_list = _choices_from_data(raw_choices)
        if not choices_list:
            raise validation_error(f"「{label}」是枚举（choice）字段，必须配置至少一个选项")
        seen_codes: set[str] = set()
        clean_choices: list[dict[str, str]] = []
        for c in choices_list:
            code = str(c.get("value") or "").strip()
            text = str(c.get("label") or "").strip()
            if not code or not text:
                raise validation_error("枚举选项的码值与中文都不能为空")
            if len(code) > 32 or len(text) > 64:
                raise validation_error("枚举选项码值最长 32 字、中文最长 64 字")
            if code in seen_codes:
                raise validation_error(f"枚举选项码值重复：{code}")
            seen_codes.add(code)
            clean_choices.append({"value": code, "label": text})
        choices_list = clean_choices
        choices_json = json.dumps([[c["value"], c["label"]] for c in choices_list], ensure_ascii=False)
    else:
        if raw_choices:
            raise validation_error("只有枚举（choice）字段可以配置选项")
        choices_list = []
        choices_json = None

    hint = str(data.get("hint") or "").strip()
    if len(hint) > 200:
        raise validation_error("提示文案最长 200 字")
    if kind == KIND_CHOICE and not hint:
        raise validation_error(f"枚举字段「{label}」必须填写 hint（术语自解释，AGENTS.md §4.0 F1）")

    # ---- 开关归一 / 校验
    if kind == KIND_TEXT:
        filterable = False
    if not visible:
        sortable = filterable = searchable = False
    if searchable and kind not in (KIND_STR, KIND_TEXT):
        _raise_422(
            "LEDGER_FIELD_FLAG_NOT_ALLOWED",
            f"「{label}」类型为 {kind}，不支持关键词搜索（只有文本/长文本可以）",
            {"kind": kind},
        )

    default_value = _normalize_custom_default(
        kind,
        label,
        max_len=max_len,
        pattern=pattern,
        choices=choices_list,
        min_value=min_value,
        max_value=max_value,
        raw=data.get("default_value"),
    )

    return {
        "label": label,
        "kind": kind,
        "required": required,
        "visible": visible,
        "sortable": sortable,
        "filterable": filterable,
        "searchable": searchable,
        "max_len": max_len,
        "min_value": min_value,
        "max_value": max_value,
        "pattern": pattern,
        "choices_json": choices_json,
        "hint": hint or None,
        "default_value": default_value,
    }


def _check_custom_data_compat(db: Session, spec: LedgerSpec, defn: LedgerCustomField, cfg: dict[str, Any]) -> None:
    """修改字段定义前检查与新约束冲突的存量值（选择项/长度/正则/范围）。"""
    V = LedgerCustomValue
    code = spec.code
    key = defn.field_key
    kind = defn.kind

    if kind == KIND_CHOICE:
        new_codes = {c["value"] for c in _choices_from_data(json.loads(cfg["choices_json"] or "[]"))}
        used = [
            str(v)
            for v in db.execute(
                select(V.val_str).where(V.ledger_code == code, V.field_key == key).distinct()
            ).scalars().all()
            if v is not None
        ]
        bad = [v for v in used if v not in new_codes]
        if bad:
            _raise_422(
                "LEDGER_CUSTOM_FIELD_CHOICES_IN_USE",
                f"选项 {'、'.join(bad)} 已被现有数据使用，不能移除；请先调整数据或保留选项",
                {"in_use": bad},
            )

    if kind in (KIND_STR, KIND_TEXT):
        if cfg["max_len"] is not None:
            # MySQL `LENGTH()` 是字节数、`CHAR_LENGTH()` 才是字符数；SQLite/PG 用 length()
            try:
                dialect_name = db.get_bind().dialect.name
            except Exception:  # noqa: BLE001
                dialect_name = ""
            len_expr = func.char_length if dialect_name in ("mysql", "mariadb", "doris") else func.length
            over = int(
                db.execute(
                    select(func.count())
                    .select_from(V)
                    .where(
                        V.ledger_code == code,
                        V.field_key == key,
                        len_expr(V.val_str) > int(cfg["max_len"]),
                    )
                ).scalar()
                or 0
            )
            if over > 0:
                _raise_422(
                    "LEDGER_CUSTOM_FIELD_VALUE_CONFLICT",
                    f"有 {over} 条现有数据超过新的长度上限 {cfg['max_len']}",
                    {"over_length_rows": over, "max_len": cfg["max_len"]},
                )
        if kind == KIND_STR and cfg["pattern"]:
            vals = [
                str(v)
                for v in db.execute(
                    select(V.val_str).where(V.ledger_code == code, V.field_key == key).distinct()
                ).scalars().all()
                if v is not None
            ]
            bad = [v for v in vals if not re.fullmatch(cfg["pattern"], v)]
            if bad:
                _raise_422(
                    "LEDGER_CUSTOM_FIELD_VALUE_CONFLICT",
                    f"有 {len(bad)} 个现有值不符合新的正则规则",
                    {"conflict_count": len(bad), "samples": bad[:5]},
                )

    if kind == KIND_INT:
        conds = []
        if cfg["min_value"] is not None:
            conds.append(V.val_int < int(cfg["min_value"]))
        if cfg["max_value"] is not None:
            conds.append(V.val_int > int(cfg["max_value"]))
        if conds:
            bad_count = int(
                db.execute(
                    select(func.count()).select_from(V).where(V.ledger_code == code, V.field_key == key, or_(*conds))
                ).scalar()
                or 0
            )
            if bad_count > 0:
                _raise_422(
                    "LEDGER_CUSTOM_FIELD_VALUE_CONFLICT",
                    f"有 {bad_count} 条现有数据超出新的数值范围",
                    {"out_of_range_rows": bad_count},
                )


def _ensure_unique_visible_label(
    db: Session, spec: LedgerSpec, label: str, *, exclude_key: str | None = None, add_visible: bool = True
) -> None:
    if not add_visible:
        return
    resolved = resolve_spec(db, spec)
    labels = [f.label for f in resolved.fields if f.key != exclude_key]
    if label in labels:
        _raise_422(
            "LEDGER_FIELD_LABEL_DUPLICATE",
            f"字段显示名「{label}」与该台账其他可见字段重复（导入/导出按显示名匹配表头）",
            {"label": label},
        )


# ====================================================================== P2 自定义字段 CRUD
def create_custom_field(
    db: Session, code: str, payload: CustomFieldCreateIn, user: CurrentUser | None
) -> dict[str, Any]:
    """新增自定义字段：自动生成 `cf_*` key，返回该台账最新详情。"""
    spec = _spec_of(code)
    existing = _custom_rows(db, code)
    if len(existing) >= CUSTOM_FIELD_LIMIT:
        _raise_422(
            "LEDGER_CUSTOM_FIELD_LIMIT",
            f"每张台账最多配置 {CUSTOM_FIELD_LIMIT} 个自定义字段（当前 {len(existing)} 个）",
            {"limit": CUSTOM_FIELD_LIMIT},
        )

    data = payload.model_dump()
    data["choices"] = _choices_from_data(payload.choices) if payload.choices is not None else None
    cfg = _normalize_custom_config(payload.kind, data)
    _ensure_unique_visible_label(db, spec, cfg["label"], add_visible=bool(cfg["visible"]))
    if cfg["required"]:
        _check_required_enable(db, spec, None)

    field_key = _generate_custom_key(db, code)
    sort_val = int(payload.sort) if payload.sort is not None else _next_sort(db, spec)
    now = now_utc()
    row = LedgerCustomField(
        ledger_code=code,
        field_key=field_key,
        label=cfg["label"],
        kind=cfg["kind"],
        required=cfg["required"],
        visible=cfg["visible"],
        sort=sort_val,
        sortable=cfg["sortable"],
        filterable=cfg["filterable"],
        searchable=cfg["searchable"],
        max_len=cfg["max_len"],
        min_value=cfg["min_value"],
        max_value=cfg["max_value"],
        pattern=cfg["pattern"],
        choices_json=cfg["choices_json"],
        hint=cfg["hint"],
        default_value=cfg["default_value"],
        created_by=getattr(user, "id", None),
        created_at=now,
        updated_by=getattr(user, "id", None),
        updated_at=now,
    )
    db.add(row)
    db.flush()
    _audit(
        db,
        user,
        AUDIT_ACTION_CREATE,
        code,
        None,
        _custom_def_payload(row),
        extra={"field_key": field_key},
    )
    return _detail_payload(db, spec)


def _custom_field_of(db: Session, code: str, field_id: int) -> LedgerCustomField:
    row = db.get(LedgerCustomField, int(field_id))
    if row is None or row.ledger_code != code:
        raise AppError("NOT_FOUND", "自定义字段不存在或无权访问", 404, {"field_id": field_id})
    return row


def update_custom_field(
    db: Session, code: str, field_id: int, payload: CustomFieldUpdateIn, user: CurrentUser | None
) -> dict[str, Any]:
    """编辑自定义字段（`kind` / `field_key` 不可改；未传字段保持原值）。"""
    spec = _spec_of(code)
    row = _custom_field_of(db, code, field_id)
    before = _custom_def_payload(row)

    changes = payload.model_dump(exclude_unset=True)
    merged: dict[str, Any] = {
        "label": row.label,
        "required": bool(row.required),
        "visible": bool(row.visible),
        "sort": int(row.sort or 0),
        "sortable": bool(row.sortable),
        "filterable": bool(row.filterable),
        "searchable": bool(row.searchable),
        "max_len": row.max_len,
        "min_value": row.min_value,
        "max_value": row.max_value,
        "pattern": row.pattern,
        "choices": _choices_from_data(json.loads(row.choices_json or "[]"))
        if row.kind == KIND_CHOICE
        else None,
        "hint": row.hint or "",
        "default_value": row.default_value,
    }
    for key, value in changes.items():
        if key in ("label", "required", "visible", "sort", "sortable", "filterable", "searchable"):
            if value is not None:
                merged[key] = value
            continue
        # nullable content fields：显式传 null 表示清空
        if key == "choices":
            merged[key] = _choices_from_data(value) if value is not None else None
        elif key == "hint":
            merged[key] = value or ""
        else:
            merged[key] = value

    cfg = _normalize_custom_config(row.kind, merged)
    old_required = bool(row.required)
    if cfg["required"] and not old_required:
        _check_required_enable(db, spec, row.field_key)
    _check_custom_data_compat(db, spec, row, cfg)
    _ensure_unique_visible_label(
        db, spec, cfg["label"], exclude_key=row.field_key, add_visible=bool(cfg["visible"])
    )

    row.label = cfg["label"]
    row.required = cfg["required"]
    row.visible = cfg["visible"]
    row.sort = int(merged.get("sort", row.sort) or 0)
    row.sortable = cfg["sortable"]
    row.filterable = cfg["filterable"]
    row.searchable = cfg["searchable"]
    row.max_len = cfg["max_len"]
    row.min_value = cfg["min_value"]
    row.max_value = cfg["max_value"]
    row.pattern = cfg["pattern"]
    row.choices_json = cfg["choices_json"]
    row.hint = cfg["hint"]
    row.default_value = cfg["default_value"]
    row.updated_by = getattr(user, "id", None)
    row.updated_at = now_utc()
    db.flush()

    after = _custom_def_payload(row)
    _audit(db, user, AUDIT_ACTION_UPDATE, code, before, after, extra={"field_key": row.field_key})
    return _detail_payload(db, spec)


def delete_custom_field(db: Session, code: str, field_id: int, user: CurrentUser | None) -> dict[str, Any]:
    """删除自定义字段：有值 409（提示改用隐藏）；无值物理删除定义。"""
    spec = _spec_of(code)
    row = _custom_field_of(db, code, field_id)
    used = int(
        db.execute(
            select(func.count())
            .select_from(LedgerCustomValue)
            .where(LedgerCustomValue.ledger_code == code, LedgerCustomValue.field_key == row.field_key)
        ).scalar()
        or 0
    )
    if used > 0:
        raise AppError(
            "LEDGER_CUSTOM_FIELD_HAS_DATA",
            f"字段「{row.label}」已有 {used} 条数据，不能删除；请改为隐藏（隐藏后数据保留，可随时恢复显示）",
            409,
            {"field_key": row.field_key, "value_rows": used},
        )
    before = _custom_def_payload(row)
    db.delete(row)
    db.flush()
    _audit(db, user, AUDIT_ACTION_DELETE, code, before, None, extra={"field_key": row.field_key})
    return _detail_payload(db, spec)


__all__ = [
    "AUDIT_ACTION_FIELDS",
    "AUDIT_ACTION_RESET",
    "AUDIT_ACTION_VIEW",
    "AUDIT_TARGET_TYPE",
    "create_custom_field",
    "delete_custom_field",
    "get_detail",
    "list_settings",
    "replace_fields",
    "reset_fields",
    "update_custom_field",
    "update_view",
]
