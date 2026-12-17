"""内置台账配置页（docs/33 P1）：**前端提交体契约 + 模式切换接线**。

与 `test_dynamic_ledger_settings_view.py` 同一套方法：后端 schema 全部 `extra="forbid"`，
前端多写/少写一个字段都要在这里红，而不是到线上才 422 / 静默不生效。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web" / "src"
VIEW = WEB / "views" / "system" / "LedgerSettingView.vue"
COMPONENT = WEB / "views" / "system" / "components" / "BuiltinLedgerSetting.vue"
API = WEB / "api" / "ledgerBuiltin.ts"


def _src(path: Path) -> str:
    assert path.exists(), f"缺文件：{path}"
    return path.read_text(encoding="utf-8")


def _return_keys(src: str, func: str) -> set[str]:
    """解析 `function <func>(...)` 里 `return { 键: 值, }` 的顶格键集合。"""
    start = src.index(f"function {func}(")
    body = src[start:]
    ret_start = body.index("return {")
    ret = body[ret_start:]
    end = ret.index("\n  }")
    block = ret[:end]
    keys = set(re.findall(r"^\s{4}(\w+):", block, re.M))
    assert keys, f"{func}() 中未解析到提交体字段"
    return keys


# ====================================================================== 1. schema 契约
class TestSchemas:
    def test_all_schemas_forbid_extra(self):
        from app.modules.ledger_config.schemas import (
            BuiltinFieldsUpdateIn,
            BuiltinFieldItemIn,
            BuiltinViewUpdateIn,
            CustomChoiceIn,
            CustomFieldCreateIn,
            CustomFieldUpdateIn,
        )

        for model in (
            BuiltinViewUpdateIn,
            BuiltinFieldItemIn,
            BuiltinFieldsUpdateIn,
            CustomChoiceIn,
            CustomFieldCreateIn,
            CustomFieldUpdateIn,
        ):
            assert model.model_config.get("extra") == "forbid", f"{model.__name__} 未开 extra='forbid'"

    def test_view_payload_keys_match_schema(self):
        from app.modules.ledger_config.schemas import BuiltinViewUpdateIn

        keys = _return_keys(_src(COMPONENT), "buildViewPayload")
        assert keys == set(BuiltinViewUpdateIn.model_fields.keys()), (
            f"显示设置提交体不一致：前端 {sorted(keys)} vs 后端 {sorted(BuiltinViewUpdateIn.model_fields)}"
        )

    def test_field_item_payload_keys_match_schema(self):
        from app.modules.ledger_config.schemas import BuiltinFieldItemIn

        keys = _return_keys(_src(COMPONENT), "toFieldPayload")
        assert keys == set(BuiltinFieldItemIn.model_fields.keys()), (
            f"字段项提交体不一致：前端 {sorted(keys)} vs 后端 {sorted(BuiltinFieldItemIn.model_fields)}"
        )

    def test_fields_payload_wraps_fields_key(self):
        from app.modules.ledger_config.schemas import BuiltinFieldsUpdateIn

        src = _src(COMPONENT)
        assert set(BuiltinFieldsUpdateIn.model_fields.keys()) == {"fields"}
        seg = src[src.index("function buildFieldsPayload") :]
        assert re.search(r"return\s*\{\s*fields:", seg), "buildFieldsPayload 必须返回 { fields: [...] }"

    def test_custom_create_payload_keys_match_schema(self):
        from app.modules.ledger_config.schemas import CustomFieldCreateIn

        keys = _return_keys(_src(COMPONENT), "buildCustomCreatePayload")
        assert keys == set(CustomFieldCreateIn.model_fields.keys()), (
            f"自定义字段创建提交体不一致：前端 {sorted(keys)} vs 后端 {sorted(CustomFieldCreateIn.model_fields)}"
        )

    def test_custom_update_payload_keys_match_schema(self):
        from app.modules.ledger_config.schemas import CustomFieldUpdateIn

        keys = _return_keys(_src(COMPONENT), "buildCustomUpdatePayload")
        assert keys == set(CustomFieldUpdateIn.model_fields.keys()), (
            f"自定义字段编辑提交体不一致：前端 {sorted(keys)} vs 后端 {sorted(CustomFieldUpdateIn.model_fields)}"
        )
        assert "kind" not in keys, "编辑提交体不得包含 kind（创建后不可改，extra=forbid 会 422）"


# ====================================================================== 2. API 路径 / 源码约束
class TestSourceContract:
    def test_api_paths_match_docs(self):
        src = _src(API)
        for path in (
            "/ledger/builtin/settings",
            "/ledger/builtin/settings/${code}",
            "/ledger/builtin/settings/${code}/fields",
            "/ledger/builtin/settings/${code}/fields/reset",
            "/ledger/builtin/settings/${code}/custom-fields",
            "/ledger/builtin/settings/${code}/custom-fields/${fieldId}",
        ):
            assert path in src, f"api/ledgerBuiltin.ts 缺路径 {path}"

    def test_no_direct_axios_or_v_has_perm(self):
        for path in (COMPONENT, API):
            src = _src(path)
            assert "from 'axios'" not in src and 'from "axios"' not in src
        src = _src(COMPONENT)
        assert "v-has-perm" not in src, "按钮权限必须用 computed/v-if，不用 mounted 一次性的 v-has-perm"
        assert "auth.has" not in src or "canWrite" in src

    def test_view_tab_wiring(self):
        src = _src(VIEW)
        assert "BuiltinLedgerSetting" in src, "台账设置页必须挂载内置台账分区"
        assert "const activeMode = ref<'dynamic' | 'builtin'>('dynamic')" in src, "默认仍是动态台账（既有行为不变）"
        assert "ledger_builtin:write" in src, "内置台账写权限码必须是 ledger_builtin:write"
        assert "BuiltinLedgerSetting v-if=\"activeMode === 'builtin'\"" in src
        # 既有动态台账的三个测试锚点仍在
        assert "function buildPayload" in src and "function colPayload" in src and "const canSave = computed(" in src

    def test_component_interactions_present(self):
        src = _src(COMPONENT)
        # 隐藏时自动关掉排序/筛选/搜索（后端也会归一，前端同步避免误解）
        assert "function onVisibleChange" in src
        assert "row.sortable = false" in src and "row.filterable = false" in src and "row.searchable = false" in src
        # 必填字段显示开关禁用
        assert "row.required && row.visible" in src
        # 保存 / 重置调用写接口（P1 内置字段 + P2 自定义字段）
        for fn in (
            "updateBuiltinView(",
            "updateBuiltinFields(",
            "resetBuiltinFields(",
            "createCustomField(",
            "updateCustomField(",
            "deleteCustomField(",
        ):
            assert fn in src, f"组件缺少接口调用 {fn}"
        # P2：新增/编辑弹窗与删除保护提示
        assert "新增字段" in src and "openEditCustom" in src and "removeCustom" in src
        assert "CustomFieldCreatePayload" in src and "CustomFieldUpdatePayload" in src

    def test_route_order_against_dynamic_router(self, b3):
        """`/ledger/builtin/settings*` 必须排在台账框架路由之前。"""
        from app.main import app

        paths = [getattr(r, "path", "") for r in app.routes]
        builtin = paths.index("/api/v1/ledger/builtin/settings")
        row = paths.index("/api/v1/ledger/delivery/{row_id}")
        assert builtin < row
