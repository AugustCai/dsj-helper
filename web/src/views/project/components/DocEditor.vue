<template>
  <el-dialog
    v-model="visible"
    :title="doc ? `在线编辑 · ${doc.name}` : '在线编辑'"
    width="min(1200px, 96vw)"
    top="3vh"
    fullscreen
    destroy-on-close
    :class="'doc-editor-dialog'"
    :close-on-click-modal="false"
    :close-on-press-escape="false"
    :show-close="false"
    @closed="onClosed"
  >
    <template #header>
      <div class="de-header">
        <div class="de-title">
          <el-icon class="de-ic"><Document /></el-icon>
          <span class="ellipsis">{{ doc?.name || '在线编辑' }}</span>
          <el-tag v-if="readonly" size="small" type="info" effect="plain">只读</el-tag>
        </div>

        <!-- 状态条：已保存 / 保存中 / 保存失败 / 只读（F1：每个状态配一句说明） -->
        <div class="de-status" :class="statusClass">
          <el-icon v-if="saveStatus === 'saving'" class="is-loading"><Loading /></el-icon>
          <el-icon v-else-if="saveStatus === 'saved'"><CircleCheck /></el-icon>
          <el-icon v-else-if="saveStatus === 'failed'"><WarningFilled /></el-icon>
        </div>
        <el-tooltip v-bind="TOOLTIP_DELAY" :content="statusHint" placement="bottom">
          <span class="de-status-text">{{ statusText }}</span>
        </el-tooltip>

        <div class="spacer" />

        <el-button v-if="canEditNow" size="small" :icon="RefreshRight" :disabled="!dirty" @click="openConflict('discard')">放弃修改</el-button>
        <el-button v-if="canEditNow" size="small" type="primary" :icon="Check" :loading="saving" :disabled="!dirty" @click="save(false)">
          保存 <span class="kbd">Ctrl/⌘+S</span>
        </el-button>
        <el-button size="small" @click="requestClose">关闭</el-button>
      </div>
    </template>

    <!-- 加载中 / 错误 / 只读他人编辑 -->
    <div v-if="loading" class="de-center"><el-skeleton :rows="10" animated /></div>

    <div v-else-if="loadError" class="de-center">
      <el-result icon="error" title="文档加载失败" :sub-title="loadError">
        <template #extra>
          <el-button @click="init">重试</el-button>
          <el-button type="primary" @click="close">关闭</el-button>
        </template>
      </el-result>
    </div>

    <div v-else-if="lockedByOther" class="de-blocked">
      <el-result icon="info" :title="`${lockOwner} 正在编辑该文档`" sub-title="同一时刻只允许一人编辑（编辑锁 90 秒自动过期），你可以只读查看，或稍后再进入。">
        <template #extra>
          <el-button type="primary" @click="enterReadonly">只读查看</el-button>
          <el-button @click="retryLock">我再试一次</el-button>
          <el-button @click="close">关闭</el-button>
        </template>
      </el-result>
    </div>

    <div v-else class="de-body">
      <!-- 只读/截断提示 -->
      <el-alert
        v-if="truncated"
        type="warning"
        :closable="false"
        show-icon
        class="mb-8"
        :title="`文件超过在线编辑上限（${fmtBytes(maxBytes)} / 5 万行），只能只读预览，请下载后用本地编辑器修改`"
      />
      <el-alert
        v-else-if="readonly"
        type="info"
        :closable="false"
        show-icon
        class="mb-8"
        :title="`当前为只读模式（${readonlyReason}）`"
      />

      <div class="de-editor">
        <!-- 行号 + 文本域（多层 flex 保证长文本滚动行为与代码编辑器一致） -->
        <div class="de-gutter" aria-hidden="true">
          <div class="de-ln" v-for="n in lineCount" :key="n">{{ n }}</div>
        </div>
        <textarea
          ref="areaRef"
          v-model="text"
          class="de-area"
          spellcheck="false"
          :readonly="readonly"
          :wrap="'off'"
          :placeholder="readonly ? '' : '在此输入内容…'"
          @keydown="onKeydown"
          @input="onInput"
          @scroll="syncScroll"
        />
      </div>

      <div class="de-foot">
        <span class="text-3 text-12">
          编码 <b class="mono">{{ meta?.encoding || 'utf-8' }}</b>
          · 换行 <b class="mono">{{ meta?.eol === 'crlf' ? 'CRLF' : 'LF' }}</b>
          <span v-if="meta?.bom"> · BOM</span>
          · 版本 <b class="mono">v{{ version }}</b>
        </span>
        <div class="spacer" />
        <span class="text-3 text-12">
          自动保存（有改动时每 {{ AUTOSAVE_SECONDS }} 秒一次，每次保存都会留历史版本）· 编辑锁心跳 {{ heartbeatSec }} 秒
        </span>
      </div>
    </div>

    <!-- 冲突弹窗：绝不静默覆盖 -->
    <el-dialog
      v-model="conflictVisible"
      :title="conflictKind === 'version' ? '内容已被他人修改' : '放弃本地修改？'"
      width="460px"
      append-to-body
      :close-on-click-modal="false"
    >
      <div class="de-conflict">
        <template v-if="conflictKind === 'version'">
          <p>
            你在编辑期间，<b>{{ conflictWho }}</b> 已把该文档保存为 <b>v{{ conflictVersion }}</b>。
            直接保存会覆盖他人的修改，因此已阻止。
          </p>
          <p class="text-3 text-12">
            选择「载入最新」会丢掉你本次未保存的修改；「另存为副本」会把你的内容保存成一个新文档（不影响原文档）。
          </p>
        </template>
        <p v-else>当前有未保存的修改，放弃后这些修改将丢失。</p>
      </div>
      <template #footer>
        <template v-if="conflictKind === 'version'">
          <el-button @click="conflictVisible = false">继续编辑</el-button>
          <el-button @click="saveAsCopy" :loading="copySaving">另存为副本</el-button>
          <el-button type="primary" @click="loadLatest">载入最新（放弃我的修改）</el-button>
        </template>
        <template v-else>
          <el-button @click="conflictVisible = false">继续编辑</el-button>
          <el-button type="danger" @click="doLeave">放弃并关闭</el-button>
        </template>
      </template>
    </el-dialog>

    <!-- 离开保护 -->
    <el-dialog v-model="leaveVisible" title="有未保存的修改" width="420px" append-to-body>
      <p>关闭编辑器前是否保存当前修改？</p>
      <template #footer>
        <el-button @click="leaveVisible = false">继续编辑</el-button>
        <el-button @click="leaveWithoutSave">不保存，直接关闭</el-button>
        <el-button type="primary" :loading="saving" @click="saveAndClose">保存并关闭</el-button>
      </template>
    </el-dialog>
  </el-dialog>
