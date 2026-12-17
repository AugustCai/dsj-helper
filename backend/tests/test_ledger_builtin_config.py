"""内置台账配置化 · 后端（docs/33 P1）：解析层 / 配置服务 / HTTP 全链路 / 权限 / 迁移。

覆盖范围（P1 = 内置字段显示配置 + Tab 文案 + 默认排序覆盖，不含自定义字段）：
- 零配置 == spec 原行为；配置即生效（每次请求解析，不需要重启）；
- 显示名 / 显隐 / 顺序 / 可排序 / 可筛选 / 可搜索 覆盖，及全部不变量 V1~V6；
- Tab 文案只影响 `GET {base}/tabs` 宿主项，不改 meta.title / 菜单 / 导出文件名；
- 隐藏字段：界面/筛选/排序/关键词/导入/导出隐藏，但 GET 仍返回已存值（非脱敏）；
- 导入适配器运行期解析（`bind_db` 钩子）；模板/导出表头同源；
- 权限：新增 `ledger_builtin:write` 默认仅 admin；读接口仍走 `sys.ledger_setting` 页面码；
- 迁移 0026 幂等 + 权限快照与 permission_def 一致。
"""
from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.errors import AppError
from app.core.permissions import CurrentUser
from app.core.timeutil import now_utc
from app.modules.ledger import service_base as svc
from app.modules.ledger.spec import get_spec
from app.modules.ledger_config import service as cfg_svc
from app.modules.ledger_config.models import LedgerFieldCfg, LedgerViewCfg
from app.modules.ledger_config.resolver import resolve_spec
from app.modules.ledger_config.schemas import BuiltinFieldsUpdateIn, BuiltinFieldItemIn, BuiltinViewUpdateIn


# ====================================================================== 夹具/工具
def _admin() -> CurrentUser:
    return CurrentUser(
        id=1,
        username="admin",
        display_name="管理员",
        org_id=None,
        is_admin=True,
        roles=["admin"],
        permissions=set(),
        data_scope="ALL",
    )


def _fields_from_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """把详情返回的当前字段状态转成 PUT /fields 提交体（全默认 = 零覆盖）。"""
    return {
        "fields": [
            {
                "field_key": f["key"],
                "label": f["label"],
                "visible": f["visible"],
                "sort": i,
                "sortable": f["sortable"],
                "filterable": f["filterable"],
                "searchable": f["searchable"],
            }
            for i, f in enumerate(detail["fields"])
        ]
    }


def _item(payload: dict[str, Any], key: str) -> dict[str, Any]:
    for f in payload["fields"]:
        if f["field_key"] == key:
            return f
    raise AssertionError(f"field {key} not in payload")


# ====================================================================== 1) 解析层
class TestResolver:
    def test_zero_config_equals_spec(self, db):
        spec = get_spec("ledger_delivery")
        resolved = resolve_spec(db, spec)
        assert resolved.tab_name == spec.title
        assert resolved.default_sort == spec.default_sort
        assert [f.key for f in resolved.fields] == list(spec.field_keys)
        assert [f.label for f in resolved.fields] == [f.label for f in spec.fields]
        assert resolved.meta() == spec.meta(), "无配置时 ResolvedLedger.meta 必须与 spec 完全一致"

    def test_resolved_duck_types_spec(self, db):
        """service/excel/import 依赖的属性都有（避免调用方改一堆 isinstance）。"""
        spec = get_spec("ledger_delivery")
        resolved = resolve_spec(db, spec)
        assert resolved.code == spec.code
        assert resolved.title == spec.title
        assert resolved.page_key == spec.page_key
        assert resolved.base_path == spec.base_path
        assert resolved.resolve_model() is spec.resolve_model()
        assert resolved.action_code("write") == spec.action_code("write")
        assert resolved.task_link == spec.task_link
        assert resolved.config_fingerprint != "default"
        # 同一个配置解析指纹稳定
        assert resolve_spec(db, spec).config_fingerprint == resolved.config_fingerprint


