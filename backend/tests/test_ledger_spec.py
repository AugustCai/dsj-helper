"""台账 **Spec 自检**（docs/23a §10 / §14 G-闸门）。

这些用例守的是"**声明本身合法**"——spec 写错时**在提交前**就红，而不是等运行到某张台账
才 500。它们对 `SPECS` 里的**每一张**台账参数化（新增台账自动进入回归，docs/23a §10 关键点），
本期 `SPECS` 为空，用测试内构造的 demo spec 做基线（同时证明 G1：只写 spec+model 即可）。

覆盖（与 docs/23a §10 的 `test_ledger_spec.py` 一行一一对应）：

1. `code` / `page_key` 全局唯一；
2. `kind` 只允许 7 种（派生列 link/multilink 例外，但必须不可导入）；
3. `choice` 字段必须有 `hint`（AGENTS.md §4.0 F1）；
4. `required` 字段必须可导入（除非显式 `importable=False`）；
5. `multilink`/`link` 必为 `importable=False`；
6. `task_link.limit > 0`，且不在 `constants.py` 里写死全局值。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _ledger_fixtures import DEMO_SPEC, PLAIN_SPEC  # noqa: E402

from app.modules.ledger import spec as sp  # noqa: E402
from app.modules.ledger.spec import (  # noqa: E402
    ALLOWED_KINDS,
    FIELD_KIND_DERIVED,
    FieldDef,
    LedgerSpec,
    TaskLinkSpec,
)
import app.modules.ledger.constants as lc  # noqa: E402

#: 所有待自检的 spec：真实 SPECS + 测试夹具（真实台账装进来后自动纳入）
REAL_SPECS = list(sp.SPECS)
ALL_SPECS = REAL_SPECS + [DEMO_SPEC, PLAIN_SPEC]
SPEC_IDS = [s.code for s in ALL_SPECS]


# ====================================================================== 1. 基础合法性
class TestSpecValidity:
    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_spec_passes_self_validation(self, spec):
        """`spec.validate()` 必须返回空清单（这是所有结构性约束的汇总入口）。"""
        problems = spec.validate()
        assert not problems, f"{spec.code} 的 spec 声明有问题：\n" + "\n".join(f"  - {p}" for p in problems)

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_code_and_page_key_are_well_formed(self, spec):
        assert spec.code.startswith("ledger_"), f"code 必须以 ledger_ 开头：{spec.code}"
        assert spec.code.islower(), f"code 只能小写：{spec.code}"
        assert spec.page_key, f"{spec.code} 缺 page_key"
        assert spec.route_path.startswith("/"), f"route_path 必须以 / 开头：{spec.route_path}"
        assert spec.route_path.strip("/") != "ledger/meta", (
            f"{spec.code} 的 route_path 不能是 /ledger/meta —— 会与 GET /ledger/meta/{{code}} 冲突"
        )

    def test_code_and_page_key_unique(self):
        codes = [s.code for s in ALL_SPECS]
        dup_codes = {c for c in codes if codes.count(c) > 1}
        assert not dup_codes, f"台账 code 重复：{dup_codes}"
        pages = [s.page_key for s in ALL_SPECS]
        dup_pages = {p for p in pages if pages.count(p) > 1}
        assert not dup_pages, f"页面 key 重复：{dup_pages}"
        routes = [s.base_path for s in ALL_SPECS]
        dup_routes = {r for r in routes if routes.count(r) > 1}
        assert not dup_routes, f"接口路径重复：{dup_routes}"

    def test_registry_matches_specs(self):
        """`REGISTRY` 与 `SPECS` 必须一致（登记漏了会导致 `get_spec` 404）。"""
        for code, spec in sp.REGISTRY.items():
            assert sp.has_spec(code)
            assert sp.get_spec(code) is spec
        assert set(sp.REGISTRY) == {s.code for s in sp.SPECS}


# ====================================================================== 2. kind 封闭集
class TestFieldKinds:
    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_kind_is_allowed(self, spec):
        """**只允许 7 种 kind**（docs/23a §13.4）；派生列例外但必须 importable=False。"""
        for f in spec.fields:
            if f.kind in FIELD_KIND_DERIVED:
                assert not f.importable, f"{spec.code}.{f.key}：派生列必须 importable=False"
                continue
            assert f.kind in ALLOWED_KINDS, (
                f"{spec.code}.{f.key} 的 kind={f.kind!r} 不在允许集 {ALLOWED_KINDS}（docs/23a §13.4）"
            )

    def test_allowed_kinds_is_exactly_seven(self):
        """框架约定：可编辑字段类型**恰好 7 种**，不许悄悄加第 8 种。"""
        assert set(ALLOWED_KINDS) == {"str", "int", "date", "datetime", "choice", "bool", "text"}

    def test_unknown_kind_is_rejected(self):
        """实证：写一个非法 kind 会被 `validate()` 抓到（不是静默通过）。"""
        bad = LedgerSpec(
            code="ledger_bad_kind",
            title="坏台账",
            model=DEMO_SPEC.resolve_model(),
            page_key="ledger.bad_kind",
            route_path="/ledger/bad_kind",
            fields=(FieldDef("x", "X", "decimal"),),
        )
        problems = bad.validate()
        assert any("kind" in p for p in problems), problems

    def test_field_keys_unique_and_snake_case(self):
        spec = LedgerSpec(
            code="ledger_dup",
            title="重复字段",
            model=DEMO_SPEC.resolve_model(),
            page_key="ledger.dup",
            route_path="/ledger/dup",
            fields=(FieldDef("a", "A", "str"), FieldDef("a", "A2", "str")),
        )
        assert any("重复" in p for p in spec.validate())

    def test_text_field_requires_max_len(self):
        """`text` 不带 max_len 会让导入把整列塞进 VARCHAR(2000) 之外 —— 必须显式声明。"""
        spec = LedgerSpec(
            code="ledger_text",
            title="长文本",
            model=DEMO_SPEC.resolve_model(),
            page_key="ledger.text",
            route_path="/ledger/text",
            fields=(FieldDef("body", "正文", "text"),),
        )
        assert any("max_len" in p for p in spec.validate())


# ====================================================================== 3. choice 必须有 hint（F1）
class TestChoiceHint:
    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_every_choice_field_has_hint(self, spec):
        """AGENTS.md §4.0 F1：界面上出现代号/枚举必须给中文名 + 一句话说明，且**随 spec 走**。"""
        offenders = [f.key for f in spec.fields if f.kind == "choice" and not f.hint]
        assert not offenders, (
            f"{spec.code} 的 choice 字段缺 hint（前端会显示裸码值，违反 §4.0 F1）：{offenders}"
        )

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_choice_has_choices_with_cn_labels(self, spec):
        for f in spec.fields:
            if f.kind != "choice":
                continue
            assert f.choices, f"{spec.code}.{f.key}：choice 必须声明 choices"
            for value, label in f.choices:
                assert value and label, f"{spec.code}.{f.key}：码值/中文不能为空"
                # 中文标签不能等于码值（那就是没写中文名）
                assert str(label) != str(value), f"{spec.code}.{f.key}：「{label}」只是码值，缺中文名"

    def test_choice_field_without_hint_is_flagged(self):
        spec = LedgerSpec(
            code="ledger_no_hint",
            title="缺 hint",
            model=DEMO_SPEC.resolve_model(),
            page_key="ledger.no_hint",
            route_path="/ledger/no_hint",
            fields=(FieldDef("lv", "级别", "choice", choices=(("a", "甲"),)),),
        )
        assert any("hint" in p for p in spec.validate())

    def test_choice_matches_cn_label_and_code(self):
        """choice 归一：码值与中文都接受，输出始终是码值（导出再转中文）。"""
        f = FieldDef("lv", "级别", "choice", choices=(("p1", "紧急"), ("p2", "一般")))
        assert f.choice_value("p1") == "p1"
        assert f.choice_value("紧急") == "p1"
        assert f.choice_value(" 一般人 ") is None


# ====================================================================== 4. required / importable
class TestRequiredAndImportable:
    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_required_fields_are_importable(self, spec):
        """必填字段必须可导入，否则"必填"永远无法通过导入满足。

        显式 `importable=False` 的必填字段是**合法例外**（派生列），这里只要求：
        不允许"既 required 又 importable=False **且不是派生列**"这种自相矛盾的声明。
        """
        for f in spec.fields:
            if f.required and not f.importable:
                assert f.kind in FIELD_KIND_DERIVED, (
                    f"{spec.code}.{f.key}：必填却不可导入（且不是派生列）→ 导入永远失败"
                )

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_multilink_columns_are_not_importable(self, spec):
        """docs/23 §7.2：超链接列是 `=HYPERLINK(...)` 公式，`data_only` 回读得到字符串，**绝不回读**。"""
        for f in spec.fields:
            if f.kind in FIELD_KIND_DERIVED:
                assert f.importable is False, (
                    f"{spec.code}.{f.key}：{f.kind} 列必须 importable=False（防止把公式字符串当数据导入）"
                )

    def test_multilink_importable_true_is_flagged(self):
        spec = LedgerSpec(
            code="ledger_bad_link",
            title="坏派生列",
            model=DEMO_SPEC.resolve_model(),
            page_key="ledger.bad_link",
            route_path="/ledger/bad_link",
            fields=(FieldDef("tasks", "任务名", "multilink", importable=True),),
        )
        assert any("importable" in p for p in spec.validate())

    def test_derived_column_cannot_be_filterable(self):
        """派生列在库里不存在，声明 filterable/sortable 会在运行期 AttributeError。"""
        spec = LedgerSpec(
            code="ledger_bad_filter",
            title="坏筛选",
            model=DEMO_SPEC.resolve_model(),
            page_key="ledger.bad_filter",
            route_path="/ledger/bad_filter",
            fields=(FieldDef("tasks", "任务名", "multilink", importable=False, filterable=True),),
        )
        assert any("filterable" in p for p in spec.validate())

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_importable_fields_cover_required_business_columns(self, spec):
        """导入模板至少要有字段（否则模板是空表）。"""
        assert spec.importable_fields, f"{spec.code} 没有任何可导入字段"


# ====================================================================== 5. task_link
class TestTaskLink:
    @pytest.mark.parametrize("spec", [s for s in ALL_SPECS if s.task_link is not None], ids=None)
    def test_task_link_limit_positive(self, spec):
        assert spec.task_link.limit > 0, f"{spec.code}.task_link.limit 必须 > 0"

    def test_task_link_limit_must_be_positive(self):
        with pytest.raises(ValueError, match="limit"):
            TaskLinkSpec(table="ledger_x_task", task_category_code="ops_x", limit=0)

    def test_task_link_table_prefix_matches_code(self):
        """关联表名以台账 code 开头，便于在库里一眼看出归属（`ledger_delivery_task`）。"""
        spec = DEMO_SPEC
        assert spec.task_link.table.startswith(spec.code)

    def test_bad_task_link_table_is_flagged(self):
        spec = LedgerSpec(
            code="ledger_bad_table",
            title="坏关联表",
            model=DEMO_SPEC.resolve_model(),
            page_key="ledger.bad_table",
            route_path="/ledger/bad_table",
            fields=(FieldDef("a", "A", "str"),),
            task_link=TaskLinkSpec(table="wrong_name", task_category_code="ops_x", limit=5),
        )
        assert any("task_link.table" in p for p in spec.validate())

    def test_limit_lives_on_spec_not_in_global_constants(self):
        """**上限不写死成全局常量**（task-2 明确要求）：每张台账自己声明 limit。

        回归背景：早期草案有全局 `LEDGER_TASK_LIMIT=10`，会让"报障台账想挂 3 个"变得无法实现。
        """
        assert not hasattr(lc, "LEDGER_TASK_LIMIT"), (
            "constants.py 不应有全局 LEDGER_TASK_LIMIT —— 上限属于 spec.task_link.limit"
        )
        # 两张 spec 可以有不同上限（证明它真的是 per-台账的）
        a = DEMO_SPEC.task_link.limit
        assert a == 3  # demo 故意用非 10，证明不是全局常量
        b = TaskLinkSpec(table="ledger_b.task", task_category_code="ops_b", limit=10)
        assert b.limit != a

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_plain_spec_has_no_task_link_routes(self, spec):
        """没有 task_link 的台账**不该**有挂接相关字段/路由（`PLAIN_SPEC` 是现成反例）。"""
        if spec.task_link is None:
            from app.modules.ledger.router_base import build_router, route_paths

            paths = [p for _m, p in route_paths(build_router(spec))]
            assert "/task-options" not in paths
            assert "/bulk-link" not in paths
            assert not any("/tasks" in p for p in paths)


# ====================================================================== 6. 默认排序 / 检索列
class TestSortAndKeyword:
    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_default_sort_resolves(self, spec):
        """默认排序引用的列必须存在且可排（否则列表排序永远退化为 id）。"""
        keys = {f.key for f in spec.fields}
        for part in str(spec.default_sort or "").split(","):
            col = part.strip().lstrip("-")
            if not col:
                continue
            assert col in keys or col in sp.BUILTIN_SORT_COLUMNS, (
                f"{spec.code} 的 default_sort={spec.default_sort!r} 引用了不存在的列 {col!r}"
            )

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_search_columns_exist(self, spec):
        keys = {f.key for f in spec.fields}
        for k in spec.search_columns:
            assert k in keys, f"{spec.code} 的检索列 {k!r} 不存在"

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_sortable_set_comes_from_spec_only(self, spec):
        """排序白名单**只来自 spec.fields[].sortable**（`?sort=` 不能注入任意列）。"""
        expected = {f.key for f in spec.fields if f.sortable}
        assert spec.sortable_keys == expected


# ====================================================================== 7. meta JSON（S1-d 消费）
class TestMetaPayload:
    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_meta_shape_matches_doc(self, spec):
        """`GET /ledger/meta/{code}` 结构与 docs/23a §5.2 一致（前端 S1-d 直接消费）。"""
        meta = spec.meta()
        for key in ("code", "title", "base_path", "fields", "taskLink"):
            assert key in meta, f"meta 缺 {key}（docs/23a §5.2）"
        assert meta["code"] == spec.code
        assert meta["title"] == spec.title
        assert meta["base_path"] == spec.route_path
        assert isinstance(meta["fields"], list) and meta["fields"]
        for fm in meta["fields"]:
            for key in ("key", "label", "kind", "required", "filterable", "sortable"):
                assert key in fm, f"字段 meta 缺 {key}"
            assert fm["kind"] in ALLOWED_KINDS or fm["kind"] in FIELD_KIND_DERIVED
            if fm["kind"] == "choice":
                # 前端 el-select 需要码值 + 中文
                assert fm["choices"] and {"value", "label"} <= set(fm["choices"][0])
            # 必填/可导入/文本化这些行为开关必须下发（前端据此决定控件与校验）
            for key in ("importable", "exportable", "textExport", "hint"):
                assert key in fm

    def test_meta_task_link_block(self):
        meta = DEMO_SPEC.meta()
        assert meta["taskLink"] is not None
        assert meta["taskLink"]["limit"] == DEMO_SPEC.task_link.limit
        assert meta["taskLink"]["categoryCode"] == DEMO_SPEC.task_link.task_category_code
        assert "categoryName" in meta["taskLink"]  # 由 router 层按分类表补齐（可为 None）

    def test_meta_without_task_link(self):
        assert PLAIN_SPEC.meta()["taskLink"] is None

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_meta_permissions_block(self, spec):
        """前端按钮显隐需要的 5 个权限码（docs/23a §8：每台账固定 5 个）。"""
        perms = spec.meta()["permissions"]
        assert set(perms) == {"read", "write", "delete", "import", "export"}
        assert perms["write"] == f"{spec.code}:write"

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=SPEC_IDS)
    def test_text_export_follows_kind(self, spec):
        """导出文本化口径（docs/23 §7.3）：str/text/choice 强制 str()，int 与时间列不强制。"""
        for f in spec.fields:
            if f.kind in ("str", "text", "choice"):
                assert f.resolved_text_export is True, f"{spec.code}.{f.key} 必须文本化导出"
            elif f.kind == "int":
                assert f.resolved_text_export is False


# ====================================================================== 8. 注册与查找
class TestRegistry:
    def test_get_spec_unknown_raises_404(self):
        from app.core.errors import AppError

        with pytest.raises(AppError) as ei:
            sp.get_spec("ledger_does_not_exist")
        assert ei.value.status_code == 404
        assert ei.value.code == "LEDGER_SPEC_NOT_FOUND"

    def test_register_duplicate_code_raises(self):
        """重复 code 必须报错，而不是"后来者静默覆盖"（两份声明的玄学问题）。"""
        code = "ledger_dup_reg_test"
        first = LedgerSpec(
            code=code,
            title="首次",
            model=DEMO_SPEC.model,
            page_key="ledger.dup_reg_test",
            route_path="/ledger/dup_reg_test",
            fields=(FieldDef("a", "A", "str"),),
        )
        second = LedgerSpec(
            code=code,
            title="重复",
            model=DEMO_SPEC.model,
            page_key="ledger.dup_reg_test2",
            route_path="/ledger/dup_reg_test2",
            fields=(FieldDef("a", "A", "str"),),
        )
        try:
            sp.register(first)
            with pytest.raises(ValueError, match="重复注册"):
                sp.register(second)
        finally:
            # 清理，避免污染其它用例（REGISTRY/SPECS 是模块级全局）
            sp.REGISTRY.pop(code, None)
            while first in sp.SPECS:
                sp.SPECS.remove(first)

    def test_constants_exist(self):
        assert lc.EXPORT_MAX_ROWS == 50000
        assert lc.IMPORT_MAX_BYTES == 500 * 1024 * 1024
        assert lc.BULK_MAX_IDS == 500
        assert lc.biz_type_of("ledger_delivery") == "ledger_delivery"
        assert lc.biz_type_of("delivery") == "ledger_delivery"


class TestFrameworkSkeletonState:
    """框架阶段（S1-b）的交付状态：**SPECS 为空**（还没装具体台账，S2 负责装）。"""

    def test_real_specs_list_is_a_list(self):
        assert isinstance(REAL_SPECS, list)

    def test_specs_package_exports_registered_specs(self):
        from app.modules.ledger import specs as specs_pkg

        assert isinstance(specs_pkg.SPECS, list)
        for s in specs_pkg.SPECS:
            assert sp.has_spec(s.code), f"{s.code} 未登记进 REGISTRY"