</template>

<script setup lang="ts">
import { Check, CircleCheck, Document, Loading, RefreshRight, WarningFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import {
  acquireDocLock,
  getDocLock,
  getDocumentText,
  heartbeatDocLock,
  releaseDocLock,
  saveDocumentText,
  uploadDocument,
  type DocTextContent,
  type ProjectDocument,
} from '@/api/project'
import { useDocKindStore } from '@/stores/docKind'
import { fmtBytes } from '@/views/project/components/docMeta'
import { TOOLTIP_DELAY } from '@/utils/tooltip'

/**
 * 文本在线编辑器（docs/20 §10.3）。
 *
 * **编辑锁协议**（与任务 Markdown 编辑锁同款：TTL 90s / 心跳 30s）：
 * 1. 进入先 `GET /documents/{id}/lock` 看谁在编辑；被他人占 → 提示「X 正在编辑」并只读，
 *    **不抢锁**（历史上"能点但点了 409"最伤体验）。
 * 2. 拿到 `POST /lock` → `lock_token`；每 30s `PATCH /lock` 心跳续期。
 * 3. **自动保存**每 15s（仅内容有变化时，`is_auto=true`）；`Ctrl/⌘+S` 手动保存。
 * 4. 保存 409 `VERSION_CONFLICT` → 弹窗「他人已保存 v{n}」，两个按钮：载入最新 / 另存为副本。
 * 5. 离开：未保存时确认（`beforeunload` 兜住浏览器关闭）；离开时 `DELETE /lock` 释放。
 */
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    doc: ProjectDocument | null
    /** 后端能力快照里是否有 `edit`（无则只读） */
    canEdit?: boolean
    /** 会话中锁已被他人持有时的提示（父页面也可能已知） */
    forceReadonly?: string
  }>(),
  { canEdit: false, forceReadonly: '' },
)
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 文档内容/时间戳变化（父页面刷新列表用） */
  (e: 'saved', version: number): void
  /**
   * 编辑器已打开并拿到锁/内容（父页面据此做"打开成功"的回执，例如新建文档后提示"已进入编辑"）。
   * 与 `saved` 不同：它只触发一次，且**不需要文档被改动**。
   */
  (e: 'ready', doc: ProjectDocument): void
  /** 「另存为副本」新建了文档（父页面刷新列表用） */
  (e: 'created', doc: ProjectDocument): void
}>()

