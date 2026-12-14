# 弹窗/侧边栏「未保存编辑保护」接入说明

> 实现：`web/src/utils/unsavedGuard.ts`（`useUnsavedGuard`）
> 起因：用户反馈"新建运维任务填好资料后，**误点弹窗外的空白处**，内容全部丢失"。

---

## 1. 它做什么

用户在弹窗 / 侧边栏里编辑过内容后，**点遮罩、按 ESC、点 ×** 不再静默关闭，
而是弹出「「xx」是否放弃未保存的内容？」：

| 用户选择 | 结果 |
|---|---|
| **确定** | 放弃本次编辑并关闭 |
| **取消** | **保持弹窗打开**，输入原样保留，继续编辑 |
| **右上角 ×**（或 ESC） | 同「取消」，继续编辑 |

**没编辑过**时点空白处仍照常关闭——不为了防误触把所有弹窗都锁死。

> 提示框**不提供「保存」按钮**：保存由表单自己的按钮负责。用户想保存就点「取消」
> 回到表单再提交。这样提示框语义单一（只问"丢不丢"），不会出现"点了保存却校验不通过"的中间态。

### 为什么用"快照对比"而不是"有 input 事件"
只统计输入事件会把「打开→点一下输入框→关闭」误判成"编辑过"，一打开就提示。
`useUnsavedGuard` 在弹窗**打开并回填完成后**拍一份 JSON 快照（`markClean()`），
关闭时比对：**内容与打开时一致 = 等同没编辑**。
因此"输入后又删回原样""双击无变化""代码回填"都不会误报。

---

## 2. 两种接入模式

### 模式 A：视图内自带 `visible` ref（推荐）

```ts
const guard = useUnsavedGuard({
  label: '新建任务',
  snapshot: () => createForm,     // 可 JSON 序列化的对象
})
const createVisible = guard.visible   // 兼容既有代码
```

```html
<el-dialog
  v-model="createVisible"
  :before-close="guard.beforeClose"
>
  <template #footer>
    <el-button @click="guard.requestClose()">取消</el-button>
  </template>
</el-dialog>
```

打开弹窗后必须 `await guard.markClean()`（或 `void guard.markClean()`），否则基线没拍，
会把回填当成编辑。

> ⚠️ **页脚「取消」不能直接写 `visible = false`**：程序化关闭**不走 `before-close`**，
> 会绕过检查静默丢弃。必须改用 `guard.requestClose()`。

### 模式 B：受控组件（`:model-value` + `@update:model-value`）

```ts
const guard = useUnsavedGuard({ label, snapshot: () => form })

async function onModelUpdate(v: boolean) {
  if (v) { emit('update:modelValue', true); await guard.markClean(); return }
  if (await guard.confirmClose()) emit('update:modelValue', false)
}
```

受控组件**不要**再绑 `before-close`——会与 `update:model-value` 二次确认互相打架。

---

## 3. 保存动作由表单自己负责

提示框只问「是否放弃」，**不再回调保存**。表单原有的「创建任务 / 确定」按钮逻辑保持不动，
接入 guard 不需要改动保存函数的签名或返回值。

---

## 4. 已接入

| 位置 | 弹窗 |
|---|---|
| `views/task/TaskListView.vue` | 新建任务（运维/专项）、批量派发、批量打回 |

已验证（Playwright，11/11）：未编辑点遮罩直接关闭、已编辑弹出「取消/确定」、
点「取消」与右上角 × 均继续编辑且输入不丢、点「确定」放弃并关闭、重开后内容已清空。

## 5. 待接入（同一套模式，逐个照抄）

按"用户会填内容 + 当前点遮罩会直接关"筛选：

- [ ] `views/task/ImageTaskDialog.vue`（图片识别建单）
- [ ] `components/task/CreateTaskDialog.vue`（专项页建单；**注意该项目前会挂载两个实例**，接线前先查清重复挂载来源）
- [ ] `views/task/CategoryView.vue`（任务分类编辑）
- [ ] `views/task/ToTaskDialog.vue`（预警转任务）
- [ ] `views/project/ProjectListView.vue`（新建/编辑专项）
- [ ] `views/ops/LeaveApplyDialog.vue`、`HolidayEntryDialog.vue`、`DutyFillDialog.vue`、`CategoryOwnerDialog.vue`
- [ ] `views/report/ReportView.vue`（生成报告）
- [ ] `views/system/OrgView.vue`、`AccessView.vue`、`CategoryView.vue`
- [ ] `views/alert/RuleTemplateView.vue`
- [ ] `views/project/components/FolderDialog.vue`、`MemberInviteDialog.vue`
- [ ] `views/resource/ResourceListView.vue`（批量改负责人）

> 已有 `:close-on-click-modal="false"` 的表单（`ResourceEditDrawer`、`UserView`、`DatasourceView`、
> `PlanListView`、`AppLinkView`、`LedgerFormDrawer` 等）**点遮罩本来就不会丢数据**，
> 优先级低；但它们的页脚「取消」仍是静默丢弃，可按需接入。

## 6. 已知风险

- **`markClean()` 的时机**：必须在回填与模板渲染完成后调用。异步回填（如分类正文模板）
  如果在 `markClean()` 之后才落地，会被判为"用户编辑"，导致打开即提示。
  接入异步回填的表单时，应把 `markClean()` 放在回填的 `await` 之后。
- **提示框不是保存入口**：它只问"是否放弃"。若将来想恢复"保存"按钮，
  需要同时处理"保存校验失败要保持打开"，否则会出现点了保存却关掉的假成功。
