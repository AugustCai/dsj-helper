"""内置台账配置化 · 手工验收 A1–A10 的自动化版本（docs/33 §11.2 P3 收口）。

每条用例对应验收清单的一项，按真实 HTTP 链路（配置端 + 台账查看端 + 导入 worker）执行：

| 用例 | 验收项 |
|---|---|
| `test_a1_*` | 改 Tab 文案只影响 Tab，不改页面标题/菜单/导出名 |
| `test_a2_*` | 内置字段改显示名；旧模板（旧表头）仍能导入；接口字段 key 不变 |
| `test_a3_*` | 隐藏内置字段：界面/模板/导出/搜索均无，但值仍在库；必填字段不可隐藏 |
| `test_a4_*` | 新增自定义 str 字段：即时生效、录入、筛选、排序（NULL 最后）、导出/模板 |
| `test_a5_*` | 自定义 date/int/choice/bool/text 五类：控件/序列化/筛选/导出/`text` 不可筛选 |
| `test_a6_*` | 关闭内置字段排序/筛选：meta 生效、非法 `?sort=` 忽略、筛选参数忽略 |
| `test_a7_*` | 删除有值自定义字段 409；隐藏保留数据；空字段可删 |
| `test_a8_*` | 非管理员（无 `ledger_builtin:write`）写接口 403；读与台账查看行为不变 |
| `test_a9_*` | 导出上限仍为 50000（5 万行性能基准由 `test_ledger_builtin_perf.py` 覆盖，`LEDGER_PERF=1`） |
| `test_a10_*` | 动态台账（Tab/筛选/导出/权限继承）不受内置台账配置影响 |

性能基准 A9 的实际性能测量见 `tests/test_ledger_builtin_perf.py`（5 万行，阈值 ≤ 2s），
该文件默认跳过、由 `LEDGER_PERF=1` 显式开启；本文件只守导出上限常量与契约。
"""
from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any, Callable

from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.permissions import CurrentUser
from tests.test_b3_sample import _assign_role, _make_role_with_perms, _make_user, _token_for, api_ok
from tests.test_dynamic_ledger_routes import dyn  # noqa: F401 - 供 TestA10 用作 pytest 夹具

BASE = "/api/v1"
CODE = "ledger_delivery"


# ====================================================================== 通用工具
def _delivery_body(**over: Any) -> dict[str, Any]:
    base = {
        "subject": "订单明细下发",
        "receiver": "某市大数据中心",
        "source_cn_name": "订单明细",
        "source_en_name": "dwd_order_detail",
        "file_path": "/data/delivery/2026/12",
        "delivered_at": "2026-12-10",
    }
    base.update(over)
    return base


