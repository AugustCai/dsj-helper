<template>
  <div class="st">
    <!-- ============================================================ 基本信息 -->
    <div class="card">
      <div class="card-head">
        <h3 class="card-title">基本信息</h3>
        <span class="text-3 text-12">名称 / 说明 / 负责人</span>
      </div>
      <el-form label-width="110px" class="st-form">
        <el-form-item label="专项名称">
          <el-input v-model="form.name" maxlength="60" show-word-limit :disabled="!canWrite" />
        </el-form-item>
        <el-form-item label="编码">
          <el-input v-model="form.code" maxlength="40" :disabled="!canWrite" placeholder="留空自动生成" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="3" maxlength="500" show-word-limit :disabled="!canWrite" />
        </el-form-item>
        <el-form-item v-if="canWrite">
          <el-button type="primary" :loading="saving" @click="saveBasic">保存基本信息</el-button>
        </el-form-item>
      </el-form>
    </div>

    <!-- ============================================================ 期限与策略 -->
    <div class="card">
      <div class="card-head">
        <h3 class="card-title">期限与策略</h3>
        <span class="text-3 text-12">影响「到期只读」与成员邀请方式</span>
      </div>
      <el-form label-width="110px" class="st-form">
        <el-form-item label="期限类型">
          <el-radio-group v-model="form.duration_type" :disabled="!canSettings" @change="onDurationChange">
            <el-radio-button v-for="d in DURATION_TYPE" :key="d.value" :value="d.value">{{ d.label }}</el-radio-button>
          </el-radio-group>
          <div class="term-hint">{{ DURATION_TYPE_HELP[form.duration_type] || '' }}</div>
        </el-form-item>
        <el-form-item v-if="form.duration_type === 'fixed'" label="结束日期" required>
          <el-date-picker v-model="form.end_at" type="date" value-format="YYYY-MM-DD" :disabled="!canSettings" placeholder="选择结束日期" />
          <div class="term-hint">结束日期过后专项自动转为「已到期」并只读；可随时续期。</div>
        </el-form-item>
        <el-form-item label="组长策略">
          <el-select v-model="form.leader_policy" :disabled="!canSettings" style="width: 260px">
            <el-option value="supervise" label="监督（只读）">
              <div class="opt-row"><span>监督（只读）</span><span class="opt-help">组长可查看专项，但不能改内容</span></div>
            </el-option>
            <el-option value="assist" label="协助（可编辑）">
              <div class="opt-row"><span>协助（可编辑）</span><span class="opt-help">组长可协助上传/编辑文档</span></div>
            </el-option>
          </el-select>
        </el-form-item>
        <el-form-item label="成员邀请">
          <el-switch v-model="form.member_invite" :disabled="!canSettings" active-text="开启后普通成员也能邀请他人（需负责人确认）" />
        </el-form-item>
        <el-form-item v-if="canSettings">
          <el-button type="primary" :loading="saving" @click="saveSettings">保存期限与策略</el-button>
        </el-form-item>
        <el-form-item v-else>
          <span class="text-3 text-12">当前没有修改设置的能力（已归档 / 已到期 / 非负责人）</span>
        </el-form-item>
      </el-form>
    </div>

    <!-- ============================================================ 续期 -->
    <div v-if="canSettings && project?.duration_type === 'fixed'" class="card">
      <div class="card-head">
        <h3 class="card-title">续期</h3>
        <span class="text-3 text-12">把结束日期延后（必须晚于今天），已到期的专项续期后恢复为进行中</span>
      </div>
      <div class="renew-row">
        <el-date-picker v-model="renewDate" type="date" value-format="YYYY-MM-DD" placeholder="新的结束日期" />
        <el-button type="primary" plain :loading="renewing" :disabled="!renewDate" @click="doRenew">续期到该日期</el-button>
      </div>
    </div>

    <!-- ============================================================ 归档 / 恢复（**没有删除**） -->
    <div class="card">
      <div class="card-head">
        <h3 class="card-title">归档</h3>
        <span class="text-3 text-12">归档后专项只读保留（含全部文档与版本），可随时恢复</span>
      </div>
      <template v-if="isArchived">
        <el-alert type="info" :closable="false" show-icon class="mb-12" :title="archiveInfo" />
        <el-button v-if="canArchive" type="primary" :loading="archiving" @click="doRestore">恢复为进行中</el-button>
      </template>
      <template v-else>
        <el-alert
          type="warning"
          :closable="false"
          show-icon
          class="mb-12"
          title="专项不支持删除：系统只提供归档（可恢复）。归档后成员不能再上传/编辑，文档仍可下载。"
        />
        <el-button v-if="canArchive" type="warning" :loading="archiving" @click="doArchive">归档专项</el-button>
        <span v-else class="text-3 text-12">没有归档权限</span>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import {
  archiveProject,
  renewProject,
  restoreProject,
  updateProject,
  type DurationTypeValue,
  type LeaderPolicyValue,
  type Project,
} from '@/api/project'
import { DURATION_TYPE, DURATION_TYPE_HELP } from '@/utils/constants'
import { fmtTime } from '@/utils/format'

/**
 * 专项设置 tab（docs/20 §8 / §10.1）。
 *
 * **绝对没有「删除专项」按钮**：后端 `DELETE /projects/{id}` 一律 410 `PROJECT_ARCHIVE_ONLY`，
 * 界面只提供「归档」（`ElMessageBox.prompt` 填原因）+「恢复」。
 * 所有写按钮都以 `capabilities` 为准（`settings` / `archive`），不自己判 `status`。
 */
