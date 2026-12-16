<template>
  <el-dialog :model-value="modelValue" title="分享任务（免登录只读）" width="760px" top="8vh" :before-close="beforeClose" @update:model-value="onVisibleUpdate" @open="load">
    <div class="share-form">
      <el-form label-width="104px" size="default">
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="有效期">
              <el-select v-model="form.expire_hours" style="width: 100%">
                <el-option label="24 小时" :value="24" />
                <el-option label="7 天（默认）" :value="168" />
                <el-option label="30 天" :value="720" />
                <el-option label="永久有效" :value="0" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="访问口令">
              <el-input v-model="form.passcode" placeholder="可选，留空则免口令" show-password clearable maxlength="32" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="访问选项">
          <div class="switch-grid">
            <el-checkbox v-model="form.mask_sensitive">脱敏敏感信息（IP/账号/jdbc/手机号/邮箱）</el-checkbox>
            <el-checkbox v-model="form.watermark">叠加水印（访问者 IP + 时间 + 内部资料）</el-checkbox>
            <el-checkbox v-model="form.include_comments">包含评论</el-checkbox>
            <el-checkbox v-model="form.allow_download">允许下载原文</el-checkbox>
          </div>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="creating" :icon="Link" @click="create">生成分享链接</el-button>
          <span class="text-3" style="margin-left: 10px; font-size: 12px">默认 7 天 · 水印开启 · 脱敏开启 · 禁止下载</span>
        </el-form-item>
      </el-form>

      <el-alert type="warning" :closable="false" show-icon>
        <template #title>内网 HTTP 链接，传输过程不加密，请勿外传。链接为只读，任何持有链接的人都能访问（如设置口令则需口令）。</template>
      </el-alert>

      <transition name="el-fade-in">
        <div v-if="newShare" class="new-share">
          <el-icon color="#16A34A"><CircleCheck /></el-icon>
          <div class="ns-body">
            <div class="ns-label">链接已生成，已自动复制：</div>
            <div class="ns-url mono">{{ newShare.url }}</div>
            <div class="ns-meta text-3">
              {{ passcodeTip }}
              · 到期 {{ newShare.expire_at ? fmtTime(newShare.expire_at) : '永久' }}
            </div>
          </div>
          <el-button size="small" :icon="CopyDocument" @click="copy(newShare.url)">再复制</el-button>
        </div>
      </transition>
    </div>

    <el-divider content-position="left">已有分享链接（{{ shares.length }}）</el-divider>

    <el-skeleton v-if="loading" :rows="3" animated />
    <div v-else-if="shares.length" class="links">
      <div v-for="s in shares" :key="s.id" class="link-row" :class="{ revoked: s.revoked_at, expired: isExpired(s) }">
        <div class="lr-main">
          <div class="lr-title">
            <el-tag v-if="s.revoked_at" size="small" type="danger" effect="plain">已撤销</el-tag>
            <el-tag v-else-if="isExpired(s)" size="small" type="warning" effect="plain">已过期</el-tag>
            <el-tag v-else size="small" type="success" effect="plain">有效</el-tag>
            <span class="mono lr-url" :title="s.url">{{ s.url || `（仅存 token 前缀 · ${s.token_prefix || '—'}…）` }}</span>
          </div>
          <div class="lr-meta">
            <span><el-icon><View /></el-icon> 访问 {{ s.view_count ?? 0 }}{{ s.max_views ? ` / ${s.max_views}` : '' }} 次</span>
            <span><el-icon><Clock /></el-icon> {{ s.expire_at ? `到期 ${fmtTime(s.expire_at)}` : '永久有效' }}</span>
            <span><el-icon><User /></el-icon> {{ s.created_by_name || '—' }}</span>
            <span v-if="s.passcode_set || s.passcode_hash" class="text-warning"><el-icon><Lock /></el-icon> 有口令</span>
            <span v-if="s.watermark" class="text-3">水印</span>
            <span v-if="s.mask_sensitive" class="text-3">脱敏</span>
          </div>
        </div>
        <div class="lr-ops">
          <el-button size="small" :disabled="!s.url" @click="copy(s.url)">复制</el-button>
          <el-button size="small" type="danger" plain :disabled="!!s.revoked_at" @click="revoke(s)">撤销</el-button>
        </div>
      </div>
    </div>
    <EmptyState v-else description="还没有生成任何分享链接" />
  </el-dialog>
</template>

