# 弹窗/侧边栏「未保存编辑保护」接入说明

> 实现：`web/src/utils/unsavedGuard.ts`（`useUnsavedGuard`）
> 起因：用户反馈"新建运维任务填好资料后，**误点弹窗外的空白处**，内容全部丢失"。

---

## 1. 它做什么

用户在弹窗 / 侧边栏里编辑过内容后，**点遮罩、按 ESC、点 ×** 不再静默关闭，而是弹出提示：

| 用户选择 | 结果 |
|---|---|
| **保存** | 调用 `onSave` 真正提交；成功才关闭 |
| **取消** | 放弃本次编辑并关闭 |
| **右上角 ×**（或 ESC） | **保持弹窗打开**，输入原样保留，继续编辑 |

**没编辑过**时点空白处仍照常关闭——不为了防误触把所有弹窗都锁死。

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
  onSave: () => doCreate(),       // 必须返回 boolean（false/抛错 = 保存失败，不关）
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
const guard = useUnsavedGuard({ label, snapshot: () => form, onSave: () => submit() })

async function onModelUpdate(v: boolean) {
  if (v) { emit('update:modelValue', true); await guard.markClean(); return }
  if (await guard.confirmClose()) emit('update:modelValue', false)
}
```

受控组件**不要**再绑 `before-close`——会与 `update:model-value` 二次确认互相打架。

---

## 3. `onSave` 必须返回布尔

多数保存函数原来在失败时 `return`（undefined），guard 会当成"保存成功"而关闭弹窗。
**接入时必须改成失败返回 `false`、成功返回 `true`**：

```ts
async function doCreate(): Promise<boolean> {
  if (!valid) return false          // 原：return
  try { await post(...); return true }
  catch { return false }            // 原：catch {}
}
```

---

## 4. 已接入

| 位置 | 弹窗 |
|---|---|
| `views/task/TaskListView.vue` | 新建任务（运维/专项）、批量派发、批量打回 |

已验证（Playwright，9/9）：未编辑点遮罩关闭、编辑后提示、× 继续编辑不丢、取消放弃、保存提交后关闭。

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
- **自定义保存校验**：表单校验失败要保持打开——这正是 `onSave` 返回 `false` 的用途，
  不要改成"无论成败都关"。
