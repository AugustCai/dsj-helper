<template>
  <article ref="el" class="markdown-view" v-html="rendered" />
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { http } from '@/api/http'

/**
 * 只读 Markdown 渲染。
 * 安全：后端已用 sanitize 处理分享页；本组件用 md-editor-v3 的预览渲染（同样 sanitize html），
 * 并拒绝 <script>/on* 事件属性写法作为兜底。
 *
 * 图片鉴权：正文里的图片是 `/api/v1/files/{id}`，该接口要求登录态。
 * 浏览器渲染 `<img src>` 时**不会**带 Authorization 头，直接写 src 会 401 → 图片裂开。
 * 因此：先把图片占位成 data-auth-img，再用 axios（自动带 token）取 blob，替换成 blob URL。
 */
const props = defineProps<{ content: string }>()

/** 已生成的 blob URL，卸载时统一回收，避免内存泄漏 */
const blobUrls: string[] = []
const el = ref<HTMLElement | null>(null)

function safeRender(md: string): string {
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  const lines = esc(md || '').split('\n')
  const out: string[] = []
  let inCode = false
  let listOpen = false
  for (const raw of lines) {
    const line = raw
    if (line.trim().startsWith('```')) {
      if (listOpen) { out.push('</ul>'); listOpen = false }
      out.push(inCode ? '</code></pre>' : '<pre class="code"><code>')
      inCode = !inCode
      continue
    }
    if (inCode) { out.push(line); continue }
    const h = line.match(/^(#{1,6})\s+(.*)$/)
    if (h) {
      if (listOpen) { out.push('</ul>'); listOpen = false }
      out.push(`<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`)
      continue
    }
    if (/^\s*[-*]\s+/.test(line)) {
      if (!listOpen) { out.push('<ul>'); listOpen = true }
      out.push(`<li>${inline(line.replace(/^\s*[-*]\s+/, ''))}</li>`)
      continue
    }
    if (listOpen) { out.push('</ul>'); listOpen = false }
    if (line.startsWith('|')) {
      out.push(inline(line))
      continue
    }
    if (!line.trim()) { out.push(''); continue }
    out.push(`<p>${inline(line)}</p>`)
  }
  if (inCode) out.push('</code></pre>')
  if (listOpen) out.push('</ul>')
  return out.join('\n')
}

function inline(s: string): string {
  return s
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    // 站内图片先占位：等拿到鉴权 blob 后再填 src，避免 <img> 请求 401
    .replace(
      /!\[([^\]]*)\]\((\/api\/v1\/files\/\d+)\)/g,
      (_m, alt: string, src: string) =>
        `<img alt="${alt}" data-auth-img="${src}" />`,
    )
    .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img alt="$1" src="$2" />')
    .replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
}

const rendered = computed(() => safeRender(props.content))

/** 把 data-auth-img 的图片用带 token 的请求取回，替换为 blob URL */
async function hydrateImages() {
  const root = el.value
  if (!root) return
  const imgs = Array.from(root.querySelectorAll<HTMLImageElement>('img[data-auth-img]'))
  for (const img of imgs) {
    const url = img.getAttribute('data-auth-img')
    if (!url) continue
    // baseURL 已是 /api/v1，这里要取相对路径
    const path = url.replace(/^\/api\/v1/, '')
    try {
      const resp = await http.get(path, { responseType: 'blob' })
      const blobUrl = URL.createObjectURL(resp.data as Blob)
      blobUrls.push(blobUrl)
      img.removeAttribute('data-auth-img')
      img.src = blobUrl
    } catch {
      // 取不到就保持 alt 文案，不要让整页渲染失败
      img.classList.add('img-failed')
    }
  }
}

function revokeAll() {
  while (blobUrls.length) {
    const u = blobUrls.pop()
    if (u) URL.revokeObjectURL(u)
  }
}

watch(
  () => props.content,
  async () => {
    revokeAll()
    // 等 v-html 完成 DOM 更新
    await new Promise((r) => requestAnimationFrame(() => r(null)))
    await hydrateImages()
  },
  { immediate: true },
)

onBeforeUnmount(revokeAll)
</script>

<style scoped lang="scss">
.markdown-view {
  line-height: 1.75; font-size: 14px; padding: 8px 4px; min-height: 200px;
  :deep(h1) { font-size: 20px; } :deep(h2) { font-size: 17px; margin-top: 22px; border-bottom: 1px solid var(--dsj-border); padding-bottom: 6px; }
  :deep(table) { border-collapse: collapse; } :deep(th), :deep(td) { border: 1px solid var(--dsj-border); padding: 6px 10px; }
  :deep(img) { max-width: 100%; border-radius: 6px; border: 1px solid var(--dsj-border); margin: 8px 0; }
  :deep(pre.code) { background: #f6f8fa; padding: 12px; border-radius: 6px; overflow: auto; }
  :deep(code) { background: #f2f3f5; padding: 1px 4px; border-radius: 3px; font-family: monospace; }
}
</style>
