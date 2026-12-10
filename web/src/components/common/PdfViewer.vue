<template>
  <!--
    PDF 只读预览（docs/20a §3.3.3 P1）：**内网老浏览器兜底**。

    **为什么需要它**：浏览器内置 PDF 阅读器（Chrome/Edge 的 PDFium）只在**新版**浏览器里有；
    内网常见的老 Edge（UWP，无内置阅读器）/ IE11 / 精简版浏览器根本打不开二进制，表现为白框或直接下载。
    这里用 `pdfjs-dist` 自己画 Canvas，不依赖浏览器内置阅读器，任何能跑 ES2020 的浏览器都能显示。

    **能力检测兜底（重要）**：`pdfjs-dist@5.x` 依赖 `Promise.withResolvers` / `OffscreenCanvas`
    等较新 API。**测到不支持就不渲染**，emit `error` 让父级降级到"原生 iframe / 下载"——
    绝不能让它抛异常把整个预览弹窗炸掉（老机器上必然是白屏 + 控制台报错）。

    **资源**：cmaps / 标准字体 / wasm 解码器（JPX、JBIG2）由构建脚本拷到 `dist/pdfjs/`，
    走**本站静态路径**（内网禁止 CDN，AGENTS §5.9）。
  -->
  <div class="pdf-viewer" :style="{ height }">
    <div class="pv-toolbar">
      <el-button-group>
        <el-button size="small" :disabled="page <= 1 || loading" @click="go(page - 1)">上一页</el-button>
        <el-button size="small" :disabled="page >= total || loading" @click="go(page + 1)">下一页</el-button>
      </el-button-group>
      <span class="pv-page num">
        <el-input-number v-model="jumpTo" size="small" :min="1" :max="Math.max(1, total)" controls-position="right"
          style="width: 90px" :disabled="loading || !total" @change="onJump" />
        / <b>{{ total || '—' }}</b>
      </span>
      <el-button-group>
        <el-button size="small" :disabled="scale <= 0.5" @click="zoom(-0.25)">缩小</el-button>
        <el-button size="small" @click="setScale(1)">{{ Math.round(scale * 100) }}%</el-button>
        <el-button size="small" :disabled="scale >= 4" @click="zoom(0.25)">放大</el-button>
      </el-button-group>
      <span class="spacer" />
      <span v-if="loading" class="pv-hint text-3">加载中…</span>
    </div>

    <div ref="scrollRef" class="pv-canvas-wrap">
      <div v-if="state === 'error'" class="pv-state">
        <el-result icon="warning" title="PDF 渲染失败" :sub-title="errText">
          <template #extra><el-button @click="load">重试</el-button></template>
        </el-result>
      </div>
      <canvas v-show="state === 'ready'" ref="canvasRef" class="pv-canvas" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'
import { onBeforeUnmount, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    blob: Blob
    /** 初始缩放（1 = 适合容器宽度，会按容器与页面宽度自动算） */
    height?: string
  }>(),
  { height: '72vh' },
)

const emit = defineEmits<{ (e: 'error', msg: string): void; (e: 'loaded'): void }>()

const scrollRef = ref<HTMLElement>()
const canvasRef = ref<HTMLCanvasElement>()
const state = ref<'loading' | 'ready' | 'error'>('loading')
const errText = ref('')
const loading = ref(false)
const page = ref(1)
const total = ref(0)
const jumpTo = ref(1)
const scale = ref(1)

/** pdfjs 的文档代理 / 渲染任务（都必须在卸载时销毁，否则 worker 与 canvas 常驻内存） */
let pdfDoc: any = null
let renderTask: any = null
/** 序号：快速切换文件时旧渲染不能覆盖新渲染（同 `AuthBlobFrame` 的 seq 写法） */
let seq = 0
let disposed = false

/**
 * 能力检测：`pdfjs-dist@5` 用了 `Promise.withResolvers`（Chrome 119+ / 老 Edge 没有）。
 * 不支持就**提前退出**，让父级降级——比等它在解析中途抛错好得多（那时已经画了一半）。
 */
function supportsPdfJs(): boolean {
  try {
    const w = window as any
    return typeof (Promise as any).withResolvers === 'function' && typeof w.Worker === 'function'
  } catch {
    return false
  }
}

/** 懒加载 pdfjs：与 `ExcelViewer` 同样理由（低频操作，不进首屏） */
async function getPdfjs(): Promise<any> {
  const mod: any = await import('pdfjs-dist')
  const worker: any = await import('pdfjs-dist/build/pdf.worker.min.mjs?url')
  // ⚠️ bundle 内 worker 必须走 `?url`（Vite 会把它当独立资源打出来），不能直接 `new Worker(...)`
  if (mod.GlobalWorkerOptions && worker?.default) {
    mod.GlobalWorkerOptions.workerSrc = worker.default
  }
  return mod
}

/** 站点静态资源目录（构建时由脚本从 pdfjs-dist 拷入，见 `scripts/copy-pdfjs-assets.mjs`） */
const ASSET_BASE = `${import.meta.env.BASE_URL || '/'}pdfjs/`.replace(/\/{2,}/g, '/')

function fail(msg: string) {
  state.value = 'error'
  errText.value = msg
  emit('error', msg)
}

