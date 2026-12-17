"""内置台账自定义字段（docs/33 P2）：定义 CRUD / 值读写 / 排序筛选 / 导入导出 / 审计 / 迁移 0027。"""
from __future__ import annotations

import importlib.util
import io
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.errors import AppError
from app.core.permissions import CurrentUser
from app.modules.ledger.spec import get_spec
from app.modules.ledger_config import service as cfg_svc
from app.modules.ledger_config.constants import CUSTOM_FIELD_LIMIT
from app.modules.ledger_config.models import LedgerCustomField, LedgerCustomValue
from app.modules.ledger_config.resolver import resolve_spec
from app.modules.ledger_config.schemas import CustomFieldCreateIn, CustomFieldUpdateIn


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


def _create_payload(label: str, kind: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "label": label,
        "kind": kind,
        "required": False,
        "visible": True,
        "sortable": True,
        "filterable": True,
        "searchable": False,
    }
    if kind == "choice":
        base["choices"] = [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}]
        base["hint"] = "测试枚举说明"
    base.update(over)
    return base


def _create(db, code: str, label: str, kind: str, **over: Any) -> dict[str, Any]:
    payload = CustomFieldCreateIn.model_validate(_create_payload(label, kind, **over))
    detail = cfg_svc.create_custom_field(db, code, payload, _admin())
    return next(f for f in detail["fields"] if f["is_custom"] and f["label"] == label)


def _custom_keys(detail: dict[str, Any]) -> list[str]:
    return [f["key"] for f in detail["fields"] if f.get("is_custom")]


def _delivery_body(**over: Any) -> dict[str, Any]:
    base = {
        "subject": "主题",
        "receiver": "某单位",
        "source_cn_name": "订单明细",
        "source_en_name": "dwd_order_detail",
        "file_path": "/data/delivery/2026/12",
        "delivered_at": "2026-12-10",
    }
    base.update(over)
    return base