def _create_custom_field(client, h: dict[str, str], label: str, kind: str, **over: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "label": label,
        "kind": kind,
        "required": False,
        "visible": True,
        "sortable": True,
        "filterable": True,
        "searchable": False,
    }
    if kind == "choice":
        payload["choices"] = [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}]
        payload["hint"] = "验收测试枚举"
    payload.update(over)
    r = client.post(f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields", json=payload, headers=h)
    assert r.status_code == 201, r.text
    return next(f for f in r.json()["fields"] if f["is_custom"] and f["label"] == label)


def _builtin_fields_payload(client, h: dict[str, str]) -> dict[str, Any]:
    detail = client.get(f"{BASE}/ledger/builtin/settings/{CODE}", headers=h).json()
    items = []
    for i, f in enumerate([x for x in detail["fields"] if not x.get("is_custom")]):
        items.append(
            {
                "field_key": f["key"],
                "label": f["label"],
                "visible": f["visible"],
                "sort": i,
                "sortable": f["sortable"],
                "filterable": f["filterable"],
                "searchable": f["searchable"],
            }
        )
    return {"fields": items}


def _put_builtin_fields(client, h: dict[str, str], mutate: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    payload = _builtin_fields_payload(client, h)
    if mutate is not None:
        for item in payload["fields"]:
            mutate(item)
    r = client.put(f"{BASE}/ledger/builtin/settings/{CODE}/fields", json=payload, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def _meta(client, h: dict[str, str]) -> dict[str, Any]:
    return api_ok(client.get(f"{BASE}/ledger/meta/{CODE}", headers=h))


def _meta_by_key(client, h: dict[str, str]) -> dict[str, dict[str, Any]]:
    return {f["key"]: f for f in _meta(client, h)["fields"]}


def _list_subjects(client, h: dict[str, str], params: dict[str, Any] | None = None, prefix: str = "delivery") -> list[str]:
    r = client.get(f"{BASE}/ledger/{prefix}", params=params or {}, headers=h)
    assert r.status_code == 200, r.text
    return [x["subject"] for x in r.json()["items"]]


def _ids(client, h: dict[str, str], params: dict[str, Any] | None = None) -> list[int]:
    r = client.get(f"{BASE}/ledger/delivery", params=params or {}, headers=h)
    assert r.status_code == 200, r.text
    return [x["id"] for x in r.json()["items"]]


def _xlsx_headers(content: bytes) -> list[str]:
    ws = load_workbook(io.BytesIO(content)).active
    return [str(c.value) for c in ws[1] if c.value is not None]


def _xlsx_rows(content: bytes) -> list[dict[str, Any]]:
    ws = load_workbook(io.BytesIO(content)).active
    headers = [str(c.value) for c in ws[1]]
    out = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        out.append(dict(zip(headers, row)))
    return out


def _import_xlsx(b3, headers: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    """走真实导入 worker（适配器 bind_db 按当前配置解析）。"""
    from app.modules.importer import service as imp

    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    user = CurrentUser(
        id=1, username="admin", display_name="管理员", org_id=None, is_admin=True, roles=["admin"], permissions=set(), data_scope="ALL"
    )
    imp.create_job(b3.db, user, file_name="acceptance.xlsx", size=len(buf.getvalue()), biz_type=CODE)
    b3.db.commit()
    stats = imp.run_one(b3.db, file_stream=io.BytesIO(buf.getvalue()))
    assert stats is not None, "没有可执行的导入任务"
    return stats


# ====================================================================== A1 Tab 文案
class TestA1TabName:
    def test_a1_tab_name_only_affects_tab(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        r = client.put(
            f"{BASE}/ledger/builtin/settings/{CODE}",
            json={"tab_name": "数据下发", "default_sort": None},
            headers=h,
        )
        assert r.status_code == 200, r.text

        # Tab 显示新文案
        tabs = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=h))
        assert tabs["host"]["title"] == "数据下发"
        assert tabs["items"][0]["kind"] == "builtin" and tabs["items"][0]["name"] == "数据下发"

        # 页面标题 / 目录名 / 抽屉标题（meta.title）保持「下发台账」
        assert _meta(client, h)["title"] == "下发台账"
        specs = api_ok(client.get(f"{BASE}/ledger/specs", headers=h))["items"]
        assert next(s for s in specs if s["code"] == CODE)["title"] == "下发台账"
        # 导出文件名仍为 spec.title
        exp = client.get(f"{BASE}/ledger/delivery/export", headers=h)
        assert exp.status_code == 200
        assert "%E4%B8%8B%E5%8F%91%E5%8F%B0%E8%B4%A6" in exp.headers.get("content-disposition", "") or "下发台账" in exp.headers.get("content-disposition", "")

        # 刷新（再次请求）保持
        tabs_again = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=h))
        assert tabs_again["host"]["title"] == "数据下发"

        # 恢复默认
        api_ok(client.put(f"{BASE}/ledger/builtin/settings/{CODE}", json={"tab_name": None, "default_sort": None}, headers=h))
        assert api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=h))["host"]["title"] == "下发台账"


