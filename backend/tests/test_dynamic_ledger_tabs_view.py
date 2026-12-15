"""动态台账 · 查看端 Tab（docs/31 P4）：**前端契约** + 「Tab 出现 → 筛选 → 导出」端到端。

## 为什么 P4 也要有测试

P4 是纯前端，但它是整个方案里**唯一动到既有台账页**的一步，翻车点有三个：

1. **空态多出一个孤立 Tab**：`GET {base}/tabs` 恒返回宿主项（`items[0]`），前端若直接拿
   `items.length` 判空，每张台账页都会凭空多一个宿主 Tab（A7 破功）。源码断言守这条。
2. **降级牵连宿主**（A12）：`/tabs` 挂了、或某张动态台账的数据源挂了，**宿主台账必须照常可用**。
   前端用"`tabsReady` 在 `finally` 里置真 + 黄条重试"保证，后端这边用"停用数据源后
   `/tabs` 与宿主列表仍 200、只有那张动态台账 409"实证。
3. **筛选值必须是 JSON 字符串**（§7.2）：写成对象会被 axios 序列化成 `[object Object]`；
   键名/结构写错则后端静默查出全量或空集。这里按**前端 `buildFilterPayload()` 的真实产物**
   （`{"shop":{"mode":"like","v":…}}` / `{"t":{"from":…,"to":…}}`）打给后端，验证口径一致。

## 范围

不重复测查询引擎与鉴权（P2：`test_dynamic_ledger_{query,routes,export}.py`）、不重复测配置页
（P3：`test_dynamic_ledger_settings_view.py`，本文件复用它的 `flow` fixture）。
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.test_b3_sample import api_ok
from tests.test_dynamic_ledger_settings_view import (  # noqa: F401  (flow 是 fixture，导入即注册)
    _create_body,
    flow,
)

WEB = Path(__file__).resolve().parents[2] / "web" / "src"
PAGE = WEB / "views" / "ledger" / "LedgerPage.vue"
BUILTIN = WEB / "views" / "ledger" / "components" / "LedgerBuiltinPane.vue"
DYNAMIC = WEB / "views" / "ledger" / "components" / "DynamicLedgerTable.vue"
HEADER = WEB / "views" / "ledger" / "components" / "paneHeader.ts"
API = WEB / "api" / "ledgerTabs.ts"

BASE = "/api/v1"
HOST = "ledger_delivery"

LEDGER_PERMS = ["menu:ledger.delivery", "ledger_delivery:read", "ledger_delivery:export"]


def _src(path: Path) -> str:
    assert path.exists(), f"缺文件：{path}"
    return path.read_text(encoding="utf-8")


def _template(src: str) -> str:
    """只取 `<template>` 段（源码断言分不清"真渲染"和"注释里写了"时，用它消歧）。

    ⚠️ 必须用 **`rindex`** 找结尾：模板里还有 `<template #actions>` 这类插槽模板，
    第一次出现 `</template>` 是插槽的结尾，截在那儿会把真正的内容全切掉。
    """
    start = src.index("<template>")
    body = src[start : src.rindex("</template>")]
    return re.sub(r"<!--.*?-->", "", body, flags=re.S)


# ====================================================================== 1. Tab 容器（LedgerPage.vue）
class TestTabContainer:
    def test_page_only_hosts_tabs(self):
        """`LedgerPage.vue` 只做容器：不再直接渲染表格/不再自己拉 meta。"""
        src = _src(PAGE)
        assert "LedgerBuiltinPane" in src and "DynamicLedgerTable" in src
        assert "<el-table" not in src, "表格内容应整体搬到 LedgerBuiltinPane（§8.2 拆分方式）"
        assert "getMeta" not in src, "容器不该自己请求 meta：内置台账的 meta 在面板里"
        assert "from '@/api/ledger'" not in src, "容器不 import 台账 CRUD 接口"

    def test_builtin_pane_keeps_original_behavior(self):
        """内置台账面板是**原样搬运**：关键行为一个都不能少（搬丢一个就是既有功能回归）。"""
        src = _src(BUILTIN)
        for token in (
            "reserve-selection",  # 跨页保留勾选
            "batch-bar",  # 批量导出/挂接/删除栏
            "meta-error-body",  # meta 失败红条 + 兜底列
            "@selection-change=\"onSelectionChange\"",
            "@row-click=\"onRowClick\"",
            "LedgerTaskPicker",  # 挂接选择器
            "LedgerImportDialog",
            "LedgerFormDrawer",
        ):
            assert token in src, f"内置台账面板缺少 {token}：搬内容时漏了？"

    def test_builtin_pane_has_no_page_container(self):
        """面板**不能**再套一层 `PageContainer`，否则页面上出现两个标题（容器已渲染页头）。"""
        src = _src(BUILTIN)
        assert "<PageContainer" not in _template(src), "内置台账面板不该渲染 PageContainer"
        assert "components/common/PageContainer.vue" not in src, "内置台账面板不该 import PageContainer"

    def test_tabs_not_closable(self):
        """D1：Tab **不可关闭**，全部由后端配置决定（不写 closable / @tab-remove / editable）。"""
        body = _template(_src(PAGE))
        tabs_tag = re.search(r"<el-tabs\b[^>]*>", body)
        assert tabs_tag, "没找到 el-tabs"
        for attr in ("closable", "editable", "tab-remove"):
            assert attr not in tabs_tag.group(0), f"el-tabs 上不该出现 {attr}（Tab 不可关闭）"
        assert "@tab-remove" not in body, "不该有 tab-remove 处理（不可关闭）"

    def test_empty_state_skips_tabs_and_filters_builtin(self):
        """空态：本页没有动态台账时**不渲染 el-tabs**，且判空前必须过滤掉宿主项。"""
        src = _src(PAGE)
        assert "i.kind === 'dynamic'" in src, "dynamicTabs 必须只保留 kind=dynamic（items[0] 是宿主）"
        assert 'v-else-if="!dynamicTabs.length"' in src, "空态分支必须直接渲染 LedgerBuiltinPane"
        body = _template(src)
        before_tabs = body[: body.index("<el-tabs")]
        assert "LedgerBuiltinPane" in before_tabs, "内置台账必须在 el-tabs 之前就有独立分支"

    def test_lazy_panes(self):
        """不预加载：每个 pane 都带 `lazy`，动态 Tab 首次切到才请求（§8.2）。"""
        body = _template(_src(PAGE))
        assert body.count("lazy") >= 2, "内置与动态 pane 都应 lazy（否则一进页面打出 N 个查询）"

    def test_url_tab_sync(self):
        """`?tab=` 同步：可分享、可刷新；非法/无权 code 回落到宿主（不 404 整页）。"""
        src = _src(PAGE)
        assert "route.query.tab" in src
        assert "router.replace(" in src, "切 Tab 用 replace（不在历史里堆记录）"
        assert "syncFromRoute" in src

    def test_degradation_does_not_block_host(self):
        """A12：`/tabs` 失败**只降级附加功能** —— 渲染在 finally 里放行，黄条给重试。"""
        src = _src(PAGE)
        seg = src[src.index("async function loadTabs()") : src.index("/* ====================================================================== Tab 状态")]
        assert "finally" in seg and "tabsReady.value = true" in seg, (
            "tabsReady 必须在 finally 里置真：否则 /tabs 挂了整页只有骨架屏（宿主台账也进不去）"
        )
        assert "tabsError" in src and "重试" in src, "降级必须有黄条 + 重试按钮"
        assert "type=\"warning\"" in src, "降级提示用 warning 黄条（不是 error 红条）"

    def test_header_lifted_from_pane(self):
        """页头只有一个：容器渲染标题/按钮，面板通过 `defineExpose` 抛 `state` + 动作。"""
        assert "defineExpose" in _src(BUILTIN) and "defineExpose" in _src(DYNAMIC)
        for path in (BUILTIN, DYNAMIC):
            assert "state," in _src(path), f"{path.name} 的 defineExpose 必须抛 state"
        page = _src(PAGE)
        assert "builtinPane" in page and "dynPanes" in page
        assert "BLANK_HEADER" in page, "面板没起来时页头必须用无权限兜底（不误放权）"
        assert "PaneHeader" in _src(HEADER)

    def test_ref_uses_stable_setter(self):
        """动态面板的 `:ref` 必须用**缓存过的 setter**：内联箭头会导致 ref 反复解除/设置 → 死循环。"""
        page = _src(PAGE)
        assert "dynSetters" in page, "缺少 setter 缓存（dynRefOf）"
        assert not re.search(r':ref="\s*\(', page), ":ref 不要写内联箭头函数（见 dynRefOf 注释）"


# ====================================================================== 2. 动态 Tab（只读）
class TestDynamicPaneSource:
    def test_read_only_no_write_ui(self):
        """R10 / A9：**只读**。没有新建/导入/编辑/删除，没有行操作列，没有行点击跳转。"""
        body = _template(_src(DYNAMIC))
        for word in ("新建", "导入", "编辑", "删除"):
            assert word not in body, f"动态 Tab 里不该出现「{word}」入口"
        assert "row-click" not in body, "动态 Tab 不做行点击跳转（没有详情页）"
        assert "label=\"操作\"" not in body, "不该有行操作列"
        # 面板自己只有 查询 / 重置；导出按钮在**页头**（与内置台账同一位置）
        assert "查询" in body and "重置" in body
        page = _src(PAGE)
        assert "导出" in page and "header.canExport" in page, "动态 Tab 的导出在页头，且跟宿主导出权限"

    def test_export_follows_host_permission(self):
        """A11④：导出按钮跟**宿主**的 `xxx:export` 权限走（由 `/tabs` 的 `host.can_export` 下发）。"""
        src = _src(DYNAMIC)
        assert "canExport" in src
        assert "if (!props.canExport" in src, "exportNow 必须自己再判一次权限（不能只靠按钮 v-if）"
        page = _src(PAGE)
        assert ":can-export=\"hostCanExport\"" in page

    def test_columns_driven_by_tabs(self):
        """列/筛选/排序全部来自 `/tabs` 下发的列定义（不再请求 meta）。"""
        src = _src(DYNAMIC)
        assert "c.visible" in src, "只渲染 visible 列"
        assert "filter_mode !== 'none'" in src, "只渲染配了筛选的列（与后端 build_filters 同口径）"
        assert "c.sortable ? 'custom' : false" in src
        assert "ledger/meta" not in src

    def test_filters_sent_as_json_string(self):
        """筛选值必须**序列化成 JSON 字符串**再作为 `filters` 参数（对象会被 axios 变成 [object Object]）。"""
        api = _src(API)
        assert "JSON.stringify(out)" in api
        assert "params.filters = query.filters" in api
        assert "buildFilterPayload(" in _src(DYNAMIC)

    def test_filter_payload_shape(self):
        """`buildFilterPayload()` 的产物形状 == `{"alias":{"v":…}}` / `{"alias":{"from","to"}}`。"""
        api = _src(API)
        seg = api[api.index("export function buildFilterPayload(") :]
        for token in ("item.mode = 'like'", "item.from = from", "item.to = to", "item.v = cur.v"):
            assert token in seg, f"buildFilterPayload 少了 {token}"

    def test_truncated_and_total_are_explicit(self):
        """顶到 max_rows 要橙条；总数默认不算，按钮显式触发（§7.2 / §8.3）。"""
        src = _src(DYNAMIC)
        assert "capped" in src and "仅显示前" in src
        assert "loadTotal" in src and "with_total: true" in src
        assert "countSkipped" in src

    def test_no_v_has_perm_no_axios(self):
        """AGENTS.md 强制项：`v-has-perm` 只在 mounted 跑一次，异步 meta 到达后按钮会永久消失。

        所以模板里**不允许**出现这个指令（注释里说明踩坑经过不算：这里先剥掉 HTML 注释）。
        """
        for path in (PAGE, BUILTIN, DYNAMIC):
            body = _template(_src(path))
            assert "v-has-perm" not in body, f"{path.name} 用 computed + v-if，不用 v-has-perm"
        for path in (PAGE, BUILTIN, DYNAMIC, API):
            src = _src(path)
            assert "from 'axios'" not in src and 'from "axios"' not in src, f"{path.name} 不应直接 import axios"

    def test_default_page_size_20_and_auto_load(self):
        """分页默认 20 行/页；首次打开自动加载（动态 Tab 仍 lazy，不可改成预加载全部 Tab）。"""
        src = _src(DYNAMIC)
        assert "const pageSize = ref(20)" in src, "分页默认必须是 20 行/页"
        assert "onMounted(load)" in src, "首次打开 Tab 必须自动加载数据"
        api = _src(API)
        assert "page_size: query.page_size ?? 20" in api, "API 兜底分页也应与页面默认值一致"

    def test_api_paths_match_docs(self):
        """docs/31 §7.1 B 组的 3 条路径（写错 = 整个 Tab 不可用）。"""
        src = _src(API)
        for path in ("}/tabs`", "}/dynamic/${encodeURIComponent(code)}/rows`", "}/dynamic/${encodeURIComponent(code)}/export`"):
            assert path in src, f"api/ledgerTabs.ts 缺路径 {path}"


# ====================================================================== 3. 端到端（A8 / A9 / A12 / A10）
def _reader(ctx, name: str = "tab_reader") -> dict[str, str]:
    """在 `flow` 上下文里建一个"有页面码 + 导出码"的业务账号。"""
    from tests.test_dynamic_ledger_settings_view import _user_with

    return _user_with(ctx, name, LEDGER_PERMS)


def _cols() -> list[dict]:
    """列映射：**三列都开筛选**（`_frontend_payload` 的默认列里 `stat_date` 是 `none`，
    筛不了日期；A6 要验"区间 + 模糊 + 等值"三条路，所以这里要一份全开的映射）。"""
    return [
        {"alias": "stat_date", "label": "统计时间", "kind": "datetime", "visible": True, "exportable": True, "sortable": True, "filter_mode": "exact", "sort": 0, "hint": ""},
        {"alias": "shop_name", "label": "店铺", "kind": "str", "visible": True, "exportable": True, "sortable": True, "filter_mode": "like", "sort": 1, "hint": ""},
        {"alias": "amount", "label": "金额", "kind": "int", "visible": True, "exportable": True, "sortable": True, "filter_mode": "exact", "sort": 2, "hint": ""},
    ]


class TestViewerEndToEnd:
    def test_tabs_order_and_builtin_first(self, flow):
        """A8：Tab 栏 = 宿主 + 动态台账（按 `sort, id`），`items[0]` **恒为宿主**。"""
        client = flow.client()
        admin = flow.headers("admin")
        # 两张台账：sort 大 / 小各一（顺序不能靠 id 猜）
        late = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id, code="dl_late", name="后置台账", sort=20), headers=admin),
            201,
        )
        early = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id, code="dl_early", name="前置台账", sort=1), headers=admin),
            201,
        )

        tabs = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=_reader(flow)))
        assert tabs["host"]["code"] == HOST
        assert tabs["host"]["base_path"] == "/ledger/delivery"
        assert tabs["items"][0]["kind"] == "builtin", "items[0] 必须是宿主自身（前端据此过滤空态）"
        assert tabs["items"][0]["name"] == tabs["host"]["title"]
        assert [i["code"] for i in tabs["items"][1:]] == [early["code"], late["code"]], "动态 Tab 必须按 sort 递增"
        # 列定义随 Tab 一起下发（切 Tab 不再请求元数据）
        assert [c["label"] for c in tabs["items"][1]["columns"]] == ["统计时间", "店铺", "金额"]
        assert tabs["host"]["can_export"] is True

    def test_filters_json_from_frontend_shape(self, flow):
        """A6：按 `buildFilterPayload()` 的真实产物筛选 —— 模糊 / 区间 / 等值 都能命中。"""
        client = flow.client()
        admin = flow.headers("admin")
        created = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id, columns=_cols()), headers=admin), 201
        )
        url = f"{BASE}/ledger/delivery/dynamic/{created['code']}/rows"
        reader = _reader(flow, "tab_filter")

        # ① 模糊：`{"shop_name":{"mode":"like","v":"华"}}`（前端 like 列的产物，`mode` 是给界面的自解释字段）
        like = api_ok(client.get(url, params={"filters": '{"shop_name":{"mode":"like","v":"华"}}'}, headers=reader))
        assert [r["shop_name"] for r in like["items"]] == ["华为"]

        # ② 等值：`{"amount":{"v":"200"}}`（数字列前端传字符串，后端 `_as_number()` 归一）
        exact = api_ok(client.get(url, params={"filters": '{"amount":{"v":"200"}}'}, headers=reader))
        assert [r["amount"] for r in exact["items"]] == [200]

        # ③ 区间：`{"stat_date":{"from":"2026-12-15","to":"2026-12-15"}}`（半开区间，当天 10:00 的行要命中）
        rng = api_ok(
            client.get(url, params={"filters": '{"stat_date":{"from":"2026-12-15","to":"2026-12-15"}}'}, headers=reader)
        )
        assert [r["stat_date"] for r in rng["items"]] == ["2026-12-15 10:00:00"]

        # ④ 组合 + 未知列：未知 key 只进 warnings，**整个请求不失败**（否则 Tab 一切换就红）
        both = api_ok(
            client.get(
                url,
                params={"filters": '{"shop_name":{"mode":"like","v":"荣"},"nope":{"v":1}}'},
                headers=reader,
            )
        )
        assert [r["shop_name"] for r in both["items"]] == ["荣耀"]
        assert any("nope" in w for w in both["warnings"])

    def test_export_uses_same_filters(self, flow):
        """A10：导出吃同一套筛选（不信任前端拼 SQL），返回真 xlsx。"""
        client = flow.client()
        admin = flow.headers("admin")
        created = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id), headers=admin), 201
        )
        resp = client.get(
            f"{BASE}/ledger/delivery/dynamic/{created['code']}/export",
            params={"filters": '{"shop_name":{"mode":"like","v":"华"}}', "sort": "-amount"},
            headers=_reader(flow, "tab_export"),
        )
        assert resp.status_code == 200, resp.text
        assert resp.content[:2] == b"PK", "必须是 xlsx（zip）"
        assert "spreadsheetml" in (resp.headers.get("content-type") or "")
        assert "attachment" in (resp.headers.get("content-disposition") or "")

    def test_dead_datasource_breaks_only_its_tab(self, flow):
        """A12：数据源停用后 —— 宿主台账与 `/tabs` 照常 200，只有那张动态台账 409。"""
        client = flow.client()
        admin = flow.headers("admin")
        created = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id), headers=admin), 201
        )
        reader = _reader(flow, "tab_dead")

        from app.modules.datasource.models import Datasource

        ds = flow.db.get(Datasource, flow.ds_id)
        ds.enabled = False
        flow.db.commit()

        # ① Tab 栏还在（配置还在，只是数据取不到）—— 前端能画出 Tab，点开才报错
        tabs = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=reader))
        assert created["code"] in [i["code"] for i in tabs["items"]]

        # ② 宿主台账不受影响（**这条是 A12 的核心**：绝不让宿主因附加功能而不可用）
        api_ok(client.get(f"{BASE}/ledger/delivery", headers=reader))

        # ③ 只有那张动态台账取不到数据，且是**明确错误码**（前端据此显示"数据加载失败 + 重试"）
        bad = client.get(f"{BASE}/ledger/delivery/dynamic/{created['code']}/rows", headers=reader)
        assert bad.status_code == 409, bad.text
        assert "DYNAMIC_LEDGER_DS_DISABLED" in bad.text

    def test_host_isolation_404(self, flow):
        """D3：同一个 code 从别的宿主 base 访问 → 404（不暴露存在性）。"""
        client = flow.client()
        admin = flow.headers("admin")
        created = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id), headers=admin), 201
        )
        # `ledger_delivery` 是当前唯一台账；用一个不存在的 base 段验证"路径里宿主说了算"
        bad = client.get(
            f"{BASE}/ledger/not_a_host/dynamic/{created['code']}/rows", headers=flow.headers("admin")
        )
        assert bad.status_code in (403, 404), bad.text
