<template>
  <!--
    提出人选择器（第 11 轮）：**可下拉选历史填过的反馈人，也可以直接手输新名字。**

    用户需求原话：「任务的提出人优化，加载之前任务填过的反馈人，可以选可以填」。

    为什么不用 `el-select` 的 `allow-create`：
    `el-select` 的 filterable + allow-create 在「手输了文字却没回车」时会**把输入框清空**
    （value 仍是旧字符串），用户以为自己填的被吞了。这里自己包一层：
    - 「输入框」是普通 `el-input`，写什么就是什么（`v-model` 直接同步），永远不丢字；
    - 右侧独立「历史」下拉按钮，点开是之前填过的名字，选中即写回输入框，
      并把该名字**最近一次**的所属/联系方式一起带出来（emit `pick`）。
  -->
  <div class="reporter-picker" :class="{ 'is-invalid': invalid }">
    <el-input
      :model-value="modelValue"
      :placeholder="placeholder"
      :maxlength="64"
      :disabled="disabled"
      clearable
      class="rp-input"
      @input="onInput"
      @focus="ensureLoaded"
      @blur="onBlur"
    >
      <template #append>
        <el-button class="rp-hist-btn" :disabled="disabled" @click="toggle" :title="historyTitle">
          <el-icon><Clock /></el-icon>
          <span>历史</span>
          <span v-if="items.length" class="rp-count">{{ items.length }}</span>
        </el-button>
      </template>
    </el-input>
    <el-popover
      v-model:visible="visible"
      :width="360"
      placement="bottom-end"
      trigger="click"
      popper-class="rp-popper"
      @show="ensureLoaded"
    >
      <template #reference>
        <span class="rp-anchor" />
      </template>
      <div class="rp-pop">
        <div class="rp-head">
          <span class="bold">此前填过的提出人</span>
          <el-button v-if="canSeeAll && scope === 'mine' && items.length > 0" size="small" text type="primary" @click="switchScope('all')">
            看全员历史
          </el-button>
          <el-button v-else-if="scope === 'all'" size="small" text type="primary" @click="switchScope('mine')">
            只看我建过的
          </el-button>
        </div>
        <el-input
          v-model="keyword"
          size="small"
          clearable
          placeholder="搜索姓名 / 所属 / 联系方式"
          :prefix-icon="Search"
          class="rp-search"
          @input="onSearchInput"
        />
        <div v-loading="loading" class="rp-list">
          <template v-if="items.length">
            <div
              v-for="it in items"
              :key="it.name"
              class="rp-item"
              :class="{ active: it.name === modelValue }"
              @mousedown.prevent="pick(it)"
            >
              <div class="rp-main">
                <span class="rp-name">{{ it.name }}</span>
                <span v-if="it.org" class="rp-org">· {{ it.org }}</span>
              </div>
              <div class="rp-meta">
                <span v-if="it.contact" class="rp-contact">{{ it.contact }}</span>
                <span v-if="it.times" class="rp-times">用过 {{ it.times }} 次</span>
                <span v-if="it.last_used_at" class="text-3">{{ fromNow(it.last_used_at) }}</span>
              </div>
            </div>
          </template>
          <div v-else-if="!loading" class="rp-empty">
            <span v-if="keyword">没有匹配的历史提出人</span>
            <span v-else>还没有历史记录 —— 直接在上方输入姓名即可，下次会出现在这里</span>
          </div>
        </div>
        <div class="rp-foot text-3 text-12">
          反馈人可以是系统外人员（业务方 / 供应商），新名字直接输入就行，无需在这里选
        </div>
      </div>
    </el-popover>
    <!-- 选中历史名字后带出的补充信息：允许现场改，随提交一起写进任务 -->
    <div v-if="picked && (org != null || contact != null)" class="rp-extra">
      <div class="rp-extra-item">
        <span class="rp-extra-label">所属</span>
        <el-input
          :model-value="org || ''"
          size="small"
          maxlength="128"
          placeholder="如：交易组（可选）"
          @update:model-value="(v: string) => emit('update:org', v)"
        />
      </div>
      <div class="rp-extra-item">
        <span class="rp-extra-label">联系方式</span>
        <el-input
          :model-value="contact || ''"
          size="small"
          maxlength="128"
          placeholder="电话 / 企微（可选）"
          @update:model-value="(v: string) => emit('update:contact', v)"
        />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Clock, Search } from '@element-plus/icons-vue'
import { computed, onMounted, ref } from 'vue'

