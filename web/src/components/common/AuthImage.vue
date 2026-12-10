<template>
  <!--
    带鉴权的图片展示（任务附件 / 子任务附件）。
    **为什么不能直接 `<el-image :src="/api/v1/files/1">`**：文件接口需要 Bearer token，
    浏览器发 `<img>` 请求不会带 Authorization → 401 → 前端拦截器跳登录（用户看到"登录已过期"）。
    这里改为 axios 拿 blob 再转 objectURL，token 由 axios 拦截器自动带上。
  -->
  <el-image
    ref="imgRef"
    :src="objectUrl || undefined"
    :preview-src-list="previewUrls.length ? previewUrls : undefined"
    :initial-index="selfIndex"
    :preview-teleported="true"
    @show="onShow"
    @hide="onHide"
    :fit="fit"
    :class="cls"
    @click="onClick"
  >
    <template #placeholder>
      <div class="img-ph"><el-icon class="is-loading"><Loading /></el-icon></div>
    </template>
    <template #error>
      <div class="img-ph"><el-icon><PictureFilled /></el-icon></div>
    </template>
  </el-image>
</template>

<script setup lang="ts">
import { Loading, PictureFilled } from '@element-plus/icons-vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { http } from '@/api/http'

const props = withDefaults(
  defineProps<{
    fileId: number
    /** 同组可预览的图片 id 列表（点击时左右切换） */
    previewIds?: number[]
    fit?: 'fill' | 'contain' | 'cover' | 'none' | 'scale-down'
    cls?: string
    /** 点击是否打开大图预览 */
    preview?: boolean
    /** 受控预览：指定打开时的起始索引（父组件点「查看大图」时用） */
    previewStart?: number
    /** 受控预览可见性（v-model:preview-visible） */
    previewVisible?: boolean
  }>(),
  { previewIds: () => [], fit: 'cover', cls: '', preview: true, previewStart: 0, previewVisible: undefined },
)

const imgRef = ref<any>(null)

/**
 * **直接点缩略图**打开预览时用的起始下标：就是「自己」在已加载列表里的位置。
 *
 * `el-image` 点图时会用 `initial-index` + 它自己按 `preview-src-list` 算出的下标；
 * 我们的列表只含**已加载**的图（见 `previewUrls`），所以这里必须给"自己"的位置，
 * 不能沿用父组件的 `previewStart`（那是「查看大图」按钮用的受控预览下标）。
 */
const selfIndex = computed(() => {
  const idx = previewUrls.value.indexOf(objectUrl.value)
  return idx >= 0 ? idx : 0
})

/**
 * 父组件请求打开预览（受控预览：点「查看大图」按钮时置 `previewVisible=true`）。
 *
 * 预览列表里**只放已加载完成的图**，所以打开前要先把目标图拿到 blob，
 * 否则 `showPreview()` 那一刻列表里可能还没有目标图，会打开成"第一张"或空白。
 */
watch(
  () => props.previewVisible,
  async (v) => {
    if (!v) return
    await warmPreview()
    await nextTick()
    imgRef.value?.showPreview?.(resolveStartIndex(props.previewStart ?? 0))
  },
)

/** 把预览需要的图都加载好（目标图优先，其余并行预热） */
async function warmPreview() {
  const ids = props.previewIds && props.previewIds.length ? props.previewIds : [props.fileId]
  const targetId = ids[props.previewStart ?? 0] ?? props.fileId
  const first = ensureLoaded(targetId)
  for (const id of ids) if (id !== targetId) void ensureLoaded(id)
  await first
}

/** 把「previewIds 下标」映射到「previewUrls 下标」；目标图没加载出来时退回第一张 */
function resolveStartIndex(want: number) {
  const ids = props.previewIds && props.previewIds.length ? props.previewIds : [props.fileId]
  const targetId = ids[want] ?? props.fileId
  const idx = previewIdsLoaded.value.indexOf(targetId)
  return idx >= 0 ? idx : 0
}

function onShow() {
  emit('update:previewVisible', true)
}
function onHide() {
  emit('update:previewVisible', false)
}

const emit = defineEmits<{ (e: 'click'): void; (e: 'update:previewVisible', v: boolean): void }>()

const objectUrl = ref<string>('')
const urlCache = ref<Record<number, string>>({})
let revoked: string[] = []

/**
 * 预览列表：**只放已真正拿到 blob 的 id**。
 *
 * 不能用「未加载的先用自身 URL」兜底：那样 `preview-src-list` 里会出现一串**同一个 URL**，
 * 用户点开大图后按左右箭头只会在同一张图上原地打转（任务详情处理记录多张截图时必现）。
 * 暂时没加载完的图在 pop 出来之前预热，等 URL 到齐列表自然补齐。
 *
 * ⚠️ 列表可能比 `previewIds` **短**（有图还在加载/加载失败），所以 `initial-index` 必须按
 * 列表里**实际存在的**那个位置算，不能直接用父组件按 `previewIds` 算出的下标，否则会指错图。
 */
const previewIdsLoaded = computed(() => {
  const ids = props.previewIds && props.previewIds.length ? props.previewIds : [props.fileId]
  return ids.filter((id) => !!urlCache.value[id])
})

const previewUrls = computed(() => {
  if (!props.preview) return []
  return previewIdsLoaded.value.map((id) => urlCache.value[id])
})

async function load(url: string) {
  // silent=true：图片加载失败由本组件的 error 插槽（占位图）兜底，
  // 不能让全局拦截器弹「加载失败」红条 —— 一个记录里坏一张图就刷满 toast。
  const resp = await http.get(url, { responseType: 'blob' } as never, true)
  return URL.createObjectURL(resp.data as Blob)
}

const loadingIds = new Set<number>()

/** 加载某张图并写入缓存（并发去重，已加载过的直接返回） */
async function ensureLoaded(id: number): Promise<string> {
  const cached = urlCache.value[id]
  if (cached) return cached
  if (loadingIds.has(id)) return ''
  loadingIds.add(id)
  try {
    const u = await load(`/files/${id}`)
    revoked.push(u)
    urlCache.value = { ...urlCache.value, [id]: u }
    return u
  } catch {
    return ''
  } finally {
    loadingIds.delete(id)
  }
}

async function loadSelf() {
  if (!props.fileId) return
  const u = await ensureLoaded(props.fileId)
  if (u) objectUrl.value = u
  else objectUrl.value = '' // 失败时走 error 插槽，不要留着上一张的 URL
  // 预热预览列表里的其它图片（点开大图时不用再等，也保证预览列表能左右切换）
  for (const id of props.previewIds || []) {
    if (id !== props.fileId) void ensureLoaded(id)
  }
}

watch(
  () => props.fileId,
  () => {
    objectUrl.value = ''
    loadSelf()
  },
  { immediate: true },
)

function onClick() {
  emit('click')
}

onBeforeUnmount(() => {
  revoked.forEach((u) => URL.revokeObjectURL(u))
  revoked = []
})
</script>

<style scoped>
.img-ph {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--el-fill-color-lighter, #f5f7fa);
  color: var(--el-text-color-placeholder, #c0c4cc);
}
</style>