# ====================================================================== 2) 配置服务
class TestViewConfig:
    def test_tab_name_only_affects_tabs(self, db):
        from app.modules.audit.models import AuditLog

        spec = get_spec("ledger_delivery")
        detail = cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(tab_name="数据下发"), _admin())
        assert detail["tab_name"] == "数据下发"
        assert detail["title"] == "下发台账"  # meta.title 不变
        resolved = resolve_spec(db, spec)
        assert resolved.tab_name == "数据下发"
        assert resolved.title == "下发台账"
        assert resolved.meta()["title"] == "下发台账"
        # 审计
        log = (
            db.execute(
                select(AuditLog)
                .where(AuditLog.target_type == cfg_svc.AUDIT_TARGET_TYPE)
                .where(AuditLog.target_id == spec.code)
                .order_by(AuditLog.id.desc())
            )
            .scalars()
            .first()
        )
        assert log is not None and log.action == cfg_svc.AUDIT_ACTION_VIEW
        assert log.after_json["tab_name"] == "数据下发"

    def test_clear_view_config_deletes_row(self, db):
        spec = get_spec("ledger_delivery")
        cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(tab_name="X", default_sort="-id"), _admin())
        assert db.execute(select(LedgerViewCfg).where(LedgerViewCfg.ledger_code == spec.code)).scalars().first()
        detail = cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(tab_name=None, default_sort=None), _admin())
        assert detail["tab_name"] == "下发台账"
        assert detail["default_sort"] == spec.default_sort
        assert db.execute(select(LedgerViewCfg).where(LedgerViewCfg.ledger_code == spec.code)).scalars().first() is None

    def test_default_sort_must_be_sortable_visible(self, db):
        spec = get_spec("ledger_delivery")
        with pytest.raises(AppError) as ei:
            cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(default_sort="-receiver"), _admin())
        assert ei.value.code == "LEDGER_DEFAULT_SORT_INVALID" and ei.value.status_code == 422
        # 合法覆盖：-subject 是 sortable
        cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(default_sort="-subject"), _admin())
        assert resolve_spec(db, spec).default_sort == "-subject"

    def test_unknown_ledger_404(self, db):
        with pytest.raises(AppError) as ei:
            cfg_svc.get_detail(db, "ledger_not_exists")
        assert ei.value.status_code == 404