import { fetchReporterCandidates, type ReporterCandidate } from '@/api/reporter'
import { fromNow } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    modelValue?: string
    /** 选中历史名字时带出的所属（父组件持有，可直接编辑） */
    org?: string | null
    /** 选中历史名字时带出的联系方式 */
    contact?: string | null
    placeholder?: string
    disabled?: boolean
    /** 是否允许切到「全员历史」（data_scope 为组内/全部时才有意义） */
    canSeeAll?: boolean
    /** 校验失败态（红框；不在这里做 rules，交给父级 el-form） */
    invalid?: boolean
  }>(),
  {
    modelValue: '',
    org: null,
    contact: null,
    placeholder: '选择此前填过的提出人，或直接输入姓名',
    disabled: false,
    canSeeAll: false,
    invalid: false,
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', v: string): void
  (e: 'update:org', v: string): void
  (e: 'update:contact', v: string): void
  (e: 'pick', v: ReporterCandidate): void
  (e: 'blur'): void
}>()

const visible = ref(false)
const loading = ref(false)
const loaded = ref(false)
const keyword = ref('')
const scope = ref<'mine' | 'all'>('mine')
const items = ref<ReporterCandidate[]>([])
/** 用户是否从历史里点选过（点过后才展示 所属/联系方式 两个补充框） */
const picked = ref(false)

const historyTitle = computed(() => (items.value.length ? `历史提出人（${items.value.length}）` : '历史提出人'))

async function load() {
  loading.value = true
  try {
    items.value = await fetchReporterCandidates({
      keyword: keyword.value.trim() || undefined,
      scope: scope.value,
      limit: 50,
    })
    loaded.value = true
  } finally {
    loading.value = false
  }
}

function ensureLoaded() {
  if (!loaded.value && !loading.value) void load()
}

let searchTimer: ReturnType<typeof setTimeout> | null = null
function onSearchInput() {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => void load(), 250)
}

function toggle() {
  visible.value = !visible.value
}

function switchScope(next: 'mine' | 'all') {
  scope.value = next
  loaded.value = false
  void load()
}

function onInput(v: string) {  emit('update:modelValue', v ?? '')
  // 手改名字后不再把上次选中的所属/联系方式当成"这个人"的
  if (picked.value) picked.value = false
}

function pick(it: ReporterCandidate) {
  emit('update:modelValue', it.name)
  emit('update:org', it.org || '')
  emit('update:contact', it.contact || '')
  emit('pick', it)
  picked.value = true
  visible.value = false
}

function onBlur() {
  emit('blur')
}

onMounted(() => {
  // 建单弹窗一打开就预热：用户点「历史」时不用等
  void load()
})
</script>

<style scoped lang="scss">
.reporter-picker {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
  &.is-invalid :deep(.el-input__wrapper) { box-shadow: 0 0 0 1px var(--el-color-danger) inset; }
}
.rp-input { width: 100%; }
.rp-hist-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  .rp-count {
    min-width: 16px;
    height: 16px;
    padding: 0 4px;
    border-radius: 8px;
    background: var(--dsj-primary-soft, #eef2ff);
    color: var(--dsj-primary, #2f6bff);
    font-size: 11px;
    line-height: 16px;
    text-align: center;
  }
}
/* 下拉按钮本身是 append，弹层锚点放在它旁边（零尺寸，不占位） */
.rp-anchor { position: absolute; right: 60px; bottom: 0; width: 1px; height: 1px; }
.rp-extra {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  .rp-extra-item { display: flex; align-items: center; gap: 6px; flex: 1; min-width: 180px; }
  .rp-extra-label { font-size: 12px; color: var(--dsj-text-3); white-space: nowrap; }
}
</style>

<style lang="scss">
/* 弹层内容不在 scoped 作用域内，单独写全局（前缀 rp- 避免污染） */
.rp-popper .rp-pop { display: flex; flex-direction: column; gap: 8px; }
.rp-popper .rp-head { display: flex; align-items: center; justify-content: space-between; font-size: 13px; }
.rp-popper .rp-search { width: 100%; }
.rp-popper .rp-list { max-height: 300px; overflow: auto; min-height: 60px; }
.rp-popper .rp-item {
  padding: 6px 8px;
  border-radius: 6px;
  cursor: pointer;
  &:hover { background: #f5f7fa; }
  &.active { background: #eef2ff; }
  + .rp-item { margin-top: 2px; }
  .rp-main { display: flex; align-items: baseline; gap: 4px; font-size: 13px; }
  .rp-name { font-weight: 500; color: #1f2329; }
  .rp-org { color: #6b7280; font-size: 12px; }
  .rp-meta {
    display: flex;
    gap: 8px;
    font-size: 12px;
    color: #9ca3af;
    margin-top: 2px;
    .rp-times { color: #6b7280; }
  }
}
.rp-popper .rp-empty { padding: 14px 8px; font-size: 12px; color: #9ca3af; text-align: center; line-height: 18px; }
.rp-popper .rp-foot { padding-top: 6px; border-top: 1px solid #f0f2f5; line-height: 16px; }
</style>
