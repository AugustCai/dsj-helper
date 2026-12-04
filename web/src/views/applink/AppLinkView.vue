<template>
  <PageContainer title="应用导航" sub="外部系统统一入口。点击卡片按配置方式打开固定地址，不携带任何参数。">
    <template #actions>
      <el-button v-if="canManage" :icon="Sort" :type="sorting ? 'primary' : 'default'" :plain="!sorting" @click="toggleSort">
        {{ sorting ? '完成排序' : '排序' }}
      </el-button>
      <el-button v-if="canManage" type="primary" :icon="Plus" @click="openCreate">新增系统</el-button>
    </template>

    <!-- 提示条：说明"仅支持跳转，不支持参数" -->
    <div class="notice">
      <el-icon class="notice-icon"><InfoFilled /></el-icon>
      <span>
        应用导航仅做<b>固定地址跳转</b>，不支持拼接资源 ID 等参数；地址须以 <code>http://</code> 或
        <code>https://</code> 开头。若需要带上下文跳转，请在各系统内自行用单号搜索。
      </span>
      <el-button v-if="useMock" text type="primary" size="small" @click="toggleMock">退出演示数据</el-button>
    </div>

    <!-- 加载 -->
    <div v-if="loading" class="cards">
      <div v-for="i in 8" :key="i" class="app-card skeleton">
        <span class="sk-icon" />
        <span class="sk-line w60" />
        <span class="sk-line w90" />
      </div>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="state-box">
      <el-empty :image-size="72" description="应用列表加载失败">
        <el-button type="primary" plain @click="load">点击重试</el-button>
        <el-button text type="primary" @click="toggleMock">用演示数据查看</el-button>
      </el-empty>
    </div>

    <!-- 空 -->
    <div v-else-if="!visibleLinks.length" class="state-box">
      <el-empty :image-size="96" description="当前没有可访问的外部系统">
        <template v-if="canManage">
          <el-button type="primary" :icon="Plus" @click="openCreate">新增系统</el-button>
        </template>
        <span v-else class="text-3">请联系管理员在「应用导航」中添加，或检查你的角色是否被授权。</span>
      </el-empty>
    </div>

    <!-- 卡片网格 -->
    <div v-else class="cards" :class="{ sorting }">
      <div
        v-for="(link, idx) in visibleLinks"
        :key="link.id"
        class="app-card"
        :class="{ disabled: link.enabled === false, sorting }"
        :style="{ '--c': colorOf(link) }"
        role="button"
        tabindex="0"
        @click="onCardClick(link)"
        @keydown.enter.prevent="onCardClick(link)"
        @keydown.space.prevent="onCardClick(link)"
      >
        <!-- 排序态：左移/右移 -->
        <div v-if="sorting" class="sort-tools" @click.stop>
          <el-button size="small" text :icon="ArrowLeft" :disabled="idx === 0" @click="move(idx, -1)" />
          <el-button size="small" text :icon="ArrowRight" :disabled="idx === visibleLinks.length - 1" @click="move(idx, 1)" />
        </div>

        <div class="app-head">
          <div class="app-icon" :style="{ background: hexToRgba(colorOf(link), 0.12), color: colorOf(link) }">
            <span v-if="iconText(link)">{{ iconText(link) }}</span>
            <el-icon v-else><Link /></el-icon>
          </div>
          <div class="app-title-wrap">
            <div class="app-name" :title="link.name">{{ link.name }}</div>
            <div class="app-mode">
              <span class="mode-chip">{{ link.open_mode === 'same_tab' ? '当前页打开' : '新窗口打开' }}</span>
              <span v-if="link.enabled === false" class="mode-chip off">已停用</span>
            </div>
          </div>

          <el-dropdown v-if="canManage && !sorting" trigger="click" class="app-menu" @command="(c: string) => onMenu(c, link)">
            <el-button text size="small" :icon="MoreFilled" @click.stop />
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="edit" :icon="Edit">编辑</el-dropdown-item>
                <el-dropdown-item command="toggle" :icon="link.enabled === false ? CircleCheck : CircleClose">
                  {{ link.enabled === false ? '启用' : '停用' }}
                </el-dropdown-item>
                <el-dropdown-item command="delete" :icon="Delete" divided>删除</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>

        <div class="app-desc">{{ link.description || '暂无描述' }}</div>

        <div class="app-foot">
          <span class="app-url mono" :title="link.url">{{ link.url }}</span>
        </div>
      </div>
    </div>

    <!-- 新增/编辑弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editing ? '编辑系统' : '新增外部系统'"
      width="560px"
      :close-on-click-modal="false"
      destroy-on-close
      @closed="resetForm"
    >
      <el-form ref="formRef" :model="form" :rules="rules" label-width="92px" label-position="left">
        <el-form-item label="系统名称" prop="name">
          <el-input v-model="form.name" maxlength="64" show-word-limit placeholder="如：调度平台" />
        </el-form-item>
        <el-form-item label="跳转地址" prop="url">
          <el-input v-model="form.url" placeholder="http://scheduler.intra/auth/#/projects" maxlength="1024" />
          <div class="form-help">完整的固定地址，仅支持 http / https；<b>不做任何参数替换</b>。</div>
        </el-form-item>
        <el-form-item label="打开方式" prop="open_mode">
          <el-radio-group v-model="form.open_mode">
            <el-radio value="new_tab">新窗口打开</el-radio>
            <el-radio value="same_tab">当前页打开</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="图标">
          <el-input v-model="form.icon" maxlength="8" placeholder="Emoji 或 1~2 个字，留空显示默认图标" />
          <div class="icon-preview">
            <div class="app-icon small" :style="{ background: hexToRgba(previewColor, 0.12), color: previewColor }">
              <span v-if="form.icon">{{ form.icon.slice(0, 2) }}</span>
              <el-icon v-else><Link /></el-icon>
            </div>
          </div>
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="255" show-word-limit placeholder="一句话说明这个系统的用途" />
        </el-form-item>
        <el-form-item label="可见角色">
          <el-select v-model="form.visible_roles" multiple placeholder="留空 = 所有角色可见" style="width: 100%">
            <el-option label="管理员" value="admin" />
            <el-option label="组长" value="leader" />
            <el-option label="运维人员" value="operator" />
          </el-select>
        </el-form-item>
        <el-form-item label="显示位置">
          <el-checkbox-group v-model="form.mount_points">
            <el-checkbox value="nav">应用导航</el-checkbox>
            <el-checkbox value="resource">资源详情「相关系统」</el-checkbox>
            <el-checkbox value="task">任务详情「相关系统」</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
