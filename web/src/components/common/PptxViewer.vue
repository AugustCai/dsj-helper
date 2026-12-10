<template>
  <!--
    PPT 只读预览（pptx-preview 1.0.7）—— 专项文档库 / 任务附件里的 `.pptx` 在线看。

    **为什么用 `mode: 'list'` 而不是 `'slide'`**：附件预览的场景是"快速扫一眼这张 PPT 讲了什么"，
    纵向平铺所有幻灯片一屏滚到底比一页页点箭头更符合这个目的；`slide` 模式留给需要"放大讲"的场合。

    ⚠️ 体积与性能（写在这里便于以后排查构建体积）：
    - `pptx-preview` **自带一份 echarts 5**（本项目主依赖是 echarts 6），打包时两份 echarts 都在产物里，
      这是重复体积的来源。**本组件不要再 import echarts**，也别指望调用方去 dedupe（版本大版本不同，dedupe 不掉）。
    - 它用 `jszip` 在浏览器里解 zip，**解析大 PPT 很慢**（几十页 + 大图时可达十几秒）。
      调用方的约定是 **> 20MB 的 PPT 直接走下载**，本组件不额外限制大小，但给了 30s 超时兜底
      （见 `PREVIEW_TIMEOUT_MS`），避免用户面对无限转圈。
    - 它是**重依赖**，本组件自身不做懒加载：调用方应该用 `defineAsyncComponent(() => import('.../PptxViewer.vue'))`
      或 `el-dialog` 的 `destroy-on-close`，让这块代码只在真正预览 PPT 时才下载。
  -->
  <div class="pptx-viewer" :style="{ height }">
    <!--
      容器结构（**两层，不能省**）：
      外层 `.pv-scroll` 是唯一的滚动容器（`overflow:auto`），高度 = `props.height`；
      内层 `.pv-canvas` 才是交给 `init()` 的真实 DOM —— 取它的 `clientWidth` 当渲染宽度。
      ⚠️ 滚动条必须在**外层**：内层一旦自己滚，宽度会扣除滚动条宽，ResizeObserver 就会在
         "重建 → 宽度变化 → 再重建"之间来回抖，表现为页面不停闪烁。
    -->
    <div ref="scrollEl" class="pv-scroll">
      <div ref="containerEl" class="pv-canvas" />
    </div>

    <div v-if="state === 'loading'" class="pv-state">
      <el-icon class="is-loading"><Loading /></el-icon>
      <span class="text-3">PPT 渲染中…{{ filename ? `（${filename}）` : '' }}</span>
    </div>

    <div v-else-if="state === 'error'" class="pv-state">
      <el-result icon="warning" title="PPT 渲染失败" :sub-title="errText">
        <template #extra>
          <!-- ⚠️ 必须包一层：`@click="render"` 会把 MouseEvent 当成 `forceWidth` 传进去 -->
          <el-button @click="() => render()">重试</el-button>
        </template>
      </el-result>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'
import { init } from 'pptx-preview'
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

/**
 * PPT 只读预览。调用方契约：
 * `<PptxViewer :blob="blob" :filename="doc.name" @error="…" @loaded="…" />`
 *
 * `blob` 由调用方持有（通常是带 token 取回的字节），本组件**不** revoke、也不改它。
 */
const props = withDefaults(
  defineProps<{
    /** 已取回的 PPT 字节（必填） */
    blob: Blob
    filename?: string
    /** 外层高度（默认 70vh） */
    height?: string
  }>(),
  { filename: '', height: '70vh' },
)

const emit = defineEmits<{ (e: 'error', msg: string): void; (e: 'loaded'): void }>()

export type PptxPreviewer = ReturnType<typeof init>

/** 容器还没量到宽度时的兜底（16:9 常规演示文稿的常见渲染宽度） */
const FALLBACK_WIDTH = 960
/** 单页渲染高度（只用于 `mode:'slide'` / 背景换算；list 模式下每页按真实版面比例确定高度） */
const DEFAULT_SLIDE_HEIGHT = 540
/** `preview()` 是内部异步渲染（解 zip + 逐页建 DOM），给一个超时兜底：30s 还没 resolve 就报错 */
const PREVIEW_TIMEOUT_MS = 30_000
/** 宽度变化小于该值不重建（滚动条出入会带来 1~15px 抖动，重建一次要几百毫秒） */
const MIN_WIDTH_DELTA = 16

