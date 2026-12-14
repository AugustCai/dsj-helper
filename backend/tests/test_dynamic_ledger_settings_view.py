"""动态台账 · 配置页（docs/31 P3）：**前端提交体契约** + 「配出第 1 张台账」端到端。

## 为什么需要这个测试

P3 是纯前端，但**翻车点全在后端契约上**：

1. **提交体多一个字段就 422**（`extra="forbid"`）。本项目已踩过三次同类坑 ——
   `def_payload()` 的返回体（含 `id` / `code` / `filterable`）如果被直接回灌 `PUT`，
   接口 422、界面只看到"保存失败"，没有一行提示说"多带了 id"。
   所以这里**解析 `LedgerSettingView.vue` 里真正提交的键**，与 schema 字段逐个比对：
   前端多写一个字段 → 红（提醒同步改 schema 或删字段）。
2. **保存前必须试跑通过**（docs/31 §8.4）：这是"不会存进必然报错的 SQL"的唯一保证。
   前端是纯 UI 门禁（`canSave`），一旦有人为了"方便"删掉它，用户在查看端点开 Tab 就报错，
   比保存失败难查得多 —— 源码断言守这条。
3. **接口路径写错 = 整页不可用**（`/settings` / `/settings/verify` / `/hosts` 都是手拼）。
   这里把 docs/31 §7.1 的 7 条路径与 `api/ledgerDynamic.ts` 里的字符串对齐。

## 范围

**不在这里**测查询引擎与鉴权（P2 已覆盖：`test_dynamic_ledger_{query,routes,export}.py`）。
本文件只测"配置页能配出来、配出来的东西能被查看端读到"。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.test_b3_sample import _make_role_with_perms, _make_user, _token_for, api_ok
from tests.test_dynamic_ledger_query import FakeConn

WEB = Path(__file__).resolve().parents[2] / "web" / "src"
VIEW = WEB / "views" / "system" / "LedgerSettingView.vue"
API = WEB / "api" / "ledgerDynamic.ts"

BASE = "/api/v1"
HOST = "ledger_delivery"

LEDGER_PERMS = [
    "menu:ledger.delivery",
    "ledger_delivery:read",
    "ledger_delivery:export",
]
SETTINGS_PERMS = [
    "menu:sys.ledger_setting",
    "ledger_dynamic:read",
    "ledger_dynamic:write",
    "ledger_dynamic:delete",
    "ledger_dynamic:verify",
]


# ====================================================================== 源码解析
def _src(path: Path) -> str:
    assert path.exists(), f"缺文件：{path}"
    return path.read_text(encoding="utf-8")


def _object_keys(src: str, func: str) -> set[str]:
    """取 `function <func>(...) { ... }` 里**顶格 4 空格**的 `键: 值,` 键集合。

    约定（写在 view 的 `buildPayload` 注释里）：提交体的字段保持"每行一个 `键: 值,`"，
    这样本测试能解析；改成展开运算符/变量名就会解析不到 → 测试红（正是要的效果）。
    """
    start = src.index(f"function {func}(")
    end = src.index("\n}\n", start)
    body = src[start:end]
    keys = set(re.findall(r"^\s{4}(\w+):", body, re.M))
    assert keys, f"{func}() 里没解析到任何字段（写法变了？见本测试文件头部说明）"
    return keys


# ====================================================================== 1. 提交体契约
class TestPayloadContract:
    def test_update_payload_keys_match_schema(self):
        """`buildPayload()` 的键 == `DynamicDefUpdateIn` 的字段（多一个 422、少一个不生效）。"""
        from app.modules.ledger_dynamic.schemas import DynamicDefUpdateIn

        view_keys = _object_keys(_src(VIEW), "buildPayload")
        schema_keys = set(DynamicDefUpdateIn.model_fields.keys())
        assert view_keys == schema_keys, (
            f"前端提交体与后端 schema 不一致：\n"
            f"  前端多出（会 422）：{sorted(view_keys - schema_keys)}\n"
            f"  前端缺少（改了不生效）：{sorted(schema_keys - view_keys)}"
        )

    def test_update_payload_has_no_code_or_id(self):
        """`code` 只在创建时单独传；`id` 不进提交体（路径里已经有了）。"""
        keys = _object_keys(_src(VIEW), "buildPayload")
        assert "code" not in keys, "更新提交体不能带 code：它等于换一张台账"
        assert "id" not in keys, "更新提交体不能带 id：路径里已经有了，多带即 422"

    def test_column_payload_keys_match_schema(self):
        """`colPayload()` 的键 == `DynamicColIn` 的字段。"""
        from app.modules.ledger_dynamic.schemas import DynamicColIn

        view_keys = _object_keys(_src(VIEW), "colPayload")
        schema_keys = set(DynamicColIn.model_fields.keys())
        assert view_keys == schema_keys, (
            f"列映射提交体不一致：前端多出 {sorted(view_keys - schema_keys)}，"
            f"缺少 {sorted(schema_keys - view_keys)}"
        )

    def test_hidden_column_never_sends_filter(self):
        """不可见列必须把 `filter_mode` 落成 `none`（后端 `HIDDEN_FILTER` 会 422）。"""
        src = _src(VIEW)
        assert "c.visible ? c.filter_mode : 'none'" in src, (
            "不可见列的 filter_mode 必须强制 none：否则用户勾掉「可见」再保存就被 422 挡住"
        )

    def test_create_passes_code_separately(self):
        """新建把 `code` 单独拼进提交体，不复用更新 payload 的字段集。"""
        src = _src(VIEW)
        assert "createDynamicSetting({ ...payload, code: f.code.trim() })" in src

    def test_api_paths_match_docs(self):
        """docs/31 §7.1 的 7 条配置端路径必须与前端封装的字符串一致（写错就是整页不可用）。"""
        src = _src(API)
        for path in (
            "/ledger/dynamic/settings",
            "/ledger/dynamic/settings/${id}",
            "/ledger/dynamic/settings/verify",
            "/ledger/dynamic/hosts",
        ):
            assert path in src, f"api/ledgerDynamic.ts 缺路径 {path}"


# ====================================================================== 2. 保存门禁
class TestSaveGate:
    """**未试跑成功前不能保存**（docs/31 §8.4）：这是 P3 唯一的行为性约束，用源码断言守住。"""

    def test_save_requires_verified_key(self):
        src = _src(VIEW)
        assert "const canSave = computed(" in src
        gate = src[src.index("const canSave = computed(") : src.index("const effectiveRows")]
        assert "sqlVerified.value" in gate, "`canSave` 必须依赖 sqlVerified —— 否则能存进没跑通的 SQL"

    def test_verified_key_covers_ds_and_sql(self):
        """试跑结论绑定 `ds_id + sql_text`：改任一项立刻作废，必须重跑。"""
        src = _src(VIEW)
        assert "`${f.ds_id}::${f.sql_text}`" in src, "试跑结论的键必须同时包含数据源与 SQL"

    def test_failed_verify_clears_gate(self):
        src = _src(VIEW)
        # verify() 的失败分支必须把 verifiedKey 置空
        seg = src[src.index("async function verify()") : src.index("function generateColumns")]
        assert seg.count("verifiedKey.value = null") >= 1, "试跑失败必须把 verifiedKey 清空"

    def test_verify_only_sends_ds_and_sql(self):
        """前端**绝不**直连数据源：试跑入参只有 `ds_id + sql_text`（+ 可选 def_id）。"""
        src = _src(VIEW)
        assert "verifyDynamicSql({" in src
        seg = src[src.index("verifyDynamicSql({") : src.index("})", src.index("verifyDynamicSql({"))]
        for key in ("ds_id", "sql_text"):
            assert key in seg
        # 任何连接信息都不该出现
        for bad in ("password", "jdbc", "host:", "port:"):
            assert bad not in seg, f"试跑入参里不应出现 {bad}"

    def test_no_v_has_perm(self):
        """AGENTS.md 强制项：按钮可见性用 `computed` + `v-if`，不用 `v-has-perm`（异步 meta 到达即失效）。"""
        assert "v-has-perm" not in _src(VIEW)

    def test_no_direct_axios(self):
        """前端请求一律走 `@/api/http` 封装（带 token、统一错误提示）。"""
        for path in (VIEW, API):
            src = _src(path)
            assert "from 'axios'" not in src and 'from "axios"' not in src, f"{path.name} 不应直接 import axios"


# ====================================================================== 3. 端到端：配出第 1 张台账
def _frontend_payload(ds_id: int, **kw) -> dict:
    """**与 `buildPayload()` 同形**的字典（键集由上面的契约测试保证一致）。

    值按"管理员在界面上会怎么填"给：默认排序指向可排序列、不可见列的 filter_mode 为 none。
    """
    payload = {
        "name": "订单日报",
        "host_ledger_code": HOST,
        "ds_id": ds_id,
        "sql_text": "SELECT stat_date, shop_name, amount FROM orders",
        "description": "每日订单量",
        "default_sort": "-stat_date",
        "max_rows": 5000,
        "enabled": True,
        "sort": 10,
        "columns": [
            {
                "alias": "stat_date",
                "label": "统计时间",
                "kind": "datetime",
                "visible": True,
                "exportable": True,
                "sortable": True,
                "filter_mode": "none",
                "sort": 0,
                "hint": "",
            },
            {
                "alias": "shop_name",
                "label": "店铺",
                "kind": "str",
                "visible": True,
                "exportable": True,
                "sortable": False,
                "filter_mode": "like",
                "sort": 1,
                "hint": "模糊匹配",
            },
            {
                "alias": "amount",
                "label": "金额",
                "kind": "int",
                "visible": True,
                "exportable": True,
                "sortable": True,
                "filter_mode": "exact",
                "sort": 2,
                "hint": "",
            },
        ],
    }
    payload.update(kw)
    return payload


def _create_body(ds_id: int, code: str = "dl_order_daily", **kw) -> dict:
    """**新建**提交体 = `{ ...buildPayload(), code }`（前端 `createDynamicSetting({ ...payload, code })` 同形）。"""
    return {**_frontend_payload(ds_id, **kw), "code": code}


@pytest.fixture()
def flow(b3, monkeypatch):
    """b3 上下文 + 一个指向假源库的数据源（不预置台账，模拟"管理员第一次配"）。"""
    conn = FakeConn()
    conn.sqlite.executescript(
        """
        CREATE TABLE orders (stat_date TEXT, shop_name TEXT, amount INTEGER);
        INSERT INTO orders VALUES ('2026-12-14 10:00:00', '华为', 100);
        INSERT INTO orders VALUES ('2026-12-15 10:00:00', '荣耀', 200);
        """
    )
    from app.modules.ledger_dynamic import query_service as qsvc

    monkeypatch.setattr(qsvc, "_open", lambda ds: (conn, "mysql", 30))

    from app.modules.datasource.models import Datasource

    ds = Datasource(name="ds_cfg_flow", type="mysql", host="127.0.0.1", port=3306, enabled=True)
    b3.db.add(ds)
    b3.db.flush()

    b3.conn = conn
    b3.ds_id = ds.id
    return b3


class TestFirstLedgerFlow:
    """P3 验收：「能配出第 1 张动态台账并跑通」。按界面的真实顺序走一遍 HTTP。"""

    def test_verify_then_create_then_read(self, flow):
        client = flow.client()
        admin = flow.headers("admin")

        # ① 试跑（界面上点「试跑」）—— 只有 ds_id + sql_text
        verified = api_ok(
            client.post(
                f"{BASE}/ledger/dynamic/settings/verify",
                json={"ds_id": flow.ds_id, "sql_text": "SELECT stat_date, shop_name, amount FROM orders"},
                headers=admin,
            )
        )
        assert verified["ok"] is True, verified["message"]
        assert verified["columns"] == ["stat_date", "shop_name", "amount"]
        assert len(verified["sample"]) == 2
        # 样例值要给前端"按结果生成映射"用（类型猜测靠它）
        assert verified["sample"][0]["shop_name"] == "华为"

        # ② 保存（试跑通过后 `canSave` 才为真）
        created = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id), headers=admin),
            201,
        )
        assert created["code"] == "dl_order_daily"
        def_id = created["id"]
        assert [c["alias"] for c in created["columns"]] == ["stat_date", "shop_name", "amount"]

        # ③ 查看端：Tab 出现在宿主页面里，列定义随 Tab 下发（D1：不额外请求 meta）
        reader = _user_with(flow, "cfg_reader", LEDGER_PERMS)
        tabs = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=reader))
        dyn = [i for i in tabs["items"] if i["kind"] == "dynamic"]
        assert [i["code"] for i in dyn] == [created["code"]]
        assert [c["label"] for c in dyn[0]["columns"]] == ["统计时间", "店铺", "金额"]

        # ④ 业务读者点开 Tab：能查到数据（列表按默认排序 -stat_date）
        rows = api_ok(
            client.get(f"{BASE}/ledger/delivery/dynamic/{created['code']}/rows", headers=reader)
        )
        assert [r["stat_date"] for r in rows["items"]] == ["2026-12-15 10:00:00", "2026-12-14 10:00:00"]
        # 默认**不**跑 COUNT(*)：前端上"总数未知"，点「查看总数」才带 with_total（P2 设计）
        assert rows["total"] is None
        counted = api_ok(
            client.get(
                f"{BASE}/ledger/delivery/dynamic/{created['code']}/rows",
                params={"with_total": "true"},
                headers=reader,
            )
        )
        assert counted["total"] == 2
        assert counted["count_skipped"] is False

        # ⑤ 再保存一次（PUT 用同一份 payload，**不带 code**）—— 这一步若带 code 就 422
        updated = api_ok(
            client.put(
                f"{BASE}/ledger/dynamic/settings/{def_id}",
                json=_frontend_payload(flow.ds_id, name="订单日报（改）"),
                headers=admin,
            )
        )
        assert updated["name"] == "订单日报（改）"

    def test_payload_with_code_is_rejected(self, flow):
        """实证"为什么提交体不能用 `def_payload()` 回灌"：多带 `code` 直接 422。"""
        client = flow.client()
        admin = flow.headers("admin")
        created = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id), headers=admin),
            201,
        )
        bad = _frontend_payload(flow.ds_id, code=created["code"])
        resp = client.put(f"{BASE}/ledger/dynamic/settings/{created['id']}", json=bad, headers=admin)
        assert resp.status_code == 422, "带 code 的更新必须 422（extra='forbid'），不能静默改名"
        assert "code" in resp.text

    def test_settings_page_lists_it_under_host(self, flow):
        """配置页左树：按宿主页面分组，管理员新建后立刻看到（含试跑结论）。"""
        client = flow.client()
        admin = flow.headers("admin")
        created = api_ok(
            client.post(f"{BASE}/ledger/dynamic/settings", json=_create_body(flow.ds_id), headers=admin),
            201,
        )
        data = api_ok(client.get(f"{BASE}/ledger/dynamic/settings", headers=admin))
        group = next(g for g in data["groups"] if g["host_ledger_code"] == HOST)
        assert group["host_title"], "宿主分组必须有中文标题（前端左树分组名）"
        assert group["orphan"] is False
        item = next(i for i in group["items"] if i["id"] == created["id"])
        assert item["name"] == "订单日报"
        # 配置端要能看出"这张还能不能跑通"（新建时还没试跑过 → None）
        assert item["last_verified_ok"] is None


def _user_with(ctx, name: str, perms: list[str]) -> dict[str, str]:
    """临时建用户 + 角色（带指定权限码），返回请求头（与 P2 路由测试同口径）。"""
    from tests.test_b3_sample import _assign_role

    db = ctx.db
    uid = _make_user(db, username=f"dlv_{name}", display_name=name)
    role_id = _make_role_with_perms(db, code=f"dlv_role_{name}", data_scope="ALL", perm_codes=perms)
    _assign_role(db, uid, role_id)
    db.commit()
    return {"Authorization": f"Bearer {_token_for(uid)}"}
