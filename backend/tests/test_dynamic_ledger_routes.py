"""动态台账 · 路由层（docs/31 P2）：**注册顺序 + 权限继承 + Tab 契约**。

三组断言各自防一类事故：

1. `TestRouteOrder` —— `GET {base}/tabs` 被框架的 `GET {base}/{row_id}` 抢占 → 永远 422。
   这是 AGENTS.md 记录过的**第 1 类事故**，测的是**全局路由表里的下标关系**（不是"调一下看看"，
   因为失败时表现是 422 而非 404，很容易被当成参数问题查半天）。
2. `TestPermissionInheritance` —— D3 的核心：动态台账**没有自己的页面码**，可见性完全继承宿主；
   无 `menu:ledger.delivery` → `/tabs` 与 `rows` 都 403；有页面码但无 `ledger_delivery:export`
   → 导出 403 且 `can_export=false`（前端据此不渲染导出按钮）。
3. `TestSettingsApi` —— 配置端 7 个接口的鉴权与分组返回（含宿主已下线的孤儿行）。
"""
from __future__ import annotations

import pytest

from tests.test_b3_sample import B3Ctx, _assign_role, _make_role_with_perms, _make_user, _token_for, api_ok
from tests.test_dynamic_ledger_query import FakeConn

BASE = "/api/v1"

#: 台账读者的权限（有页面码 + 全部操作码）
LEDGER_PERMS = [
    "menu:ledger.delivery",
    "ledger_delivery:read",
    "ledger_delivery:write",
    "ledger_delivery:delete",
    "ledger_delivery:import",
    "ledger_delivery:export",
]
#: 只有页面码、没有导出码（A11④）
NO_EXPORT_PERMS = [p for p in LEDGER_PERMS if p != "ledger_delivery:export"]
#: 配置端权限（对齐 `sys.ledger_setting` 的 4 个操作码）
SETTINGS_PERMS = [
    "menu:sys.ledger_setting",
    "ledger_dynamic:read",
    "ledger_dynamic:write",
    "ledger_dynamic:delete",
    "ledger_dynamic:verify",
]


def _user_with(ctx: B3Ctx, name: str, perms: list[str]) -> dict[str, str]:
    """在 b3 库里临时建一个用户 + 角色（带指定权限码），返回它的请求头。"""
    db = ctx.db
    uid = _make_user(db, username=f"dl_{name}", display_name=name)
    role_id = _make_role_with_perms(db, code=f"dl_role_{name}", data_scope="ALL", perm_codes=perms)
    _assign_role(db, uid, role_id)
    db.commit()
    return {"Authorization": f"Bearer {_token_for(uid)}"}


@pytest.fixture()
def dyn(b3, monkeypatch):
    """b3 上下文 + 一张挂在 `ledger_delivery` 下的动态台账 + 假源库连接。"""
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

    ds = Datasource(name="ds_dyn_http", type="mysql", host="127.0.0.1", port=3306, enabled=True)
    b3.db.add(ds)
    b3.db.flush()

    client = b3.client()
    api_ok(
        client.post(
            f"{BASE}/ledger/dynamic/settings",
            json={
                "code": "dl_h_order",
                "name": "订单日报",
                "host_ledger_code": "ledger_delivery",
                "ds_id": ds.id,
                "sql_text": "SELECT stat_date, shop_name, amount FROM orders",
                "default_sort": "-stat_date",
                "columns": [
                    {"alias": "stat_date", "label": "统计时间", "kind": "datetime", "sortable": True},
                    {"alias": "shop_name", "label": "店铺", "kind": "str", "filter_mode": "like"},
                    {"alias": "amount", "label": "金额", "kind": "int", "sortable": True},
                ],
            },
            headers=b3.headers("admin"),
        ),
        201,
    )
    b3.conn = conn
    return b3


# ====================================================================== 1) 路由顺序
class TestRouteOrder:
    def _index(self, path: str, method: str | None = None) -> int:
        from app.main import app

        for i, route in enumerate(app.routes):
            if getattr(route, "path", None) != path:
                continue
            if method and method not in (getattr(route, "methods", set()) or set()):
                continue
            return i
        raise AssertionError(f"路由不存在：{method or ''} {path}")

    def test_tabs_registered_before_row_id(self):
        tabs = self._index(f"{BASE}/ledger/delivery/tabs")
        row = self._index(f"{BASE}/ledger/delivery/{{row_id}}")
        assert tabs < row, "`/tabs` 必须注册在框架的 `/{row_id}` 之前，否则永远 422"

    def test_dynamic_rows_registered_before_row_id(self):
        rows = self._index(f"{BASE}/ledger/delivery/dynamic/{{code}}/rows")
        row = self._index(f"{BASE}/ledger/delivery/{{row_id}}")
        assert rows < row

    def test_verify_registered_before_def_id(self):
        verify = self._index(f"{BASE}/ledger/dynamic/settings/verify", "POST")
        detail = self._index(f"{BASE}/ledger/dynamic/settings/{{def_id}}", "PUT")
        assert verify < detail, "`/settings/verify` 必须早于 `/settings/{def_id}`"

    def test_builtin_ledger_routes_still_mounted(self):
        """加了 Tab 路由后，原有台账接口**一个都不能少**（回归）。"""
        for path in ("template", "import", "export", "task-options", "bulk-link", "{row_id}"):
            self._index(f"{BASE}/ledger/delivery/{path}")

    def test_tabs_reachable_over_http(self, dyn):
        resp = dyn.client().get(f"{BASE}/ledger/delivery/tabs", headers=dyn.headers("admin"))
        api_ok(resp, 200)  # 不是 422 —— 这就是"顺序对了"的直接证据


