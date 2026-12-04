# UNIT-backend-3 · 运维任务协作 + AI + 文件 + 报告 + 看板 + 种子模板

> 状态：**已完成**（2026-12-03 开工，2026-12-04 收尾）
> 拥有：`app/modules/{task,ai,file,report,dashboard}/`、`app/db/seed_templates.py`

## 1. 交付内容

| 模块 | 核心能力 |
|------|----------|
| `task` | 任务 CRUD、Markdown 定式模板渲染、版本快照、**编辑锁**（心跳/TTL/移交）、**编辑记录 `task_edit_log`**（自动保存存 unified diff + ±行数 + 摘要；手动保存全文入 `task_version`）、评论/活动流、**免登录分享**（sha256 存储、口令、过期、撤销、脱敏、水印）、公开接口 `public/shares` |
| `ai` | OpenAI 兼容 Provider（httpx、超时/重试/熔断）、**模板降级**（AI 不可用也能生成初稿，`degraded=true`）、调用日志 `ai_call_log`、配置管理（key 脱敏+加密） |
| `file` | 上传/下载（`get_store()`：本地或 MinIO）、图片校验、鉴权分发 |
| `report` | 周报/月报：统计聚合（预警/任务/资源指标）+ AI 叙述（降级只输出统计）、导出 md/html |
| `dashboard` | 看板/组件 CRUD、布局保存、组件注册表（15 种）、数据集查询（按角色数据范围）、首页 KPI/趋势 |
| `db/seed_templates.py` | 3 套任务模板、5 套规则模板、4 套看板模板（幂等） |

## 2. 接口清单（前缀 `/api/v1`）

| GET | `/tasks` |
| POST | `/tasks` |
| GET | `/tasks/{task_id}` |
| PUT | `/tasks/{task_id}` |
| PUT | `/tasks/{task_id}/autosave` |
| POST | `/tasks/{task_id}/lock` |
| POST | `/tasks/{task_id}/lock/heartbeat` |
| DELETE | `/tasks/{task_id}/lock` |
| POST | `/tasks/{task_id}/lock/request` |
| GET | `/tasks/{task_id}/versions` |
| POST | `/tasks/{task_id}/versions` |
| GET | `/tasks/{task_id}/versions/{v1}/diff/{v2}` |
| POST | `/tasks/{task_id}/versions/{version}/restore` |
| GET | `/tasks/{task_id}/edit-logs` |
| GET | `/tasks/{task_id}/edit-logs/{log_id}` |
| GET | `/tasks/{task_id}/edit-logs/{log_id}/diff` |
| PUT | `/tasks/{task_id}/status` |
| GET | `/tasks/{task_id}/members` |
| POST | `/tasks/{task_id}/members` |
| DELETE | `/tasks/{task_id}/members/{user_id}` |
| GET | `/tasks/{task_id}/comments` |
| POST | `/tasks/{task_id}/comments` |
| GET | `/tasks/{task_id}/activity` |
| POST | `/tasks/{task_id}/ai/generate` |
| POST | `/tasks/{task_id}/ai/polish` |
| POST | `/tasks/{task_id}/ai/summary` |
| POST | `/tasks/{task_id}/shares` |
| GET | `/tasks/{task_id}/shares` |
| DELETE | `/shares/{share_id}` |
| GET | `/public/shares/{token}` |
| POST | `/public/shares/{token}/verify` |
| GET | `/task-templates` |
| GET | `/task-templates/{code}` |
| PUT | `/task-templates/{code}` |
| GET | `/system/ai-config` |
| PUT | `/system/ai-config` |
| POST | `/system/ai-config/test` |
| GET | `/system/ai-logs` |
| POST | `/files` |
| GET | `/files/{file_id}` |
| DELETE | `/files/{file_id}` |
| GET | `/public/shares/{token}/files/{file_id}` |
| GET | `/files/{file_id}/meta` |
| GET | `/reports` |
| POST | `/reports` |
| GET | `/reports/{report_id}` |
| DELETE | `/reports/{report_id}` |
| GET | `/reports/{report_id}/export` |
| GET | `/reports/preview/stats` |
| GET | `/boards` |
| POST | `/boards` |
| GET | `/boards/widget-types` |
| GET | `/boards/templates` |
| POST | `/boards/widgets/query` |
| GET | `/boards/ensure-default` |
| GET | `/boards/{board_id}` |
| PUT | `/boards/{board_id}` |
| DELETE | `/boards/{board_id}` |
| PUT | `/boards/{board_id}/layout` |
| POST | `/boards/{board_id}/widgets` |
| PUT | `/boards/{board_id}/widgets/{widget_id}` |
| DELETE | `/boards/{board_id}/widgets/{widget_id}` |
| GET | `/home/overview` |
| GET | `/home/trend` |

