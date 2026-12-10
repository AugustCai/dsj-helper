<template>
  <!--
    Word 文档高保真只读预览（`docx-preview` 路线，与 `ExcelViewer` 同档）。

    **为什么要有这个组件**（与后端 `render/html` 的"内容模式"分工）：
    - 后端 `render_docx()` 把正文转成"已转义的纯内容 HTML"（标题/段落/表格/列表/图片），
      优点是零风险、不吃前端内存，代价是**丢掉分页、页眉页脚、脚注、样式表**——用户看不出"这页到底长什么样"。
    - 这里是"**尽量像 Word**"的增强档：`docx-preview` 在浏览器里解析 OOXML，按真实纸张尺寸、
      页边距、样式表逐页铺出来。**分页**是选它而不是服务端渲染的核心理由（打印预览的口径才一致）。
    - ⚠️ **只用一种**：调用方优先试本组件，失败立即 `emit('error')` 降级到服务端内容模式
      （见 `DocPreviewDialog`）。两条路线**绝不能同时渲染**，否则用户会看到两份不一样的正文。

    契约：`blob` 是**调用方已经带 token 取回来的字节**——本组件**不发任何请求**，
    所以也不会重复触发"401 被当成会话过期跳登录"那条链路（见 `AuthBlobFrame` 头部注释）。
  -->
  <div class="dxv" :style="{ height }">
    <div v-if="state === 'loading'" class="dxv-state">
      <el-icon class="is-loading"><Loading /></el-icon>
      <span class="text-3">文档渲染中…{{ filename ? `（${filename}）` : '' }}</span>
    </div>

    <!--
      失败时**不**自己下载、也不自己重试成"内容模式"：降级策略归父组件（它有下载按钮与降级接口），
      这里只把原因 emit 出去，同时给一个可读的兜底文案，避免出现一块纯白的空框。
    -->
    <div v-else-if="state === 'error'" class="dxv-state">
      <el-result icon="warning" title="Word 渲染失败" :sub-title="errText">
        <template #extra>
          <el-button @click="render">重试</el-button>
        </template>
      </el-result>
    </div>

    <!--
      正文与样式**分两个容器**：`renderAsync(data, body, style, options)` 的第 3 参是样式容器。
      docx-preview 会把**所有 `<style>` 节点**（默认样式 / 主题 CSS 变量 / styles.xml / 编号 / 内嵌字体）
      塞进它，其余节点（正文、页眉页脚、`.docx-wrapper`）进第 2 参。
      ⚠️ 少传第 3 参时它会**自动回退成 body 容器**（`styleContainer ?? (styleContainer = bodyContainer)`），
      文档样式表就直接落在正文 DOM 里——`scoped` 只认节点所在的组件，管不到这些运行时生成的 `<style>`，
      一旦文档里有同名类/通配选择器（Word 导出的样式表经常是 `.Normal`、`p`、`*` 这类宽口径），
      就会**串到整页**（侧边栏、按钮全变形）。所以这里两个容器必须分开。
      它默认不可见：只负责"让样式生效"，不参与布局。
    -->
    <div v-show="state === 'ready'" class="dxv-scroll">
      <div ref="bodyRef" class="dxv-body" />
      <div ref="styleRef" class="dxv-style" aria-hidden="true" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    /** 调用方已带 token 取回的字节（本组件不负责请求，也不负责 revoke 调用方的 objectURL） */
    blob: Blob
    filename?: string
    /** 外层固定高度；内部滚动，不是整页滚 */
    height?: string
  }>(),
  { filename: '', height: '68vh' },
)

const emit = defineEmits<{ (e: 'error', msg: string): void; (e: 'loaded'): void }>()

const bodyRef = ref<HTMLElement>()
const styleRef = ref<HTMLElement>()
const state = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const errText = ref('')

/** 序号：快速切换文档时，**旧渲染的异步回调不能覆盖新文档**（写法同 `AuthBlobFrame` 的 seq） */
let seq = 0
/** 卸载标记：`renderAsync` 是异步的，回来时组件可能已经没了，此时绝不能再去碰 DOM */
let disposed = false

/**
 * `renderAsync` 的选项。
 * ⚠️ 下面三个 `false` 是**安全闸门**，不是性能开关，不要为了"还原度"打开：
 * - `renderComments: false`　批注气泡里是文档作者写的任意文本，且在预览里纯属噪音；
 * - `renderChanges: false`　　修订痕迹会以删除线/插入色渲染，很容易被误读成正文内容；
 * - `renderAltChunks: false`　altChunk 是"把一段外部 HTML 塞进 Word"的机制，**等于在预览里执行外来 HTML**，一律不渲染。
 */