# ====================================================================== 2) 权限继承
class TestPermissionInheritance:
    def test_without_page_code_403(self, dyn):
        """没有 `menu:ledger.delivery`：Tab 栏 / 查询 / 导出**全部 403**（D3）。"""
        headers = _user_with(dyn, "nopage", ["menu:task.list"])
        client = dyn.client()
        for url in (
            f"{BASE}/ledger/delivery/tabs",
            f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows",
            f"{BASE}/ledger/delivery/dynamic/dl_h_order/export",
        ):
            assert client.get(url, headers=headers).status_code == 403, url

    def test_page_code_grants_read(self, dyn):
        headers = _user_with(dyn, "reader", NO_EXPORT_PERMS)
        client = dyn.client()
        data = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=headers))
        assert data["host"]["can_export"] is False, "无 export 码 → 前端不该渲染导出按钮"
        assert len(data["items"]) == 2

        rows = api_ok(client.get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows", headers=headers))
        assert len(rows["items"]) == 2

    def test_export_requires_action_code(self, dyn):
        headers = _user_with(dyn, "noexport", NO_EXPORT_PERMS)
        assert dyn.client().get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/export", headers=headers).status_code == 403

    def test_export_ok_with_code(self, dyn):
        headers = _user_with(dyn, "exporter", LEDGER_PERMS)
        resp = dyn.client().get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/export", headers=headers)
        # 不走 `api_ok`：xlsx 是二进制，拼错误信息时 `.text` 会解码失败
        assert resp.status_code == 200, resp.status_code
        assert resp.headers["content-type"].startswith("application/vnd.openxmlformats")
        assert "attachment" in resp.headers["content-disposition"]
        assert resp.content[:2] == b"PK", "必须是 xlsx（zip）字节流"


# ====================================================================== 3) Tab 契约
class TestTabsContract:
    def test_first_item_is_host(self, dyn):
        data = api_ok(dyn.client().get(f"{BASE}/ledger/delivery/tabs", headers=dyn.headers("admin")))
        assert data["host"]["code"] == "ledger_delivery"
        assert data["host"]["page_key"] == "ledger.delivery"
        assert data["items"][0] == {
            "kind": "builtin",
            "code": "ledger_delivery",
            "name": "下发台账",
            "description": "",
            "sort": 0,
            "columns": [],
        }
        dyn_item = data["items"][1]
        assert dyn_item["kind"] == "dynamic" and dyn_item["code"] == "dl_h_order"
        assert [c["alias"] for c in dyn_item["columns"]] == ["stat_date", "shop_name", "amount"]
        assert dyn_item["columns"][1]["filterable"] is True, "`filterable` 派生字段必须在列定义里"

    def test_disabled_def_disappears_from_tabs(self, dyn):
        """停用后 Tab 消失，但配置页仍看得到（§5.1）。"""
        client = dyn.client()
        detail = api_ok(client.get(f"{BASE}/ledger/dynamic/settings", headers=dyn.headers("admin")))
        item = detail["groups"][0]["items"][0]
        # ⚠️ PUT 只接受 `DynamicDefUpdateIn` 的字段：回传 `id` / `code` / 派生的 `filterable`
        #    会被 `extra="forbid"` 拒（这正是 P1 要的行为，前端提交必须是干净的编辑体）
        payload = {
            "name": item["name"],
            "host_ledger_code": item["host_ledger_code"],
            "ds_id": item["ds_id"],
            "sql_text": item["sql_text"],
            "description": item["description"],
            "default_sort": item["default_sort"],
            "max_rows": item["max_rows"],
            "enabled": False,
            "sort": item["sort"],
            "columns": [
                {k: c[k] for k in ("alias", "label", "kind", "visible", "exportable", "sortable", "filter_mode", "sort", "hint")}
                for c in item["columns"]
            ],
        }
        api_ok(client.put(f"{BASE}/ledger/dynamic/settings/{item['id']}", json=payload, headers=dyn.headers("admin")))

        tabs = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=dyn.headers("admin")))
        assert [i["code"] for i in tabs["items"]] == ["ledger_delivery"]
        # 配置页仍可见
        groups = api_ok(client.get(f"{BASE}/ledger/dynamic/settings", headers=dyn.headers("admin")))
        assert groups["groups"][0]["items"][0]["enabled"] is False

    def test_rows_paging_and_sort(self, dyn):
        data = api_ok(
            dyn.client().get(
                f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows?page_size=1&sort=amount",
                headers=dyn.headers("admin"),
            )
        )
        assert [r["amount"] for r in data["items"]] == [100]
        assert data["truncated"] is True and data["has_more"] is True
        assert data["total"] is None, "总数默认不算"

    def test_rows_unknown_code_404(self, dyn):
        resp = dyn.client().get(f"{BASE}/ledger/delivery/dynamic/dl_nope/rows", headers=dyn.headers("admin"))
        assert resp.status_code == 404
        assert resp.json()["code"] == "DYNAMIC_LEDGER_NOT_FOUND"

    def test_filters_over_http(self, dyn):
        data = api_ok(
            dyn.client().get(
                f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows",
                params={"filters": '{"shop_name":{"v":"华"}}'},
                headers=dyn.headers("admin"),
            )
        )
        assert [r["shop_name"] for r in data["items"]] == ["华为"]

    def test_page_size_over_cap_422(self, dyn):
        resp = dyn.client().get(
            f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows?page_size=500", headers=dyn.headers("admin")
        )
        assert resp.status_code == 422, "page_size ≤ 200（Query 层直接拒）"