async function load() {
  const my = ++seq
  state.value = 'loading'
  errText.value = ''
  total.value = 0
  page.value = 1
  jumpTo.value = 1
  if (!supportsPdfJs()) {
    fail('当前浏览器不支持 PDF.js 所需特性（可用「下载」查看，或换用新版 Chrome/Edge）。')
    return
  }
  try {
    const pdfjs = await getPdfjs()
    if (my !== seq || disposed) return
    // 已有一份文档时先销毁，避免重复打开同一文件时 worker 叠加
    try {
      await pdfDoc?.destroy?.()
    } catch {
      /* 忽略：销毁失败不影响新文档 */
    }
    pdfDoc = await pdfjs.getDocument({
      data: new Uint8Array(await props.blob.arrayBuffer()),
      // 中文 PDF 必须给 cMap：不给会报 "CMap not found"，页面只显示方块
      cMapUrl: `${ASSET_BASE}cmaps/`,
      cMapPacked: true,
      standardFontDataUrl: `${ASSET_BASE}standard_fonts/`,
      wasmUrl: `${ASSET_BASE}wasm/`,
    }).promise
    if (my !== seq || disposed) return
    total.value = pdfDoc.numPages
    emit('loaded')
    await renderPage(1, my)
  } catch (e: any) {
    if (my !== seq || disposed) return
    fail(`PDF 渲染失败：${e?.message || e}`)
  }
}

async function renderPage(n: number, my = seq) {
  if (!pdfDoc || !canvasRef.value) return
  loading.value = true
  try {
    // 上一个未完成的渲染必须取消，否则两次渲染会同时写同一张 canvas
    try {
      renderTask?.cancel?.()
    } catch {
      /* 已完成的 task 取消会抛，忽略 */
    }
    const p = await pdfDoc.getPage(n)
    if (my !== seq || disposed) return
    // 以容器宽度为基准算缩放：**不写死倍数**，否则窄屏看半个页面、宽屏周围一大片空白
    const wrapW = (scrollRef.value?.clientWidth || 800) - 24
    const base = p.getViewport({ scale: 1 })
    const fit = wrapW / base.width
    const viewport = p.getViewport({ scale: Math.max(0.2, fit * scale.value) })
    const canvas = canvasRef.value
    const ctx = canvas.getContext('2d')
    if (!ctx) {
      fail('浏览器不支持 Canvas 2D，无法渲染 PDF。')
      return
    }
    // devicePixelRatio 补偿：不补的话高分屏上文字发虚
    const dpr = Math.min(3, window.devicePixelRatio || 1)
    canvas.width = Math.floor(viewport.width * dpr)
    canvas.height = Math.floor(viewport.height * dpr)
    canvas.style.width = `${Math.floor(viewport.width)}px`
    canvas.style.height = `${Math.floor(viewport.height)}px`
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    renderTask = p.render({ canvasContext: ctx, viewport })
    await renderTask.promise
    if (my !== seq || disposed) return
    state.value = 'ready'
    page.value = n
    jumpTo.value = n
  } catch (e: any) {
    // 取消渲染不是错误（切换页时会主动 cancel），别把 AbortException 当失败弹给用户
    if (e?.name === 'RenderingCancelledException') return
    if (my !== seq || disposed) return
    fail(`PDF 第 ${n} 页渲染失败：${e?.message || e}`)
  } finally {
    if (my === seq) loading.value = false
  }
}

function go(n: number) {
  if (n < 1 || n > total.value || loading.value) return
  void renderPage(n)
}

function onJump(v: number | undefined) {
  const n = Number(v || 1)
  if (n === page.value) return
  go(n)
}

function zoom(delta: number) {
  scale.value = Math.min(4, Math.max(0.5, Number((scale.value + delta).toFixed(2))))
  void renderPage(page.value)
}

function setScale(v: number) {
  scale.value = v
  void renderPage(page.value)
}

watch(
  () => props.blob,
  () => {
    if (props.blob) void load()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  disposed = true
  try {
    renderTask?.cancel?.()
  } catch {
    /* 忽略 */
  }
  try {
    pdfDoc?.destroy?.()
  } catch {
    /* 忽略 */
  }
  pdfDoc = null
  renderTask = null
  // canvas 尺寸归零，尽快释放显存（大 PDF 单页 canvas 可达几十 MB）
  if (canvasRef.value) {
    canvasRef.value.width = 0
    canvasRef.value.height = 0
  }
})

defineExpose({ reload: load })
</script>

<style scoped lang="scss">
.pdf-viewer {
  display: flex;
  flex-direction: column;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  overflow: hidden;
}
.pv-toolbar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  background: var(--dsj-surface);
  border-bottom: 1px solid var(--dsj-border-soft);
  font-size: 12px;
  flex-wrap: wrap;
}
.pv-page { display: inline-flex; align-items: center; gap: 4px; }
.pv-hint { font-size: 12px; }
.spacer { flex: 1; }
.pv-canvas-wrap {
  flex: 1;
  overflow: auto;
  display: flex;
  justify-content: center;
  align-items: flex-start;
  padding: 12px;
}
.pv-state { width: 100%; }
.pv-canvas {
  background: #fff;
  box-shadow: var(--dsj-shadow);
  border-radius: 2px;
}
</style>