# ====================================================================== 1) 定义校验
class TestCustomFieldDefinition:
    def test_create_all_kinds_and_resolve(self, db):
        spec = get_spec("ledger_delivery")
        fields = [
            _create(
                db,
                spec.code,
                "批次",
                "str",
                max_len=50,
                pattern=r"^[A-Z0-9-]+$",
                default_value="B-001",
                searchable=True,
            ),
            _create(db, spec.code, "数量", "int", min_value=0, max_value=1000, default_value="10"),
            _create(db, spec.code, "截止日", "date", default_value="2026-12-20"),
            _create(db, spec.code, "截止时刻", "datetime", default_value="2026-12-20T10:00:00"),
            _create(db, spec.code, "级别2", "choice", default_value="甲"),
            _create(db, spec.code, "已确认", "bool", default_value="true"),
            _create(db, spec.code, "说明", "text", max_len=500, searchable=True),
        ]
        assert [f["key"] for f in fields] == [f["key"] for f in fields]
        for f in fields:
            assert f["is_custom"] is True
            assert f["key"].startswith("cf_")
            assert f["custom_id"]
        by_label = {f["label"]: f for f in fields}
        assert by_label["说明"]["filterable"] is False  # text 不可筛选
        assert by_label["说明"]["searchable"] is True
        assert by_label["级别2"]["choices"] == [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}]
        assert by_label["级别2"]["default_value"] == "a"  # 中文默认值归一为码值
        assert by_label["已确认"]["default_value"] == "true"

        resolved = resolve_spec(db, spec)
        meta = resolved.meta()
        meta_by_label = {f["label"]: f for f in meta["fields"]}
        assert meta_by_label["批次"]["searchable"] is True
        assert meta_by_label["数量"]["min"] == 0 and meta_by_label["数量"]["max"] == 1000
        assert meta_by_label["级别2"]["choices"][0]["label"] == "甲"
        assert meta_by_label["说明"]["filterable"] is False

    def test_validation_errors(self, db):
        spec = get_spec("ledger_delivery")

        # 非法 kind（派生列/小数都不允许）
        for bad_kind in ("multilink", "link", "decimal", "nope"):
            with pytest.raises(AppError) as ei:
                _create(db, spec.code, "坏类型", bad_kind)
            assert ei.value.status_code == 422

        # 与内置可见字段重名（V1）
        with pytest.raises(AppError) as ei:
            _create(db, spec.code, "主题", "str")
        assert ei.value.code == "LEDGER_FIELD_LABEL_DUPLICATE"

        # choice 必填 choices / 非空选项 / 码值唯一 / hint
        with pytest.raises(AppError):
            _create(db, spec.code, "无选项", "choice", choices=[], hint="x")
        with pytest.raises(AppError):
            _create(db, spec.code, "无说明", "choice", choices=[{"value": "a", "label": "A"}], hint="")
        with pytest.raises(AppError):
            _create(db, spec.code, "重码", "choice", choices=[{"value": "a", "label": "A"}, {"value": "a", "label": "B"}], hint="x")
        with pytest.raises(AppError):
            _create(db, spec.code, "空码", "choice", choices=[{"value": " ", "label": "A"}], hint="x")

        # 类型专属约束
        with pytest.raises(AppError):
            _create(db, spec.code, "正则错", "str", pattern="[")
        with pytest.raises(AppError):
            _create(db, spec.code, "非文本正则", "int", pattern="^a$")
        with pytest.raises(AppError):
            _create(db, spec.code, "整数长度", "int", max_len=10)
        with pytest.raises(AppError):
            _create(db, spec.code, "范围反了", "int", min_value=10, max_value=1)
        with pytest.raises(AppError):
            _create(db, spec.code, "默认值错", "int", min_value=0, max_value=5, default_value="99")
        with pytest.raises(AppError):
            _create(db, spec.code, "默认正则错", "str", pattern="^[A-Z]+$", default_value="abc")
        with pytest.raises(AppError):
            _create(db, spec.code, "非文本搜索", "int", searchable=True)
        assert cfg_svc._field_state(resolve_spec(db, spec), spec, db)  # 未产生脏定义

        # text filterable 自动归一为 False；隐藏字段三开关归一为 False
        f_text = _create(db, spec.code, "长文本", "text", filterable=True)
        assert f_text["filterable"] is False
        f_hidden = _create(db, spec.code, "隐藏字段", "str", visible=False, sortable=True, filterable=True, searchable=True)
        assert (f_hidden["visible"], f_hidden["sortable"], f_hidden["filterable"], f_hidden["searchable"]) == (
            False,
            False,
            False,
            False,
        )

    def test_update_immutable_keys_rejected(self, db):
        spec = get_spec("ledger_delivery")
        f = _create(db, spec.code, "批次", "str")
        # 提交 kind / field_key 被 extra="forbid" 拒绝
        for bad in ({"kind": "int"}, {"field_key": "cf_other"}):
            with pytest.raises(Exception):
                CustomFieldUpdateIn.model_validate(bad)
        # 跨台账/未知 field_id 404
        with pytest.raises(AppError) as ei:
            cfg_svc.update_custom_field(db, "ledger_tiansuan", f["custom_id"], CustomFieldUpdateIn(label="x"), _admin())
        assert ei.value.status_code == 404

    def test_limit_30(self, db):
        spec = get_spec("ledger_delivery")
        for i in range(CUSTOM_FIELD_LIMIT):
            db.add(
                LedgerCustomField(
                    ledger_code=spec.code,
                    field_key=f"cf_seed{i:02d}",
                    label=f"字段{i}",
                    kind="str",
                    max_len=20,
                    visible=True,
                    sortable=True,
                    filterable=True,
                    searchable=False,
                )
            )
        db.flush()
        with pytest.raises(AppError) as ei:
            _create(db, spec.code, "第31个", "str")
        assert ei.value.code == "LEDGER_CUSTOM_FIELD_LIMIT"