# ====================================================================== A2 字段改名 + 旧模板兼容
class TestA2Rename:
    def test_a2_rename_field_keeps_key_and_accepts_old_template(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        def mutate(it: dict[str, Any]) -> None:
            if it["field_key"] == "receiver_contact":
                it["label"] = "联系人"

        saved = _put_builtin_fields(client, h, mutate)
        by_key = {f["key"]: f for f in saved["fields"]}
        assert by_key["receiver_contact"]["label"] == "联系人"
        assert by_key["receiver_contact"]["key"] == "receiver_contact"  # 接口字段 key 不变

        meta = _meta_by_key(client, h)
        assert meta["receiver_contact"]["label"] == "联系人"

        # 提交体仍用原 key
        created = client.post(
            f"{BASE}/ledger/delivery",
            json=_delivery_body(subject="改名后的行", receiver_contact="张三"),
            headers=h,
        )
        assert created.status_code == 201, created.text
        assert created.json()["receiver_contact"] == "张三"

        # 列表 / 模板 / 导出表头显示新名「联系人」，不再出现「接收方联系人」
        tpl = client.get(f"{BASE}/ledger/delivery/template", headers=h)
        tpl_headers = _xlsx_headers(tpl.content)
        assert any(x.startswith("联系人") for x in tpl_headers), tpl_headers
        assert not any("接收方联系人" in x for x in tpl_headers), tpl_headers

        exp = client.get(f"{BASE}/ledger/delivery/export", headers=h)
        exp_headers = _xlsx_headers(exp.content)
        assert "联系人" in exp_headers and "接收方联系人" not in exp_headers, exp_headers

        # 旧模板（旧表头「接收方联系人」）仍可导入，值落到 receiver_contact
        stats = _import_xlsx(
            b3,
            ["主题*", "接收方*", "推送数据源中文名称*", "英文名称*", "文件目录*", "下发时间*", "接收方联系人"],
            [["旧模板导入行", "某单位", "订单明细", "dwd_order_detail", "/data/old", "2026-12-11", "李四"]],
        )
        assert stats["status"] == "success" and stats["success_rows"] == 1, stats
        items = client.get(f"{BASE}/ledger/delivery", params={"keyword": "旧模板导入行"}, headers=h).json()["items"]
        assert len(items) == 1 and items[0]["receiver_contact"] == "李四", items


# ====================================================================== A3 隐藏内置字段
class TestA3Hide:
    def test_a3_hide_remark_keeps_data_and_required_cannot_hide(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        created = client.post(
            f"{BASE}/ledger/delivery",
            json=_delivery_body(subject="隐藏字段验证行", remark="隐藏后备注XYZ"),
            headers=h,
        )
        assert created.status_code == 201, created.text
        rid = created.json()["id"]

        def hide_remark(it: dict[str, Any]) -> None:
            if it["field_key"] == "remark":
                it["visible"] = False

        saved = _put_builtin_fields(client, h, hide_remark)
        remark_cfg = next(f for f in saved["fields"] if f["key"] == "remark")
        assert remark_cfg["visible"] is False
        assert remark_cfg["sortable"] is False and remark_cfg["filterable"] is False and remark_cfg["searchable"] is False

        # meta / 模板 / 导出均无该字段
        meta_keys = _meta(client, h)["fields"]
        assert "remark" not in {f["key"] for f in meta_keys}
        tpl_headers = _xlsx_headers(client.get(f"{BASE}/ledger/delivery/template", headers=h).content)
        assert not any("备注" in x for x in tpl_headers), tpl_headers
        exp_headers = _xlsx_headers(client.get(f"{BASE}/ledger/delivery/export", headers=h).content)
        assert not any("备注" in x for x in exp_headers), exp_headers

        # 已存数据仍在库（GET 仍返回值）；关键词不再搜索隐藏字段
        detail = api_ok(client.get(f"{BASE}/ledger/delivery/{rid}", headers=h))
        assert detail["remark"] == "隐藏后备注XYZ"
        assert api_ok(client.get(f"{BASE}/ledger/delivery", params={"keyword": "隐藏后备注XYZ"}, headers=h))["total"] == 0

        # 尝试隐藏必填字段「主题」→ 拒绝
        def hide_subject(it: dict[str, Any]) -> None:
            if it["field_key"] == "subject":
                it["visible"] = False

        bad = _put_builtin_fields_expect_fail(client, h, hide_subject)
        assert bad.status_code == 422 and bad.json()["code"] == "LEDGER_FIELD_REQUIRED_HIDE_FORBIDDEN"

        # 重新显示（恢复默认）后原值出现
        api_ok(client.put(f"{BASE}/ledger/builtin/settings/{CODE}/fields/reset", headers=h))
        assert "remark" in _meta_by_key(client, h)
        items = client.get(f"{BASE}/ledger/delivery", params={"keyword": "隐藏字段验证行"}, headers=h).json()["items"]
        assert items and items[0]["remark"] == "隐藏后备注XYZ"


def _put_builtin_fields_expect_fail(client, h: dict[str, str], mutate: Callable[[dict[str, Any]], None]):
    payload = _builtin_fields_payload(client, h)
    for item in payload["fields"]:
        mutate(item)
    return client.put(f"{BASE}/ledger/builtin/settings/{CODE}/fields", json=payload, headers=h)


# ====================================================================== A4 新增自定义 str 字段
class TestA4CustomStr:
    def test_a4_custom_batch_field_full_flow(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        f = _create_custom_field(client, h, "下发批次", "str", max_len=64)
        key = f["key"]
        assert key.startswith("cf_") and f["filterable"] is True and f["sortable"] is True

        # 无需重启立即出现在 meta
        meta = _meta_by_key(client, h)
        assert key in meta and meta[key]["label"] == "下发批次" and meta[key]["kind"] == "str"

        # 录入（第 3 行不填）
        for subject, batch, day in (
            ("A 行", "P-001", "2026-12-10"),
            ("B 行", "P-002", "2026-12-11"),
            ("C 行", None, "2026-12-12"),
        ):
            payload: dict[str, Any] = {"subject": subject, "delivered_at": day}
            if batch is not None:
                payload[key] = batch
            r = client.post(f"{BASE}/ledger/delivery", json=_delivery_body(**payload), headers=h)
            assert r.status_code == 201, r.text
            if batch is not None:
                assert r.json()[key] == batch

        # 筛选等值命中
        assert _list_subjects(client, h, {key: "P-002"}) == ["B 行"]
        # 排序升降序生效且空值排最后
        assert _list_subjects(client, h, {"sort": key}) == ["A 行", "B 行", "C 行"]
        assert _list_subjects(client, h, {"sort": "-" + key}) == ["B 行", "A 行", "C 行"]

        # 导出 / 模板包含该列
        exp_headers = _xlsx_headers(client.get(f"{BASE}/ledger/delivery/export", headers=h).content)
        assert "下发批次" in exp_headers, exp_headers
        exp_rows = _xlsx_rows(client.get(f"{BASE}/ledger/delivery/export", headers=h).content)
        assert {r.get("下发批次") for r in exp_rows} == {"P-001", "P-002", None}
        tpl_headers = _xlsx_headers(client.get(f"{BASE}/ledger/delivery/template", headers=h).content)
        assert "下发批次" in tpl_headers, tpl_headers


# ====================================================================== A5 自定义五类字段
class TestA5CustomKinds:
    def test_a5_date_int_choice_bool_text(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        f_date = _create_custom_field(client, h, "截止日", "date")
        f_int = _create_custom_field(client, h, "数量", "int", min_value=0, max_value=1000)
        f_choice = _create_custom_field(client, h, "级别", "choice")
        f_bool = _create_custom_field(client, h, "已确认", "bool")
        f_text = _create_custom_field(client, h, "说明", "text", max_len=200)

        meta = _meta_by_key(client, h)
        assert meta[f_date["key"]]["kind"] == "date"
        assert meta[f_int["key"]]["kind"] == "int" and meta[f_int["key"]]["min"] == 0 and meta[f_int["key"]]["max"] == 1000
        assert meta[f_choice["key"]]["kind"] == "choice"
        assert [c["label"] for c in meta[f_choice["key"]]["choices"]] == ["甲", "乙"]
        assert meta[f_bool["key"]]["kind"] == "bool"
        assert meta[f_text["key"]]["kind"] == "text" and meta[f_text["key"]]["filterable"] is False, "text 不可筛选"

        bodies = [
            (
                "行1",
                {f_date["key"]: "2026-12-20", f_int["key"]: 100, f_choice["key"]: "甲", f_bool["key"]: True, f_text["key"]: "长文本一号"},
            ),
            (
                "行2",
                {f_date["key"]: "2026-12-22", f_int["key"]: 200, f_choice["key"]: "b", f_bool["key"]: False, f_text["key"]: "长文本二号"},
            ),
            ("行3", {}),
        ]
        for subj, extra in bodies:
            r = client.post(f"{BASE}/ledger/delivery", json=_delivery_body(subject=subj, **extra), headers=h)
            assert r.status_code == 201, r.text
            body = r.json()
            if subj == "行1":
                assert body[f_date["key"] + "_on"] == "2026-12-20"
                assert body[f_choice["key"]] == "a" and body[f_choice["key"] + "_label"] == "甲"
                assert body[f_bool["key"]] is True and body[f_int["key"]] == 100
                assert body[f_text["key"]] == "长文本一号"

        # 区间 / 等值筛选
        assert _list_subjects(client, h, {f_date["key"] + "_from": "2026-12-20", f_date["key"] + "_to": "2026-12-20"}) == ["行1"]
        assert _list_subjects(client, h, {f_int["key"] + "_min": 150}) == ["行2"]
        assert _list_subjects(client, h, {f_choice["key"]: "甲"}) == ["行1"]
        assert _list_subjects(client, h, {f_choice["key"]: "b"}) == ["行2"]
        assert _list_subjects(client, h, {f_bool["key"]: "true"}) == ["行1"]
        # text 不提供筛选：传了参数也被忽略（返回全部 3 行）
        assert len(_list_subjects(client, h, {f_text["key"]: "长文本一号"})) == 3

        # 导出：表头含各列，choice 写中文
        exp = client.get(f"{BASE}/ledger/delivery/export", headers=h)
        headers = _xlsx_headers(exp.content)
        for label in ("截止日", "数量", "级别", "已确认", "说明"):
            assert label in headers, headers
        rows = _xlsx_rows(exp.content)
        by_subject = {r["主题"]: r for r in rows}
        assert by_subject["行1"]["级别"] == "甲"
        assert by_subject["行2"]["级别"] == "乙"
        assert by_subject["行1"]["已确认"] in ("是", True)
        date_cell = by_subject["行1"]["截止日"]
        date_text = date_cell.isoformat() if hasattr(date_cell, "isoformat") else str(date_cell)
        assert date_text.startswith("2026-12-20"), date_cell
        assert by_subject["行1"]["说明"] == "长文本一号"


# ====================================================================== A6 关闭内置排序 / 筛选
class TestA6DisableBuiltin:
    def test_a6_disable_inline_sort_and_filter(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        # 主题降序（C,B,A）与默认排序（-delivered_at：B,A,C）明确不同
        for subject, receiver, day in (
            ("B", "单位甲", "2026-12-12"),
            ("C", "单位乙", "2026-12-10"),
            ("A", "单位丙", "2026-12-11"),
        ):
            r = client.post(
                f"{BASE}/ledger/delivery",
                json=_delivery_body(subject=subject, receiver=receiver, delivered_at=day),
                headers=h,
            )
            assert r.status_code == 201, r.text

        default_ids = _ids(client, h)
        default_subjects = _list_subjects(client, h)
        assert default_subjects == ["B", "A", "C"], default_subjects
        # 此时 subject 可排序（升序 A,B,C / 降序 C,B,A）
        assert _list_subjects(client, h, {"sort": "subject"}) == ["A", "B", "C"]
        assert _list_subjects(client, h, {"sort": "-subject"}) == ["C", "B", "A"]
        # 此时 receiver 可筛选
        assert _list_subjects(client, h, {"receiver": "单位甲"}) == ["B"]

        def mutate(it: dict[str, Any]) -> None:
            if it["field_key"] == "subject":
                it["sortable"] = False
            if it["field_key"] == "receiver":
                it["filterable"] = False

        _put_builtin_fields(client, h, mutate)
        meta = _meta_by_key(client, h)
        assert meta["subject"]["sortable"] is False
        assert meta["receiver"]["filterable"] is False

        # 非法 ?sort=subject 被忽略 → 回落默认排序（-delivered_at）
        assert _list_subjects(client, h, {"sort": "subject"}) == default_subjects
        assert _list_subjects(client, h, {"sort": "-subject"}) == default_subjects
        assert _ids(client, h, {"sort": "subject"}) == default_ids
        # 不可筛选字段的参数被忽略 → 返回全部 3 行
        assert len(_list_subjects(client, h, {"receiver": "单位甲"})) == 3


# ====================================================================== A7 删除自定义字段
class TestA7DeleteCustomField:
    def test_a7_delete_guard_hide_and_empty_delete(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        f_used = _create_custom_field(client, h, "有值字段", "str")
        r = client.post(
            f"{BASE}/ledger/delivery",
            json=_delivery_body(subject="带自定义值的行", **{f_used["key"]: "V1"}),
            headers=h,
        )
        assert r.status_code == 201, r.text

        # 有值删除 → 409 提示改用隐藏
        d1 = client.delete(f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields/{f_used['custom_id']}", headers=h)
        assert d1.status_code == 409 and d1.json()["code"] == "LEDGER_CUSTOM_FIELD_HAS_DATA", d1.text

        # 隐藏后数据保留；隐藏状态仍不可删
        r = client.put(
            f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields/{f_used['custom_id']}",
            json={"visible": False},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert f_used["key"] not in _meta_by_key(client, h)
        d2 = client.delete(f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields/{f_used['custom_id']}", headers=h)
        assert d2.status_code == 409, d2.text
        items = client.get(f"{BASE}/ledger/delivery", params={"keyword": "带自定义值的行"}, headers=h).json()["items"]
        assert items and items[0][f_used["key"]] == "V1", "隐藏字段数据仍在"

        # 重新显示 → 原值出现
        api_ok(
            client.put(
                f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields/{f_used['custom_id']}",
                json={"visible": True},
                headers=h,
            )
        )
        assert f_used["key"] in _meta_by_key(client, h)
        items = client.get(f"{BASE}/ledger/delivery", params={"keyword": "带自定义值的行"}, headers=h).json()["items"]
        assert items[0][f_used["key"]] == "V1"

        # 无值字段可彻底删除
        f_empty = _create_custom_field(client, h, "空字段", "str")
        assert f_empty["key"] in _meta_by_key(client, h)
        deleted = client.delete(f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields/{f_empty['custom_id']}", headers=h)
        assert deleted.status_code == 200, deleted.text
        assert f_empty["key"] not in _meta_by_key(client, h)


# ====================================================================== A8 权限
class TestA8Permissions:
    def test_a8_non_admin_write_forbidden_read_unchanged(self, b3):
        db = b3.db
        uid = _make_user(db, username="acc_reader", display_name="只读用户")
        rid = _make_role_with_perms(
            db,
            code="acc_reader_role",
            data_scope="ALL",
            perm_codes=[
                "menu:sys.ledger_setting",
                "ledger_dynamic:read",
                "menu:ledger.delivery",
                "ledger_delivery:read",
            ],
        )
        _assign_role(db, uid, rid)
        db.commit()
        hr = {"Authorization": f"Bearer {_token_for(uid)}"}
        client = b3.client()

        # 读接口可用；台账查看可用；台账写入仍 403（权限行为不变）
        assert client.get(f"{BASE}/ledger/builtin/settings", headers=hr).status_code == 200
        assert client.get(f"{BASE}/ledger/builtin/settings/{CODE}", headers=hr).status_code == 200
        assert client.get(f"{BASE}/ledger/delivery", headers=hr).status_code == 200
        assert client.post(f"{BASE}/ledger/delivery", json=_delivery_body(), headers=hr).status_code == 403

        # 所有配置写接口 403（无 ledger_builtin:write）
        fields_payload = {"fields": []}  # 鉴权先于校验；不需要合法体
        writes = [
            ("PUT", f"{BASE}/ledger/builtin/settings/{CODE}", {"tab_name": "越权", "default_sort": None}),
            ("PUT", f"{BASE}/ledger/builtin/settings/{CODE}/fields", fields_payload),
            ("PUT", f"{BASE}/ledger/builtin/settings/{CODE}/fields/reset", None),
            ("POST", f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields", {"label": "越权字段", "kind": "str"}),
            ("PUT", f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields/1", {"label": "越权改名"}),
            ("DELETE", f"{BASE}/ledger/builtin/settings/{CODE}/custom-fields/1", None),
        ]
        for method, url, body in writes:
            resp = client.request(method, url, json=body, headers=hr)
            assert resp.status_code == 403, f"{method} {url} -> {resp.status_code}: {resp.text}"

        # 配置未被越权修改
        detail = api_ok(client.get(f"{BASE}/ledger/builtin/settings/{CODE}", headers=b3.headers("admin")))
        assert detail["tab_name"] == "下发台账"
        assert detail["fields"]


# ====================================================================== A9 导出上限 + 基准契约
class TestA9ExportAndPerfContract:
    def test_a9_export_limit_unchanged(self):
        from app.modules.ledger.constants import EXPORT_MAX_ROWS
        from app.modules.ledger.router_base import _export_limit

        assert EXPORT_MAX_ROWS == 50000
        assert _export_limit() == 50000

    def test_a9_perf_benchmark_file_covers_50k_target(self):
        perf = Path(__file__).with_name("test_ledger_builtin_perf.py")
        src = perf.read_text(encoding="utf-8")
        assert "LEDGER_PERF" in src
        assert 'os.environ.get("LEDGER_PERF_ROWS", "50000")' in src
        assert 'os.environ.get("LEDGER_PERF_TARGET_MS", "2000")' in src
        assert "custom int sort" in src and "custom str filter" in src and "custom keyword" in src


# ====================================================================== A10 动态台账回归
class TestA10DynamicRegression:
    def test_a10_dynamic_tab_rows_export_unaffected(self, dyn):
        client = dyn.client()
        h = dyn.headers("admin")

        tabs0 = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=h))
        assert tabs0["host"]["title"] == "下发台账"
        assert [i["kind"] for i in tabs0["items"]] == ["builtin", "dynamic"]
        dyn_tab0 = tabs0["items"][1]
        assert dyn_tab0["code"] == "dl_h_order" and dyn_tab0["name"] == "订单日报"
        rows0 = api_ok(client.get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows", headers=h))
        assert len(rows0["items"]) == 2
        exp0 = client.get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/export", headers=h)
        assert exp0.status_code == 200 and exp0.content[:2] == b"PK"

        # 修改内置台账配置：Tab 文案 + 隐藏备注字段
        api_ok(client.put(f"{BASE}/ledger/builtin/settings/{CODE}", json={"tab_name": "数据下发", "default_sort": None}, headers=h))

        def hide_remark(it: dict[str, Any]) -> None:
            if it["field_key"] == "remark":
                it["visible"] = False

        _put_builtin_fields(client, h, hide_remark)
        meta = _meta_by_key(client, h)
        assert "remark" not in meta

        # 动态 Tab / 行数据 / 导出均不受影响
        tabs1 = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=h))
        assert tabs1["host"]["title"] == "数据下发" and tabs1["items"][0]["name"] == "数据下发"
        assert tabs1["items"][1] == dyn_tab0, "内置配置不得改动动态 Tab 定义"
        rows1 = api_ok(client.get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows", headers=h))
        assert rows1["items"] == rows0["items"]
        exp1 = client.get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/export", headers=h)
        assert exp1.status_code == 200 and exp1.content[:2] == b"PK"

        # 动态台账权限继承不受影响：无页面码 403，有页面码可读
        from tests.test_dynamic_ledger_routes import _user_with

        no_page = _user_with(dyn, "acc_nopage", ["menu:task.list"])
        assert client.get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows", headers=no_page).status_code == 403
        reader = _user_with(dyn, "acc_dynreader", ["menu:ledger.delivery", "ledger_delivery:read"])
        r_reader = client.get(f"{BASE}/ledger/delivery/dynamic/dl_h_order/rows", headers=reader)
        assert r_reader.status_code == 200

        # 恢复默认后内置台账回到原样；其它无配置台账（天算）行为不变
        api_ok(client.put(f"{BASE}/ledger/builtin/settings/{CODE}", json={"tab_name": None, "default_sort": None}, headers=h))
        api_ok(client.put(f"{BASE}/ledger/builtin/settings/{CODE}/fields/reset", headers=h))
        tabs2 = api_ok(client.get(f"{BASE}/ledger/delivery/tabs", headers=h))
        assert tabs2["host"]["title"] == "下发台账"
        assert [i["kind"] for i in tabs2["items"]] == ["builtin", "dynamic"]
        assert api_ok(client.get(f"{BASE}/ledger/meta/ledger_tiansuan", headers=h))["title"] == "天算台账"
        assert api_ok(client.get(f"{BASE}/ledger/tiansuan", headers=h))["total"] == 0
