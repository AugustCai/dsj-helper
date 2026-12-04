# UNIT · frontend-1（骨架 + 工作台 + 资源 + 系统管理）

> 状态：**已完成**（2026-12-03 ~ 2026-12-04，由 root 收尾 `PreferenceView`）
> 范围：`web/src/{router,layouts,stores,utils,styles,components/common}`、`views/workbench/`、`views/resource/`、`views/system/*`、`views/ProfileView.vue`

## 1. 骨架（其他前端共用，改动需同步）

- `vite.config.ts`：Vite 6 + Element Plus 按需自动导入（unplugin-auto-import / unplugin-vue-components）+ `@` 别名 + `/api` 代理
- `router/index.ts`：全部路由 + `menuTree`（`perm` 控制显隐）；`/login`、`/s/:token` 为 public
- `layouts/DefaultLayout.vue`：可折叠侧栏、面包屑、全局搜索、应用下拉（`/app-links`）、通知铃铛、用户菜单
- `api/http.ts`：get/post/put/del + 401 跳登录 + 统一错误 toast + `PageResult<T>`
- `stores/auth.ts`、`directives/permission.ts`（`v-has-perm`）、`utils/{format,constants}.ts`
- `styles/tokens.scss`：主色 `#2F6BFF`、背景 `#F5F7FA`、圆角 8、13px 正文、状态语义色

## 2. 页面清单

| 页面 | 文件 | 说明 |
|------|------|------|
| 工作台 | `views/workbench/WorkbenchView.vue` | KPI×4、最新预警表、30 天趋势、状态环形、待办任务；按角色显示文案 |
| 资源台账 | `views/resource/ResourceListView.vue` | 多条件筛选、批量操作、状态圆点、导出、导入入口、新建/编辑抽屉 |
| 资源详情 | `views/resource/ResourceDetailView.vue` | sticky 状态条；Tab：概览（基本信息/最新状态/相关系统跳转/趋势图）、更新轨迹（检查明细表）、巡检计划、预警规则、预警记录、配置 |
| 规则编辑 | `views/resource/RuleEditor.vue` | 未更新 / 同比波动 / 采集失败三组参数 + 历史模拟 |
| 巡检计划 | `views/resource/PlanListView.vue` | 列表、启停、立即执行 |
| 采集记录 | `views/resource/JobListView.vue` | 状态/错误类型筛选、耗时 |
| 导入 | `views/resource/ResourceImportDialog.vue` | Excel/CSV 上传 + 错误行报告 |
| 用户与角色 | `views/system/UserView.vue` | 用户 CRUD、角色权限矩阵 |
| 组织 | `views/system/OrgView.vue` | 树形组织 |
| 数据源 | `views/system/DatasourceView.vue` | 连接状态、类型切换、测试连接（延迟+版本）、探测方言 |
| 分类标签 | `views/system/CategoryView.vue` | 分类树 + 标签 |
| 通知配置 | `views/system/NotifyView.vue` | 企微/钉钉/SMTP + 测试发送 |
| AI 配置 | `views/system/AiView.vue` | OpenAI 兼容参数 + 测试 + 调用日志 |
| 审计 | `views/system/AuditView.vue` | 筛选 + 详情抽屉 |
| 系统偏好 | `views/system/PreferenceView.vue` | 与 `/system/preferences` 字段对齐（brand_name/logo_url/timezone/retain_*/page_size） |
| 个人中心 | `views/ProfileView.vue` | 基本信息 + 修改密码 |

## 3. 接口依赖
`/auth/me`、`/users*`、`/roles*`、`/orgs*`、`/datasources*`、`/resources*`（含 timeline/series/check-now）、`/categories`、`/tags`、`/inspect/plans|jobs`、`/alert-rules/*`、`/app-links`、`/system/{notify-config,ai-config,ai-logs,preferences}`、`/audit-logs`、`/home/overview|trend`

## 4. 验证
- `npx tsc --noEmit` 0 error；`npx vite build` ✅；`node devcheck.mjs` 全量 65/65 ✅
- 浏览器人工点检未做（遗留）

## 5. 遗留
- 资源台账"列设置记忆"未实现（表头自定义）
- 资源详情"分区热力图"以表格呈现（未用热力图组件）
