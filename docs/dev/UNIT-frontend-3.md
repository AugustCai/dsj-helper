# UNIT-frontend-3 · 看板（个人/专项/全体）+ 应用导航

> 状态：**已完成**（2026-12-03 ~ 2026-12-04）
> 范围：`web/src/views/board/*`、`web/src/views/applink/AppLinkView.vue`、`web/src/components/board/*`、`web/src/api/{board,applink}.ts`、`web/src/utils/{boardMock,boardWidgets,boardPresets}.ts`

## 1. 看板

| 文件 | 说明 |
|------|------|
| `components/board/BoardShell.vue`（648 行） | 看板外壳：编辑模式、拖拽/缩放、添加组件、布局保存（debounce）、刷新、自动刷新 |
| `components/board/GridBoard.vue`（346 行） | **自研 12 列栅格**（Vue3 下 vue-grid-layout 2.x 为 Vue2 组件，改用自研：鼠标事件拖拽 + 右下角缩放 + 碰撞检测） |
| `components/board/WidgetRenderer.vue`（691 行） | 按返回 `type` 分派：kpi / line / bar / pie / table / grid（状态墙）/ heatmap（日历热力）；空态/错误重试 |
| `components/board/WidgetCard.vue` | 卡片外壳：标题、刷新、⋯ 菜单（编辑配置/复制/删除） |
| `components/board/AddWidgetDialog.vue` + `ConfigFieldForm.vue` | 从 `/boards/widget-types` 拉注册表 → 按 `config_schema.fields` 动态渲染配置表单 → 预览 → 添加 |
| `views/board/BoardView.vue` | 我的看板：无看板时从模板创建（`template_key`） |
| `views/board/ProjectBoardView.vue` | 专项看板：选择专项 → 按 scope 查询 |
| `views/board/GlobalBoardView.vue` | 全体大板：深色大屏、`?tv=1` 全屏、自动刷新 |
| `utils/boardMock.ts` | 演示数据（`?mock=1`），仅用于接口不可用时展示，正常走真实接口 |

支持 15 种组件类型（与后端 `GET /boards/widget-types` 一致）：kpi、trend.delta、rank.delta、dist.state、dist.category、dist.alert_type、dist.task、trend.alert、trend.alert_close、list.alert、heat.calendar、status.grid、rank.tasks、list.task、trend.check_quality。

## 2. 应用导航
`views/applink/AppLinkView.vue`（712 行）：卡片网格；管理员（`applink:manage`）可新增/编辑/删除/排序/启停；表单校验 URL 必须 `http(s)://`；**点击按 open_mode 打开固定 URL，不携带任何参数、不做替换、不内嵌 iframe**。

## 3. 验证
`npx tsc --noEmit` ✅ ｜ `npx vite build` ✅ ｜ `node devcheck.mjs` 65/65 ✅

## 4. 遗留
- 未做组件级 PNG/CSV 导出（设计文档中提到，V1.1 补）
- 大屏轮播未做（定时刷新已有）