# ====================================================================== 4) 配置端
class TestSettingsApi:
    def test_list_grouped_by_host(self, dyn):
        data = api_ok(dyn.client().get(f"{BASE}/ledger/dynamic/settings", headers=dyn.headers("admin")))
        assert data["groups"][0]["host_ledger_code"] == "ledger_delivery"
        assert data["groups"][0]["host_title"] == "下发台账"
        assert data["groups"][0]["orphan"] is False
        assert data["hosts"][0]["code"] == "ledger_delivery"
        assert data["total"] == 1

    def test_operator_403(self, dyn):
        """operator 默认拿不到 `sys.ledger_setting`（P1 已把它整组设为系统专用）。"""
        for url in (f"{BASE}/ledger/dynamic/settings", f"{BASE}/ledger/dynamic/hosts"):
            assert dyn.client().get(url, headers=dyn.headers("alice")).status_code == 403, url

    def test_settings_reader_can_read_not_write(self, dyn):
        headers = _user_with(dyn, "cfg_read", ["menu:sys.ledger_setting", "ledger_dynamic:read"])
        client = dyn.client()
        api_ok(client.get(f"{BASE}/ledger/dynamic/settings", headers=headers))
        resp = client.post(
            f"{BASE}/ledger/dynamic/settings",
            json={
                "code": "dl_nope",
                "name": "无权限",
                "host_ledger_code": "ledger_delivery",
                "ds_id": 1,
                "sql_text": "SELECT 1 AS a",
                "columns": [{"alias": "a", "label": "A", "kind": "int"}],
            },
            headers=headers,
        )
        assert resp.status_code == 403

    def test_verify_endpoint_returns_conclusion(self, dyn):
        """试跑：成功给出列名/样例/耗时；**失败也返回 200 + ok=false**（管理员要看错误原文）。"""
        client = dyn.client()
        ok = api_ok(
            client.post(
                f"{BASE}/ledger/dynamic/settings/verify",
                json={"ds_id": 1, "sql_text": "SELECT stat_date, shop_name FROM orders"},
                headers=dyn.headers("admin"),
            )
        )
        assert ok["ok"] is True and ok["columns"] == ["stat_date", "shop_name"]
        assert ok["sample"] and ok["elapsed_ms"] >= 0

        bad = api_ok(
            client.post(
                f"{BASE}/ledger/dynamic/settings/verify",
                json={"ds_id": 1, "sql_text": "UPDATE orders SET amount = 0"},
                headers=dyn.headers("admin"),
            )
        )
        assert bad["ok"] is False
        assert bad["error_code"] == "DYNAMIC_LEDGER_SQL_NOT_READONLY"

    def test_verify_records_conclusion_on_def(self, dyn):
        client = dyn.client()
        listing = api_ok(client.get(f"{BASE}/ledger/dynamic/settings", headers=dyn.headers("admin")))
        item = listing["groups"][0]["items"][0]
        assert item["last_verified_ok"] is None
        api_ok(
            client.post(
                f"{BASE}/ledger/dynamic/settings/verify",
                json={
                    "ds_id": item["ds_id"],
                    "sql_text": item["sql_text"],
                    "def_id": item["id"],
                },
                headers=dyn.headers("admin"),
            )
        )
        again = api_ok(client.get(f"{BASE}/ledger/dynamic/settings/{item['id']}", headers=dyn.headers("admin")))
        assert again["last_verified_ok"] is True
        assert again["last_verified_at"] is not None

    def test_create_rejects_other_host(self, dyn):
        resp = dyn.client().post(
            f"{BASE}/ledger/dynamic/settings",
            json={
                "code": "dl_bad_host",
                "name": "错宿主",
                "host_ledger_code": "ledger_nope",
                "ds_id": 1,
                "sql_text": "SELECT 1 AS a",
                "columns": [{"alias": "a", "label": "A", "kind": "int"}],
            },
            headers=dyn.headers("admin"),
        )
        assert resp.status_code == 422
        assert resp.json()["code"] == "DYNAMIC_LEDGER_HOST_INVALID"