<script setup lang="ts">
import { CircleCheck, Clock, CopyDocument, Link, Lock, User, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { del, get, post } from '@/api/http'
import EmptyState from '@/components/common/EmptyState.vue'
import { fmtTime } from '@/utils/format'
import { copyText } from '@/utils/clipboard'
import { useUnsavedGuard } from '@/utils/unsavedGuard'

/**
 * 分享弹窗（docs/07 §6 / docs/10 §8）
 * - 生成：POST /tasks/{id}/shares {expire_hours, passcode, mask_sensitive, watermark, allow_download, include_comments}
 *   → {share_id|id, url, token?, expire_at}
 * - 列表：GET /tasks/{id}/shares
 * - 撤销：DELETE /shares/{sid}
 */
const props = defineProps<{ modelValue: boolean; taskId?: number; taskNo?: string }>()
const emit = defineEmits<{ 'update:modelValue': [boolean] }>()

const loading = ref(false)
const creating = ref(false)
const shares = ref<any[]>([])
const newShare = ref<any>(null)
const form = reactive({ expire_hours: 168, passcode: '', mask_sensitive: true, watermark: true, allow_download: false, include_comments: false })

const passcodeTip = computed(() => (form.passcode ? '已设置访问口令，请单独告知对方' : '无口令，任何拿到链接的人均可访问'))

/** 分享设置未保存保护（与「新建运维任务」一致）：改过有效期/口令/选项后误点遮罩不丢 */
const guard = useUnsavedGuard({
  label: '分享任务',
  snapshot: () => ({ ...form }),
})

/** 遮罩 / ESC / × 在 el-dialog 真正关闭前先确认，选「取消」时主弹窗保持打开（同 AddProgressDialog） */
async function beforeClose(done: () => void) {
  if (!(await guard.confirmClose())) return
  emit('update:modelValue', false)
  done()
}

/** 受控关闭：遮罩 / ESC / × 已由 beforeClose 拦截，这里兜底程序化关闭的回传 */
async function onVisibleUpdate(v: boolean) {
  if (v) {
    emit('update:modelValue', true)
    return
  }
  // el-dialog afterLeave 会在程序化关闭后回传一次 update:modelValue(false)；此时父组件已关，
  // 忽略该回传，避免关闭/提交后再次触发未保存确认（同 AddProgressDialog）。
  if (!props.modelValue) return
  if (!(await guard.confirmClose())) return
  emit('update:modelValue', false)
}

async function load() {
  if (!props.taskId) return
  loading.value = true
  try {
    const res = await get<any>(`/tasks/${props.taskId}/shares`, undefined, true).catch(() => null)
    const list = Array.isArray(res) ? res : res?.items || []
    shares.value = list
  } finally {
    loading.value = false
  }
}

function isExpired(s: any) {
  return !!s.expire_at && new Date(s.expire_at).valueOf() < Date.now()
}

async function create() {
  if (!props.taskId) return
  creating.value = true
  try {
    const res = await post<any>(`/tasks/${props.taskId}/shares`, {
      expire_hours: form.expire_hours,
      passcode: form.passcode || null,
      mask_sensitive: form.mask_sensitive,
      watermark: form.watermark,
      allow_download: form.allow_download,
      include_comments: form.include_comments,
    })
    // 后端可能返回 {share: {...}, url, token} 或平铺结构
    const payload = res?.share ? { ...res.share, url: res.share.url || res.url } : res
    const url: string = payload?.url || (payload?.token ? `${location.origin}/#/s/${payload.token}` : '')
    newShare.value = { ...payload, url }
    if (url) {
      await copy(url, false)
      ElMessage.success('分享链接已生成并复制')
    } else {
      ElMessage.success('分享链接已生成')
    }
    await load()
  } catch {
    /* 拦截器已提示 */
  } finally {
    creating.value = false
  }
}

async function copy(url: string, tip = true) {
  if (!url) return
  // 内网 HTTP 非安全上下文兜底统一走 utils/clipboard（不要再自己判 navigator.clipboard）
  const ok = await copyText(url)
  if (!ok) {
    ElMessage.warning('复制失败，请手动选择链接复制')
    return
  }
  if (tip) ElMessage.success('链接已复制')
}

async function revoke(s: any) {
  const go = await ElMessageBox.confirm('撤销后该链接立即失效（已访问的内容不受影响），确认撤销？', '撤销分享', { type: 'warning' }).catch(() => null)
  if (!go) return
  await del(`/shares/${s.id}`)
  ElMessage.success('已撤销')
  await load()
}

watch(
  () => props.modelValue,
  (v) => {
    if (v) {
      newShare.value = null
      void guard.markClean()
      load()
    }
  },
)
</script>

<style scoped lang="scss">
.switch-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 2px 16px;
  :deep(.el-checkbox) { margin-right: 0; }
}
.new-share {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid #b7ebc6;
  background: #f2fbf5;
  border-radius: 6px;
  .ns-body { flex: 1; min-width: 0; }
  .ns-label { font-size: 12px; color: var(--dsj-success); font-weight: 600; }
  .ns-url { font-size: 12px; word-break: break-all; margin: 2px 0; }
  .ns-meta { font-size: 12px; }
}
.links { max-height: 320px; overflow: auto; }
.link-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--dsj-border);
  border-radius: 6px;
  margin-bottom: 8px;
  &.revoked { opacity: 0.55; }
  &.expired { opacity: 0.75; }
  .lr-main { flex: 1; min-width: 0; }
  .lr-title { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .lr-url { font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
  .lr-meta {
    display: flex;
    gap: 14px;
    flex-wrap: wrap;
    margin-top: 4px;
    font-size: 12px;
    color: var(--dsj-text-3);
    span { display: inline-flex; align-items: center; gap: 3px; }
  }
  .lr-ops { display: flex; gap: 6px; flex: none; }
}
</style>
