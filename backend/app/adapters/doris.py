"""Doris 适配器（MySQL 协议，PyMySQL）。

docs/05 §2.3：
- 更新判定：有分区列 → `SELECT MAX(dt)`；无分区键自增列 → `MAX(id)`；
- 全量计数：`SHOW PARTITIONS FROM db.tbl` 取各分区 RowCount 求和（**最快，默认推荐**）；
  退化为 `COUNT(*)`（Doris 列存很快）或 `information_schema` 估算；
- 分区：`SHOW PARTITIONS` → 最新分区、分区行数、数据版本；`SHOW` 返回列随版本有差异，
  因此用**列名模糊匹配**解析（`PartitionName` / `RowCount` / `DataSize` ...），并支持 `dialect_json.partition_parse` 覆盖语义。

Doris 无 information_schema.TABLES.TABLE_ROWS（部分版本有 TABLE_ROWS=0），所以估算策略走分区求和。
"""
from __future__ import annotations

import re
from typing import Any

from app.adapters.base import (
    CountStrategy,
    DataSourceConf,
    Mode,
    PartitionInfo,
    ProbeRequest,
    ProbeResult,
    quote_ident,
    validate_ident,
)
from app.adapters.mysql import MySQLAdapter


class DorisAdapter(MySQLAdapter):
    type = "doris"
    dialect = "doris"
    default_port = 9030
    identifier_quote = "`"
    supports_partition = True
    capabilities = {"table_scan", "partition", "rowid", "partition_rows", "show_partitions"}

    def capability_partition_rows(self) -> bool:
        return True

    # ---------------------------------------------------------------- 模板
    def templates(self, ds: DataSourceConf) -> dict[str, Any]:
        d: dict[str, Any] = {
            "count_expr": "COUNT(*)",
            "estimate_sql": None,  # Doris 不用 information_schema 估算
            "partition_sql": "SHOW PARTITIONS FROM {table_full}",
            "partition_parse": "show_partitions",
            "partition_sort": "name",
            "supports_partition": True,
        }
        d.update((ds.dialect_json or {}).get("templates") or {})
        return d

    def resolve_count_strategy(self, req: ProbeRequest, supports_partition: bool | None = None) -> CountStrategy:
        if req.mode in (Mode.PARTITIONS.value, Mode.BOTH.value):
            # 分区明细本身已经拿到分区行数 → 直接求和
            raw = (req.resource.count_strategy or "auto").lower()
            if raw in ("auto", "estimate", "partition"):
                return CountStrategy.PARTITION
        return super().resolve_count_strategy(req, supports_partition=True)

    # ---------------------------------------------------------------- 解析 SHOW PARTITIONS
    _COL_KEYS = {
        "name": ("partitionname", "partition_name", "partition"),
        "rows": ("rowcount", "rows", "row_count", "table_rows"),
        "min_value": ("minvalue", "min_value"),
        "max_value": ("maxvalue", "max_value", "partitionkey"),
        "updated_at": ("updatedtime", "update_time", "updated_at"),
    }

    def _map_columns(self, cols: list[str]) -> dict[str, int]:
        idx: dict[str, int] = {}
        lowered = [re.sub(r"[^a-z0-9_]", "", str(c).lower()) for c in cols]
        for key, aliases in self._COL_KEYS.items():
            for pos, name in enumerate(lowered):
                if name in aliases:
                    idx[key] = pos
                    break
        return idx

    def _parse_partitions(self, rows, cols, meta) -> list[PartitionInfo]:
        if meta.get("partition_parse") != "show_partitions":
            return super()._parse_partitions(rows, cols, meta)
        mapping = self._map_columns(cols)
        infos: list[PartitionInfo] = []
        for row in rows:
            try:
                name = row[mapping["name"]] if "name" in mapping else row[0]
            except (IndexError, KeyError):
                continue
            name_s = str(name) if name is not None else ""
            if not name_s:
                continue
            rows_v = None
            if "rows" in mapping:
                try:
                    rows_v = int(str(row[mapping["rows"]]).strip())
                except (TypeError, ValueError, IndexError):
                    rows_v = None
            infos.append(
                PartitionInfo(
                    name=name_s,
                    rows=rows_v,
                    max_value=self._cell(row, mapping.get("max_value")),
                    min_value=self._cell(row, mapping.get("min_value")),
                    updated_at=self._cell(row, mapping.get("updated_at")),
                )
            )
        infos.sort(key=lambda p: p.name)
        if infos:
            infos[-1].latest = True
        meta["partition_columns"] = mapping
        return infos

    @staticmethod
    def _cell(row, pos: int | None) -> str | None:
        if pos is None:
            return None
        try:
            v = row[pos]
        except (IndexError, TypeError):
            return None
        return None if v is None else str(v)

    # ---------------------------------------------------------------- 结果
    def _finalize(self, req: ProbeRequest, probe: ProbeResult, results, meta) -> ProbeResult:
        parts = probe.partition_summary or []
        if parts and req.mode in (Mode.PARTITIONS.value, Mode.BOTH.value):
            known = [p.rows for p in parts if p.rows is not None]
            if known and len(known) == len(parts):
                probe.row_count = int(sum(known))
                probe.row_count_exact = False
                probe.extra["count_source"] = "partition_sum"
                # 分区的 MAX 字符串（若 partition key 是日期）可作为更新判定的补充证据
                probe.extra["partition_count"] = len(parts)
        return super()._finalize(req, probe, results, meta)

    # ---------------------------------------------------------------- 发现
    def discover_objects(self, ds: DataSourceConf, schema: str | None = None) -> list[Any]:
        sch = validate_ident(schema or ds.database_name or "", "schema")
        try:
            result = self._execute(ds, [f"SHOW TABLES FROM {quote_ident(sch)}"], int((ds.conn_options or {}).get("timeout_sec") or 10))
        except Exception:  # noqa: BLE001
            return []
        from app.adapters.base import ObjectRef

        rows = result[0][0] if result else []
        out = []
        for row in rows:
            name = str(row[0]) if row else ""
            if name:
                out.append(ObjectRef(schema=sch, name=name, object_type="TABLE"))
        return out
