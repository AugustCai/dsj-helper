<template>
  <div class="diff-view">
    <div class="diff-head">
      <div class="text-3 mono">
        <slot name="meta">
          <span v-if="log">{{ log.user_name }} · {{ fmtTimeSec(log.created_at) }}</span>
        </slot>
      </div>
      <div class="spacer" />
      <el-radio-group v-model="viewMode" size="small">
        <el-radio-button value="unified">行内</el-radio-button>
        <el-radio-button value="split">并排</el-radio-button>
      </el-radio-group>
    </div>

    <div v-if="loading" class="diff-body"><el-skeleton :rows="8" animated /></div>

    <div v-else-if="viewMode === 'unified'" class="diff-body">
      <table class="diff-table">
        <tbody>
          <tr
            v-for="(line, i) in unifiedLines"
            :key="i"
            :class="lineClass(line)"
          >
            <td class="ln old">{{ line.oldNo ?? '' }}</td>
            <td class="ln new">{{ line.newNo ?? '' }}</td>
            <td class="sign">{{ line.sign }}</td>
            <td class="code">{{ line.text }}</td>
          </tr>
          <tr v-if="!unifiedLines.length"><td colspan="4" class="text-3 empty-diff">内容无变化</td></tr>
        </tbody>
      </table>
    </div>

    <div v-else class="diff-body">
      <table class="diff-table split">
        <thead>
          <tr>
            <th colspan="2">旧内容</th>
            <th colspan="2">新内容</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(pair, i) in splitRows" :key="i">
            <td class="ln">{{ pair.leftNo ?? '' }}</td>
            <td class="code" :class="pair.leftType">{{ pair.left ?? '' }}</td>
            <td class="ln">{{ pair.rightNo ?? '' }}</td>
            <td class="code" :class="pair.rightType">{{ pair.right ?? '' }}</td>
          </tr>
          <tr v-if="!splitRows.length"><td colspan="4" class="text-3 empty-diff">内容无变化</td></tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { fmtTimeSec } from '@/utils/format'

/**
 * 统一 diff 查看器（行内 / 并排）。
 * 数据来源：GET /tasks/{id}/edit-logs/{log_id}/diff → { diff_text | old_text/new_text }
 * - 有 unified diff 文本 → 行内视图直接展示；并排视图尝试解析 hunk 还原；
 * - 只有新旧全文 → 前端做 LCS 行 diff（内容量小，性能足够）。
 */
const props = withDefaults(
  defineProps<{
    diffText?: string | null
    oldText?: string | null
    newText?: string | null
    log?: any
    loading?: boolean
  }>(),
  { diffText: '', oldText: null, newText: null, log: null, loading: false },
)

const viewMode = ref<'unified' | 'split'>('unified')

interface UnifiedLine {
  oldNo?: number
  newNo?: number
  sign: '+' | '-' | ' ' | '@' | ''
  text: string
}

function parseUnified(diff: string): UnifiedLine[] {
  const out: UnifiedLine[] = []
  if (!diff) return out
  let oldNo = 0
  let newNo = 0
  for (const raw of diff.split('\n')) {
    if (/^(---|\+\+\+)\s/.test(raw)) continue
    const hunk = raw.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/)
    if (hunk) {
      oldNo = Number(hunk[1])
      newNo = Number(hunk[2])
      out.push({ sign: '@', text: raw })
      continue
    }
    const c = raw[0]
    if (c === '+') out.push({ sign: '+', newNo: newNo++, text: raw.slice(1) })
    else if (c === '-') out.push({ sign: '-', oldNo: oldNo++, text: raw.slice(1) })
    else if (c === ' ' || raw === '') out.push({ sign: ' ', oldNo: oldNo++, newNo: newNo++, text: raw.slice(1) })
    else out.push({ sign: '', text: raw })
  }
  return out
}

