<template>
  <!--
    鉴权 blob 预览器（docs/20 §10.7 硬约束）。

    **为什么所有字节都必须走这里**：`/documents/{id}/raw` 需要 `Authorization: Bearer`，
    浏览器直接 `<iframe src="/api/v1/documents/1/raw">` / `<img src="/api/v1/...">` **不会带 token**
    → 后端 401 → 前端拦截器判定"会话过期" → 清 token 跳登录（docs/19 v1.2 真实踩坑）。
    因此统一：`fetch(url)`（走 `api/http.ts` 的 axios 实例）→ `URL.createObjectURL` → 渲染。

    **内存泄漏防护**：objectURL 在关闭/卸载/换文档时必须 `revokeObjectURL`，
    否则"长列表连续预览"会把整份文件常驻在内存里（200MB 文档点几次就崩）。
    这里用 `release()` 统一回收，并额外处理"异步返回时组件已卸载"的竞态（`disposed`）。
  -->
  <div class="blob-frame" :style="{ height }">
    <div v-if="state === 'loading'" class="bf-state">
      <el-icon class="is-loading"><Loading /></el-icon>
      <span class="text-3">加载中…{{ filename ? `（${filename}）` : '' }}</span>
    </div>

    <div v-else-if="state === 'error'" class="bf-state">
      <el-result icon="error" :title="errorText || '文件加载失败'" :sub-title="subError">
        <template #extra>
          <el-button @click="load">重试</el-button>
        </template>
      </el-result>
    </div>

    <!-- 图片：`<img>`；`contain` 保证整图可见，不裁切 -->
    <div v-else-if="realMode === 'image'" class="bf-image">
      <img :src="objectUrl" :alt="filename || '图片'" class="bf-img" />
    </div>

    <!-- PDF：浏览器内置阅读器。blob: 与原页同源，不受 X-Frame-Options 影响 -->
    <iframe v-else-if="realMode === 'pdf'" :src="objectUrl" class="bf-iframe" :title="filename || 'PDF 预览'" />

    <!-- 其他（html 等）：sandbox 不带 allow-scripts，杜绝文档内脚本执行 -->
    <iframe
      v-else
      :src="objectUrl"
      class="bf-iframe"
      :title="filename || '文档预览'"
      sandbox="allow-same-origin"
    />
  </div>
</template>

<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { errorMessage, http } from '@/api/http'

/**
 * 鉴权 blob 预览（`url` 是 `/api/v1` 之后的相对路径，如 `/documents/12/raw`）。
 *
 * 也可直接传 `blob`（调用方已经拿过字节时，避免重复请求）；
 * `blob` 由调用方持有生命周期，本组件**不** revoke 外部传入的 blob。
 */
const props = withDefaults(
  defineProps<{
    /** 相对 `/api/v1` 的地址（如 `/documents/1/raw`） */
    url?: string
    /** 外部已取得的字节（与 `url` 二选一；优先使用） */
    blob?: Blob | null
    /** MIME（缺省时按 blob.type 与扩展名推断） */
    mime?: string
    filename?: string
    /** 高度（默认 70vh） */
    height?: string
    /** 强制渲染方式（默认按 mime/扩展名推断） */
    mode?: 'image' | 'pdf' | 'frame'
  }>(),
  { url: '', blob: null, mime: '', filename: '', height: '70vh', mode: undefined },
)

const emit = defineEmits<{ (e: 'loaded', blob: Blob): void; (e: 'error', msg: string): void }>()

const objectUrl = ref('')
const state = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const errorText = ref('')
const subError = ref('')
const realType = ref('')
/** 组件已卸载标记：避免"请求回来时组件已销毁"仍去创建 objectURL */
let disposed = false
let seq = 0

const ext = computed(() => {
  const name = (props.filename || props.url || '').toLowerCase()
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot + 1) : ''
})

/**
 * 渲染方式判定：**扩展名优先，其次 MIME**。
 *
 * 为什么要以扩展名为主：后端对 `.svg` 返回的 `Content-Type` 可能是 `image/svg`
 * 甚至 `application/octet-stream`（不是 `image/svg+xml`），只看 MIME 会把它当 HTML 塞进 iframe。
 * 而 SVG 走 `<img>` 是**安全口径**（`<img>` 不执行脚本；iframe 内联 SVG 则可能带脚本，
 * docs/20 §5.7 明确要求 SVG 用 `<img>`）。
 */
const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'avif', 'ico']

const realMode = computed<'image' | 'pdf' | 'frame'>(() => {
  if (props.mode) return props.mode
  if (IMAGE_EXTS.includes(ext.value)) return 'image'
  if (ext.value === 'pdf') return 'pdf'
  const m = (props.mime || realType.value || '').toLowerCase()
  if (m.startsWith('image/') || m === 'image/svg') return 'image'
  if (m.includes('pdf')) return 'pdf'
  // 没有扩展名/未知扩展名时再退回 MIME 兜底；其余（html 等）一律 sandbox iframe
  return 'frame'
})

function release() {
  if (objectUrl.value) {
    URL.revokeObjectURL(objectUrl.value)
    objectUrl.value = ''
  }
}

async function load() {
  const my = ++seq
  release()
  errorText.value = ''
  subError.value = ''
  if (!props.url && !props.blob) {
    state.value = 'idle'
    return
  }
  state.value = 'loading'
  try {
    let blob = props.blob
    if (!blob) {
      const resp = await http.get(props.url as string, { responseType: 'blob', timeout: 120000 })
      blob = resp.data as Blob
    }
    if (my !== seq || disposed) return
    realType.value = blob.type || props.mime || ''
    objectUrl.value = URL.createObjectURL(blob)
    state.value = 'ready'
    emit('loaded', blob)
  } catch (e) {
    if (my !== seq || disposed) return
    release()
    state.value = 'error'
    errorText.value = errorMessage(e)
    // blob 接口失败时后端返回 JSON；这里补一句可操作的建议，避免"白屏+一句报错"
    subError.value = '可以是文件损坏、格式不支持或超出在线预览上限，请改用「下载」。'
    emit('error', errorText.value)
  }
}

watch(
  () => [props.url, props.blob],
  () => load(),
  { immediate: true },
)

onBeforeUnmount(() => {
  disposed = true
  release()
})

defineExpose({ reload: load })
</script>

<style scoped>
.blob-frame {
  position: relative;
  width: 100%;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  overflow: hidden;
}
.bf-state {
  height: 100%;
  min-height: 160px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
}
.bf-image { height: 100%; display: flex; align-items: center; justify-content: center; padding: 8px; }
.bf-img { max-width: 100%; max-height: 100%; object-fit: contain; background: #fff; box-shadow: var(--dsj-shadow); }
.bf-iframe { width: 100%; height: 100%; border: 0; display: block; background: #fff; }
</style>
