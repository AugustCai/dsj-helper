"""内置台账自定义字段 · 5 万行性能基准（docs/33 P3）。

验收目标（docs/33 §7.3 / A9）：
- 5 万行台账 + 6 个自定义字段（str/int/date/choice/bool/text，各 80% 行有值）下，
  单条件自定义筛选、自定义字段排序（升/降/多列混合）、自定义关键词搜索 **均 ≤ 2s**；
- 同时核对结果正确性：筛选命中数、排序 NULL 恒排最后、分页稳定无重复；
- 导出上限仍为 `EXPORT_MAX_ROWS = 50000`。

默认跳过（5 万行造数约 8–12s，不拖慢日常全量回归）：

    LEDGER_PERF=1 python -m pytest tests/test_ledger_builtin_perf.py -s -q

可选环境变量：
- `LEDGER_PERF_ROWS`：行数（默认 50000，调小可做冒烟）；
- `LEDGER_PERF_TARGET_MS`：单查询耗时阈值（默认 2000）；
- `LEDGER_PERF_URL`：改为在外部库跑（如 `mysql+pymysql://...`，会对该库 drop_all/create_all）。
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, insert, select

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.permissions import CurrentUser
from app.modules.ledger import service_base as svc
from app.modules.ledger.constants import EXPORT_MAX_ROWS
from app.modules.ledger.spec import get_spec
from app.modules.ledger.specs.delivery import DeliveryLedger
from app.modules.ledger_config import service as cfg_svc
from app.modules.ledger_config.models import LedgerCustomValue
from app.modules.ledger_config.resolver import resolve_spec
from app.modules.ledger_config.schemas import CustomFieldCreateIn

PERF_ENABLED = os.environ.get("LEDGER_PERF") == "1"
PERF_ROWS = int(os.environ.get("LEDGER_PERF_ROWS", "50000"))
TARGET_MS = float(os.environ.get("LEDGER_PERF_TARGET_MS", "2000"))
SKIP_REASON = "性能基准默认跳过：LEDGER_PERF=1 运行 50k 行（docs/33 P3）"

#: 造数基准日（UTC 零点；业务自然日 = 北京时间 = 同一天）
BASE_DAY = datetime(2026, 12, 1, 0, 0, 0)
#: 有自定义值的行：i % 5 != 0（其余 20% 用于验证 NULL 排最后）
VALUE_STRIDE = 5
#: 时间自定义值：BASE_DAY + (i % DATE_SPAN) 天
DATE_SPAN = 300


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


class TestPerfContract:
    """不依赖 5 万行造数的契约：导出上限不变（A9 第二半句）。"""

    def test_export_limit_unchanged(self):
        assert EXPORT_MAX_ROWS == 50000

    def test_perf_switch_documented(self):
        src = Path(__file__).read_text(encoding="utf-8")
        assert "LEDGER_PERF=1" in src and "LEDGER_PERF_TARGET_MS" in src


@pytest.mark.perf
@pytest.mark.skipif(not PERF_ENABLED, reason=SKIP_REASON)
class TestPerf50k:
    """5 万行性能基准 + 结果正确性（显式 `LEDGER_PERF=1` 才跑）。"""

    @staticmethod
    def _create_custom_fields(db) -> dict[str, str]:
        spec_id = get_spec("ledger_delivery").code

        def mk(label: str, kind: str, **extra: Any) -> str:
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
                payload["choices"] = [{"value": f"v{i}", "label": f"选项{i}"} for i in range(5)]
                payload["hint"] = "选项说明"
            payload.update(extra)
            detail = cfg_svc.create_custom_field(db, spec_id, CustomFieldCreateIn.model_validate(payload), _admin())
            return next(f["key"] for f in detail["fields"] if f["is_custom"] and f["label"] == label)

        return {
            "str": mk("批次", "str", max_len=64, searchable=True),
            "int": mk("数量", "int", min_value=0, max_value=10**9),
            "date": mk("截止日", "date"),
            "choice": mk("级别", "choice"),
            "bool": mk("已确认", "bool"),
            "text": mk("说明", "text", max_len=300, searchable=True),
        }

    @classmethod
    def _seed(cls, db) -> dict[str, Any]:
        spec = get_spec("ledger_delivery")
        keys = cls._create_custom_fields(db)
        n = PERF_ROWS

        ledger_rows = []
        for i in range(1, n + 1):
            ledger_rows.append(
                {
                    "subject": f"主题-{i % 5000:05d}",
                    "receiver": f"单位-{i % 500:03d}",
                    "receiver_contact": None,
                    "source_cn_name": f"数据源-{i % 100}",
                    "source_en_name": f"dwd_tbl_{i % 100}",
                    "file_path": f"/data/delivery/2026/12/{i % 500}",
                    "volume": i % 10000,
                    "volume_unit": "count",
                    "delivered_at": BASE_DAY + timedelta(days=i % DATE_SPAN),
                    "remark": None,
                    "created_by": 1,
                    "created_at": BASE_DAY,
                    "updated_by": 1,
                    "updated_at": BASE_DAY,
                }
            )
        for start in range(0, len(ledger_rows), 5000):
            db.execute(insert(DeliveryLedger), ledger_rows[start : start + 5000])

        value_rows: list[dict[str, Any]] = []
        for i in range(1, n + 1):
            if i % VALUE_STRIDE == 0:
                continue
            value_rows.append(
                {"ledger_code": spec.code, "row_id": i, "field_key": keys["str"], "val_str": f"B-{i:06d}", "val_int": None, "val_dt": None}
            )
            value_rows.append(
                {"ledger_code": spec.code, "row_id": i, "field_key": keys["int"], "val_str": None, "val_int": (i * 7) % 100000, "val_dt": None}
            )
            value_rows.append(
                {"ledger_code": spec.code, "row_id": i, "field_key": keys["date"], "val_str": None, "val_int": None, "val_dt": BASE_DAY + timedelta(days=i % DATE_SPAN)}
            )
            value_rows.append(
                {"ledger_code": spec.code, "row_id": i, "field_key": keys["choice"], "val_str": f"v{i % 5}", "val_int": None, "val_dt": None}
            )
            value_rows.append(
                {"ledger_code": spec.code, "row_id": i, "field_key": keys["bool"], "val_str": None, "val_int": i % 2, "val_dt": None}
            )
            value_rows.append(
                {
                    "ledger_code": spec.code,
                    "row_id": i,
                    "field_key": keys["text"],
                    "val_str": f"说明文本-{i}-alpha" if i % 10 == 1 else f"普通说明-{i}",
                    "val_int": None,
                    "val_dt": None,
                }
            )
        for start in range(0, len(value_rows), 5000):
            db.execute(insert(LedgerCustomValue), value_rows[start : start + 5000])
        db.flush()

        present = [i for i in range(1, n + 1) if i % VALUE_STRIDE != 0]
        int_values = [(i * 7) % 100000 for i in present]
        expected = {
            "receiver_001": sum(1 for i in range(1, n + 1) if i % 500 == 1),
            "int_range": sum(1 for v in int_values if 100 <= v <= 110),
            "date_range": sum(1 for i in present if 9 <= i % DATE_SPAN <= 19),
            "choice_v2": sum(1 for i in present if i % 5 == 2),
            "bool_true": sum(1 for i in present if i % 2 == 1),
            "keyword_alpha": sum(1 for i in present if i % 10 == 1),
            "int_min": min(int_values),
            "int_max": max(int_values),
        }
        return {"spec": spec, "keys": keys, "expected": expected, "present_count": len(present), "resolved": resolve_spec(db, spec)}

    @staticmethod
    def _timed(results: list[tuple[str, float, Any]], name: str, fn) -> Any:
        t0 = time.perf_counter()
        out = fn()
        ms = (time.perf_counter() - t0) * 1000
        results.append((name, ms, out))
        return out

    def test_custom_field_filter_sort_keyword_within_target(self, db):
        env = self._seed(db)
        resolved = env["resolved"]
        keys = env["keys"]
        exp = env["expected"]
        assert resolved.default_sort  # 生效视图
        assert set(keys.values()) <= {f.key for f in resolved.fields}
        # 造数校验（价值表确实写入）
        value_count = db.execute(
            select(func.count()).select_from(LedgerCustomValue).where(LedgerCustomValue.ledger_code == "ledger_delivery")
        ).scalar()
        assert int(value_count or 0) == env["present_count"] * 6

        results: list[tuple[str, float, Any]] = []

        def page(**kw):
            return svc.list_rows(
                resolved,
                db,
                filters=kw.pop("filters", {}),
                keyword=kw.pop("keyword", None),
                page=kw.pop("page", 1),
                page_size=kw.pop("page_size", 20),
                sort=kw.pop("sort", ""),
            )

        # ------------------------------------------------------------------ 基线（内置字段）
        base_filter = self._timed(
            results, "builtin filter receiver", lambda: page(filters={"receiver": "单位-001"})["total"]
        )
        assert base_filter == exp["receiver_001"], (base_filter, exp["receiver_001"])
        self._timed(results, "builtin sort -delivered_at", lambda: page(sort="-delivered_at")["items"][0]["id"])

        # ------------------------------------------------------------------ 自定义字段筛选
        str_filter = self._timed(
            results, "custom str filter", lambda: page(filters={keys["str"]: "B-000002"})["total"]
        )
        assert str_filter == 1

        int_filter = self._timed(
            results,
            "custom int range filter",
            lambda: page(filters={keys["int"] + "_min": 100, keys["int"] + "_max": 110})["total"],
        )
        assert int_filter == exp["int_range"], (int_filter, exp["int_range"])

        date_filter = self._timed(
            results,
            "custom date range filter",
            lambda: page(
                filters={keys["date"] + "_from": "2026-12-10", keys["date"] + "_to": "2026-12-20"}
            )["total"],
        )
        assert date_filter == exp["date_range"], (date_filter, exp["date_range"])

        choice_filter = self._timed(
            results, "custom choice filter", lambda: page(filters={keys["choice"]: "v2"})["total"]
        )
        assert choice_filter == exp["choice_v2"], (choice_filter, exp["choice_v2"])

        bool_filter = self._timed(
            results, "custom bool filter", lambda: page(filters={keys["bool"]: "true"})["total"]
        )
        assert bool_filter == exp["bool_true"], (bool_filter, exp["bool_true"])

        kw_total = self._timed(results, "custom keyword", lambda: page(keyword="alpha")["total"])
        assert kw_total == exp["keyword_alpha"], (kw_total, exp["keyword_alpha"])

        # ------------------------------------------------------------------ 自定义字段排序
        asc = self._timed(results, "custom int sort asc", lambda: page(sort=keys["int"]))
        asc_vals = [x[keys["int"]] for x in asc["items"]]
        assert asc_vals[0] == exp["int_min"], (asc_vals[0], exp["int_min"])
        assert asc_vals == sorted(asc_vals)

        desc = self._timed(results, "custom int sort desc", lambda: page(sort="-" + keys["int"]))
        desc_vals = [x[keys["int"]] for x in desc["items"]]
        assert desc_vals[0] == exp["int_max"], (desc_vals[0], exp["int_max"])
        assert desc_vals == sorted(desc_vals, reverse=True)

        # NULL 恒排最后：非空行数可整除每页 20 时，最后一个非空页之后所有页全为空
        assert env["present_count"] % 20 == 0, "LEDGER_PERF_ROWS 需为 25 的倍数（保证 80% 有值行可整除每页 20）"
        non_null_pages = env["present_count"] // 20
        last_non_null = page(sort=keys["int"], page=non_null_pages, page_size=20)["items"]
        first_null = page(sort=keys["int"], page=non_null_pages + 1, page_size=20)["items"]
        assert all(x[keys["int"]] is not None for x in last_non_null), "非空页末尾不应出现 NULL"
        assert all(x[keys["int"]] is None for x in first_null), "自定义排序 NULL 必须恒排最后"
        total_pages = (PERF_ROWS + 19) // 20
        last_page_ids = [x["id"] for x in page(sort=keys["int"], page=total_pages, page_size=20)["items"]]
        assert len(set(last_page_ids)) == len(last_page_ids), "末页不应有重复 id"

        str_full = page(sort=keys["str"], page=non_null_pages, page_size=20)["items"]
        assert str_full and all(x[keys["str"]] is not None for x in str_full)

        self._timed(results, "custom str sort asc", lambda: page(sort=keys["str"]))
        self._timed(results, "custom str sort desc", lambda: page(sort="-" + keys["str"]))
        date_desc = self._timed(results, "custom date sort desc", lambda: page(sort="-" + keys["date"]))
        date_vals = [x[keys["date"]] for x in date_desc["items"]]
        assert all(v is not None for v in date_vals)
        assert date_vals == sorted(date_vals, reverse=True)

        multi = self._timed(results, "custom multi sort (-qty,batch)", lambda: page(sort="-" + keys["int"] + "," + keys["str"]))
        multi_ids = [x["id"] for x in multi["items"]]
        assert len(set(multi_ids)) == len(multi_ids), "多列排序首页不应重复"

        # ------------------------------------------------------------------ 阈值断言 + 报告
        print("\n=== 5 万行内置台账性能基准（行数=%d，目标 ≤ %.0f ms）===" % (PERF_ROWS, TARGET_MS))
        slow: list[tuple[str, float]] = []
        for name, ms, extra in results:
            status = "OK" if ms <= TARGET_MS else "SLOW"
            text = str(extra)
            if len(text) > 48:
                text = text[:48] + "…"
            print(f"[{status:4s}] {name:34s} {ms:8.1f} ms   {text}")
            if ms > TARGET_MS:
                slow.append((name, ms))
        assert not slow, f"超过性能目标 {TARGET_MS:.0f}ms：{slow}"