const AUTOSAVE_SECONDS = 15
const docKind = useDocKindStore()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const areaRef = ref<HTMLTextAreaElement | null>(null)
const loading = ref(false)
const loadError = ref('')
const text = ref('')
const lastSavedText = ref('')
/** 远端版本号（保存成功后同步递增） */
const version = ref(1)
const meta = ref<DocTextContent | null>(null)
const truncated = ref(false)
const maxBytes = computed(() => meta.value?.max_bytes || docKind.editLimits.max_bytes)

const lockToken = ref('')
const lockHeldByMe = ref(false)
const lockedByOther = ref(false)
const lockOwner = ref('')
const readonlyReason = ref('')

const saveStatus = ref<'idle' | 'dirty' | 'saving' | 'saved' | 'failed'>('idle')
const lastSavedAt = ref<Date | null>(null)
const saving = ref(false)
const conflictVisible = ref(false)
const conflictKind = ref<'version' | 'discard'>('version')
const conflictVersion = ref(0)
const conflictWho = ref('')
const copySaving = ref(false)
const leaveVisible = ref(false)
const heartbeatSec = computed(() => docKind.lock.heartbeat_seconds || 30)

let heartbeatTimer: number | null = null
let autosaveTimer: number | null = null
/** 组件已卸载：挡住异步回调里的 UI 更新 */
let disposed = false
/** 正在保存时不再发起下一次（避免并发写同一版本 → 必然 409 假冲突） */
let inFlight = false

const dirty = computed(() => text.value !== lastSavedText.value)
const readonly = computed(() => !props.canEdit || !!props.forceReadonly || truncated.value || !!readonlyReason.value || !lockHeldByMe.value)
const canEditNow = computed(() => !readonly.value)
const lineCount = computed(() => text.value.split('\n').length)

const statusText = computed(() => {
  if (truncated.value) return '只读 · 超过编辑上限'
  if (readonly.value && !lockHeldByMe.value) return lockHeldByOtherHint.value ? '只读 · 他人正在编辑' : '只读'
  if (saveStatus.value === 'saving') return '保存中…'
  if (saveStatus.value === 'failed') return '保存失败（将自动重试）'
  if (dirty.value) return '有未保存的修改'
  if (lastSavedAt.value) return `已保存 ${hhmmss(lastSavedAt.value)}`
  return '已同步'
})
const lockHeldByOtherHint = computed(() => lockedByOther.value || !!props.forceReadonly)
const statusHint = computed(() => {
  if (saveStatus.value === 'failed') return '网络中断或版本冲突，内容仍在编辑器中；按 Ctrl+S 重试'
  if (dirty.value) return '自动保存每 15 秒执行一次'
  return '内容与原文件一致'
})
const statusClass = computed(() => ({ ok: saveStatus.value === 'saved' || (!dirty.value && saveStatus.value !== 'failed'), warn: saveStatus.value === 'failed' }))