class TestFieldConfig:
    def test_zero_diff_save_creates_no_rows(self, db):
        spec = get_spec("ledger_tiansuan")
        payload = BuiltinFieldsUpdateIn(**_fields_from_detail(cfg_svc.get_detail(db, spec.code)))
        detail = cfg_svc.replace_fields(db, spec.code, payload, _admin())
        assert detail["fields"], "详情仍返回全部字段"
        rows = db.execute(select(LedgerFieldCfg).where(LedgerFieldCfg.ledger_code == spec.code)).scalars().all()
        assert rows == [], "与默认完全一致时不应落任何覆盖行（零配置零差异）"
        assert resolve_spec(db, spec).meta() == spec.meta()

    def test_rename_hide_reorder_and_flags(self, db):
        spec = get_spec("ledger_delivery")
        detail = cfg_svc.get_detail(db, spec.code)
        payload = _fields_from_detail(detail)
        # 改显示名、隐藏备注（可选）、把文件目录调到最前、接收方关闭筛选、主题关闭可排序（先改默认排序）
        # 因为默认排序 -delivered_at 不变，可排序开关只动 subject（非默认排序字段）
        cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(default_sort="-delivered_at"), _admin())
        _item(payload, "receiver")["label"] = "联系人"
        _item(payload, "receiver")["filterable"] = False
        _item(payload, "remark")["visible"] = False
        _item(payload, "remark")["filterable"] = False
        _item(payload, "subject")["sortable"] = False
        _item(payload, "file_path")["label"] = "落盘目录"
        # 把 file_path 调到第 1 位
        for f in payload["fields"]:
            f["sort"] = 0 if f["field_key"] == "file_path" else f["sort"] + 1
        saved = cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**payload), _admin())
        by_key = {f["key"]: f for f in saved["fields"]}
        assert by_key["receiver"]["label"] == "联系人" and by_key["receiver"]["filterable"] is False
        assert by_key["remark"]["visible"] is False
        assert by_key["subject"]["sortable"] is False
        assert saved["fields"][0]["key"] == "file_path" and saved["fields"][0]["label"] == "落盘目录"

        resolved = resolve_spec(db, spec)
        assert [f.key for f in resolved.fields][0] == "file_path"
        assert "remark" not in [f.key for f in resolved.fields], "隐藏字段不出现在生效字段（meta/写 schema/导入导出）"
        assert "remark" in [f.key for f in resolved.all_fields], "隐藏字段仍保留在 all_fields（序列化/审计）"
        assert resolved.field_map["receiver"].label == "联系人"
        assert resolved.field_map["subject"].sortable is False
        # 隐藏字段三个开关强制 False
        rem = resolved.field_map["remark"]
        assert (rem.sortable, rem.filterable, rem.searchable) == (False, False, False)
        assert resolved.meta()["fields"][0]["key"] == "file_path"

    def test_hidden_field_auto_disables_flags(self, db):
        spec = get_spec("ledger_tiansuan")
        payload = _fields_from_detail(cfg_svc.get_detail(db, spec.code))
        # 前端正常不会这么传；后端按 docs/33 V2 自动归一，不报错
        _item(payload, "remark")["visible"] = False
        _item(payload, "remark")["sortable"] = True
        _item(payload, "remark")["searchable"] = True
        cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**payload), _admin())
        f = resolve_spec(db, spec).field_map["remark"]
        assert (f.sortable, f.filterable, f.searchable) == (False, False, False)

    def test_invariants(self, db):
        spec = get_spec("ledger_delivery")
        base = _fields_from_detail(cfg_svc.get_detail(db, spec.code))

        # V5：必填字段不能隐藏
        p = {**base, "fields": [dict(x) for x in base["fields"]]}
        _item(p, "subject")["visible"] = False
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "LEDGER_FIELD_REQUIRED_HIDE_FORBIDDEN"

        # V1：可见字段显示名唯一
        p = {"fields": [dict(x) for x in base["fields"]]}
        _item(p, "receiver")["label"] = "主题"
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "LEDGER_FIELD_LABEL_DUPLICATE"

        # V3：text 不可筛选；派生列不可排序/筛选/搜索；非文本不可搜索
        p = {"fields": [dict(x) for x in base["fields"]]}
        _item(p, "remark")["filterable"] = True
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "LEDGER_FIELD_FLAG_NOT_ALLOWED"

        p = {"fields": [dict(x) for x in base["fields"]]}
        _item(p, "tasks")["sortable"] = True
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "LEDGER_FIELD_FLAG_NOT_ALLOWED"

        p = {"fields": [dict(x) for x in base["fields"]]}
        _item(p, "volume")["searchable"] = True
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "LEDGER_FIELD_FLAG_NOT_ALLOWED"

        # 字段集合必须完整
        p = {"fields": [dict(x) for x in base["fields"][:-1]]}
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "LEDGER_FIELDS_INVALID"

        # 空显示名（pydantic 放过纯空格，服务层再判）
        p = {"fields": [dict(x) for x in base["fields"]]}
        _item(p, "receiver")["label"] = "   "
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "VALIDATION_ERROR"

    def test_default_sort_guard_when_field_sort_disabled(self, db):
        spec = get_spec("ledger_delivery")
        base = _fields_from_detail(cfg_svc.get_detail(db, spec.code))
        # 关闭 delivered_at 排序但默认排序仍是 -delivered_at → 拒绝
        p = {"fields": [dict(x) for x in base["fields"]]}
        _item(p, "delivered_at")["sortable"] = False
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert ei.value.code == "LEDGER_DEFAULT_SORT_INVALID"
        # 先把默认排序改成 -id，再关闭 delivered_at 排序 → 成功
        cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(default_sort="-id"), _admin())
        cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert resolve_spec(db, spec).default_sort == "-id"
        # 把默认排序指向 subject，再把 subject 关排序 → 拒绝
        cfg_svc.update_view(db, spec.code, BuiltinViewUpdateIn(default_sort="-subject"), _admin())
        p2 = {"fields": [dict(x) for x in base["fields"]]}
        _item(p2, "delivered_at")["sortable"] = False
        _item(p2, "subject")["sortable"] = False
        with pytest.raises(AppError) as ei:
            cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p2), _admin())
        assert ei.value.code == "LEDGER_DEFAULT_SORT_INVALID"

    def test_reset_fields(self, db):
        spec = get_spec("ledger_delivery")
        p = _fields_from_detail(cfg_svc.get_detail(db, spec.code))
        _item(p, "receiver")["label"] = "联系人"
        _item(p, "remark")["visible"] = False
        cfg_svc.replace_fields(db, spec.code, BuiltinFieldsUpdateIn(**p), _admin())
        assert resolve_spec(db, spec).field_map["receiver"].label == "联系人"
        detail = cfg_svc.reset_fields(db, spec.code, _admin())
        assert all(f["label"] == f["defaults"]["label"] for f in detail["fields"])
        assert all(f["visible"] for f in detail["fields"])
        assert db.execute(select(LedgerFieldCfg).where(LedgerFieldCfg.ledger_code == spec.code)).scalars().all() == []
        assert resolve_spec(db, spec).meta() == spec.meta()

    def test_reset_blocked_if_view_default_sort_invalid(self, db):
        spec = get_spec("ledger_delivery")
        # 先把某字段设为可排序？不需要：把默认排序改成引用「原本不可排序但被配置打开」的字段：
        # 以 tiansuan 为例：把 reviewer 打开 sortable，默认排序指向 -reviewer，再恢复默认字段配置会失效
        t = get_spec("ledger_tiansuan")
        p = _fields_from_detail(cfg_svc.get_detail(db, t.code))
        _item(p, "reviewer")["sortable"] = True
        cfg_svc.replace_fields(db, t.code, BuiltinFieldsUpdateIn(**p), _admin())
        cfg_svc.update_view(db, t.code, BuiltinViewUpdateIn(default_sort="-reviewer"), _admin())
        with pytest.raises(AppError) as ei:
            cfg_svc.reset_fields(db, t.code, _admin())
        assert ei.value.code == "LEDGER_DEFAULT_SORT_INVALID"
        # 先把默认排序改回合法值再重置
        cfg_svc.update_view(db, t.code, BuiltinViewUpdateIn(default_sort=None), _admin())
        cfg_svc.reset_fields(db, t.code, _admin())
        assert resolve_spec(db, t).meta() == t.meta()


