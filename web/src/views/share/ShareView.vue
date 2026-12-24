<template>
  <div class="share-root">
    <ShareWatermark v-if="watermarkOn" :text="watermarkText" :sub-text="watermarkSub" :opacity="0.055" />

    <!-- 顶部（独立简洁布局，无任何系统导航/内部链接） -->
    <header class="s-header">
      <div class="brand">
        <img src="/favicon.svg" alt="logo" class="logo-img" />
        <div class="brand-text">
          <div class="b1">运维支撑平台</div>
          <div class="b2">只读分享 · 免登录访问</div>
        </div>
      </div>
      <div class="h-right">
        <span v-if="data?.created_by_name" class="by">由 {{ data.created_by_name }} 分享</span>
        <span v-if="data?.expire_at" class="exp">有效期至 {{ fmtTime(data.expire_at) }}</span>
        <span v-else-if="state === 'ok'" class="exp">长期有效</span>
        <span class="warn-tag">内网链接 请勿外传</span>
      </div>
    </header>

    <main class="s-main">
      <!-- 加载 -->
      <div v-if="state === 'loading'" class="s-card">
        <el-skeleton :rows="2" animated />
        <div style="height: 24px" />
        <el-skeleton :rows="10" animated />
      </div>

      <!-- 需要口令 -->
      <div v-else-if="state === 'passcode'" class="s-card narrow passcode-card">
        <div class="pc-icon"><el-icon :size="28"><Lock /></el-icon></div>
        <h2 class="pc-title">该分享已设置访问口令</h2>
        <p class="pc-sub">请向分享人索取口令后访问。连续输错 5 次将被临时限制。</p>
        <div class="pc-form">
          <el-input
            v-model="passcode"
            size="large"
            placeholder="请输入访问口令"
            show-password
            maxlength="32"
            autofocus
            @keyup.enter="verify"
          />
          <el-button size="large" type="primary" :loading="verifying" :disabled="!passcode" @click="verify">进入查看</el-button>
        </div>
        <div v-if="passcodeError" class="pc-err"><el-icon><WarningFilled /></el-icon>{{ passcodeError }}</div>
      </div>

      <!-- 失效 / 不存在 -->
      <div v-else-if="state === 'expired'" class="s-card narrow result-card">
        <div class="rc-icon warn"><el-icon :size="32"><Clock /></el-icon></div>
        <h2>链接已失效</h2>
        <p class="text-2">该分享链接已过期、被撤销或不存在。如需查看，请联系分享人重新生成。</p>
        <el-button @click="load">重新检查</el-button>
      </div>

      <!-- 服务端错误 / 网络错误 -->
      <div v-else-if="state === 'error'" class="s-card narrow result-card">
        <div class="rc-icon danger"><el-icon :size="32"><CircleClose /></el-icon></div>
        <h2>暂时无法打开</h2>
        <p class="text-2">{{ errorText || '分享服务暂不可用，请稍后重试。' }}</p>
        <el-button @click="load">重试</el-button>
      </div>

      <!-- 正文 -->
      <template v-else-if="state === 'ok' && data">
        <div class="s-card">
          <div class="doc-head">
            <div class="dh-main">
              <div class="mono text-3 doc-no">{{ data.task_no }}</div>
              <h1 class="doc-title">{{ data.title }}</h1>
              <div class="doc-meta">
                <span v-if="data.owner_name">负责人 <b>{{ data.owner_name }}</b></span>
                <span v-if="data.priority">优先级 <b>{{ taskPriorityLabel(data.priority) }}</b></span>
                <span v-if="data.created_at">创建 {{ fmtTime(data.created_at) }}</span>
                <span v-if="data.updated_at">更新 {{ fmtTime(data.updated_at) }}</span>
                <span v-if="data.allow_download" class="dl">
                  <el-button link type="primary" size="small" @click="download">下载原文</el-button>
                </span>
              </div>
            </div>
            <div class="dh-right">
              <span v-if="data.status" class="status-pill" :class="`st-${data.status}`">{{ statusLabel }}</span>
            </div>
          </div>

          <div class="doc-divider" />

          <!-- 后端已 sanitize 的 HTML 直接渲染（docs/10 §11.3） -->
          <article v-if="data.content_html" class="doc-body" v-html="data.content_html" />
          <article v-else class="doc-body" v-html="renderedFallback" />

          <div v-if="data.images?.length" class="doc-images">
            <div class="di-title">附件图片</div>
            <div class="di-grid">
              <a v-for="img in data.images" :key="img.id || img.url" :href="img.url" target="_blank" rel="noopener noreferrer">
                <img :src="img.url" :alt="img.name || '附件图片'" />
              </a>
            </div>
          </div>

          <div class="doc-foot">
            <span>只读分享 · 文档版本 v{{ data.content_version ?? '-' }}</span>
            <span v-if="maskOn">已开启脱敏</span>
            <span v-if="data.include_comments && data.comments?.length">含 {{ data.comments.length }} 条评论</span>
          </div>

          <!-- 含评论时只读展示 -->
          <div v-if="data.include_comments && data.comments?.length" class="doc-comments">
            <div class="dc-title">评论（只读）</div>
            <div v-for="c in data.comments" :key="c.id" class="dc-item">
              <span class="dc-user">{{ c.user_name }}</span>
              <span class="text-3 dc-time">{{ fmtTime(c.created_at) }}</span>
              <div class="dc-text">{{ c.content }}</div>
            </div>
          </div>
        </div>
      </template>
    </main>

    <footer class="s-footer">
      <span>本页面为只读分享，不提供任何编辑/导航入口。</span>
      <span class="dot">·</span>
      <span>内网链接经 HTTP 传输不加密，请勿转发至外部。</span>
    </footer>
  </div>