# ====================================================================== 2) 必填 / 修改冲突 / 删除
class TestCustomFieldLifecycle:
    def test_required_historical_empty_rows_blocked(self, db):
        from app.modules.ledger import service_base as svc

        spec = get_spec("ledger_delivery")
        # 空台账允许直接建必填自定义字段
        f_req = _create(db, spec.code, "必填字段", "str", required=True)
        # 不填必填自定义字段 → 422
        with pytest.raises(AppError) as ei:
            svc.create_row(db, resolve_spec(db, spec), _delivery_body(), _admin())
        assert ei.value.status_code == 422
        # 填了就能建
        row = svc.create_row(db, resolve_spec(db, spec), _delivery_body(**{f_req["key"]: "x"}), _admin())
        assert row.id

        # 新台账（空）→ 新建可选字段，之后加一行未填该字段；再尝试改 required → V8 拒绝
        f2 = _create(db, spec.code, "可选后改必填", "str")
        svc.create_row(
            db, resolve_spec(db, spec), _delivery_body(subject="第二行", **{f_req["key"]: "y"}), _admin()
        )
        with pytest.raises(AppError) as ei:
            cfg_svc.update_custom_field(
                db, spec.code, f2["custom_id"], CustomFieldUpdateIn(required=True), _admin()
            )
        assert ei.value.code == "LEDGER_CUSTOM_FIELD_REQUIRED_NOT_EMPTY"

    def test_update_data_conflicts(self, db):
        from app.modules.ledger import service_base as svc

        spec = get_spec("ledger_delivery")
        f_str = _create(db, spec.code, "编号", "str", max_len=10, pattern=r"^[A-Z]+$")
        f_choice = _create(db, spec.code, "等级", "choice")
        f_int = _create(db, spec.code, "数值", "int", min_value=0, max_value=100)
        svc.create_row(
            db,
            resolve_spec(db, spec),
            _delivery_body(**{f_str["key"]: "ABCDEFGH", f_choice["key"]: "a", f_int["key"]: 50}),
            _admin(),
        )
        db.flush()

        with pytest.raises(AppError) as ei:
            cfg_svc.update_custom_field(db, spec.code, f_str["custom_id"], CustomFieldUpdateIn(max_len=5), _admin())
        assert ei.value.code == "LEDGER_CUSTOM_FIELD_VALUE_CONFLICT"
        with pytest.raises(AppError) as ei:
            cfg_svc.update_custom_field(db, spec.code, f_str["custom_id"], CustomFieldUpdateIn(pattern=r"^[0-9]+$"), _admin())
        assert ei.value.code == "LEDGER_CUSTOM_FIELD_VALUE_CONFLICT"
        with pytest.raises(AppError) as ei:
            cfg_svc.update_custom_field(
                db,
                spec.code,
                f_choice["custom_id"],
                CustomFieldUpdateIn(choices=[{"value": "b", "label": "乙"}]),
                _admin(),
            )
        assert ei.value.code == "LEDGER_CUSTOM_FIELD_CHOICES_IN_USE"
        with pytest.raises(AppError) as ei:
            cfg_svc.update_custom_field(db, spec.code, f_int["custom_id"], CustomFieldUpdateIn(min_value=60), _admin())
        assert ei.value.code == "LEDGER_CUSTOM_FIELD_VALUE_CONFLICT"

        # 合法的修改：改显示名/开关/默认值/扩大范围
        detail = cfg_svc.update_custom_field(
            db,
            spec.code,
            f_str["custom_id"],
            CustomFieldUpdateIn(label="编号2", visible=True, filterable=False, max_len=20, default_value="ZZ"),
            _admin(),
        )
        f = next(x for x in detail["fields"] if x["key"] == f_str["key"])
        assert f["label"] == "编号2" and f["filterable"] is False and f["default_value"] == "ZZ"
        # 重名
        with pytest.raises(AppError) as ei:
            cfg_svc.update_custom_field(db, spec.code, f_str["custom_id"], CustomFieldUpdateIn(label="主题"), _admin())
        assert ei.value.code == "LEDGER_FIELD_LABEL_DUPLICATE"

    def test_delete_protection(self, db):
        from app.modules.ledger import service_base as svc

        spec = get_spec("ledger_delivery")
        f_empty = _create(db, spec.code, "空字段", "str")
        f_used = _create(db, spec.code, "有值字段", "str")
        svc.create_row(db, resolve_spec(db, spec), _delivery_body(**{f_used["key"]: "v"}), _admin())
        db.flush()
        with pytest.raises(AppError) as ei:
            cfg_svc.delete_custom_field(db, spec.code, f_used["custom_id"], _admin())
        assert ei.value.status_code == 409 and ei.value.code == "LEDGER_CUSTOM_FIELD_HAS_DATA"
        detail = cfg_svc.delete_custom_field(db, spec.code, f_empty["custom_id"], _admin())
        assert f_empty["key"] not in [x["key"] for x in detail["fields"]]


