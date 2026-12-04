# UNIT-backend-2 · 采集巡检 + 预警引擎 + 通知 + 后台 worker

> 状态：**已完成**（2026-12-03 开工，2026-12-04 收尾联调）
> 拥有：`backend/app/adapters/`、`app/modules/{inspect,alert,notify}/`、`app/worker/`

## 1. 交付内容

| 目录 | 说明 |
|------|------|
| `app/adapters/` | 适配器 SPI：`base.py`（BaseAdapter/ProbeRequest/ProbeResult/方言）、`mysql.py`、`pg.py`（含 PG 9.2 `pg_legacy` 方言）、`doris.py`、`libra.py`（PG 9.2.4 内核实测同源）、`registry.py` |
| `app/modules/inspect/` | 巡检计划/任务/快照/日指标/状态事件；`schedule_due_plans`、`check_now`、时间线、序列、分区、执行质量 |
| `app/modules/alert/` | `models.py`（规则模板/规则/预警/事件/通知日志/心跳）、`rulespec.py`（默认值+合并+校验）、`engine.py`（未更新/同比波动/零增量/全量/分区/采集失败判定）、`service.py`、`router.py` |
| `app/modules/notify/` | `channels.py`（站内信/企微钉钉 webhook/邮件，全部 try-except 不影响主流程）、`router.py` |
| `app/worker/` | `scheduler.py`（DB next_run_at + `GET_LOCK`）、`runner.py`（SKIP LOCKED 抢占 + 线程池 + 超时/退避）、`evaluator.py`（评估周期）、`retention.py`（数据清理）、`__main__.py`（`python -m app.worker`） |

## 2. 接口清单（前缀 `/api/v1`）

| GET | `/alerts` |
| GET | `/alerts/stats` |
| GET | `/alerts/{alert_id}` |
| POST | `/alerts/{alert_id}/ack` |
| POST | `/alerts/{alert_id}/resolve` |
| POST | `/alerts/{alert_id}/silence` |
| POST | `/alerts/{alert_id}/comment` |
| POST | `/alerts/{alert_id}/to-task` |
| GET | `/alert-rules/templates` |
| POST | `/alert-rules/templates` |
| PUT | `/alert-rules/templates/{template_id}` |
| DELETE | `/alert-rules/templates/{template_id}` |
| GET | `/alert-rules/resource/{resource_id}` |
| PUT | `/alert-rules/resource/{resource_id}` |
| POST | `/alert-rules/resource/{resource_id}/simulate` |
| GET | `/notifications` |
| GET | `/notifications/unread-count` |
| POST | `/notifications/read` |
| GET | `/notifications/{notification_id}` |
| GET | `/system/notify-config` |
| PUT | `/system/notify-config` |
| POST | `/system/notify-config/test` |

另含 inspect：`GET/POST/PUT/DELETE /inspect/plans`、`POST /inspect/plans/{id}/run`、`GET /inspect/jobs`、`GET /inspect/overview`、`POST /inspect/cron-preview`、`GET /resources/{id}/timeline|series|partitions`、`POST /resources/{id}/check-now`

## 3. 关键实现说明

- **预警口径 = 同比**：`ratio = 本期/上期`；`≤ deviation_factor_low` 骤降、`≥ deviation_factor_high` 激增；`|Δ| ≥ min_abs_rows`；上期缺失/为 0 回退滚动基线；学习期（`learn_days`）内不告警。
- **规则合并**：`默认值 ← 模板 ← 资源覆盖`；模板兼容 `{no_update,volume,check_failed}` 字典与 `[{type,params}]` 数组两种写法。
- **去重**：`dedup_key`（资源+类别+子类型+自然日）同日只保留一条 open，`fire_count` 累加；恢复自动关闭。
- **worker 容错**：没有真实源库时仅记录 `error_type`；单资源异常不影响其他资源。
- **只读保护**：适配器强制只读会话 + `statement_timeout` + 信号量限流 + 标识符白名单。

## 4. 测试

```bash
cd backend && python3 -m pytest tests -q            # 含 test_b2_worker_evaluator.py
TEST_DB_NAME=dsj_t_it python3 -m pytest tests -q -m mysql
```
覆盖：同比骤降触发、正常不触发、学习期抑制、调度 tick 生成计划任务、规则合并/校验。

## 5. 未完成 / 注意

- Doris / Libra 真实环境未联调（无环境），仅按方言实现与单测；
- Kafka 适配器 V2 再做；
- worker 的 `retention.run_forever` 每小时清理一次，分区 DROP 优化待接入真实分区表。