# ====================================================================== 3) HTTP 全链路
def _delivery_body(**over) -> dict[str, Any]:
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


class TestHttpFlow:
    BASE = "/api/v1"

    def _admin_headers(self, b3):
        return b3.headers("admin")

    def test_list_detail_and_meta_chain(self, b3):
        h = self._admin_headers(b3)
        client = b3.client()
        res = client.get(f"{self.BASE}/ledger/builtin/settings", headers=h)
        assert res.status_code == 200, res.text
        items = res.json()["items"]
        assert [i["code"] for i in items] == ["ledger_delivery", "ledger_tiansuan", "ledger_erratum"]
        assert items[0]["tab_name"] == "下发台账" and items[0]["tab_name_override"] is None

        detail = client.get(f"{self.BASE}/ledger/builtin/settings/ledger_delivery", headers=h).json()
        assert detail["code"] == "ledger_delivery" and len(detail["fields"]) == 11
        by_key = {f["key"]: f for f in detail["fields"]}
        assert by_key["subject"]["allowed"]["hide"] is False
        assert by_key["remark"]["allowed"]["hide"] is True
        assert by_key["tasks"]["allowed"]["sortable"] is False
        assert by_key["tasks"]["is_derived"] is True
        assert by_key["delivered_at"]["defaults"]["sortable"] is True

        # 改 Tab 文案
        r = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery",
            json={"tab_name": "数据下发", "default_sort": None},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert r.json()["tab_name"] == "数据下发"

        tabs = client.get(f"{self.BASE}/ledger/delivery/tabs", headers=h).json()
        assert tabs["host"]["title"] == "数据下发"
        assert tabs["items"][0]["name"] == "数据下发"
        # 仅 Tab 文案：meta.title / specs 目录 / 导出文件名仍沿用 spec.title
        meta = client.get(f"{self.BASE}/ledger/meta/ledger_delivery", headers=h).json()
        assert meta["title"] == "下发台账"
        specs = client.get(f"{self.BASE}/ledger/specs", headers=h).json()["items"]
        assert next(i for i in specs if i["code"] == "ledger_delivery")["title"] == "下发台账"

    def test_hidden_field_full_chain(self, b3):
        h = self._admin_headers(b3)
        client = b3.client()
        # 先建一条带备注的记录（此时备注可见）
        r = client.post(
            f"{self.BASE}/ledger/delivery",
            json=_delivery_body(subject="旧记录", remark="秘密备注XYZ"),
            headers=h,
        )
        assert r.status_code == 201, r.text
        old_id = r.json()["id"]

        # 配置：receiver 改名联系人；remark 隐藏；receiver_contact 保持
        detail = client.get(f"{self.BASE}/ledger/builtin/settings/ledger_delivery", headers=h).json()
        p = _fields_from_detail(detail)
        _item(p, "receiver")["label"] = "联系人"
        _item(p, "remark")["visible"] = False
        fields_resp = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery/fields", json=p, headers=h
        )
        assert fields_resp.status_code == 200, fields_resp.text
        saved = fields_resp.json()
        by_key = {f["key"]: f for f in saved["fields"]}
        assert by_key["receiver"]["label"] == "联系人"
        assert by_key["remark"]["visible"] is False

        # meta：隐藏字段不下发；显示名生效
        meta = client.get(f"{self.BASE}/ledger/meta/ledger_delivery", headers=h).json()
        meta_keys = [f["key"] for f in meta["fields"]]
        assert "remark" not in meta_keys and "tasks" in meta_keys
        assert next(f for f in meta["fields"] if f["key"] == "receiver")["label"] == "联系人"

        # GET 仍返回隐藏字段的已存值（非脱敏；docs/33 §5.3）
        detail_old = client.get(f"{self.BASE}/ledger/delivery/{old_id}", headers=h).json()
        assert detail_old["remark"] == "秘密备注XYZ"

        # 写入时提交隐藏字段 → 422（extra="forbid"）
        bad = client.post(f"{self.BASE}/ledger/delivery", json=_delivery_body(remark="想写隐藏字段"), headers=h)
        assert bad.status_code == 422, bad.text
        errs = bad.json()["detail"]["errors"]
        assert any(e["type"] == "extra_forbidden" and e["loc"][-1] == "remark" for e in errs), errs

        # 正常新建（不带隐藏字段）
        ok = client.post(f"{self.BASE}/ledger/delivery", json=_delivery_body(subject="新记录"), headers=h)
        assert ok.status_code == 201, ok.text

        # 局部更新只传可见字段：隐藏字段原值保留
        upd = client.put(f"{self.BASE}/ledger/delivery/{old_id}", json={"subject": "改后的旧记录"}, headers=h)
        assert upd.status_code == 200, upd.text
        assert upd.json()["subject"] == "改后的旧记录"
        assert upd.json()["remark"] == "秘密备注XYZ"

        # keyword 不搜隐藏字段
        kw = client.get(f"{self.BASE}/ledger/delivery", params={"keyword": "秘密备注XYZ"}, headers=h).json()
        assert kw["total"] == 0, "隐藏字段不应参与关键词搜索"
        kw_ok = client.get(f"{self.BASE}/ledger/delivery", params={"keyword": "改后的旧记录"}, headers=h).json()
        assert kw_ok["total"] == 1

        # 关闭 receiver 筛选后，传 receiver 参数应被忽略（返回全部 2 条）
        p2 = _fields_from_detail(saved)
        _item(p2, "receiver")["label"] = "联系人"
        _item(p2, "receiver")["filterable"] = False
        _item(p2, "remark")["visible"] = False
        assert client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery/fields", json=p2, headers=h
        ).status_code == 200
        fl = client.get(
            f"{self.BASE}/ledger/delivery", params={"receiver": "不存在的单位"}, headers=h
        ).json()
        assert fl["total"] == 2, "不可筛选字段的查询参数应被忽略"

        # 导出：表头用新显示名「联系人」，不含隐藏的「备注」
        exp = client.get(f"{self.BASE}/ledger/delivery/export", headers=h)
        assert exp.status_code == 200
        ws = load_workbook(io.BytesIO(exp.content)).active
        headers_row = [c.value for c in ws[1]]
        assert "联系人" in headers_row and "接收方" not in headers_row
        assert "备注" not in headers_row

        # 导入模板：同源（新显示名 + 隐藏列不出现）
        tpl = client.get(f"{self.BASE}/ledger/delivery/template", headers=h)
        assert tpl.status_code == 200
        tws = load_workbook(io.BytesIO(tpl.content)).active
        tpl_headers = [c.value for c in tws[1]]
        assert any(str(x).startswith("联系人") for x in tpl_headers)
        assert not any("备注" in str(x) for x in tpl_headers)

        # 导入适配器：旧显示名「接收方*」仍可识别；隐藏列被忽略
        from app.modules.ledger.import_adapter import build_ledger_adapter

        resolved = resolve_spec(b3.db, get_spec("ledger_delivery"))
        adapter = build_ledger_adapter(resolved)
        col_index = adapter.match_headers(
            ["主题*", "接收方*", "推送数据源中文名称*", "英文名称*", "文件目录*", "下发时间*", "备注"]
        )
        assert "remark" not in col_index and "receiver" in col_index

        # 恢复默认
        reset = client.put(f"{self.BASE}/ledger/builtin/settings/ledger_delivery/fields/reset", headers=h)
        assert reset.status_code == 200, reset.text
        meta2 = client.get(f"{self.BASE}/ledger/meta/ledger_delivery", headers=h).json()
        assert "remark" in [f["key"] for f in meta2["fields"]]
        assert next(f for f in meta2["fields"] if f["key"] == "receiver")["label"] == "接收方"

    def test_default_sort_override_in_list_and_meta(self, b3):
        h = self._admin_headers(b3)
        client = b3.client()
        for subject in ("B 主题", "A 主题", "C 主题"):
            assert client.post(
                f"{self.BASE}/ledger/delivery", json=_delivery_body(subject=subject), headers=h
            ).status_code == 201
        r = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery",
            json={"tab_name": None, "default_sort": "subject"},
            headers=h,
        )
        assert r.status_code == 200, r.text
        meta = client.get(f"{self.BASE}/ledger/meta/ledger_delivery", headers=h).json()
        assert meta["defaultSort"] == "subject"
        items = client.get(f"{self.BASE}/ledger/delivery", headers=h).json()["items"]
        assert [i["subject"] for i in items] == ["A 主题", "B 主题", "C 主题"]

    def test_bad_payload_and_422_shapes(self, b3):
        h = self._admin_headers(b3)
        client = b3.client()
        # 多字段（extra=forbid）
        r = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery",
            json={"tab_name": "X", "bogus": 1},
            headers=h,
        )
        assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"
        assert any(e["type"] == "extra_forbidden" for e in r.json()["detail"]["errors"])
        # 尝试覆盖不可配字段（kind 等）→ extra_forbidden
        detail = client.get(f"{self.BASE}/ledger/builtin/settings/ledger_delivery", headers=h).json()
        p = _fields_from_detail(detail)
        p["fields"][0]["kind"] = "int"
        r = client.put(f"{self.BASE}/ledger/builtin/settings/ledger_delivery/fields", json=p, headers=h)
        assert r.status_code == 422
        # 未知台账 404
        assert client.get(f"{self.BASE}/ledger/builtin/settings/ledger_nope", headers=h).status_code == 404
        # 隐藏必填字段 422
        p = _fields_from_detail(detail)
        _item(p, "subject")["visible"] = False
        r = client.put(f"{self.BASE}/ledger/builtin/settings/ledger_delivery/fields", json=p, headers=h)
        assert r.status_code == 422 and r.json()["code"] == "LEDGER_FIELD_REQUIRED_HIDE_FORBIDDEN"

    def test_route_order(self, b3):
        from app.main import app

        paths = [(getattr(r, "path", ""), getattr(r, "methods", set()) or set()) for r in app.routes]

        def index(path: str, method: str = "GET") -> int:
            for i, (p, ms) in enumerate(paths):
                if p == path and method in ms:
                    return i
            raise AssertionError(f"route not found: {method} {path}")

        settings = index(f"{self.BASE}/ledger/builtin/settings")
        detail = index(f"{self.BASE}/ledger/builtin/settings/{{code}}")
        row = index(f"{self.BASE}/ledger/delivery/{{row_id}}", "GET")
        assert settings < row and detail < row, "内置台账配置路由必须排在 /ledger/{base} 之前"
        # 静态 reset 与 fields 均存在且可路由（非被 {row_id} 抢占）
        assert index(f"{self.BASE}/ledger/builtin/settings/{{code}}/fields/reset", "PUT") < row
        assert index(f"{self.BASE}/ledger/builtin/settings/{{code}}/fields", "PUT") < row


