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
    :initial-index="previewStartIdx"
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
const previewStartIdx = ref(0)

/** 父组件请求打开预览 */
watch(
  () => props.previewVisible,
  (v) => {
    if (v) {
      previewStartIdx.value = props.previewStart ?? 0
      nextTick(() => imgRef.value?.showPreview?.())
    }
  },
)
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

const previewIndex = computed(() => {
  const idx = (props.previewIds || []).indexOf(props.fileId)
  return idx >= 0 ? idx : 0
})

/** 预览列表：已加载过的用缓存 URL，未加载的先用自身 */
const previewUrls = computed(() => {
  if (!props.preview) return []
  const ids = props.previewIds && props.previewIds.length ? props.previewIds : [props.fileId]
  return ids.map((id) => urlCache.value[id] || objectUrl.value).filter(Boolean)
})

async function load(url: string) {
  const resp = await http.get(url, { responseType: 'blob' } as never)
  return URL.createObjectURL(resp.data as Blob)
}

async function loadSelf() {
  if (!props.fileId) return
  if (urlCache.value[props.fileId]) {
    objectUrl.value = urlCache.value[props.fileId]
    return
  }
  try {
    const u = await load(`/files/${props.fileId}`)
    revoked.push(u)
    urlCache.value = { ...urlCache.value, [props.fileId]: u }
    objectUrl.value = u
    // 预热预览列表里的其它图片（点开大图时不用再等）
    for (const id of props.previewIds || []) {
      if (urlCache.value[id]) continue
      load(`/files/${id}`).then((x) => {
        revoked.push(x)
        urlCache.value = { ...urlCache.value, [id]: x }
      })
    }
  } catch {
    // 加载失败由 error 插槽兜底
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
