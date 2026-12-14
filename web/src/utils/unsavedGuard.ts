/**
 * 弹窗 / 侧边栏的**未保存编辑保护**（v1.0.17）。
 *
 * ## 解决什么问题
 * 用户在新建筑任务、编辑用户等表单里填了一堆内容，手一滑点到遮罩（弹窗外的空白处），
 * Element Plus 默认 `close-on-click-modal=true` 会**直接关闭并丢弃全部输入**。
 * 这是最伤体验的一类误操作：不是点错按钮，而是"点到别的地方"就白干。
 *
 * ## 期望行为（产品要求，逐条对应）
 * - **没编辑过** → 点空白处照常关闭（不要为了防误触就把所有弹窗都锁死）。
 * - **编辑过** → 点空白处**不关闭**，弹出提示：
 *   - 点 **「保存」** → 执行传入的 `onSave`，成功才关；
 *   - 点 **「取消」** → 放弃本次编辑并关闭；
 *   - 点 **右上角 ×** → **保持弹窗打开**，输入原样，用户继续编辑。
 *
 * ## 为什么用「快照对比」而不是「input 事件计数」
 * 只监听 `input` 会把这些情况误判成"已编辑"：
 * 打开弹窗→点一下输入框→关闭（什么都没改）、双击无变化、输入后又删回原样、
 * 或者表单由代码回填（`resetForm()` 赋值）触发的变化。
 * 快照对比能天然处理这些：**内容与打开时一致 = 等同没编辑**。
 *
 * ## 三个必须小心的点
 * 1. **快照时机**：必须在弹窗**打开并回填完成之后**拍快照（`await markClean()`），
 *    否则会把"回填"误判成"用户编辑"——打开编辑弹窗后什么都不动就提示，会很烦人。
 * 2. **程序化关闭不走 `before-close`**：页脚「取消」按钮若直接写 `visible = false`，
 *    会**绕过**脏检查静默丢弃。必须改用 `requestClose()`。
 * 3. **保存失败不能关**：`onSave` 抛错或返回 `false` 时保持弹窗打开，否则输入照样丢。
 *
 * ## 用法
 * ```ts
 * const guard = useUnsavedGuard({
 *   label: '新建任务',
 *   snapshot: () => createForm,          // 返回可 JSON 序列化的对象即可
 *   onSave: doCreate,                    // 返回 false / 抛错 = 保存失败，不关
 * })
 *
 * // 打开时
 * guard.visible.value = true
 * await guard.markClean()                // 回填完成后再拍基线
 * ```
 * ```html
 * <el-dialog
 *   v-model="guard.visible"
 *   :before-close="guard.beforeClose"
 *   :close-on-click-modal="true"
 * >
 *   ...
 *   <el-button @click="guard.requestClose()">取消</el-button>
 * </el-dialog>
 * ```
 */
import { ElMessageBox } from 'element-plus'
import { nextTick, ref, type Ref } from 'vue'

/** `onSave` 的返回值约定：返回 `false` 表示"保存未成功，保持弹窗打开"；其它一律视为成功。 */
export type SaveResult = void | boolean | Promise<void | boolean>

export interface GuardOptions {
  /** 给用户看的对象名，用于提示文案，如「新建运维任务」「编辑用户」 */
  label: string
  /** 采集用于比对的快照（返回一个可 JSON 序列化的对象） */
  snapshot: () => unknown
  /** 点「保存」时真正执行保存；抛错或返回 false 都视为失败，弹窗不关 */
  onSave?: () => SaveResult
}

export interface GuardExposed {
  /** 打开/关闭弹窗（`v-model` 绑定它） */
  visible: Ref<boolean>
  /** 是否检测到未保存编辑（可用于在标题旁显示小圆点） */
  dirty: Ref<boolean>
  /**
   * 弹窗打开、表单回填完成后重新采集基线快照。
   * **返回 Promise，必须 await**，否则"打开后立刻点遮罩"会因基线还没拍完而误判为脏。
   */
  markClean: () => Promise<void>
  /**
   * 传给 `<el-dialog>/<el-drawer>` 的 `:before-close`。
   * **遮罩点击、ESC、右上角 ×** 都会走这里，三种入口一次性覆盖。
   */
  beforeClose: (done: () => void) => Promise<void>
  /**
   * 程序化请求关闭（页脚「取消」按钮用）。
   * `v-model` 直接赋值**不会**经过 `before-close`，所以必须走这个函数才受保护。
   */
  requestClose: () => Promise<void>
  /**
   * **受控组件**（`:model-value` + `@update:model-value`，如 CreateTaskDialog / ImageTaskDialog）用。
   * 返回 `true` = 可以关闭；`false` = 保持打开。
   * 受控组件不要用 `before-close`（会与 `update:model-value` 二次确认打架）。
   */
  confirmClose: () => Promise<boolean>
  /** 无条件关闭（保存成功后的兜底，跳过脏检查） */
  closeSilently: () => void
}

