<template>
  <!--
    批次进度条（docs/27 §7.5）
    - 无进行中批次时**整块不渲染**（`v-if` 在外层），避免占位把下面的卡片推下去（F2/F5）
    - 数据全部来自 `GET /reports/jobs?status=active`，不做前端插值计算
  -->
  <div v-if="job" class="card job-progress">
    <div class="jp-head">
      <div class="jp-title">
        <el-icon class="jp-icon" :class="{ spin: running }"><Loading /></el-icon>
        <span>{{ running ? '周报生成中' : '等待生成' }}</span>
        <el-tag size="small" effect="plain" type="info">{{ triggerLabel }}</el-tag>
        <span class="text-3 jp-period">{{ periodLabel }}</span>
      </div>
      <div class="jp-actions">
        <span class="jp-count">
          <b class="num">{{ job.succeeded }}</b> 成功
          <template v-if="job.failed"> · <b class="num danger">{{ job.failed }}</b> 失败</template>
          <template v-if="job.skipped"> · <b class="num">{{ job.skipped }}</b> 跳过</template>
          <span class="text-3"> / 共 {{ job.total }} 份</span>
        </span>
        <el-button v-if="job.failed" size="small" type="warning" plain :loading="retrying" @click="onRetry">
          重试失败项
        </el-button>
        <el-button size="small" link type="primary" @click="openDetail">明细</el-button>
      </div>
    </div>
    <el-progress
      :percentage="job.percent"
      :status="job.failed && job.percent >= 100 ? 'warning' : undefined"
      :stroke-width="8"
      :show-text="false"
    />
    <div v-if="job.failed" class="jp-fail text-3">失败项可在「明细」里查看原因并单独重试。</div>
  </div>
</template>

<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'

import { fetchJob, retryJobFailed, type ReportJob } from '@/api/report'

const props = defineProps<{ job: ReportJob | null }>()
const emit = defineEmits<{ (e: 'open', jobId: number): void; (e: 'retried'): void }>()

const retrying = ref(false)

const running = computed(() => props.job?.status === 'running')
const triggerLabel = computed(() => {
  const t = props.job?.trigger
  return t === 'cron' ? '系统自动' : t === 'cli' ? '命令行' : '手动'
})
const periodLabel = computed(() => {
  const j = props.job
  if (!j?.period_start) return ''
  return `${fmt(j.period_start)} ~ ${fmt(j.period_end)}`
})

function fmt(d?: string | null) {
  return d ? String(d).slice(5) : '-'
}

function openDetail() {
  if (props.job) emit('open', props.job.id)
}

async function onRetry() {
  if (!props.job) return
  retrying.value = true
  try {
    const res = await retryJobFailed(props.job.id)
    ElMessage.success(`已重新排队 ${res.requeued} 份`)
    emit('retried')
  } catch {
    /* 拦截器已提示 */
  } finally {
    retrying.value = false
  }
}

/** 供父组件打开明细用 */
async function loadDetail(): Promise<ReportJob | null> {
  if (!props.job) return null
  return fetchJob(props.job.id)
}

defineExpose({ loadDetail })
</script>

<style scoped lang="scss">
.job-progress {
  margin-bottom: 12px;
  padding: 12px 16px;
}
.jp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.jp-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 500;
}
.jp-icon {
  color: var(--el-color-primary);
}
.jp-icon.spin {
  animation: jp-rotate 1.4s linear infinite;
}
@keyframes jp-rotate {
  to {
    transform: rotate(360deg);
  }
}
.jp-period {
  font-size: 12px;
  font-weight: 400;
}
.jp-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}
.jp-count .danger {
  color: var(--el-color-danger);
}
.jp-fail {
  margin-top: 6px;
  font-size: 12px;
}
</style>