</template>

<script setup lang="ts">
import { CircleClose, Clock, Lock, WarningFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import { get, post } from '@/api/http'
import ShareWatermark from '@/components/markdown/ShareWatermark.vue'
import { TASK_STATUS, labelOf, taskPriorityLabel } from '@/utils/constants'
import { fmtTime } from '@/utils/format'

/**
 * 免登录分享页（docs/11 §3.8 / docs/07 §6.2 / docs/10 §8）
 * - GET  /public/shares/{token}            → 200 内容 / 401 PASSCODE_REQUIRED / 410 SHARE_EXPIRED
 * - POST /public/shares/{token}/verify     → 口令校验通过后返回内容
 * - 不出现任何导航、系统菜单、内部链接；水印由前端叠加。
 */
interface ShareData {
  task_no?: string
  title: string
  status?: string
  priority?: string
  owner_name?: string
  created_by_name?: string
  created_at?: string
  updated_at?: string
  expire_at?: string | null
  content_version?: number
  content_html?: string
  content_md?: string
  images?: { id?: number; url: string; name?: string }[]
  watermark?: boolean
  mask_sensitive?: boolean
  allow_download?: boolean
  include_comments?: boolean
  comments?: any[]
}

const route = useRoute()
const token = String(route.params.token || '')

const state = ref<'loading' | 'passcode' | 'expired' | 'ok' | 'error'>('loading')
const data = ref<ShareData | null>(null)
const passcode = ref('')
const verifying = ref(false)
const passcodeError = ref('')
const errorText = ref('')
const clientIp = ref('')

const watermarkOn = computed(() => data.value?.watermark !== false && state.value !== 'loading')
const maskOn = computed(() => !!data.value?.mask_sensitive)
const watermarkText = computed(() => {
  const ip = clientIp.value ? ` ${clientIp.value}` : ''
  return `内部资料 请勿外传${ip}`
})
const watermarkSub = computed(() => (data.value?.created_by_name ? `· ${data.value.created_by_name}` : ''))
const statusLabel = computed(() => labelOf(TASK_STATUS, data.value?.status))

/** 仅当后端没有返回 content_html 时的兜底渲染（md-editor-v3 组件按需：这里用轻量安全渲染，避免引入大依赖） */
const renderedFallback = computed(() => {
  const md = data.value?.content_md || ''
  return md ? simpleMarkdown(md) : '<p class="text-3">（文档内容为空）</p>'
})

function esc(s: string) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

function inlineMd(s: string) {
  return esc(s)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img alt="$1" src="$2" />')
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
}

function simpleMarkdown(md: string) {
  const out: string[] = []
  let inCode = false
  let inList = false
  let inTable = false
  for (const raw of md.replace(/\r\n/g, '\n').split('\n')) {
    const line = raw
    if (line.trim().startsWith('```')) {
      if (inList) { out.push('</ul>'); inList = false }
      if (inTable) { out.push('</tbody></table>'); inTable = false }
      out.push(inCode ? '</code></pre>' : '<pre><code>')
      inCode = !inCode
      continue
    }
    if (inCode) { out.push(esc(line)); continue }
    if (/^\s*---\s*$/.test(line)) { out.push('<hr/>'); continue }
    const h = line.match(/^(#{1,6})\s+(.*)$/)
    if (h) {
      if (inList) { out.push('</ul>'); inList = false }
      out.push(`<h${h[1].length}>${inlineMd(h[2])}</h${h[1].length}>`)
      continue
    }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      if (/^\s*\|[\s:|-]+\|\s*$/.test(line)) continue
      const cells = line.trim().replace(/^\||\|$/g, '').split('|').map((c) => inlineMd(c.trim()))
      if (!inTable) { out.push('<table><tbody>'); inTable = true }
      out.push(`<tr>${cells.map((c) => `<td>${c}</td>`).join('')}</tr>`)
      continue
    } else if (inTable) { out.push('</tbody></table>'); inTable = false }
    if (/^\s*[-*]\s+\[[ xX]\]\s+/.test(line)) {
      if (!inList) { out.push('<ul class="task-list">'); inList = true }
      const done = /\[[xX]\]/.test(line)
      out.push(`<li>${done ? '☑' : '☐'} ${inlineMd(line.replace(/^\s*[-*]\s+\[[ xX]\]\s+/, ''))}</li>`)
      continue
    }
    if (/^\s*[-*]\s+/.test(line)) {
      if (!inList) { out.push('<ul>'); inList = true }
      out.push(`<li>${inlineMd(line.replace(/^\s*[-*]\s+/, ''))}</li>`)
      continue
    }
    if (inList) { out.push('</ul>'); inList = false }
    if (line.startsWith('>')) { out.push(`<blockquote>${inlineMd(line.replace(/^>\s?/, ''))}</blockquote>`); continue }
    if (!line.trim()) { out.push(''); continue }
    out.push(`<p>${inlineMd(line)}</p>`)
  }
  if (inCode) out.push('</code></pre>')
  if (inList) out.push('</ul>')
  if (inTable) out.push('</tbody></table>')
  return out.join('\n')
}

async function load() {
  state.value = 'loading'
  try {
    const res = await get<any>(`/public/shares/${token}`, undefined, true)
    onData(res)
  } catch (e: any) {
    const code = e?.response?.data?.code
    const status = e?.response?.status
    if (code === 'PASSCODE_REQUIRED' || status === 401) {
      state.value = 'passcode'
      // 有些实现会在 401 里带上 title 提示，尽量展示
      if (e?.response?.data?.detail?.title) data.value = { title: e.response.data.detail.title }
    } else if (code === 'SHARE_EXPIRED' || code === 'NOT_FOUND' || status === 410 || status === 404 || status === 403) {
      state.value = 'expired'
    } else if (!e?.response) {
      state.value = 'error'
      errorText.value = e?.message || ''
    } else {
      state.value = 'expired'
    }
  }
}

function onData(res: any) {
  data.value = res
  state.value = 'ok'
  passcodeError.value = ''
}

async function verify() {
  if (!passcode.value) return
  verifying.value = true
  passcodeError.value = ''
  try {
    const res = await post<any>(`/public/shares/${token}/verify`, { passcode: passcode.value }, true)
    onData(res)
    ElMessage.success('口令验证通过')
  } catch (e: any) {
    const code = e?.response?.data?.code
    if (code === 'SHARE_EXPIRED') {
      state.value = 'expired'
    } else if (code === 'RATE_LIMITED' || e?.response?.status === 429) {
      passcodeError.value = '尝试次数过多，请 1 分钟后再试'
    } else {
      passcodeError.value = e?.response?.data?.message || '口令不正确，请重试'
    }
  } finally {
    verifying.value = false
  }
}

function download() {
  if (!data.value) return
  const md = data.value.content_md || ''
  if (!md) {
    ElMessage.info('该分享未提供可下载的原文')
    return
  }
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `${data.value.task_no || 'share'}.md`
  a.click()
  URL.revokeObjectURL(a.href)
}

onMounted(() => {
  // 文档标题（分享页不暴露系统名以外的内部信息）
  document.title = '任务分享 · 运维支撑平台'
  load()
})
</script>

<style scoped lang="scss">
$border: #e5e7eb;
$text1: #111827;
$text2: #4b5563;
$text3: #9ca3af;

.share-root {
  min-height: 100vh;
  background: linear-gradient(180deg, #f7f9fc 0%, #f2f5f9 220px, #f5f7fa 100%);
  display: flex;
  flex-direction: column;
  font-size: 14px;
  color: $text1;
}

/* 顶栏 */
.s-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 28px;
  background: #fff;
  border-bottom: 1px solid $border;
  flex-wrap: wrap;
  .brand { display: flex; align-items: center; gap: 10px; }
  .logo-img {
    width: 34px;
    height: 34px;
    border-radius: 8px;
    display: block;
  }
  .b1 { font-size: 14px; font-weight: 600; line-height: 1.3; }
  .b2 { font-size: 12px; color: $text3; }
  .h-right { display: flex; align-items: center; gap: 14px; font-size: 12px; color: $text2; flex-wrap: wrap; }
  .by { color: $text1; font-weight: 500; }
  .exp { color: $text3; }
  .warn-tag {
    color: #dc2626;
    background: #fef2f2;
    border: 1px solid #fecaca;
    border-radius: 4px;
    padding: 2px 8px;
    font-weight: 600;
    letter-spacing: 0.5px;
  }
}

.s-main { flex: 1; width: 100%; max-width: 900px; margin: 0 auto; padding: 24px 20px 40px; }
.s-card {
  background: #fff;
  border-radius: 10px;
  border: 1px solid $border;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04), 0 4px 16px rgba(0, 0, 0, 0.03);
  padding: 28px 34px 22px;
  &.narrow { max-width: 460px; margin: 60px auto 0; text-align: center; padding: 36px 32px; }
}

/* 口令 */
.passcode-card {
  .pc-icon {
    width: 56px;
    height: 56px;
    margin: 0 auto 14px;
    border-radius: 50%;
    background: #eef3ff;
    color: #2f6bff;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .pc-title { font-size: 17px; font-weight: 600; margin: 0 0 6px; }
  .pc-sub { font-size: 13px; color: $text3; margin: 0 0 20px; line-height: 1.6; }
  .pc-form { display: flex; gap: 10px; }
  .pc-err {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 4px;
    margin-top: 12px;
    color: #dc2626;
    font-size: 12px;
  }
}

/* 失效 */
.result-card {
  .rc-icon {
    width: 60px;
    height: 60px;
    margin: 0 auto 14px;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    &.warn { background: #fffbeb; color: #f59e0b; }
    &.danger { background: #fef2f2; color: #dc2626; }
  }
  h2 { font-size: 17px; margin: 0 0 8px; }
  p { font-size: 13px; line-height: 1.7; margin: 0 0 18px; }
}

/* 文档 */
.doc-head { display: flex; gap: 16px; align-items: flex-start; }
.dh-main { flex: 1; min-width: 0; }
.doc-no { font-size: 12px; letter-spacing: 0.5px; }
.doc-title { font-size: 22px; font-weight: 600; line-height: 1.4; margin: 6px 0 10px; color: $text1; }
.doc-meta {
  display: flex;
  gap: 18px;
  flex-wrap: wrap;
  font-size: 12px;
  color: $text3;
  b { color: $text2; font-weight: 600; }
}
.status-pill {
  display: inline-block;
  padding: 3px 10px;
  border-radius: 12px;
  font-size: 12px;
  font-weight: 500;
  background: #f3f4f6;
  color: $text2;
  white-space: nowrap;
  &.st-resolved, &.st-closed { background: #ecfdf3; color: #16a34a; }
  &.st-in_progress, &.st-open { background: #eef3ff; color: #2f6bff; }
  &.st-pending { background: #f5f3ff; color: #8b5cf6; }
  &.st-draft { background: #f3f4f6; color: $text3; }
}
.doc-divider { height: 1px; background: $border; margin: 20px 0 8px; }

.doc-body {
  line-height: 1.8;
  font-size: 14px;
  color: $text2;
  word-break: break-word;
  :deep(h1) { font-size: 20px; font-weight: 600; color: $text1; margin: 24px 0 10px; }
  :deep(h2) { font-size: 17px; font-weight: 600; color: $text1; margin: 26px 0 10px; padding-bottom: 6px; border-bottom: 1px solid $border; }
  :deep(h3) { font-size: 15px; font-weight: 600; color: $text1; margin: 20px 0 8px; }
  :deep(p) { margin: 0 0 10px; }
  :deep(ul), :deep(ol) { padding-left: 22px; margin: 0 0 12px; }
  :deep(li) { margin: 3px 0; }
  :deep(ul.task-list) { list-style: none; padding-left: 4px; }
  :deep(blockquote) { margin: 10px 0; padding: 8px 14px; border-left: 3px solid #c7d7ff; background: #f7f9ff; color: $text2; }
  :deep(table) { width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13px; }
  :deep(th), :deep(td) { border: 1px solid $border; padding: 7px 10px; text-align: left; }
  :deep(th) { background: #fafbfc; font-weight: 600; }
  :deep(code) { background: #f3f5f8; padding: 1px 5px; border-radius: 3px; font-size: 12.5px; font-family: 'SFMono-Regular', Consolas, monospace; color: #c7254e; }
  :deep(pre) { background: #f6f8fa; padding: 12px 14px; border-radius: 6px; overflow: auto; margin: 12px 0; }
  :deep(pre code) { background: none; color: $text1; padding: 0; }
  :deep(img) { max-width: 100%; border-radius: 6px; border: 1px solid $border; }
  :deep(a) { color: #2f6bff; }
  :deep(hr) { border: none; border-top: 1px solid $border; margin: 20px 0; }
  :deep(hr:first-child) { display: none; }
}

.doc-images {
  margin-top: 24px;
  .di-title { font-size: 13px; font-weight: 600; color: $text1; margin-bottom: 8px; }
  .di-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 10px; }
  img { width: 100%; height: 120px; object-fit: cover; border-radius: 6px; border: 1px solid $border; }
}

.doc-foot {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  margin-top: 28px;
  padding-top: 14px;
  border-top: 1px dashed $border;
  font-size: 12px;
  color: $text3;
}

.doc-comments {
  margin-top: 24px;
  .dc-title { font-size: 13px; font-weight: 600; margin-bottom: 8px; }
  .dc-item { padding: 8px 0; border-top: 1px solid #f1f3f6; font-size: 13px; }
  .dc-user { font-weight: 600; }
  .dc-time { margin-left: 8px; font-size: 12px; }
  .dc-text { margin-top: 2px; color: $text2; white-space: pre-wrap; }
}

.s-footer {
  text-align: center;
  padding: 18px;
  font-size: 12px;
  color: $text3;
  border-top: 1px solid $border;
  background: #fff;
  .dot { margin: 0 6px; }
}

@media (max-width: 640px) {
  .s-card { padding: 20px 18px 16px; }
  .doc-title { font-size: 18px; }
  .s-header { padding: 12px 16px; }
  .s-main { padding: 16px 12px 28px; }
}
</style>