/**
 * 应用导航（外部系统跳转）：docs/11 §3.10、docs/10 §12.1
 * 铁律：点击 = 按 open_mode 打开 **固定 URL**，不携带参数、不做任何替换。
 */
import { ArrowLeft, ArrowRight, CircleCheck, CircleClose, Delete, Edit, InfoFilled, Link, MoreFilled, Plus, Sort } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import { createAppLink, deleteAppLink, isValidAppUrl, listAppLinks, openAppLink, sortAppLinks, updateAppLink } from '@/api/applink'
import type { AppLink, AppLinkPayload } from '@/api/applink'
import { useAuthStore } from '@/stores/auth'

import PageContainer from '@/components/common/PageContainer.vue'

const auth = useAuthStore()
const route = useRoute()

const canManage = computed(() => auth.has('applink:manage'))

const links = ref<AppLink[]>([])
const loading = ref(false)
const error = ref(false)
const useMock = ref(route.query.mock === '1')
const sorting = ref(false)

const visibleLinks = computed(() =>
  links.value
    .filter((l) => (useMock.value ? true : l.enabled !== false))
    .slice()
    .sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0) || a.id - b.id),
)

const COLORS = ['#2F6BFF', '#0E9F6E', '#D97706', '#DC2626', '#7C3AED', '#0891B2', '#DB2777', '#4F46E5']

function colorOf(link: AppLink) {
  return COLORS[(link.id || 0) % COLORS.length]
}

function iconText(link: AppLink) {
  const s = (link.icon || '').trim()
  if (!s) return ''
  // 支持 emoji 或短文本
  return Array.from(s).slice(0, 2).join('')
}

