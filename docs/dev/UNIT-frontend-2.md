# UNIT-frontend-2 · 预警中心 + 运维任务（MD 编辑器 / 编辑记录 / 分享）+ 报告中心 + 专项管理

> 状态：**已完成**（2026-12-03 ~ 2026-12-04）
> 范围：`web/src/views/{alert,task,share,report,project}/`、`web/src/components/markdown/`

## 1. 页面清单

| 页面 | 文件 | 说明 |
|------|------|------|
| 预警中心 | `views/alert/AlertListView.vue`（776 行） | 统计条（未处理/P1/今日新增/MTTA）、筛选（状态/类型/级别/资源远程搜索/只看我负责的）、批量认领；行点击右侧抽屉：证据指标、证据柱状图（含阈值线）、流转时间线、认领/静默/关闭/转任务 |
| 规则模板 | `views/alert/RuleTemplateView.vue` | 模板列表 + JSON 编辑 |
| 任务列表 | `views/task/TaskListView.vue` | 状态多选/优先级/关键字、**列表↔按人分组**（组长视角：进行中/超期/近期完成）、新建任务 |
| 任务详情 | `views/task/TaskDetailView.vue`（1315 行） | sticky 状态条、状态流转、分享、AI 助手；左栏属性+**编辑记录时间轴（±行数/摘要/diff/恢复）**+活动流；右栏 正文/评论；**md-editor-v3 三态**（编辑/分屏/预览）、图片粘贴上传、编辑锁开始编辑/心跳/自动保存提示/请求编辑权；AI 生成初稿·润色·摘要 |
| 转任务 | `views/task/ToTaskDialog.vue` | 模板/优先级/协作者/截止/AI 开关 |
| 分享 | `views/task/ShareDialog.vue` | 有效期/口令/脱敏/水印/允许下载；生成即复制；已生成链接列表、访问次数、撤销 |
| 成员 | `views/task/MemberDialog.vue` | 协作者增删 |
| 分享页 | `views/share/ShareView.vue`（536 行） | 免登录独立布局、口令、失效页、水印、"内网链接勿外传"提示、只读渲染 |
| 报告中心 | `views/report/ReportView.vue` | 周报/月报列表、生成（类型/范围/时间）、详情渲染、导出 |
| 专项管理 | `views/project/ProjectListView.vue` | 专项列表/新建/编辑/归档、成员、纳管资源 |
| 组件 | `components/markdown/DiffView.vue`、`MarkdownView.vue` | 编辑记录 diff 与只读渲染 |

## 2. 关键交互实现
- **编辑锁**：进入详情先只读；「开始编辑」→ `POST /tasks/{id}/lock`，30s 心跳、15s 自动保存（`PUT /autosave`），失败/被抢占自动转只读并提示复制内容
- **编辑记录**：每次自动保存后刷新时间轴，显示 `+N/-M` 与摘要；点开可看 unified diff 并「恢复到该版本」
- **分享**：生成后立即复制链接；分享页通过 `/api/v1/public/shares/{token}` 无鉴权读取（口令 401 → 输入后 verify）

## 3. 接口依赖
`/alerts*`（含 stats/ack/resolve/silence/to-task）、`/alert-rules/*`、`/tasks*`（lock/autosave/versions/edit-logs/comments/members/shares/ai）、`/shares/{id}`、`/public/shares/*`、`/files`、`/reports*`、`/projects*`

## 4. 验证
`npx tsc --noEmit` ✅ ｜ `npx vite build` ✅ ｜ `node devcheck.mjs` 65/65 ✅

## 5. 遗留
- 实时多人提示用轮询（30s）而非 SSE
- AI 流式输出前端按整段呈现
