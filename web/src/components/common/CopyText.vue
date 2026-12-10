<template>
  <span class="copy-text" :class="{ mono, block }">
    <span class="txt" :title="display">{{ display }}</span>
    <el-icon v-if="copyable" class="cp" :class="{ ok: copied }" :title="copied ? '已复制' : '复制'" @click.stop="doCopy">
      <Select v-if="copied" />
      <CopyDocument v-else />
    </el-icon>
  </span>
</template>

<script setup lang="ts">
import { CopyDocument, Select } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'

import { copyText } from '@/utils/clipboard'

/** 表名/单号一键复制（docs/11 §5） */
const props = withDefaults(
  defineProps<{ text?: string | number | null; mono?: boolean; copyable?: boolean; block?: boolean }>(),
  { text: '', mono: false, copyable: true, block: false },
)

const display = computed(() => (props.text === null || props.text === undefined || props.text === '' ? '-' : String(props.text)))
const copied = ref(false)

async function doCopy() {
  const ok = await copyText(display.value)
  if (ok) {
    copied.value = true
    setTimeout(() => (copied.value = false), 1200)
  } else {
    ElMessage.warning('复制失败，请手动选择文本')
  }
}
</script>

<style scoped>
.copy-text { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; }
.txt { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cp { cursor: pointer; color: var(--dsj-text-3); font-size: 13px; flex-shrink: 0; }
.cp:hover { color: var(--dsj-primary); }
.cp.ok { color: var(--dsj-success); }
.block { width: 100%; }
</style>