function hexToRgba(hex: string, alpha: number) {
  const h = hex.replace('#', '')
  const n = parseInt(h.length === 3 ? h.split('').map((c) => c + c).join('') : h, 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`
}

// ---------------- 数据 ----------------
const MOCK_LINKS: AppLink[] = [
  { id: 1, name: '调度平台', icon: '🗓', url: 'http://scheduler.intra/auth/#/projects', open_mode: 'new_tab', description: '查看与操作数据任务调度计划', sort: 1, enabled: true, mount_points: ['nav', 'resource'] },
  { id: 2, name: '告警平台', icon: '🚨', url: 'http://alert.intra/console', open_mode: 'new_tab', description: '基础设施告警与处理流水', sort: 2, enabled: true, mount_points: ['nav'] },
  { id: 3, name: '工单系统', icon: '🎫', url: 'http://ticket.intra/', open_mode: 'new_tab', description: '提交与跟踪运维工单', sort: 3, enabled: true, mount_points: ['nav', 'task'] },
  { id: 4, name: '监控大盘', icon: '📈', url: 'http://grafana.intra/d/dsj-overview', open_mode: 'new_tab', description: '数据库与作业指标总览', sort: 4, enabled: true, mount_points: ['nav', 'resource'] },
  { id: 5, name: '数据资产目录', icon: '📚', url: 'http://catalog.intra/#/', open_mode: 'same_tab', description: '元数据与血缘查询', sort: 5, enabled: true, mount_points: ['nav'] },
  { id: 6, name: '发布系统', icon: '🚀', url: 'http://deploy.intra/pipelines', open_mode: 'new_tab', description: '变更发布（管理员可见）', sort: 6, enabled: false, mount_points: ['nav'] },
]

async function load() {
  loading.value = true
  error.value = false
  if (useMock.value) {
    links.value = JSON.parse(JSON.stringify(MOCK_LINKS))
    loading.value = false
    return
  }
  try {
    const res = await listAppLinks()
    const list = Array.isArray(res) ? res : (res as any)?.items || []
    links.value = list.map(normalize)
  } catch {
    error.value = true
    links.value = []
  } finally {
    loading.value = false
  }
}

function normalize(l: any): AppLink {
  const toArr = (v: any) => {
    if (v === null || v === undefined || v === '') return null
    if (Array.isArray(v)) return v
    return String(v)
      .split(',')
      .map((s: string) => s.trim())
      .filter(Boolean)
  }
  return {
    ...l,
    id: Number(l.id),
    open_mode: l.open_mode === 'same_tab' ? 'same_tab' : 'new_tab',
    enabled: l.enabled === undefined ? true : !!l.enabled,
    visible_roles: toArr(l.visible_roles),
    mount_points: toArr(l.mount_points),
  }
}

function toggleMock() {
  useMock.value = !useMock.value
  load()
}

// ---------------- 打开（固定 URL，无参数） ----------------
function onCardClick(link: AppLink) {
  if (sorting.value) return
  if (link.enabled === false) {
    ElMessage.warning('该系统已停用')
    return
  }
  // 唯一入口：openAppLink —— window.open(link.url, target, 'noopener,noreferrer')
  openAppLink(link)
}

// ---------------- 排序 ----------------
function toggleSort() {
  sorting.value = !sorting.value
  if (!sorting.value) persistSort()
}

async function move(idx: number, delta: number) {
  const list = visibleLinks.value
  const target = idx + delta
  if (target < 0 || target >= list.length) return
  const arr = [...list]
  const [item] = arr.splice(idx, 1)
  arr.splice(target, 0, item)
  // 重排 sort 并同步到 links
  const orderMap = new Map(arr.map((l, i) => [l.id, i + 1]))
  links.value = links.value.map((l) => ({ ...l, sort: orderMap.get(l.id) ?? l.sort }))
}

async function persistSort() {
  const ids = visibleLinks.value.map((l) => l.id)
  if (useMock.value) {
    ElMessage.success('排序已保存（演示模式不落库）')
    return
  }
  try {
    await sortAppLinks(ids)
    ElMessage.success('排序已保存')
  } catch {
    ElMessage.error('排序保存失败')
  }
}

// ---------------- 新增 / 编辑 ----------------
interface FormState {
  name: string
  url: string
  open_mode: 'new_tab' | 'same_tab'
  icon: string
  description: string
  visible_roles: string[]
  mount_points: string[]
  enabled: boolean
}

const dialogVisible = ref(false)
const editing = ref<AppLink | null>(null)
const saving = ref(false)
const formRef = ref<FormInstance>()

const form = reactive<FormState>({
  name: '',
  url: '',
  open_mode: 'new_tab',
  icon: '',
  description: '',
  visible_roles: [],
  mount_points: ['nav'],
  enabled: true,
})

const previewColor = computed(() => (editing.value ? colorOf(editing.value) : COLORS[0]))

const rules: FormRules = {
  name: [
    { required: true, message: '请填写系统名称', trigger: 'blur' },
    { min: 1, max: 64, message: '名称长度 1~64', trigger: 'blur' },
  ],
  url: [
    { required: true, message: '请填写跳转地址', trigger: 'blur' },
    {
      validator: (_r, v: string, cb: (e?: Error) => void) => {
        if (!v) return cb(new Error('请填写跳转地址'))
        const lower = v.trim().toLowerCase()
        if (!/^https?:\/\//.test(lower)) return cb(new Error('地址必须以 http:// 或 https:// 开头'))
        if (lower.includes('javascript:')) return cb(new Error('地址不合法'))
        if (v.length > 1024) return cb(new Error('地址过长（≤1024）'))
        cb()
      },
      trigger: 'blur',
    },
  ],
}

function openCreate() {
  editing.value = null
  Object.assign(form, {
    name: '',
    url: '',
    open_mode: 'new_tab',
    icon: '',
    description: '',
    visible_roles: [],
    mount_points: ['nav'],
    enabled: true,
  })
  dialogVisible.value = true
}

function openEdit(link: AppLink) {
  editing.value = link
  Object.assign(form, {
    name: link.name,
    url: link.url,
    open_mode: link.open_mode,
    icon: (link.icon || '').toString(),
    description: link.description || '',
    visible_roles: Array.isArray(link.visible_roles) ? [...link.visible_roles] : [],
    mount_points: Array.isArray(link.mount_points) ? [...link.mount_points] : ['nav'],
    enabled: link.enabled !== false,
  })
  dialogVisible.value = true
}

function resetForm() {
  editing.value = null
  formRef.value?.clearValidate()
}

async function submit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  if (!isValidAppUrl(form.url)) {
    ElMessage.error('跳转地址必须以 http:// 或 https:// 开头')
    return
  }
  const payload: AppLinkPayload = {
    name: form.name.trim(),
    url: form.url.trim(),
    open_mode: form.open_mode,
    icon: form.icon.trim() || null,
    description: form.description.trim() || null,
    visible_roles: form.visible_roles.length ? form.visible_roles : null,
    mount_points: form.mount_points.length ? form.mount_points : ['nav'],
    enabled: form.enabled,
  }
  if (useMock.value) {
    if (editing.value) {
      Object.assign(editing.value, payload)
      ElMessage.success('已保存（演示模式不落库）')
    } else {
      links.value.push(normalize({ ...payload, id: Date.now(), sort: links.value.length + 1 }))
      ElMessage.success('已新增（演示模式不落库）')
    }
    dialogVisible.value = false
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      const updated = await updateAppLink(editing.value.id, payload)
      const idx = links.value.findIndex((l) => l.id === editing.value!.id)
      if (idx >= 0) links.value[idx] = normalize({ ...links.value[idx], ...payload, ...(updated || {}) })
      ElMessage.success('已保存')
    } else {
      const created = await createAppLink(payload)
      links.value.push(normalize(created || { ...payload, id: Date.now(), sort: links.value.length + 1 }))
      ElMessage.success('已新增')
    }
    dialogVisible.value = false
    await load()
  } catch {
    ElMessage.error('保存失败')
  } finally {
    saving.value = false
  }
}

async function onMenu(cmd: string, link: AppLink) {
  if (cmd === 'edit') return openEdit(link)
  if (cmd === 'toggle') return toggleEnabled(link)
  if (cmd === 'delete') return remove(link)
}

async function toggleEnabled(link: AppLink) {
  const next = link.enabled === false
  if (useMock.value) {
    link.enabled = next
    ElMessage.success(next ? '已启用（演示）' : '已停用（演示）')
    return
  }
  try {
    await updateAppLink(link.id, { enabled: next })
    link.enabled = next
    ElMessage.success(next ? '已启用' : '已停用')
  } catch {
    ElMessage.error('操作失败')
  }
}

async function remove(link: AppLink) {
  try {
    await ElMessageBox.confirm(`确定删除「${link.name}」？删除后所有用户都看不到该入口。`, '删除外部系统', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  if (useMock.value) {
    links.value = links.value.filter((l) => l.id !== link.id)
    ElMessage.success('已删除（演示模式不落库）')
    return
  }
  try {
    await deleteAppLink(link.id)
    links.value = links.value.filter((l) => l.id !== link.id)
    ElMessage.success('已删除')
  } catch {
    ElMessage.error('删除失败')
  }
}

onMounted(load)
</script>

<style scoped lang="scss">
.notice {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 14px;
  margin-bottom: 16px;
  border-radius: 8px;
  background: #f2f6ff;
  border: 1px solid #dbe5ff;
  color: #33477a;
  font-size: 12.5px;
  line-height: 1.6;
  b {
    color: #1e3a8a;
  }
  code {
    font-family: 'SFMono-Regular', Consolas, monospace;
    background: rgba(47, 107, 255, 0.08);
    padding: 1px 4px;
    border-radius: 3px;
  }
}
.notice-icon {
  margin-top: 3px;
  color: var(--dsj-primary);
  flex-shrink: 0;
}

.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(248px, 1fr));
  gap: 16px;
}
.app-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 16px 12px;
  background: #fff;
  border-radius: 8px;
  box-shadow: var(--dsj-shadow);
  border: 1px solid transparent;
  cursor: pointer;
  text-align: left;
  transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
  outline: none;
  min-height: 148px;
  overflow: hidden;
  &::before {
    content: '';
    position: absolute;
    inset: 0 0 auto 0;
    height: 3px;
    background: var(--c, var(--dsj-primary));
    opacity: 0.85;
  }
  &:hover,
  &:focus-visible {
    transform: translateY(-2px);
    box-shadow: 0 6px 20px rgba(16, 24, 40, 0.09);
    border-color: #dbe5ff;
  }
  &:focus-visible {
    box-shadow: 0 0 0 2px var(--dsj-primary), 0 6px 20px rgba(16, 24, 40, 0.09);
  }
  &.disabled {
    opacity: 0.55;
    cursor: not-allowed;
    &:hover {
      transform: none;
      box-shadow: var(--dsj-shadow);
    }
  }
  &.sorting {
    cursor: default;
  }
}
.app-head {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}
.app-icon {
  width: 38px;
  height: 38px;
  border-radius: 9px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 19px;
  flex-shrink: 0;
  & :deep(.el-icon) {
    font-size: 18px;
  }
  &.small {
    width: 32px;
    height: 32px;
    font-size: 16px;
  }
}
.app-title-wrap {
  flex: 1;
  min-width: 0;
}
.app-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--dsj-text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.app-mode {
  display: flex;
  gap: 6px;
  margin-top: 3px;
}
.mode-chip {
  font-size: 11px;
  color: var(--dsj-text-3);
  border: 1px solid var(--dsj-border);
  border-radius: 4px;
  padding: 0 4px;
  line-height: 16px;
  &.off {
    color: #b45309;
    border-color: #fde68a;
    background: #fffbeb;
  }
}
.app-menu {
  margin: -4px -6px 0 0;
}
.app-desc {
  font-size: 12px;
  color: var(--dsj-text-2);
  line-height: 1.55;
  flex: 1;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.app-foot {
  border-top: 1px dashed #eef1f6;
  padding-top: 8px;
}
.app-url {
  font-size: 11px;
  color: var(--dsj-text-3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  display: block;
}
.sort-tools {
  position: absolute;
  top: 8px;
  right: 8px;
  display: flex;
  gap: 2px;
  z-index: 2;
  background: #fff;
  border-radius: 6px;
  box-shadow: 0 1px 4px rgba(16, 24, 40, 0.12);
}

.state-box {
  padding: 56px 16px;
  background: #fff;
  border-radius: 8px;
  box-shadow: var(--dsj-shadow);
}

/* 骨架 */
.skeleton {
  cursor: default;
  gap: 12px;
  &:hover {
    transform: none;
    box-shadow: var(--dsj-shadow);
  }
}
.sk-icon {
  width: 38px;
  height: 38px;
  border-radius: 9px;
  background: #eef2f8;
}
.sk-line {
  height: 10px;
  border-radius: 5px;
  background: linear-gradient(90deg, #f1f4f9 25%, #e7ecf4 37%, #f1f4f9 63%);
  background-size: 400% 100%;
  animation: sk 1.3s ease infinite;
  &.w60 { width: 60%; }
  &.w90 { width: 90%; }
}
@keyframes sk {
  0% { background-position: 100% 50%; }
  100% { background-position: 0 50%; }
}

.form-help {
  font-size: 11px;
  color: var(--dsj-text-3);
  line-height: 1.5;
  margin-top: 2px;
  width: 100%;
}
.icon-preview {
  margin-left: 10px;
}
</style>