/** LCS 行 diff（只有新旧全文时使用） */
function lcsDiff(oldStr: string, newStr: string): UnifiedLine[] {
  const a = (oldStr || '').split('\n')
  const b = (newStr || '').split('\n')
  const n = a.length
  const m = b.length
  // 大文本降级：超过 800 行直接用"全删+全增"，避免 O(n*m) 卡顿
  if (n * m > 640000) {
    return [
      ...a.map((t, i) => ({ sign: '-' as const, oldNo: i + 1, text: t })),
      ...b.map((t, i) => ({ sign: '+' as const, newNo: i + 1, text: t })),
    ]
  }
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }
  const out: UnifiedLine[] = []
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      out.push({ sign: ' ', oldNo: ++i, newNo: ++j, text: a[i - 1] })
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      out.push({ sign: '-', oldNo: ++i, text: a[i - 1] })
    } else {
      out.push({ sign: '+', newNo: ++j, text: b[j - 1] })
    }
  }
  while (i < n) out.push({ sign: '-', oldNo: ++i, text: a[i - 1] })
  while (j < m) out.push({ sign: '+', newNo: ++j, text: b[j - 1] })
  return out
}

const unifiedLines = computed<UnifiedLine[]>(() => {
  if (props.diffText) return parseUnified(props.diffText)
  if (props.oldText !== null || props.newText !== null) return lcsDiff(props.oldText || '', props.newText || '')
  return []
})

/** unified → 并排：连续的 -/+ 配对成左右行 */
const splitRows = computed(() => {
  const lines = unifiedLines.value
  const rows: { leftNo?: number; left?: string; leftType: string; rightNo?: number; right?: string; rightType: string }[] = []
  const pendingDel: UnifiedLine[] = []
  const pendingAdd: UnifiedLine[] = []
  const flush = () => {
    const n = Math.max(pendingDel.length, pendingAdd.length)
    for (let k = 0; k < n; k++) {
      const l = pendingDel[k]
      const r = pendingAdd[k]
      rows.push({
        leftNo: l?.oldNo,
        left: l?.text,
        leftType: l ? 'del' : 'filler',
        rightNo: r?.newNo,
        right: r?.text,
        rightType: r ? 'add' : 'filler',
      })
    }
    pendingDel.length = 0
    pendingAdd.length = 0
  }
  for (const line of lines) {
    if (line.sign === '-') pendingDel.push(line)
    else if (line.sign === '+') pendingAdd.push(line)
    else {
      flush()
      rows.push({ leftNo: line.oldNo, left: line.text, leftType: '', rightNo: line.newNo, right: line.text, rightType: '' })
    }
  }
  flush()
  return rows
})

function lineClass(line: UnifiedLine) {
  return line.sign === '+' ? 'add' : line.sign === '-' ? 'del' : line.sign === '@' ? 'hunk' : ''
}

watch(
  () => [props.diffText, props.oldText, props.newText],
  () => {
    viewMode.value = 'unified'
  },
)
</script>

<style scoped lang="scss">
.diff-view { display: flex; flex-direction: column; min-height: 0; }
.diff-head { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.spacer { flex: 1; }
.diff-body {
  max-height: 58vh;
  overflow: auto;
  border: 1px solid var(--dsj-border);
  border-radius: 6px;
  background: #fff;
}
.diff-table {
  width: 100%;
  border-collapse: collapse;
  font-family: 'SFMono-Regular', Consolas, Menlo, monospace;
  font-size: 12px;
  line-height: 1.55;
  th {
    position: sticky;
    top: 0;
    background: #fafbfc;
    font-family: inherit;
    font-weight: 600;
    text-align: left;
    padding: 4px 8px;
    border-bottom: 1px solid var(--dsj-border);
    color: var(--dsj-text-2);
  }
  td { padding: 0 8px; vertical-align: top; white-space: pre-wrap; word-break: break-all; }
  td.ln { width: 44px; min-width: 44px; text-align: right; color: #b9bfc9; user-select: none; background: #fafbfc; }
  td.sign { width: 16px; text-align: center; color: var(--dsj-text-3); }
  tr.add td { background: #e8f8ee; }
  tr.add td.sign { color: var(--dsj-success); }
  tr.del td { background: #fdecec; }
  tr.del td.sign { color: var(--dsj-danger); }
  tr.hunk td { background: #eef2ff; color: var(--dsj-text-3); }
  .code.add { background: #e8f8ee; }
  .code.del { background: #fdecec; }
  .code.filler { background: #f6f7f9; }
  .empty-diff { padding: 20px; text-align: center; font-family: inherit; }
}
</style>
