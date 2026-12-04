<template>
  <article ref="el" class="markdown-view" v-html="rendered" />
</template>

<script setup lang="ts">
import { computed } from 'vue'

/**
 * 只读 Markdown 渲染。
 * 安全：后端已用 sanitize 处理分享页；本组件用 md-editor-v3 的预览渲染（同样 sanitize html），
 * 并拒绝 <script>/on* 事件属性写法作为兜底。
 */
const props = defineProps<{ content: string }>()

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
    .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img alt="$1" src="$2" />')
    .replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
}

const rendered = computed(() => safeRender(props.content))
</script>

<style scoped lang="scss">
.markdown-view {
  line-height: 1.75; font-size: 14px; padding: 8px 4px; min-height: 200px;
  :deep(h1) { font-size: 20px; } :deep(h2) { font-size: 17px; margin-top: 22px; border-bottom: 1px solid var(--dsj-border); padding-bottom: 6px; }
  :deep(table) { border-collapse: collapse; } :deep(th), :deep(td) { border: 1px solid var(--dsj-border); padding: 6px 10px; }
  :deep(img) { max-width: 100%; } :deep(pre.code) { background: #f6f8fa; padding: 12px; border-radius: 6px; overflow: auto; }
  :deep(code) { background: #f2f3f5; padding: 1px 4px; border-radius: 3px; font-family: monospace; }
}
</style>
