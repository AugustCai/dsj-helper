"""数据安全备份（docs/29）。

**为什么需要这个模块**：`deploy/backup.sh` 的历史注释写明「系统库 MySQL 由 DBA 备份体系负责，
本脚本不处理数据库」，而 `upgrade.sh` 调它执行的"升级前备份"因此**从未备份过数据库**。
本模块补上这个缺口：管理员在「系统设置 → 数据备份」里手动/定时/升级前备份数据库，
并在破坏性升级失败时有一份可回滚的快照。

分层（与 `report` / `importer` 同构）：
- `models`          `sys_backup_job`（队列 + 结果，一张表）
- `config_service`  定时策略（存 `system_config`，**唯一时间口径** `next_run_at()`）
- `dumper`          真正调用 `mysqldump`（子进程 + gzip，密码走 `MYSQL_PWD`）
- `service`         入队 / 列表 / 删除 / 保留策略 / 磁盘保护
- `router`          `/system/backups*`
"""
