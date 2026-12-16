<!--
  AI 评审「问题描述」（docs/19 §3.7.1）—— 澄清式反问

  设计要点（与后端 problem_review.py 一一对应）：
  - **可选、不改变流程**：评审只服务于「把问题描述补充清楚」，不推进状态机、不触发通知；
  - **AI 判定清晰即完成**：不阻塞任何其他操作，结束时只给「已澄清」徽标；
  - **仅「一键并入」写问题描述**：问答过程只落会话，点按钮才调 `/apply` 落库；
  - **没有 AI 就不提供**：入口由后端 `review.can_review` 判定，AI 不可用时弹窗只给提示、不编造问题。
-->
<template>
  <el-dialog
    :model-value="modelValue"
    :title="headerTitle"
    width="560px"
    top="6vh"
    class="problem-review"
    destroy-on-close
    :close-on-click-modal="false"
    :before-close="beforeClose"
    @update:model-value="onVisibleUpdate"
    @closed="onClosed"
  >
    <!-- 加载首轮问题 -->
    <div v-if="loading" class="state">
      <el-skeleton :rows="4" animated />
      <div class="hint text-3">AI 正在阅读问题描述，准备需要澄清的问题…</div>
    </div>

    <!-- AI 不可用 / 出错 -->
    <div v-else-if="errorMsg" class="state">
      <EmptyState description="AI 评审暂不可用" :image-size="56">
        <p class="err-text">{{ errorMsg }}</p>
        <el-button size="small" @click="close">知道了</el-button>
      </EmptyState>
    </div>

    <!-- 已澄清：展示摘要 + 建议的新描述 -->
    <template v-else-if="session && session.status === 'done'">
      <el-result icon="success" title="信息已足够" :sub-title="doneSubtitle">
        <template #extra>
          <p class="summary-label">澄清摘要</p>
          <div class="summary">{{ session.summary || '（AI 未给出摘要）' }}</div>
          <p class="summary-label">并入后的问题描述（预览）</p>
          <pre class="merged">{{ session.merged_text || '（空）' }}</pre>
        </template>
      </el-result>
    </template>

    <!-- 问答中 -->
    <template v-else-if="session && session.status === 'active'">
      <div class="turn-bar">
        <span class="turn">第 {{ session.turn }} / {{ session.max_turns }} 轮</span>
        <span class="text-3" style="font-size: 12px">回答越具体，问题描述越少来回沟通</span>
      </div>

      <div class="q-list">
        <div v-for="(q, idx) in session.questions" :key="q.id" class="q-item">
          <div class="q-text">
            <span class="q-no">{{ idx + 1 }}</span>
            <span>{{ q.text }}</span>
          </div>
          <div v-if="q.why" class="q-why">{{ q.why }}</div>
          <el-radio-group v-if="q.options?.length" v-model="draft[q.id].choice" class="q-opts">
            <el-radio v-for="opt in q.options" :key="opt" :value="opt">{{ opt }}</el-radio>
          </el-radio-group>
          <el-input
            v-if="q.allow_text !== false"
            v-model="draft[q.id].text"
            type="textarea"
            :rows="2"
            :maxlength="2000"
            :placeholder="q.options?.length ? '补充说明（可选）' : '请填写回答'"
            @keydown.ctrl.enter="submitAnswer"
            @keydown.meta.enter="submitAnswer"
          />
        </div>
      </div>

      <div class="history">
        <div class="history-head" @click="historyOpen = !historyOpen">
          <span>前面的问答（{{ answeredCount }} 条）</span>
          <el-icon><component :is="historyOpen ? ArrowUp : ArrowDown" /></el-icon>
        </div>
        <div v-if="historyOpen" class="history-body">
          <div v-for="t in historyTurns" :key="t.turn" class="h-turn">
            <div v-for="q in t.questions || []" :key="q.id" class="h-line">
              <span class="h-q">问：{{ q.text }}</span>
              <span class="h-a">答：{{ answerText(t, q.id) || '未回答' }}</span>
            </div>
          </div>
          <div v-if="!historyTurns.length" class="text-3" style="font-size: 12px">暂无</div>
        </div>
      </div>
    </template>

    <template #footer>
      <el-button v-if="session && session.status !== 'done'" text :loading="canceling" @click="doCancel">结束评审</el-button>
      <template v-if="session && session.status === 'done'">
        <el-button :loading="canceling" @click="doCancel">结束评审</el-button>
        <el-button type="primary" :loading="applying" @click="doApply">一键并入问题描述</el-button>
      </template>
      <el-button v-else-if="session && session.status === 'active'" type="primary" :loading="submitting" @click="submitAnswer">
        提交回答
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowUp } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'
import { del, errorMessage, post } from '@/api/http'
import EmptyState from '@/components/common/EmptyState.vue'
import { useUnsavedGuard } from '@/utils/unsavedGuard'