class TestPermissions:
    BASE = "/api/v1"

    def test_non_admin_write_requires_action(self, b3):
        from tests.test_b3_sample import _assign_role, _make_role_with_perms, _make_user, _token_for

        db = b3.db
        # 只读角色：有页面码 + 动态读，但无 ledger_builtin:write
        uid = _make_user(db, username="builtin_reader", display_name="只读")
        rid = _make_role_with_perms(
            db, code="builtin_reader_role", data_scope="ALL", perm_codes=["menu:sys.ledger_setting", "ledger_dynamic:read"]
        )
        _assign_role(db, uid, rid)
        db.commit()
        h_read = {"Authorization": f"Bearer {_token_for(uid)}"}
        client = b3.client()
        assert client.get(f"{self.BASE}/ledger/builtin/settings", headers=h_read).status_code == 200
        assert (
            client.put(
                f"{self.BASE}/ledger/builtin/settings/ledger_delivery",
                json={"tab_name": "X", "default_sort": None},
                headers=h_read,
            ).status_code
            == 403
        )

        # 授予 ledger_builtin:write 后可写
        uid2 = _make_user(db, username="builtin_writer", display_name="可配")
        rid2 = _make_role_with_perms(
            db,
            code="builtin_writer_role",
            data_scope="ALL",
            perm_codes=["menu:sys.ledger_setting", "ledger_builtin:write"],
        )
        _assign_role(db, uid2, rid2)
        db.commit()
        h_write = {"Authorization": f"Bearer {_token_for(uid2)}"}
        r = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery",
            json={"tab_name": "X", "default_sort": None},
            headers=h_write,
        )
        assert r.status_code == 200, r.text

    def test_catalog_action_defaults_admin_only(self):
        from app.modules.user import permission_def as pd

        act = pd.ACTION_BY_KEY["sys.ledger_setting.builtin_write"]
        assert act.code == "ledger_builtin:write"
        assert act.pages == ("sys.ledger_setting",)
        assert act.no_default is True