## 3. 关键实现说明

- **编辑锁**：`POST /tasks/{id}/lock` 返回 token；心跳 30s 续期，TTL 90s；被占用返回 409 `LOCK_HELD`（detail.holder）；`/lock/request` 通知持锁人。
- **编辑记录**：每次 autosave / 手动保存 / AI 生成 / 恢复 都写 `task_edit_log`（user/save_type/±行数/summary/diff_text），并控制台审计摘要。
- **分享**：`token` 明文只返回一次；默认 168h、脱敏、水印、禁下载；`/public/shares/{token}` 无需登录，口令错误 401、失效 410。
- **AI 降级**：`AI_ENABLED=false` 或调用失败 → `render_template_fallback()` 用 Jinja2 + 事实字段生成；`degraded=true`。
- **看板数据集**：跨模块表读取全部 `has_table()` 守卫，表不存在返回空结构，保证可独立测试。

## 4. 测试

```bash
cd backend && python3 -m pytest tests -q
TEST_DB_NAME=dsj_t_it python3 -m pytest tests -q -m mysql
```
`tests/test_b3_*.py` 覆盖：任务创建→锁→自动保存产生 edit_log→版本 diff→恢复；分享 token/口令/过期/撤销/脱敏；AI 降级；看板组件查询空结构不报错。

## 5. 未完成

- 报告 PDF 导出（V2，当前 md/html）；
- AI 流式 SSE 已实现后端，前端按整段使用；
- 真实 AI 网关未联调（无 key），当前均为降级路径验证。

---

## 6. 追加能力：图片识别建任务（2026-12-04）

| 位置 | 内容 |
|------|------|
| `app/modules/ai/image_recognize.py` | **新增**：`recognize()`（读取 file_object 图片 → base64 data URL → OpenAI 兼容 Vision → `_normalize()` 容错 → 降级 `needs_manual`）、`generate_content()`、`build_task_content()`（定式正文渲染） |
| `app/modules/ai/service.py` | **新增** `generate_task_from_image()`：识别结果 → 定式正文润色（AI 失败降级模板）；`SYSTEM_PROMPT_IMAGE_TASK` |
| `app/modules/ai/router.py` | `profiles` 增加 `image_recognize`（可单独指定视觉模型） |
| `app/modules/task/service.py` | **新增** `create_task_from_recognized()`：渲染正文 + 原图挂到任务 + 正文追加「问题反馈截图」+ 活动 `create_from_image` |
| `app/modules/task/router.py` | **新增** `POST /tasks/recognize-image`（不落库）、`POST /tasks/from-image`（落库，`ai_polish` 可关） |
| `app/modules/task/schemas.py` | `ImageTaskRecognizeIn` / `ImageTaskCreateIn` |
| `web/src/views/task/ImageTaskDialog.vue` | **新增**：上传（≤5 张）→ 识别 → 表单（反馈人/反馈时间/问题摘要/经过/分类/优先级/涉及资源/期望/关联资源）→ 创建；AI 不可用时提示手工填写 |
| `web/src/views/task/TaskListView.vue` | 工具栏/空态增加「从图片创建」入口 |

识别抽取字段：`kind(chat/error_screenshot/monitor/table)`、`reporter`、`reported_at`、`problem`、`detail`（保留聊天先后顺序）、`category`、`priority`、`related_tables`、`expected`、`confidence`。

**降级策略**：AI 未启用/失败 → 返回空 info + `needs_manual=true`，**绝不编造聊天内容**；用户可手工填写后通过 `from-image` 创建（正文由模板渲染，AI 润色自动关闭）。

**测试**：`tests/test_b3_image_task.py`（4 例）——AI 未启用降级、非图片拒绝、AI JSON 解析、识别结果建任务并挂图。全量 `pytest tests -q` 33 passed。