const props = defineProps<{
  project: Project | null
  canSettings?: boolean
  canArchive?: boolean
  /** 名称/说明/负责人可改（`proj.write` 对应的能力是 `settings` 或 `manage_member`，这里由父页面给） */
  canWrite?: boolean
}>()
const emit = defineEmits<{ (e: 'refresh'): void }>()

const form = reactive<{
  name: string
  code: string
  description: string
  duration_type: DurationTypeValue
  end_at: string | null
  leader_policy: LeaderPolicyValue
  member_invite: boolean
}>({
  name: '',
  code: '',
  description: '',
  duration_type: 'ongoing',
  end_at: null,
  leader_policy: 'supervise',
  member_invite: true,
})

const saving = ref(false)
const renewing = ref(false)
const archiving = ref(false)
const renewDate = ref<string | null>(null)

const isArchived = computed(() => (props.project?.effective_status || props.project?.status) === 'archived')
const archiveInfo = computed(() => {
  const p = props.project
  if (!p?.archived_at) return '该专项已归档。'
  return `该专项于 ${fmtTime(p.archived_at)} 归档${p.archive_note ? `，原因：${p.archive_note}` : ''}。`
})

function fill(p: Project | null) {
  if (!p) return
  form.name = p.name || ''
  form.code = p.code || ''
  form.description = p.description || ''
  form.duration_type = (p.duration_type as DurationTypeValue) || 'ongoing'
  form.end_at = p.end_at || null
  form.leader_policy = (p.leader_policy as LeaderPolicyValue) || 'supervise'
  form.member_invite = p.member_invite !== false
}

watch(() => props.project?.id, () => fill(props.project), { immediate: true })

function onDurationChange() {
  if (form.duration_type === 'ongoing') form.end_at = null
}

async function saveBasic() {
  const p = props.project
  if (!p) return
  if (!form.name.trim()) {
    ElMessage.warning('专项名称不能为空')
    return
  }
  saving.value = true
  try {
    // 只传改动的字段（后端 ProjectUpdateIn 开了 extra="forbid"，整行回传会 422）
    await updateProject(p.id, {
      name: form.name.trim(),
      code: form.code.trim() || null,
      description: form.description.trim() || null,
    })
    ElMessage.success('已保存')
    emit('refresh')
  } catch (e) {
    ElMessage.error(`保存失败：${errorMessage(e)}`)
  } finally {
    saving.value = false
  }
}

async function saveSettings() {
  const p = props.project
  if (!p) return
  if (form.duration_type === 'fixed' && !form.end_at) {
    ElMessage.warning('有期限专项必须选择结束日期')
    return
  }
  saving.value = true
  try {
    await updateProject(p.id, {
      duration_type: form.duration_type,
      // 长期专项必须传 null 清空结束日期（传 undefined = 不改，后端会 422 DURATION_MISMATCH）
      end_at: form.duration_type === 'fixed' ? form.end_at : null,
      leader_policy: form.leader_policy,
      member_invite: form.member_invite,
    })
    ElMessage.success('设置已保存')
    emit('refresh')
  } catch (e) {
    ElMessage.error(`保存失败：${errorMessage(e)}`)
  } finally {
    saving.value = false
  }
}

async function doRenew() {
  const p = props.project
  if (!p || !renewDate.value) return
  renewing.value = true
  try {
    await renewProject(p.id, renewDate.value)
    ElMessage.success('已续期')
    renewDate.value = null
    emit('refresh')
  } catch (e) {
    ElMessage.error(`续期失败：${errorMessage(e)}`)
  } finally {
    renewing.value = false
  }
}

async function doArchive() {
  const p = props.project
  if (!p) return
  let note = ''
  try {
    const res = await ElMessageBox.prompt(
      '归档后专项转为只读（可恢复，不能删除）。请填写归档原因：',
      '归档专项',
      {
        type: 'warning',
        confirmButtonText: '归档',
        cancelButtonText: '取消',
        inputPlaceholder: '例如：本期目标已全部达成',
        // prompt 默认会把上次输入残留填进来（Element Plus 的行为），必须显式清空
        inputValue: '',
        inputValidator: (v: string) => {
          const t = (v || '').trim()
          if (t.length < 5) return '请填写至少 5 个字的原因'
          return true
        },
      },
    )
    note = (res.value || '').trim()
  } catch {
    return
  }
  archiving.value = true
  try {
    await archiveProject(p.id, note)
    ElMessage.success('专项已归档（可随时恢复）')
    emit('refresh')
  } catch (e) {
    ElMessage.error(`归档失败：${errorMessage(e)}`)
  } finally {
    archiving.value = false
  }
}

async function doRestore() {
  const p = props.project
  if (!p) return
  try {
    await ElMessageBox.confirm('恢复后专项回到「进行中」（若有期限且已过期，则为「已到期」）。是否继续？', '恢复专项', {
      type: 'info',
      confirmButtonText: '恢复',
    })
  } catch {
    return
  }
  archiving.value = true
  try {
    await restoreProject(p.id)
    ElMessage.success('已恢复')
    emit('refresh')
  } catch (e) {
    ElMessage.error(`恢复失败：${errorMessage(e)}`)
  } finally {
    archiving.value = false
  }
}
</script>

<style scoped lang="scss">
.st { padding: 16px; }
.st-form { max-width: 620px; }
.renew-row { display: flex; align-items: center; gap: 10px; }
.term-hint { font-size: 12px; color: var(--dsj-text-3); margin-top: 4px; width: 100%; }
</style>