const scrollEl = ref<HTMLDivElement | null>(null)
const containerEl = ref<HTMLDivElement | null>(null)
const state = ref<'loading' | 'ready' | 'error'>('loading')
const errText = ref('')

/** 当前预览器实例（销毁后置空，避免重复 destroy） */
let previewer: PptxPreviewer | null = null
let observer: ResizeObserver | null = null
/** 最近一次成功 init 的宽度（判断宽度变化是否值得重建） */
let lastWidth = 0
/**
 * 序号：快速连续切换文件时，旧的 `preview()` 可能比新的更晚 resolve。
 * 每次 `render()` 自增，异步回来先比对 `my !== seq` 直接丢弃（参考 `AuthBlobFrame.vue` 的写法）。
 */
let seq = 0
/** 已卸载标记：卸载后异步回来不能再 init，更不能 emit */
let disposed = false
/** 超时兜底 timer */
let timeoutTimer: ReturnType<typeof setTimeout> | null = null

function clearTimeoutTimer() {
  if (timeoutTimer !== null) {
    clearTimeout(timeoutTimer)
    timeoutTimer = null
  }
}

/**
 * ⚠️ 销毁预览器 —— 本组件最容易泄漏的地方：
 * `pptx-preview` 渲染时会把 pptx 包内的图片/媒体转成 **blob: URL**（`URL.createObjectURL`）挂在 DOM 上
 * （见其 `reader/index` 里 `new Blob(...)` + createObjectURL 的媒体分支），并注册内部事件/定时器；
 * **它的 `destroy()` 只清内部事件总线，不 revoke 这些 blob: URL**，
 * 所以这里必须：① 调 `destroy()`；② **手动清空容器 innerHTML** 把带 blob: URL 的节点一并丢掉
 * （节点被移除后浏览器才会释放其 blob 引用）。只做 ① 或只做 ② 都会残留。
 */
function teardown() {
  clearTimeoutTimer()
  try {
    previewer?.destroy?.()
  } catch {
    /* 库内部的 destroy 出错不能影响后续清理 */
  }
  previewer = null
  if (containerEl.value) containerEl.value.innerHTML = ''
}

function fail(msg: string) {
  teardown()
  state.value = 'error'
  errText.value = msg
  emit('error', msg)
}

/** 取渲染宽度：优先真实容器，量不到（display:none / 未布局）时用兜底值 */
function measureWidth(): number {
  const w = containerEl.value?.clientWidth || 0
  return w > 0 ? Math.floor(w) : FALLBACK_WIDTH
}

/** 能力检测：老浏览器 / SSR 场景下没有 ResizeObserver，不能让整个弹窗炸掉 */
function canUseObserver(): boolean {
  return typeof ResizeObserver !== 'undefined'
}

/**
 * 真正建预览器并渲染。
 * @param force 文件切换时强制重建；宽度驱动时由调用方判断是否值得重建
 */
async function render(forceWidth = 0) {
  const my = ++seq
  // 上一次渲染彻底清掉（先断 observer，避免清空 DOM 时触发一次尺寸回调）
  disconnectObserver()
  teardown()

  if (!props.blob) return
  if (!containerEl.value) {
    // onMounted + nextTick 之后仍然没有容器（例如外层 v-if 还没渲染），直接报错而不是静默转圈
    fail('PPT 渲染失败：预览容器未就绪')
    return
  }

  state.value = 'loading'
  errText.value = ''

  const width = forceWidth > 0 ? forceWidth : measureWidth()
  const height = Math.max(120, Math.floor(containerEl.value.clientHeight || DEFAULT_SLIDE_HEIGHT))

  // 超时兜底：`preview()` 内部没有 abort 能力，只能"到点先报错 + 清容器"，
  // 若能拿到预览器则一并 destroy（此时它多半已经卡死，清掉比留着好）
  timeoutTimer = setTimeout(() => {
    if (my !== seq || disposed) return
    fail(`PPT 渲染超时（超过 ${PREVIEW_TIMEOUT_MS / 1000} 秒），文件可能过大或已损坏，请改用「下载」查看。`)
  }, PREVIEW_TIMEOUT_MS)

  try {
    // ⚠️ `preview()` 只吃 **ArrayBuffer**，不是 Blob；取字节这一步也可能失败（blob 已被释放）
    const buf = await props.blob.arrayBuffer()
    if (my !== seq || disposed) return

    // 能力检测：万一容器在异步期间被移出文档（如弹窗已关闭但未卸载），
    // 此时 clientWidth=0，用兜底宽度 init 出来的内容也是白的，不如直接等下一次触发
    if (!containerEl.value) return

    const el = containerEl.value
    previewer = init(el, { width, height, mode: 'list' })
    lastWidth = width

    // 先抓局部引用：超时兜底可能已经把 `previewer` 置空，这里不能再读模块级变量
    const p = previewer
    await p.preview(buf)
    // 回来时已被新渲染取代 / 已卸载 / 已超时报错 —— 全部丢弃。
    // ⚠️ 超时后 `seq` 不变，所以**必须**再看 `state`：否则迟到的 resolve 会把"超时错误"改回 ready
    // （用户会看到一块空白的"就绪"区域，比明确报错更难排查）。
    if (my !== seq || disposed) return
    if (state.value !== 'loading') return

    clearTimeoutTimer()
    // 空 PPT（全是空 slides）也算渲染成功，但给一句提示，避免用户对着白屏以为坏了
    if (p.slideCount === 0) {
      state.value = 'error'
      errText.value = 'PPT 渲染失败：文件里没有可显示的幻灯片'
      emit('error', errText.value)
      return
    }
    state.value = 'ready'
    emit('loaded')
  } catch (e: any) {
    // 不抛未捕获异常：统一 emit 给调用方弹 toast，自己也显示可重试的提示
    if (my !== seq || disposed) return
    fail(`PPT 渲染失败：${e?.message || e}`)
  }
}