# ====================================================================== 3) 行 CRUD / 值读写 / 审计 / 隐藏
class TestCustomValuesHttp:
    BASE = "/api/v1"

    def _fields(self, client, h) -> dict[str, str]:
        specs = [
            ("cf_batch", "批次", "str", {"searchable": True}),
            ("cf_qty", "数量", "int", {"min_value": 0, "max_value": 1000}),
            ("cf_date", "截止日", "date", {}),
            ("cf_level", "级别", "choice", {}),
            ("cf_ok", "已确认", "bool", {}),
            ("cf_note", "说明", "text", {"max_len": 200, "searchable": True}),
        ]
        keys: dict[str, str] = {}
        for _name, label, kind, extra in specs:
            r = client.post(
                f"{self.BASE}/ledger/builtin/settings/ledger_delivery/custom-fields",
                json=_create_payload(label, kind, **extra),
                headers=h,
            )
            assert r.status_code == 201, r.text
            f = next(x for x in r.json()["fields"] if x["is_custom"] and x["label"] == label)
            keys[label] = f["key"]
        return keys

    def test_crud_values_audit_hide(self, b3):
        h = b3.headers("admin")
        client = b3.client()
        k = self._fields(client, h)
        meta = client.get(f"{self.BASE}/ledger/meta/ledger_delivery", headers=h).json()
        assert set(k.values()) <= {f["key"] for f in meta["fields"]}

        body = _delivery_body(
            subject="自定义行1",
            **{
                k["批次"]: "B-001",
                k["数量"]: 25,
                k["截止日"]: "2026-12-20",
                k["级别"]: "甲",  # choice 接受中文
                k["已确认"]: True,
                k["说明"]: "长说明文本",
            },
        )
        r = client.post(f"{self.BASE}/ledger/delivery", json=body, headers=h)
        assert r.status_code == 201, r.text
        row = r.json()
        rid = row["id"]
        assert row[k["批次"]] == "B-001"
        assert row[k["数量"]] == 25
        assert row[k["截止日"] + "_on"] == "2026-12-20"
        assert row[k["截止日"]] == "2026-12-19T16:00:00Z"  # 北京日零时 → UTC
        assert row[k["级别"]] == "a" and row[k["级别"] + "_label"] == "甲"
        assert row[k["已确认"]] is True
        assert row[k["说明"]] == "长说明文本"

        # 第二行（部分自定义字段为空）
        r2 = client.post(
            f"{self.BASE}/ledger/delivery",
            json=_delivery_body(subject="自定义行2", **{k["批次"]: "B-002", k["数量"]: 5}),
            headers=h,
        )
        assert r2.status_code == 201, r2.text
        rid2 = r2.json()["id"]
        assert r2.json()[k["级别"]] is None and r2.json()[k["级别"] + "_label"] is None

        # 更新：改值 + 清空一个值
        upd = client.put(
            f"{self.BASE}/ledger/delivery/{rid}",
            json={k["数量"]: None, k["批次"]: "B-009"},
            headers=h,
        )
        assert upd.status_code == 200, upd.text
        assert upd.json()[k["数量"]] is None and upd.json()[k["批次"]] == "B-009"
        # 其他未提交的自定义字段保持
        assert upd.json()[k["级别"]] == "a"

        # 审计含自定义字段 key
        from app.modules.audit.models import AuditLog

        logs = (
            b3.db.execute(
                select(AuditLog)
                .where(AuditLog.target_type == "ledger_delivery")
                .order_by(AuditLog.id.desc())
            )
            .scalars()
            .all()
        )
        upd_log = next(x for x in logs if x.action == "ledger.update")
        assert upd_log.after_json[k["批次"]] == "B-009"
        assert upd_log.before_json[k["数量"]] == 25 and upd_log.after_json[k["数量"]] is None
        create_log = next(x for x in logs if x.action == "ledger.create" and x.after_json.get("id") == rid)
        assert create_log.after_json[k["级别"]] == "a"

        # 隐藏自定义字段：meta 不出现；GET 仍返回值；提交隐藏字段 422；局部更新保留
        detail = client.get(f"{self.BASE}/ledger/builtin/settings/ledger_delivery", headers=h).json()
        fld = next(f for f in detail["fields"] if f["custom_id"] and f["key"] == k["批次"])
        r = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery/custom-fields/{fld['custom_id']}",
            json={"visible": False},
            headers=h,
        )
        assert r.status_code == 200, r.text
        meta2 = client.get(f"{self.BASE}/ledger/meta/ledger_delivery", headers=h).json()
        assert k["批次"] not in [f["key"] for f in meta2["fields"]]
        got = client.get(f"{self.BASE}/ledger/delivery/{rid}", headers=h).json()
        assert got[k["批次"]] == "B-009", "隐藏字段 GET 仍返回已存值（非脱敏）"
        bad = client.put(f"{self.BASE}/ledger/delivery/{rid}", json={k["批次"]: "X"}, headers=h)
        assert bad.status_code == 422
        ok = client.put(f"{self.BASE}/ledger/delivery/{rid}", json={"subject": "改名后"}, headers=h)
        assert ok.status_code == 200, ok.text
        assert ok.json()[k["批次"]] == "B-009"

        # 删除行 2：自定义值行级联清理
        cnt_before = b3.db.execute(
            select(func.count()).select_from(LedgerCustomValue).where(
                LedgerCustomValue.ledger_code == "ledger_delivery", LedgerCustomValue.row_id == rid2
            )
        ).scalar()
        assert cnt_before == 2
        d = client.delete(f"{self.BASE}/ledger/delivery/{rid2}", headers=h)
        assert d.status_code == 200, d.text
        cnt_after = b3.db.execute(
            select(func.count()).select_from(LedgerCustomValue).where(
                LedgerCustomValue.ledger_code == "ledger_delivery", LedgerCustomValue.row_id == rid2
            )
        ).scalar()
        assert cnt_after == 0

    def test_filter_sort_keyword_default_sort(self, b3):
        h = b3.headers("admin")
        client = b3.client()
        k = self._fields(client, h)
        rows_in = [
            ("A", "B-001", 30, "2026-12-20", "a", True, "找关键词Alpha"),
            ("B", "B-002", 10, "2026-12-21", "b", False, "普通说明"),
            ("C", "B-003", None, "2026-12-19", "a", True, "普通说明二"),
        ]
        for subj, batch, qty, day, lvl, ok, note in rows_in:
            payload = {
                k["批次"]: batch,
                k["截止日"]: day,
                k["级别"]: lvl,
                k["已确认"]: ok,
                k["说明"]: note,
            }
            if qty is not None:
                payload[k["数量"]] = qty
            r = client.post(f"{self.BASE}/ledger/delivery", json=_delivery_body(subject=subj, **payload), headers=h)
            assert r.status_code == 201, r.text

        def subjects(**params):
            r = client.get(f"{self.BASE}/ledger/delivery", params=params, headers=h)
            assert r.status_code == 200, r.text
            return [x["subject"] for x in r.json()["items"]]

        # 等值筛选（str / choice / bool）
        assert subjects(**{k["批次"]: "B-002"}) == ["B"]
        assert subjects(**{k["级别"]: "b"}) == ["B"]
        assert sorted(subjects(**{k["已确认"]: "true"})) == ["A", "C"]
        # int 区间
        assert subjects(**{k["数量"] + "_min": 15, k["数量"] + "_max": 100}) == ["A"]
        # date 业务日闭区间（含起止当天）
        assert sorted(subjects(**{k["截止日"] + "_from": "2026-12-20", k["截止日"] + "_to": "2026-12-21"})) == ["A", "B"]
        # keyword（自定义 searchable 字段）
        assert subjects(keyword="关键词Alpha") == ["A"]
        # 排序：自定义 int 升序 → NULL 仍排最后；降序 → NULL 仍排最后
        assert subjects(sort=k["数量"]) == ["B", "A", "C"]
        assert subjects(sort="-" + k["数量"]) == ["A", "B", "C"]
        # 自定义 str 排序
        assert subjects(sort="-" + k["批次"]) == ["C", "B", "A"]
        # 默认排序覆盖为自定义字段
        r = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery",
            json={"tab_name": None, "default_sort": k["数量"]},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert subjects() == ["B", "A", "C"]

        # 关闭 searchable 后 keyword 不再命中自定义字段
        detail = client.get(f"{self.BASE}/ledger/builtin/settings/ledger_delivery", headers=h).json()
        fld = next(f for f in detail["fields"] if f["key"] == k["说明"])
        r = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery/custom-fields/{fld['custom_id']}",
            json={"searchable": False, "sortable": False},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert subjects(keyword="关键词Alpha") == []

    def test_export_template_import(self, b3):
        h = b3.headers("admin")
        client = b3.client()
        k = self._fields(client, h)
        # 再加一个必填自定义字段（新建台账为空，允许）
        r = client.post(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery/custom-fields",
            json=_create_payload("必填项", "str", required=True),
            headers=h,
        )
        assert r.status_code == 201, r.text
        k_req = next(f["key"] for f in r.json()["fields"] if f["is_custom"] and f["label"] == "必填项")

        created = client.post(
            f"{self.BASE}/ledger/delivery",
            json=_delivery_body(
                subject="导出源",
                **{k["批次"]: "12-3", k["数量"]: 7, k["截止日"]: "2026-12-20", k["级别"]: "b", k["已确认"]: True, k_req: "R"},
            ),
            headers=h,
        )
        assert created.status_code == 201, created.text

        # 导出：含自定义列、中文枚举、文本防转换、日期格式
        exp = client.get(f"{self.BASE}/ledger/delivery/export", headers=h)
        assert exp.status_code == 200
        ws = load_workbook(io.BytesIO(exp.content)).active
        headers = [c.value for c in ws[1]]
        row_cells = {headers[i]: c for i, c in enumerate(ws[2])}
        assert "批次" in headers and "必填项" in headers and "说明" in headers
        assert row_cells["批次"].value == "12-3" and row_cells["批次"].data_type == "s"
        assert row_cells["数量"].value == 7
        assert row_cells["级别"].value == "乙"
        assert row_cells["已确认"].value == "是"

        # 隐藏自定义字段后导出/模板都不含
        detail = client.get(f"{self.BASE}/ledger/builtin/settings/ledger_delivery", headers=h).json()
        f_note = next(f for f in detail["fields"] if f["key"] == k["说明"])
        detail = client.put(
            f"{self.BASE}/ledger/builtin/settings/ledger_delivery/custom-fields/{f_note['custom_id']}",
            json={"visible": False},
            headers=h,
        ).json()
        exp2 = client.get(f"{self.BASE}/ledger/delivery/export", headers=h)
        headers2 = [c.value for c in load_workbook(io.BytesIO(exp2.content)).active[1]]
        assert "说明" not in headers2 and "批次" in headers2

        # 模板：自定义列 + 必填自定义字段带 *；隐藏字段不出现
        tpl = client.get(f"{self.BASE}/ledger/delivery/template", headers=h)
        assert tpl.status_code == 200
        tpl_headers = [c.value for c in load_workbook(io.BytesIO(tpl.content)).active[1]]
        assert any(str(x) == "批次" for x in tpl_headers)
        assert any(str(x).startswith("必填项") and str(x).endswith("*") for x in tpl_headers)
        assert "说明" not in tpl_headers

        # 导入：新建 + 更新（按内置去重键），自定义值落库；缺必填自定义列 → 422
        from app.modules.importer import adapters as imp_adapters
        from app.modules.importer import service as imp

        resolved = resolve_spec(b3.db, get_spec("ledger_delivery"))
        # `ledger_delivery` 适配器已由应用启动注册；worker 会调 bind_db 按执行时配置解析（含自定义字段）
        assert imp_adapters.ADAPTERS.get("ledger_delivery") is not None
        # 缺必填自定义列 → open() 422
        wb_bad = Workbook()
        ws_bad = wb_bad.active
        ws_bad.append(["主题*", "接收方*", "推送数据源中文名称*", "英文名称*", "文件目录*", "下发时间*"])
        buf_bad = io.BytesIO()
        wb_bad.save(buf_bad)
        from app.modules.ledger.import_service import submit_import

        class _Uf:
            def __init__(self, b: bytes):
                self.file = io.BytesIO(b)
                self.filename = "bad.xlsx"
                self.content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        with pytest.raises(AppError) as ei:
            submit_import(b3.db, _admin(), resolved, _Uf(buf_bad.getvalue()))  # type: ignore[arg-type]
        assert ei.value.status_code == 422 and "必填项" in str(ei.value.detail)

        # 正常导入（含自定义列）
        headers = ["主题*", "接收方*", "推送数据源中文名称*", "英文名称*", "文件目录*", "下发时间*", "批次", "数量", "截止日", "级别", "已确认", "必填项"]
        wb = Workbook()
        ws = wb.active
        ws.append(headers)
        ws.append(["导入新行", "某单位", "订单", "tbl_x", "/data/x", "2026-12-10", "IMP-1", 9, "2026-12-22", "甲", "是", "RQ"])
        ws.append(["导出源", "某单位", "订单明细", "dwd_order_detail", "/data/delivery/2026/12", "2026-12-10", "IMP-UPD", 88, "2026-12-23", "b", "否", "RQ2"])
        buf = io.BytesIO()
        wb.save(buf)
        user = CurrentUser(id=7, username="imp", display_name="导入", org_id=None, is_admin=True, roles=["admin"], permissions=set(), data_scope="ALL")
        imp.create_job(b3.db, user, file_name="custom.xlsx", size=len(buf.getvalue()), biz_type="ledger_delivery")
        b3.db.commit()
        stats = imp.run_one(b3.db, file_stream=io.BytesIO(buf.getvalue()))
        assert stats is not None and stats["status"] == "success", stats
        assert stats["success_rows"] == 2 and stats["failed_rows"] == 0, stats

        items = client.get(f"{self.BASE}/ledger/delivery", headers=h).json()["items"]
        by_subject = {i["subject"]: i for i in items}
        assert by_subject["导入新行"][k["批次"]] == "IMP-1"
        assert by_subject["导入新行"][k["数量"]] == 9
        assert by_subject["导入新行"][k["截止日"] + "_on"] == "2026-12-22"
        assert by_subject["导入新行"][k["级别"]] == "a" and by_subject["导入新行"][k["级别"] + "_label"] == "甲"
        assert by_subject["导入新行"][k_req] == "RQ"
        # 已存在行按内置去重键更新，自定义值同步更新
        assert by_subject["导出源"][k["批次"]] == "IMP-UPD"
        assert by_subject["导出源"][k["数量"]] == 88
        assert by_subject["导出源"][k_req] == "RQ2"


# ====================================================================== 4) 迁移 0027
MIGRATION_0027 = (
    Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0027_ledger_custom_fields.py"
)


def _load_0027():
    spec = importlib.util.spec_from_file_location("mig0027", MIGRATION_0027)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class TestMigration0027:
    def test_chain_and_idempotent(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, inspect as sa_inspect
        from sqlalchemy.pool import StaticPool

        m = _load_0027()
        assert m.revision == "0027_ledger_custom_fields"
        assert m.down_revision == "0026_ledger_builtin_config"
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m.upgrade()
                m.upgrade()
            names = set(sa_inspect(conn).get_table_names())
            assert {"ledger_custom_field", "ledger_custom_value"} <= names
            idx = {i["name"] for i in sa_inspect(conn).get_indexes("ledger_custom_value")}
            assert {"idx_ledger_custom_value_lookup", "idx_ledger_custom_value_int", "idx_ledger_custom_value_dt"} <= idx
            with Operations.context(ctx):
                m.downgrade()
            names = set(sa_inspect(conn).get_table_names())
            assert "ledger_custom_field" not in names and "ledger_custom_value" not in names
        engine.dispose()