function hhmmss(d: Date) {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/* ------------------------------------------------------------------ 生命周期 */

function clearTimers() {
  if (heartbeatTimer) window.clearInterval(heartbeatTimer)
  if (autosaveTimer) window.clearInterval(autosaveTimer)
  heartbeatTimer = null
  autosaveTimer = null
}

async function init() {
  const doc = props.doc
  if (!doc) return
  loading.value = true
  loadError.value = ''
  truncated.value = false
  readonlyReason.value = ''
  lockedByOther.value = false
  lockHeldByMe.value = false
  try {
    if (props.forceReadonly) {
      readonlyReason.value = props.forceReadonly
    } else {
      // ① 先看锁：别人在编辑 → 只读，绝不抢
      const st = await getDocLock(doc.id)
      if (st.held && st.lock) {
        lockedByOther.value = true
        lockOwner.value = st.lock.owner_name || '其他用户'
        loading.value = false
        return
      }
      // ② 拿锁
      const acquired = await acquireDocLock(doc.id)
      lockToken.value = acquired.lock_token
      lockHeldByMe.value = true
      startHeartbeat(doc.id)
    }
    // ③ 取内容
    const content = await getDocumentText(doc.id)
    meta.value = content
    text.value = content.text || ''
    lastSavedText.value = text.value
    version.value = content.version || 1
    truncated.value = !!content.truncated || !content.editable
    if (truncated.value) readonlyReason.value = '文件超过在线编辑上限'
    saveStatus.value = 'idle'
    if (lockHeldByMe.value) startAutosave()
    emit('ready', doc)
  } catch (e) {
    loadError.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

/** 被他人占用时的「我再试一次 / 只读查看」 */
async function retryLock() {
  void init()
}

function enterReadonly() {
  lockedByOther.value = false
  readonlyReason.value = `${lockOwner.value} 正在编辑，当前为只读预览`
}

function startHeartbeat(docId: number) {
  if (heartbeatTimer) window.clearInterval(heartbeatTimer)
  heartbeatTimer = window.setInterval(async () => {
    if (!lockToken.value || !lockHeldByMe.value) return
    try {
      await heartbeatDocLock(docId, lockToken.value, version.value)
    } catch (e) {
      // 锁丢了（超时被他人接管）：转为只读，禁止继续保存，**明确提示**
      const msg = errorMessage(e)
      lockHeldByMe.value = false
      if (heartbeatTimer) window.clearInterval(heartbeatTimer)
      heartbeatTimer = null
      readonlyReason.value = `编辑锁已失效（${msg}），为避免覆盖他人修改已转为只读；请复制内容后重新进入`
      ElMessage.warning(readonlyReason.value)
    }
  }, heartbeatSec.value * 1000)
}

function startAutosave() {
  if (autosaveTimer) window.clearInterval(autosaveTimer)
  autosaveTimer = window.setInterval(() => {
    if (dirty.value && !saving.value && canEditNow.value) void save(true)
  }, AUTOSAVE_SECONDS * 1000)
}

/* ------------------------------------------------------------------ 编辑与保存 */

function onKeydown(ev: KeyboardEvent) {
  // Ctrl/⌘ + S 手动保存（阻止浏览器"网页另存为"）
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
    ev.preventDefault()
    if (canEditNow.value && dirty.value) void save(false)
    return
  }
  // Tab 插入两个空格（textarea 里 Tab 默认跳焦，编辑 SQL/YAML 极不顺手）
  if (ev.key === 'Tab' && canEditNow.value) {
    ev.preventDefault()
    const el = areaRef.value
    if (!el) return
    const start = el.selectionStart
    const end = el.selectionEnd
    text.value = `${text.value.slice(0, start)}  ${text.value.slice(end)}`
    requestAnimationFrame(() => {
      el.selectionStart = el.selectionEnd = start + 2
    })
  }
}

function onInput() {
  if (dirty.value) saveStatus.value = 'dirty'
  else if (saveStatus.value !== 'saving') saveStatus.value = lastSavedAt.value ? 'saved' : 'idle'
}

/** 行号与文本域同步滚动 */
function syncScroll() {
  const el = areaRef.value
  const gut = el?.parentElement?.querySelector('.de-gutter') as HTMLElement | null
  if (el && gut) gut.scrollTop = el.scrollTop
}

/**
 * 保存。
 * @param isAuto 自动保存（`is_auto=true`，版本总结写"自动保存"）
 */
async function save(isAuto: boolean) {
  const doc = props.doc
  if (!doc || !canEditNow.value || inFlight) return
  if (!dirty.value) {
    if (!isAuto) ElMessage.info('内容没有变化，无需保存')
    return
  }
  inFlight = true
  saving.value = true
  saveStatus.value = 'saving'
  const payload = text.value
  try {
    const res = await saveDocumentText(doc.id, {
      text: payload,
      base_version: version.value,
      lock_token: lockToken.value,
      note: isAuto ? '自动保存' : '手动保存',
      is_auto: isAuto,
      encoding: meta.value?.encoding || 'utf-8',
      eol: (meta.value?.eol || 'lf') as 'lf' | 'crlf',
    })
    lastSavedText.value = payload
    if (res.changed === false) {
      saveStatus.value = 'saved'
      lastSavedAt.value = new Date()
      return
    }
    version.value = res.version ?? version.value + 1
    saveStatus.value = 'saved'
    lastSavedAt.value = new Date()
    emit('saved', version.value)
    if (!isAuto) ElMessage.success(res.diff_stat ? `已保存 v${version.value}（${res.diff_stat}）` : `已保存 v${version.value}`)
  } catch (e) {
    const status = (e as { response?: { status?: number; data?: { code?: string; detail?: Record<string, unknown> } } })?.response
    const code = status?.data?.code
    if (status?.status === 409 && (code === 'VERSION_CONFLICT' || code === 'LOCK_LOST')) {
      saveStatus.value = 'failed'
      if (code === 'VERSION_CONFLICT') {
        conflictVersion.value = Number((status.data?.detail?.current_version as number) || version.value + 1)
        conflictWho.value = String((status.data?.detail?.user_name as string) || '其他成员')
        conflictVisible.value = true
        conflictKind.value = 'version'
      } else {
        ElMessage.error('编辑锁已失效，已转为只读，请复制内容后重新进入')
        readonlyReason.value = '编辑锁已失效'
      }
      return
    }
    saveStatus.value = 'failed'
    if (!isAuto) ElMessage.error(`保存失败：${errorMessage(e)}（内容仍保留在编辑器中，可重试）`)
  } finally {
    inFlight = false
    saving.value = false
  }
}

/** 载入最新（放弃我的修改） */
async function loadLatest() {
  const doc = props.doc
  if (!doc) return
  conflictVisible.value = false
  lockToken.value && (await releaseQuietly(doc.id))
  const savedReadonly = readonlyReason.value
  readonlyReason.value = ''
  try {
    const acquired = await acquireDocLock(doc.id)
    lockToken.value = acquired.lock_token
    lockHeldByMe.value = true
    startHeartbeat(doc.id)
    const content = await getDocumentText(doc.id)
    meta.value = content
    text.value = content.text || ''
    lastSavedText.value = text.value
    version.value = content.version || 1
    saveStatus.value = 'saved'
    ElMessage.success(`已载入最新内容（v${version.value}）`)
  } catch (e) {
    ElMessage.error(`载入最新失败：${errorMessage(e)}`)
    readonlyReason.value = savedReadonly
  }
}

/** 另存为副本：把当前编辑内容作为一个新文档上传（不改原文档） */
async function saveAsCopy() {
  const doc = props.doc
  if (!doc) return
  copySaving.value = true
  try {
    const stamp = new Date()
    const p = (n: number) => String(n).padStart(2, '0')
    const suffix = `-副本-${stamp.getFullYear()}${p(stamp.getMonth() + 1)}${p(stamp.getDate())}${p(stamp.getHours())}${p(stamp.getMinutes())}`
    const dot = doc.name.lastIndexOf('.')
    const copyName = dot > 0 ? `${doc.name.slice(0, dot)}${suffix}${doc.name.slice(dot)}` : `${doc.name}${suffix}`
    const blob = new Blob([text.value], { type: 'text/plain;charset=utf-8' })
    const file = new File([blob], copyName, { type: 'text/plain;charset=utf-8' })
    const created = await uploadDocument(doc.project_id, file, { folderId: doc.folder_id ?? null, onConflict: 'rename' })
    conflictVisible.value = false
    ElMessage.success(`已另存为副本「${created.name}」`)
    emit('created', created)
    lastSavedText.value = text.value
  } catch (e) {
    ElMessage.error(`另存为副本失败：${errorMessage(e)}`)
  } finally {
    copySaving.value = false
  }
}

async function openConflict(kind: 'version' | 'discard') {
  conflictKind.value = kind
  conflictVisible.value = true
}

/* ------------------------------------------------------------------ 关闭与离开保护 */

async function releaseQuietly(docId: number) {
  const token = lockToken.value
  lockToken.value = ''
  lockHeldByMe.value = false
  if (!token) return
  try {
    await releaseDocLock(docId, token)
  } catch {
    /* 释放失败不打扰用户：锁会按 TTL(90s) 自动过期 */
  }
}

/** 用户点「关闭」 */
function requestClose() {
  if (dirty.value && canEditNow.value) {
    leaveVisible.value = true
    return
  }
  void close()
}

async function close() {
  const doc = props.doc
  clearTimers()
  if (doc) await releaseQuietly(doc.id)
  visible.value = false
  emit('update:modelValue', false)
}

function doLeave() {
  conflictVisible.value = false
  void close()
}

async function saveAndClose() {
  await save(false)
  if (saveStatus.value === 'failed' || dirty.value) {
    ElMessage.warning('保存未成功，已保留编辑内容（请重试或复制内容）')
    leaveVisible.value = false
    return
  }
  leaveVisible.value = false
  void close()
}

function leaveWithoutSave() {
  leaveVisible.value = false
  void close()
}

/** 弹窗被外部（点 X / v-model）关闭时同样保护 + 释放锁 */
function onClosed() {
  disposed = true
  clearTimers()
  const doc = props.doc
  if (doc) void releaseQuietly(doc.id)
  text.value = ''
  lastSavedText.value = ''
  meta.value = null
  saveStatus.value = 'idle'
  lastSavedAt.value = null
}

/**
 * 浏览器关闭/刷新/整页跳转：有未保存内容时必须提示。
 * 现代浏览器只认 `preventDefault()` + `returnValue`（自定义文案已被禁用）。
 * 注意：**只在"锁在本机且内容有改动"时拦**，只读查看不打扰用户。
 */
function beforeUnload(e: BeforeUnloadEvent) {
  if (!visible.value || !dirty.value || !canEditNow.value) return
  e.preventDefault()
  e.returnValue = '有未保存的修改'
  return e.returnValue
}

watch(
  () => [props.modelValue, props.doc?.id],
  ([v]) => {
    if (v) {
      disposed = false
      void init()
    }
  },
  { immediate: true },
)

window.addEventListener('beforeunload', beforeUnload)

onBeforeUnmount(() => {
  disposed = true
  clearTimers()
  window.removeEventListener('beforeunload', beforeUnload)
  const doc = props.doc
  if (doc && lockToken.value) void releaseQuietly(doc.id)
})
</script>

<style scoped lang="scss">
.de-header {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-right: 8px;
  .de-title { display: flex; align-items: center; gap: 6px; min-width: 0; max-width: 40%; font-weight: 600; font-size: 14px; }
  .de-ic { color: var(--dsj-primary); }
  .de-status { display: inline-flex; }
  .de-status-text { font-size: 12px; color: var(--dsj-text-2); white-space: nowrap; }
  .de-status.ok + .de-status-text { color: var(--dsj-success); }
  .de-status.warn + .de-status-text { color: var(--dsj-danger); }
  .kbd { font-size: 10px; opacity: 0.75; margin-left: 2px; }
}
.de-center { padding: 24px; }
.de-blocked { padding: 40px 0; }
.de-body { height: calc(100vh - 150px); display: flex; flex-direction: column; min-height: 0; }
.de-editor {
  flex: 1;
  min-height: 0;
  display: flex;
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  overflow: hidden;
  background: #fff;
  font-family: var(--dsj-font-mono);
  font-size: 12.5px;
  line-height: 20px;
}
.de-gutter {
  width: 52px;
  flex-shrink: 0;
  overflow: hidden;
  padding: 8px 8px 8px 0;
  text-align: right;
  color: var(--dsj-text-3);
  background: #fafbfc;
  border-right: 1px solid var(--dsj-border-soft);
  user-select: none;
  .de-ln { height: 20px; }
}
.de-area {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  resize: none;
  padding: 8px 12px;
  font-family: inherit;
  font-size: inherit;
  line-height: inherit;
  color: var(--dsj-text-1);
  white-space: pre;
  overflow: auto;
  tab-size: 2;
}
.de-foot { display: flex; align-items: center; gap: 8px; padding: 6px 2px 0; }
.de-conflict p { margin: 0 0 10px; line-height: 1.6; }
</style>
