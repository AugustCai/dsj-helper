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

**必须同时绑 `:before-close`**：

```html
<el-dialog
  :model-value="modelValue"
  :before-close="beforeClose"
  @update:model-value="onModelUpdate"
>
```

```ts
const guard = useUnsavedGuard({ label, snapshot: () => form })

/**
 * 遮罩 / ESC / × 走这里：el-dialog 会等 done() 才关闭。
 * 选「取消」直接 return、不调 done / 不 emit → 主弹窗保持打开、内容保留。
 */
async function beforeClose(done: () => void) {
  if (!(await guard.confirmClose())) return
  emit('update:modelValue', false)
  done()
}

async function onModelUpdate(v: boolean) {
  if (v) { emit('update:modelValue', true); await guard.markClean(); return }
  // ⚠️ 必须先判 props.modelValue：程序化关闭 / 确认放弃后父组件已置 false，
  // el-dialog 离场动画结束（afterLeave）还会回传一次 update:modelValue(false)；
  // 不忽略会在提交成功后误弹「放弃未保存内容」
  if (!props.modelValue) return
  if (await guard.confirmClose()) emit('update:modelValue', false)
}
```

⚠️ **不能只靠 `@update:model-value` 拦截用户关闭**：el-dialog 没绑 `before-close` 时，
点遮罩 / ESC / × 会先把自己的内部 `visible` 置 false（主弹窗立刻消失），再在 `afterLeave`
才 emit `update:modelValue(false)`。此时确认框才弹出来 → 选「取消」主弹窗也不会回来，
且父组件的 `modelValue` 仍为 `true`，再点打开按钮也不会重新弹出。`before-close` 正是把
"确认"提前到真正关闭之前。

保存成功后的程序化关闭直接 `emit('update:modelValue', false)`，跳过未保存检查；
注意必须在回填 / 重置完成之后才 `markClean()`（异步数据落地后基线才不会把回填当成编辑）。

### 动态标题

`label` 支持传函数，在每次弹提示时读取。同一个弹窗复用多种动作时用它给出准确标题，
例如 `AddProgressDialog` 的 `label: () => props.title`（「提交完成」「停止任务」「添加处理记录」等），
或子任务弹窗 `() => (editing.value ? '编辑步骤' : '添加步骤')`。

---

## 3. 保存动作由表单自己负责

提示框只问「是否放弃」，**不再回调保存**。表单原有的「创建任务 / 确定」按钮逻辑保持不动，
接入 guard 不需要改动保存函数的签名或返回值。

---

## 4. 已接入

| 位置 | 弹窗 |
|---|---|
| `views/task/TaskListView.vue` | 新建任务（运维/专项）、批量派发、批量打回 |
| `views/task/TaskDetailView.vue` | 变更任务分类 |
| `views/task/ShareDialog.vue` | 分享任务（有效期/口令/选项） |
| `components/task/TaskOpsDetail.vue` | 派发任务、转为专项任务、修改任务标题、升级任务优先级、编辑协作人 |
| `components/task/AddProgressDialog.vue` | 添加处理记录、接收、开始处理、提交完成、确认完成、打回、重新打开、撤销、停止任务、挂起、恢复（任务详情与任务列表共用，同文件已统一保护） |
| `components/task/TaskSubtaskPanel.vue` | 添加备注 / 附件、添加 / 编辑步骤、批量指派实施人 |
| `components/task/TaskProblemReview.vue` | AI 评审（问题描述问答草稿） |

> 任务详情里的 `DangerConfirm`（转为专项任务二次确认）只是确认框，没有可填写内容，不接未保存保护。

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