/** 序列化快照；循环引用等极端情况退化成"永远视为脏"，宁可多提示也不丢数据。 */
function safeSerialize(value: unknown): string {
  try {
    return JSON.stringify(value ?? null)
  } catch {
    return `__unserializable_${Date.now()}_${Math.random()}__`
  }
}

export function useUnsavedGuard(opts: GuardOptions): GuardExposed {
  const visible = ref(false)
  const dirty = ref(false)
  /** 打开时的基线（弹窗刚打开、表单回填完毕后的内容） */
  let baseline = ''
  /** 已在提示中（防止用户狂点遮罩弹出多个确认框） */
  let prompting = false

  function resetDirty() {
    dirty.value = false
  }

  function isDirtyNow(): boolean {
    return safeSerialize(opts.snapshot()) !== baseline
  }

  function markClean(): Promise<void> {
    // 等回填/模板渲染带来的响应式变化落定后再拍基线。
    // 16ms 约两帧：足够让 `el-form` 的 model 变更后的 watcher 跑完，
    // 又不会让「打开后立刻点遮罩」的用户察觉到延迟。
    return nextTick().then(
      () =>
        new Promise<void>((resolve) => {
          setTimeout(() => {
            baseline = safeSerialize(opts.snapshot())
            resetDirty()
            resolve()
          }, 16)
        }),
    )
  }

  /**
   * 判断"是否允许关闭"。返回 `true` = 可以关；`false` = 保持打开继续编辑。
   *
   * 提示框语义（Element Plus MessageBox 只有两个按钮 + 右上角 ×）：
   * confirm = 保存 / cancel = 取消（放弃） / close(×, ESC) = 继续编辑。
   */
  async function confirmIfDirty(): Promise<boolean> {
    if (!isDirtyNow()) return true
    if (prompting) return false
    prompting = true
    dirty.value = true
    try {
      await ElMessageBox.confirm(
        `「${opts.label}」中有尚未保存的内容。\n点「保存」直接提交；点「取消」放弃本次编辑；点右上角 × 可继续编辑。`,
        '有未保存的编辑',
        {
          // cancel 与 close（× / ESC）必须区分：前者放弃，后者继续编辑
          distinguishCancelAndClose: true,
          confirmButtonText: '保存',
          cancelButtonText: '取消',
          type: 'warning',
          // 点提示框自己的遮罩不关闭，避免"再点一下空白就丢"
          closeOnClickModal: false,
          showClose: true,
        },
      )
      // 走到这里 = 用户选了「保存」
      if (opts.onSave) {
        try {
          const result = await opts.onSave()
          if (result === false) return false // 保存失败：保持打开
        } catch {
          return false // onSave 抛错：保持打开，让用户能改
        }
      }
      resetDirty()
      return true
    } catch (action) {
      // 'cancel' = 点「取消」→ 放弃编辑
      if (action === 'cancel') {
        resetDirty()
        return true
      }
      // 'close' = 点 × / ESC → **不关**，继续编辑
      return false
    } finally {
      prompting = false
    }
  }

  async function beforeClose(done: () => void): Promise<void> {
    // 关闭动作统一交给 done()，不额外置 visible=false（否则与 v-model 重复触发一次收尾）
    if (await confirmIfDirty()) done()
  }

  async function requestClose(): Promise<void> {
    if (await confirmIfDirty()) closeSilently()
  }

  function closeSilently() {
    resetDirty()
    visible.value = false
  }

  return { visible, dirty, markClean, beforeClose, requestClose, confirmClose: confirmIfDirty, closeSilently }
}