/**
 * 宽度变化时重建。
 * ⚠️ 为什么必须重建而不是改样式：`pptx-preview` 在 `init()` 时按 `options.width` **一次性算出缩放比**
 * 与每页的渲染尺寸，事后改 DOM 宽度只会让整张幻灯片溢出/留白（它不会重算）。窄屏（如 375px）
 * 如果不传宽度，它按 pptx 自身版面（常见 960/1280）渲染 → 出横向滚动条、右侧内容被切。
 */
function onResize() {
  if (disposed || state.value === 'loading') return
  const w = measureWidth()
  if (Math.abs(w - lastWidth) < MIN_WIDTH_DELTA) return
  // 重建要重新解 zip + 逐页建 DOM，代价不小：阈值内（滚动条出入、1~15px 抖动）不动；
  // 且 `loading` 期间不重建（在途的 preview 已作废一次就够了，连续打断只会越来越慢）
  void render(w)
}

function attachObserver() {
  disconnectObserver()
  if (!canUseObserver() || !scrollEl.value) return
  // 观察**外层**：内层宽度就是外层内容区宽度；观察内层会在重建清空 DOM 时拿不到尺寸
  observer = new ResizeObserver(() => onResize())
  observer.observe(scrollEl.value)
}

function disconnectObserver() {
  observer?.disconnect()
  observer = null
}

watch(
  () => props.blob,
  (b) => {
    if (b) void render()
  },
)

onMounted(async () => {
  // ⚠️ `init()` 必须拿到**已布局**的真实 DOM：在 `onMounted` 同步阶段容器的 clientWidth 可能还是 0
  // （尤其 await 挂载在 `el-dialog` 里的场景），所以再等一个 `nextTick`。
  await nextTick()
  if (disposed) return
  attachObserver()
  void render()
})

onBeforeUnmount(() => {
  disposed = true
  // 顺序固定：先标记并递增 seq 让所有在途 async 作废 → 断 observer → destroy + 清容器
  seq++
  disconnectObserver()
  teardown()
})

defineExpose({ reload: () => render() })
</script>

<style scoped>
.pptx-viewer {
  position: relative;
  width: 100%;
  min-height: 240px;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  overflow: hidden;
}
/* 外层是唯一滚动容器：纵向滚所有幻灯片，横向只在极端窄屏出现 */
.pv-scroll {
  width: 100%;
  height: 100%;
  overflow: auto;
  /* 预留一点内边距，幻灯片不贴边 */
  padding: 8px;
  box-sizing: border-box;
}
/* 真正的预览容器：交给 pptx-preview 的 wrapper 绝对宽度 = 这里的内容宽度 */
.pv-canvas {
  width: 100%;
}
/* 库内部给每页套的 wrapper 默认黑底、无间距，这里补一点间隔，平铺时更容易区分页边界 */
.pv-canvas :deep(.pptx-preview-wrapper) {
  background: var(--dsj-bg) !important;
}
.pv-canvas :deep(.pptx-preview-slide-wrapper) {
  margin-bottom: 12px;
  box-shadow: var(--dsj-shadow);
}
.pv-state {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  background: var(--dsj-bg);
}
</style>