# ====================================================================== 4) 导入 worker 钩子
class TestImporterBind:
    def test_worker_binds_config_and_ignores_hidden_column(self, db):
        from app.db.base import Base
        from _ledger_fixtures import DEMO_SPEC, DemoLedger, DemoLedgerTask

        Base.metadata.create_all(db.get_bind(), tables=[DemoLedger.__table__, DemoLedgerTask.__table__])
        db.add(
            LedgerFieldCfg(
                ledger_code="ledger_demo",
                field_key="remark",
                label=None,
                visible=False,
                sort=70,
                sortable=False,
                filterable=False,
                searchable=False,
                updated_at=now_utc(),
            )
        )
        db.commit()

        # 构造一份带「备注」列的文件（配置隐藏后该列应被忽略）
        wb = Workbook()
        ws = wb.active
        ws.append(["主题*", "下发时间*", "备注"])
        ws.append(["隐藏列测试", "2026-12-10", "不应该写入备注"])
        buf = io.BytesIO()
        wb.save(buf)
        content = buf.getvalue()

        from app.modules.importer import adapters as imp_adapters
        from app.modules.importer import service as imp
        from app.modules.ledger.import_adapter import build_ledger_adapter

        before_adapters = dict(imp_adapters.ADAPTERS)
        before_action = dict(imp_adapters.BIZ_ACTION)
        before_supported = tuple(imp_adapters.SUPPORTED_BIZ_TYPES)
        adapter = build_ledger_adapter(DEMO_SPEC)
        imp_adapters.register_adapter(adapter)
        try:
            user = _admin()
            imp.create_job(db, user, file_name="demo.xlsx", size=len(content), biz_type=DEMO_SPEC.code)
            db.commit()
            stats = imp.run_one(db, file_stream=io.BytesIO(content))
            assert stats is not None and stats["status"] == "success", stats
            rows = db.execute(select(DemoLedger)).scalars().all()
            assert [r.subject for r in rows] == ["隐藏列测试"]
            assert rows[0].remark is None, "隐藏字段应从导入中排除（worker 必须按执行时配置解析）"
        finally:
            imp_adapters.ADAPTERS.clear()
            imp_adapters.ADAPTERS.update(before_adapters)
            imp_adapters.BIZ_ACTION.clear()
            imp_adapters.BIZ_ACTION.update(before_action)
            imp_adapters.SUPPORTED_BIZ_TYPES = before_supported