const OPTIONS = {
  inWrapper: true,
  /**
   * ⚠️ **必须与下面的 CSS 类名成对**：docx-preview 给正文元素挂的是 `options.className`
   * （默认 `docx`），同时用 `${className}-wrapper` 生成外层容器与样式选择器。
   * 这里改成 `dxv-page`，是因为 <style scoped> 会给本组件内所有元素加上 `data-v-xxx`，
   * 改成自有前缀后 `:deep()` 选择器不会与其它页面里可能出现的同名 `.docx` 撞车。
   */
  className: 'dxv-page',
  breakPages: true, // 分页（这是选它而不是服务端渲染的核心理由）
  renderHeaders: true,
  renderFooters: true,
  renderFootnotes: true,
  renderEndnotes: true,
  renderComments: false,
  renderChanges: false,
  renderAltChunks: false,
  ignoreLastRenderedPageBreak: false,
  useBase64URL: false,
} as const

/**
 * 渲染后的 DOM 安全后处理（**XSS / 隐私防线，必须在 renderAsync 之后逐条执行**）。
 *
 * 为什么非做不可：docx-preview 是"**忠实还原**"渲染器——文档里写什么它就生成什么，
 * 包括 `<img src="http://外网/x.png">` 和 `<a href="javascript:...">`。
 * 这些元素一旦进到我们自己的页面 DOM 里，威胁就不止于"内容难看"：
 * 1. **外链图片 = 隐私泄漏 + 被动追踪**：浏览器会拿着用户的内网 IP / Referer 去请求那个外网地址，
 *    文档作者因此知道"谁在什么时候打开了这份文件"；内网环境这些地址多半还会挂起，把预览拖到白屏。
 * 2. **`javascript:` 链接 = 点击即执行**：这是唯一一个"渲染完才算数"的洞——
 *    docx-preview 不过滤 href 协议，我们必须在挂上页面后亲手兜底。
 * 3. `data:` / `file:` 等同样不做白名单放行，统一中性化，宁可点不动也不要给执行面。
 */
function sanitizeRendered(root: HTMLElement) {
  // ① 外链图片一律移除：在**当前文档范围内**取（不碰宿主页面其它图片）
  root.querySelectorAll('img[src]').forEach((img) => {
    const src = (img.getAttribute('src') || '').trim()
    // 只有 http(s) 是外链；`data:`（docx-preview 已把内嵌图片转成 data URL 或 blob URL）保留
    if (/^https?:/i.test(src) || src.startsWith('//')) img.remove()
  })

  // ② 超链接协议兜底：非 http/https 的一律中性化；放行的外链补 rel + target
  root.querySelectorAll('a[href]').forEach((a) => {
    const href = (a.getAttribute('href') || '').trim()
    if (/^https?:/i.test(href)) {
      // `noopener`：新标签页拿不到 `window.opener`，无法用 `opener.location = ...` 反向操控本页（反向钓鱼）
      // `noreferrer`：不把本页地址带给对方站点
      a.setAttribute('rel', 'noopener noreferrer')
      a.setAttribute('target', '_blank')
    } else {
      // `javascript:` / `data:` / `vbscript:` / `file:` 以及相对路径：全部点不动
      // （相对路径在本应用里会打到 `/#/...` 的 hash 路由上，同样不是文档想要的）
      a.setAttribute('href', 'javascript:void(0)')
      a.removeAttribute('target')
      a.removeAttribute('rel')
    }
  })
}

/**
 * 清空两个容器。
 * ⚠️ `docx-preview` **没有提供 destroy/unmount**：DOM、它内部建出来的 blob URL 都随节点常驻内存。
 * 不手动 `innerHTML = ''` 的话，每预览一次就多留一整份文档（含内嵌大图），
 * "连续预览十几个附件"后浏览器内存直接翻倍。
 */
function clearContainers() {
  if (bodyRef.value) bodyRef.value.innerHTML = ''
  if (styleRef.value) styleRef.value.innerHTML = ''
}