interface ReviewQuestion {
  id: string
  text: string
  why?: string
  options?: string[]
  allow_text?: boolean
}

interface ReviewTurn {
  turn: number
  questions: ReviewQuestion[]
  answers?: Record<string, { choices?: string[]; text?: string }>
}

interface ReviewSession {
  session_id: number
  status: 'active' | 'done' | 'applied' | 'canceled'
  turn: number
  max_turns: number
  questions?: ReviewQuestion[]
  turns?: ReviewTurn[]
  summary?: string
  merged_text?: string
  resumed?: boolean
}

const props = defineProps<{ modelValue: boolean; taskId: number }>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'applied'): void
}>()

const loading = ref(false)
const submitting = ref(false)
const applying = ref(false)
const canceling = ref(false)
const errorMsg = ref('')
const session = ref<ReviewSession | null>(null)
const historyOpen = ref(false)
/** 当前轮每题的草稿：单选 + 自由作答 */
const draft = reactive<Record<string, { choice: string; text: string }>>({})

/** 评审弹窗未保存保护：本轮已作答未提交时关闭需确认（与「新建运维任务」一致） */
const guard = useUnsavedGuard({
  label: 'AI 评审',
  snapshot: () => {
    const out: Record<string, { choice: string; text: string }> = {}
    for (const [k, v] of Object.entries(draft)) out[k] = { choice: v.choice, text: v.text }
    return out
  },
})

const headerTitle = computed(() => {
  if (session.value?.status === 'done') return 'AI 评审 · 已澄清'
  return 'AI 评审问题描述'
})

const doneSubtitle = computed(() => {
  const t = session.value?.turn || 1
  return `经过 ${t} 轮问答，AI 认为问题描述已足够清晰。确认后点「一键并入问题描述」写回任务。`
})

/** 已经答完的轮次（最后一轮是当前轮） */
const historyTurns = computed(() => (session.value?.turns || []).slice(0, -1))
const answeredCount = computed(() =>
  historyTurns.value.reduce((n, t) => n + Object.values(t.answers || {}).filter((a) => a?.choices?.length || a?.text).length, 0),
)

function answerText(turn: ReviewTurn, qid: string) {
  const a = turn.answers?.[qid]
  if (!a) return ''
  const parts = [...(a.choices || [])]
  if (a.text) parts.push(a.text)
  return parts.join('；')
}

function resetDraft() {
  Object.keys(draft).forEach((k) => delete draft[k])
  for (const q of session.value?.questions || []) {
    draft[q.id] = { choice: '', text: '' }
  }
}

/** 打开即开始（后端幂等：已有 active 会话直接恢复，不重复调 AI） */
watch(
  () => props.modelValue,
  async (open) => {
    if (!open) return
    await start()
  },
  { immediate: true },
)

async function start() {
  loading.value = true
  errorMsg.value = ''
  session.value = null
  try {
    // silent=true：本弹窗自己渲染错误卡片，避免再被全局拦截器弹一条同义 toast
    const res = await post<ReviewSession>(`/tasks/${props.taskId}/problem-ai/review/start`, {}, true)
    session.value = res
    resetDraft()
    void guard.markClean()
    if (res.resumed && res.status === 'active') ElMessage.info('已恢复上次未完成的评审')
  } catch (e) {
    const code = (e as any)?.response?.data?.code
    if (code === 'AI_UNAVAILABLE') {
      errorMsg.value = (e as any).response.data.message || 'AI 未启用或暂不可用，可在「系统管理 → AI 配置」中开启。'
    } else {
      errorMsg.value = errorMessage(e) || '发起评审失败，请稍后重试'
    }
  } finally {
    loading.value = false
  }
}

async function submitAnswer() {
  const s = session.value
  if (!s || !s.questions?.length) return
  const answers = s.questions
    .map((q) => ({ question_id: q.id, choices: draft[q.id]?.choice ? [draft[q.id].choice] : [], text: (draft[q.id]?.text || '').trim() }))
    .filter((a) => a.choices.length || a.text)
  if (!answers.length) {
    ElMessage.warning('请至少回答一个问题')
    return
  }
  submitting.value = true
  try {
    // 每题只能选一个（后端收 choices 数组，这里约定单选）
    const res = await post<ReviewSession>(`/tasks/${props.taskId}/problem-ai/review/answer`, { session_id: s.session_id, answers })
    session.value = res
    resetDraft()
    void guard.markClean()
    if (res.status === 'done') ElMessage.success('AI 认为信息已足够，可点「一键并入问题描述」')
  } catch {
    // http.ts 已 toast
  } finally {
    submitting.value = false
  }
}