# ====================================================================== 5) 迁移 0026
MIGRATION_PATH = (
    Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0026_ledger_builtin_config.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig0026", MIGRATION_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class TestMigration0026:
    def test_revision_chain(self):
        m = _load_migration()
        assert m.revision == "0026_ledger_builtin_config"
        assert m.down_revision == "0025_task_urge_log"

    def test_snapshot_matches_permission_def(self):
        from app.modules.user import permission_def as pd

        m = _load_migration()
        assert m.PAGE_KEY == "sys.ledger_setting"
        for action_key, code, name, _sort in m.NEW_ACTIONS:
            act = pd.ACTION_BY_KEY[action_key]
            assert act.code == code and act.name == name
            assert act.pages == (m.PAGE_KEY,)
        for code, name, perm_type, _sort, _desc in m.NEW_PERMISSION_CODES:
            assert code in pd.PERMISSION_CODE_SET
            d = pd.PERMISSION_DEF_BY_CODE[code]
            assert d.perm_type == perm_type and d.name == name
            assert code in pd.SYS_ONLY_CODES

    def test_upgrade_idempotent_and_downgrade(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, inspect as sa_inspect, text
        from sqlalchemy.pool import StaticPool

        from app.db.base import Base
        from app.db.base_import import import_all_models

        m = _load_migration()
        import_all_models()
        sys_tables = [t for name, t in Base.metadata.tables.items() if name.startswith("sys_")]
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine, tables=sys_tables)
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m.upgrade()
                m.upgrade()  # 幂等
            names = set(sa_inspect(conn).get_table_names())
            assert {"ledger_view_cfg", "ledger_field_cfg"} <= names
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_permission WHERE code = 'ledger_builtin:write'")
            ).scalar() == 1
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_action WHERE action_key = 'sys.ledger_setting.builtin_write'")
            ).scalar() == 1
            with Operations.context(ctx):
                m.downgrade()
            names = set(sa_inspect(conn).get_table_names())
            assert "ledger_view_cfg" not in names and "ledger_field_cfg" not in names
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_permission WHERE code = 'ledger_builtin:write'")
            ).scalar() == 0
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_action WHERE action_key = 'sys.ledger_setting.builtin_write'")
            ).scalar() == 0
        engine.dispose()
