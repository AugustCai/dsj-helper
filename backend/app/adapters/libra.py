"""Libra 适配器 = PostgreSQL 适配器（Libra 为 **PostgreSQL 9.2.4 内核**，docs/05 §2.4）。

只覆盖：
- `type` 显示名称映射；
- 默认方言 `pg_legacy`（9.2 行为：reltuples 估算、pg_inherits 继承分区、无 FILTER/LATERAL）；
- 可能特有的表命名/分区约定通过 `dialect_json` 配置（如 `templates.partition_name_pattern`）。

不再需要 GPDB 专用分支（gp_dist_random 等能力 V2 再看）。
"""
from __future__ import annotations

from app.adapters.base import DataSourceConf
from app.adapters.pg import PGAdapter


class LibraAdapter(PGAdapter):
    type = "libra"
    dialect = "pg_legacy"
    default_port = 5432
    display_name = "Libra (PostgreSQL 9.2.4)"
    # 9.2 无声明式分区
    capabilities = {"table_scan", "rowid", "estimate", "legacy_partition", "read_timeout", "inherited_partition"}

    def dialect_for_version(self, version_num: int | None, ds: DataSourceConf | None = None) -> str:
        """libra 默认走 pg_legacy；显式配置 dialects 才覆盖（即使版本号探测异常也保持 legacy）。"""
        forced = ((ds.dialect_json if ds else None) or {}).get("dialect")
        if forced:
            return str(forced)
        return "pg_legacy"

    def templates(self, ds: DataSourceConf):
        tpl = super().templates(ds)
        tpl["pg_version"] = "9.2.4"
        tpl["supports_partition"] = True
        tpl["partition_parse"] = "pg_inherits"
        # 继承分区命名约定（如 t_order_20261201 / t_order_2026_12_01）
        din = (ds.dialect_json or {}).get("partition_name_pattern")
        if din:
            tpl["partition_name_pattern"] = din
        return tpl

    def test_connection(self, ds: DataSourceConf):
        res = super().test_connection(ds)
        if res.ok:
            res.dialect = self.dialect_for_version(res.version_num, ds)
        return res