async function doApply() {
  const s = session.value
  if (!s) return
  applying.value = true
  try {
    await post(`/tasks/${props.taskId}/problem-ai/review/apply`, { session_id: s.session_id })
    ElMessage.success('已并入问题描述')
    emit('applied')
    emit('update:modelValue', false)
  } catch {
    // http.ts 已 toast（如 REVIEW_ALREADY_APPLIED）
  } finally {
    applying.value = false
  }
}

async function doCancel() {
  const s = session.value
  if (!s) {
    close()
    return
  }
  // 结束评审会**丢弃**本轮问答成果（之后不能再并入），必须二次确认
  try {
    await ElMessageBox.confirm('结束评审将丢弃本次问答结果，之后不能并入问题描述。确定结束吗？', '结束评审', {
      type: 'warning',
      confirmButtonText: '结束评审',
      cancelButtonText: '继续评审',
    })
  } catch {
    return // 用户取消，保持弹窗
  }
  canceling.value = true
  try {
    await del(`/tasks/${props.taskId}/problem-ai/review/${s.session_id}`)
    // 已结束评审：程序化关闭，跳过未保存提示
    emit('update:modelValue', false)
  } catch {
    // http.ts 已 toast；**失败不关弹窗**，避免用户以为已结束
  } finally {
    canceling.value = false
  }
}

/** × / ESC / 遮罩 在 el-dialog 真正关闭前先确认；选「取消」时主弹窗保持打开（同 AddProgressDialog） */
async function beforeClose(done: () => void) {
  if (!(await guard.confirmClose())) return
  emit('update:modelValue', false)
  done()
}

/** 受控关闭：× / ESC / 「结束评审」/ 知道了 都先过未保存检查 */
async function onVisibleUpdate(v: boolean) {
  if (v) {
    emit('update:modelValue', true)
    return
  }
  // 程序化关闭 / 结束评审 / 并入问题描述后父组件已置 false；el-dialog afterLeave 还会回传一次
  // `update:modelValue(false)`，忽略它，否则提交完成后会误弹「放弃未保存内容」。
  if (!props.modelValue) return
  if (!(await guard.confirmClose())) return
  emit('update:modelValue', false)
}

function close() {
  void onVisibleUpdate(false)
}

function onClosed() {
  // 关闭即复位，下次打开重新 start（幂等）
  session.value = null
  errorMsg.value = ''
  resetDraft()
  void guard.markClean()
  historyOpen.value = false
}
</script>

<style scoped>
.state {
  padding: 4px 0;
}

.hint {
  margin-top: 10px;
  font-size: 12px;
}

.err-text {
  margin: 6px 0 12px;
  font-size: 13px;
  color: var(--el-text-color-regular, #606266);
  text-align: center;
}

.turn-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.turn {
  font-size: 12px;
  font-weight: 600;
  color: var(--el-color-primary, #2f6bff);
}

.q-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: 46vh;
  overflow-y: auto;
  padding-right: 4px;
}

.q-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 6px;
  background: var(--el-fill-color-lighter, #fafafa);
}

.q-text {
  display: flex;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.5;
  color: var(--el-text-color-primary, #303133);
}

.q-no {
  flex: 0 0 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--el-color-primary, #2f6bff);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  line-height: 18px;
  text-align: center;
}

.q-why {
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
}

.q-opts {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.q-opts :deep(.el-radio) {
  height: 24px;
  margin-right: 0;
}

.history {
  margin-top: 12px;
  border-top: 1px dashed var(--el-border-color-lighter, #ebeef5);
  padding-top: 8px;
}

.history-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
  cursor: pointer;
  user-select: none;
}

.history-body {
  margin-top: 6px;
  max-height: 28vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.h-turn {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.h-q,
.h-a {
  font-size: 12px;
  line-height: 1.5;
  word-break: break-word;
}

.h-q {
  color: var(--el-text-color-regular, #606266);
}

.h-a {
  color: var(--el-text-color-secondary, #909399);
  padding-left: 14px;
}

.summary-label {
  margin: 12px 0 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-regular, #606266);
  text-align: left;
}

.summary {
  font-size: 13px;
  line-height: 1.7;
  text-align: left;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--el-color-success-light-9, #f0f9eb);
  color: var(--el-text-color-primary, #303133);
}

.merged {
  margin: 0;
  max-height: 26vh;
  overflow: auto;
  text-align: left;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 12px;
  line-height: 1.7;
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  background: var(--el-fill-color-lighter, #fafafa);
  color: var(--el-text-color-primary, #303133);
}

.text-3 {
  color: var(--el-text-color-secondary, #909399);
}
</style>