async function render() {
  const my = ++seq
  /**
   * ⚠️ **先快照 blob，再 await**：`props.blob` 是 getter，`await` 之后再读会被 Vue 的依赖追踪重新求值，
   * 在 `watch` 立即执行 + 期间父组件重渲染的场景下容易读到"下一份"字节，
   * 造成"渲染的是新文档、但序号属于旧调用"的错乱。快照之后本次调用自始至终只认这一份数据。
   */
  const blob = props.blob
  // ⚠️ `watch(..., { immediate: true })` 在 setup 阶段**同步**执行，此时模板还没挂载 ——
  // `bodyRef` 是 undefined。所以先等一帧拿到真实容器，再动手（用 `v-show` 而非 `v-if` 也正因为这里
  // 需要容器"永远存在"，否则 `innerHTML` 清理和 docx 的样式容器都得跟着重来）。
  await nextTick()
  const body = bodyRef.value
  const style = styleRef.value
  if (disposed || my !== seq || !body || !style) return

  // 重新渲染前先清场：上一次的 DOM 必须在下一次追加之前消失，否则新文档会拼在旧文档下面
  clearContainers()
  errText.value = ''
  state.value = 'loading'

  if (!blob) {
    state.value = 'error'
    errText.value = 'Word 文档渲染失败：没有取到文件内容。'
    emit('error', errText.value)
    return
  }

  try {
    // 动态导入：docx-preview + jszip 解压后约 200KB，只有真的点开 Word 附件才需要，
    // 静态 import 会拖慢首屏（与 `ExcelViewer` 对 exceljs 的处理同口径）
    const { renderAsync } = await import('docx-preview')
    if (my !== seq || disposed) return

    // 第 2 参 = 正文容器，第 3 参 = 样式容器（**分开传**，见模板注释）
    await renderAsync(blob, body, style, { ...OPTIONS })

    // 渲染期间用户可能已经切走了：此时残留的 DOM 属于旧文档，丢掉即可，不要改状态
    if (my !== seq || disposed) return

    sanitizeRendered(body)
    state.value = 'ready'
    // 下一帧再通知父组件：父组件常在 `loaded` 里切 UI（比如收起骨架屏），
    // 等 DOM 真正落到渲染队列后再 emit，避免"loaded 到了但画面还是空的"
    await nextTick()
    if (my !== seq || disposed) return
    emit('loaded')
  } catch (e: any) {
    if (my !== seq || disposed) return
    // ⚠️ 失败必须吞掉异常：这里不 catch 会变成 unhandled rejection，
    // 父组件收不到 `error` 就不会降级到服务端内容模式，用户看到的只是一个空框
    clearContainers()
    state.value = 'error'
    errText.value = `Word 文档渲染失败：${e?.message || e}`
    emit('error', errText.value)
  }
}

watch(
  () => props.blob,
  () => void render(),
  { immediate: true },
)

onBeforeUnmount(() => {
  disposed = true
  // 先置 disposed 再清 DOM：清完之后若还有在途的 renderAsync 回来，它会看到 disposed 直接返回
  clearContainers()
})
</script>

<style scoped lang="scss">
.dxv {
  display: flex;
  flex-direction: column;
  min-height: 240px;
  /* 纸张之外的底色用全局令牌，深色看板/普通页面都能适配 */
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  overflow: hidden;
}
.dxv-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
}
/* 滚动容器：高度由外层 prop 固定，长文档在这里滚，不把整页顶长 */
.dxv-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
/* 样式容器默认不可见：docx-preview 把文档自带的 <style> 塞进来，这里只要"生效"不要"占位"。
 * ⚠️ 用 `display:none` 而不是 `v-show`/`visibility`：`<style>` 节点在 display:none 的父级里**依然生效**，
 * 而 docx-preview 唯一依赖真实布局的是 `computePixelToPoint(container)`——它只测量**正文容器**宽度
 * （且只在 `experimental` 开的时候用），从不测量样式容器，所以隐藏它是安全的。
 * 反过来说：不要把正文容器也隐藏掉，否则纸张宽度算不出来、分页全错。 */
.dxv-style {
  display: none;
}
/*
 * 只调纸张间距与观感，**不碰** `.dxv-page` 内部排版（字体/行高/页宽都由 docx-preview 还原）。
 * ⚠️ 类名用 `dxv-page`/`dxv-page-wrapper`（见 OPTIONS.className），不是默认的 `.docx`。
 */
.dxv-body :deep(.dxv-page-wrapper) {
  padding: 12px;
  /* docx-preview 默认给 wrapper 铺 `background: gray`；这里换成项目底色，否则预览区是一块突兀的灰 */
  background: var(--dsj-bg);
}
.dxv-body :deep(.dxv-page-wrapper > section.dxv-page) {
  /* 单页纸张：docx-preview 自带投影，只把最后一页的多余外边距收掉，避免底部空白一截 */
  margin-bottom: 12px;
}
.dxv-body :deep(.dxv-page-wrapper > section.dxv-page:last-child) {
  margin-bottom: 0;
}
</style>
