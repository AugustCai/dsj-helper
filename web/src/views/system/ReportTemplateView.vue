<template>
  <PageContainer title="周报模板" sub="维护周报的正文格式、AI 提示词与自动生成时间（保存后下一次生成即生效）">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
      <el-button :icon="View" @click="doPreview">试渲染</el-button>
      <el-button type="warning" plain @click="doReset">恢复出厂默认</el-button>
      <el-button type="primary" :loading="saving" @click="doSave">保存</el-button>
    </template>

    <el-skeleton v-if="loading && !tpl" :rows="12" animated />
    <div v-else-if="tpl" class="tpl-layout">
      <!-- 左：编辑区 -->
      <div class="card tpl-editor">
        <el-tabs v-model="tab">
          <!-- 正文模板 -->
          <el-tab-pane label="正文模板" name="body">
            <div class="panel-tip text-3">
              用 <code v-text="'{{变量}}'"></code> 占位；<code>## *标题</code> 表示**必填章节**。
              下方「插入变量」可直接点，避免手打出错。
            </div>

            <!-- 章节结构一览（F1：让人看得懂每一节由谁填） -->
            <div class="sections">
              <div v-for="s in sections" :key="s.key" class="sec-card">
                <div class="sec-title">
                  {{ s.title }}
                  <span v-if="s.required" class="req">*</span>
                </div>
                <el-tag size="small" :type="sourceMeta(s.source).type as any" effect="plain">
                  {{ sourceMeta(s.source).label }}
                </el-tag>
              </div>
              <div v-if="!sections.length" class="text-3">还没有识别到章节（用 <code>## 标题</code> 定义）</div>
            </div>

            <div class="var-bar">
              <span class="text-3">插入变量：</span>
              <el-select v-model="insertVar" placeholder="选择变量" size="small" style="width: 240px" @change="onInsertVar">
                <el-option v-for="v in tpl.available_variables" :key="v.name" :label="`${v.name} · ${v.label}`" :value="v.name" />
              </el-select>
              <span class="text-3">（点击后插入到光标处）</span>
            </div>

            <MarkdownEditor ref="editorRef" v-model="form.body_md" height="420px" placeholder="周报正文模板…" />
            <div class="counter text-3">{{ form.body_md.length }} / 20000 字符</div>
          </el-tab-pane>

          <!-- AI 提示词 -->
          <el-tab-pane label="AI 提示词" name="prompt">
            <div class="panel-tip text-3">
              AI **只写「本周工作总结」这一段**，其余章节由系统渲染或本人填写；
              所以提示词里不要让它"写整篇周报"。
            </div>
            <el-form label-width="110px">
              <el-form-item label="启用 AI 撰写">
                <el-switch v-model="form.ai_enabled" />
                <span class="text-3" style="margin-left: 8px; font-size: 12px">
                  关闭后「本周工作总结」留占位句，由本人填写
                </span>
              </el-form-item>
              <el-form-item label="系统提示词">
                <el-input v-model="form.prompt_system" type="textarea" :rows="6" placeholder="给 AI 的角色与写作要求…" />
              </el-form-item>
              <el-form-item label="用户提示词">
                <el-input v-model="form.prompt_user" type="textarea" :rows="6" placeholder="事实数据与具体要求…" />
              </el-form-item>
              <el-form-item label="温度">
                <el-input-number v-model="form.ai_temperature" :min="0" :max="2" :step="0.1" :precision="2" />
                <span class="term-hint text-3">
                  留空 = 沿用「AI 配置」里的全局温度。越低越稳定，周报这类脚本化正文建议 0.3。
                </span>
              </el-form-item>
              <el-form-item label="最大输出长度">
                <el-input-number v-model="form.ai_max_tokens" :min="1" :max="262144" :step="256" />
                <span class="term-hint text-3">留空 = 沿用全局配置</span>
              </el-form-item>
            </el-form>
          </el-tab-pane>

          <!-- 生成设置（生成时间可配） -->
          <el-tab-pane label="生成设置" name="schedule">
            <el-form label-width="130px">
              <el-form-item label="自动生成时间">
                <el-select v-model="cfg.dow" style="width: 120px" @change="refreshPreview">
                  <el-option v-for="d in DOW_OPTIONS" :key="d.value" :label="`每${d.label}`" :value="d.value" />
                </el-select>
                <el-time-select
                  v-model="cfg.time"
                  start="00:00"
                  step="00:30"
                  end="23:30"
                  placeholder="选择时刻"
                  style="width: 130px; margin-left: 8px"
                  @change="refreshPreview"
                />
                <span class="term-hint text-3">北京时间；保存后**下一次调度即生效**，不用重启后台</span>
              </el-form-item>
              <el-form-item label="落后补跑窗口">
                <el-input-number v-model="cfg.catchup_days" :min="0" :max="7" @change="refreshPreview" />
                <span class="text-3" style="margin-left: 6px">天</span>
                <div class="term-hint text-3">
                  后台在触发时刻没运行（停机/重启）时，恢复后仍在这个天数内就补生成；0 = 只在当天。超过就跳过，可用命令行补。
                </div>
              </el-form-item>
              <el-form-item label="无任务也生成">
                <el-switch v-model="cfg.empty_report" />
                <span class="term-hint text-3">关闭时，本周没有任何任务的运维人员不生成周报（避免一堆空报告）</span>
              </el-form-item>
              <el-form-item label="生成后通知本人">
                <el-switch v-model="cfg.notify_self" />
                <span class="term-hint text-3">开启后每人每份都发一条站内信，人多的团队会比较吵</span>
              </el-form-item>
              <el-form-item label="必填章节强制">
                <el-switch v-model="cfg.require_star_sections" />
                <span class="term-hint text-3">
                  开启后带 * 的章节为空时**阻止保存**；关闭时只标黄「待补充」（推荐关闭）
                </span>
              </el-form-item>
            </el-form>

            <!-- 影响预览：改动时实时由后端算，不允许前端自己推 -->
            <div class="impact">
              <div class="impact-title">影响预览</div>
              <template v-if="preview">
                <div class="text-3">{{ preview.impact }}</div>
                <div class="impact-row">
                  <span class="text-3">下次生成：</span>
                  <b>{{ cfg.cron_label || '' }} · {{ preview.next_run_at_local }}</b>
                </div>
                <div class="impact-row">
                  <span class="text-3">将生成：</span>
                  <b>{{ preview.next_period.label }}（{{ preview.next_period.start }} ~ {{ preview.next_period.end }}）</b>
                  <el-tag size="small" type="success" effect="plain">本周</el-tag>
                </div>
                <el-alert
                  v-if="preview.week_completeness_warn"
                  type="warning"
                  :closable="false"
                  show-icon
                  style="margin-top: 8px"
                  title="周报统计「本周（周一~周日）」，把生成日设在周一~周四会漏掉当周剩余天数的工作，建议选周五~周日"
                />
              </template>
              <div v-else class="text-3">改动设置后这里会实时显示"下次什么时候生成、生成哪一周"。</div>
            </div>
          </el-tab-pane>

          <!-- 变量说明 -->
          <el-tab-pane label="变量说明" name="vars">
            <el-table :data="tpl.available_variables" size="small">
              <el-table-column prop="name" label="变量名" width="180">
                <template #default="{ row }"><code v-text="`{{${row.name}}}`"></code></template>
              </el-table-column>
              <el-table-column prop="label" label="含义" />
            </el-table>
          </el-tab-pane>

          <!-- 修改历史 -->
          <el-tab-pane label="修改历史" name="history">
            <el-table :data="history" size="small">
              <el-table-column label="时间" width="160">
                <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
              </el-table-column>
              <el-table-column prop="username" label="操作人" width="110" />
              <el-table-column label="动作" width="170">
                <template #default="{ row }">
                  {{ row.action === 'report.schedule.update' ? '修改生成设置' : '修改模板' }}
                </template>
              </el-table-column>
              <el-table-column label="版本" width="90">
                <template #default="{ row }">
                  <span v-if="row.after?.version">v{{ row.after.version }}</span>
                  <span v-else class="text-3">-</span>
                </template>
              </el-table-column>
            </el-table>
            <EmptyState v-if="!history.length" description="还没有修改记录" />
          </el-tab-pane>
        </el-tabs>
      </div>

      <!-- 右：预览 -->
      <div class="card tpl-preview">
        <div class="preview-head">
          <span>渲染预览</span>
          <span v-if="previewPeriod" class="text-3">{{ previewPeriod }}</span>
        </div>
        <el-scrollbar class="preview-body">
          <MarkdownView v-if="previewHtml" :content="previewHtml" />
          <EmptyState v-else description="点右上角「试渲染」查看真实数据渲染效果" />
        </el-scrollbar>
      </div>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { Refresh, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import {
  DOW_OPTIONS,
  fetchTemplate,
  fetchTemplateConfig,
  fetchTemplateHistory,
  previewTemplate,
  previewTemplateConfig,
  resetTemplate,
  updateTemplate,
  updateTemplateConfig,
  type ReportSection,
  type ReportTemplate,
  type ReportTemplateConfig,
  type SchedulePreview,
} from '@/api/report'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import MarkdownEditor from '@/components/markdown/MarkdownEditor.vue'
import MarkdownView from '@/components/markdown/MarkdownView.vue'
import { REPORT_SECTION_SOURCE } from '@/utils/constants'
import { fmtTime } from '@/utils/format'

/**
 * 周报模板维护（docs/27 §7.6）
 *
 * 两块**分开保存**（两个 PUT）：
 * - 正文 / 提示词 → `PUT /system/report-template`（version +1）
 * - 生成时间 / 开关 → `PUT /system/report-template/config`（不让改个时间就把模板版本+1）
 */
const loading = ref(false)
const saving = ref(false)
const tab = ref('body')
const tpl = ref<ReportTemplate | null>(null)
const history = ref<any[]>([])
const previewHtml = ref('')
const previewPeriod = ref('')
const insertVar = ref('')
const editorRef = ref<any>(null)

const form = reactive({
  body_md: '',
  prompt_system: '',
  prompt_user: '',
  ai_enabled: true,
  ai_temperature: null as number | null,
  ai_max_tokens: null as number | null,
})

const cfg = reactive<Partial<ReportTemplateConfig>>({
  dow: 6,
  time: '15:00',
  catchup_days: 2,
  empty_report: false,
  notify_self: false,
  require_star_sections: false,
  cron_label: '每周日 15:00',
})
const preview = ref<SchedulePreview | null>(null)

/** 章节结构：优先用后端解析结果，兜底用模板正文现场解析 */
const sections = ref<ReportSection[]>([])

function sourceMeta(source: string) {
  return REPORT_SECTION_SOURCE[source] || { label: source, type: 'info' }
}

async function loadAll() {
  loading.value = true
  try {
    const [t, c] = await Promise.all([fetchTemplate(), fetchTemplateConfig()])
    tpl.value = t
    form.body_md = t.body_md
    form.prompt_system = t.prompt_system
    form.prompt_user = t.prompt_user
    form.ai_enabled = t.ai_enabled
    form.ai_temperature = t.ai_temperature
    form.ai_max_tokens = t.ai_max_tokens
    sections.value = t.sections || []
    Object.assign(cfg, c)
    await refreshPreview()
    fetchTemplateHistory()
      .then((h) => (history.value = h.items || []))
      .catch(() => (history.value = []))
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

/** 生成设置的影响预览（**只算不存**，由后端算时间） */
async function refreshPreview() {
  try {
    preview.value = await previewTemplateConfig({
      dow: cfg.dow,
      time: cfg.time,
      catchup_days: cfg.catchup_days,
    })
    if (preview.value?.after?.cron_label) cfg.cron_label = preview.value.after.cron_label
  } catch {
    preview.value = null
  }
}

function onInsertVar(name: string) {
  if (!name) return
  const token = `{{${name}}}`
  const editor = editorRef.value?.$el?.querySelector?.('textarea') as HTMLTextAreaElement | undefined
  if (editor && typeof editor.selectionStart === 'number') {
    const start = editor.selectionStart
    const end = editor.selectionEnd
    form.body_md = form.body_md.slice(0, start) + token + form.body_md.slice(end)
  } else {
    form.body_md += token
  }
  insertVar.value = ''
}

async function doPreview() {
  try {
    const res = await previewTemplate({})
    previewHtml.value = res.rendered_md
    previewPeriod.value = `${res.period.label}（${res.period.start} ~ ${res.period.end}）`
    sections.value = res.sections || sections.value
    if (res.unknown_variables?.length) {
      ElMessage.warning(`渲染结果里还有未知变量：${res.unknown_variables.join('、')}`)
    } else {
      ElMessage.success('试渲染完成（AI 段用占位文本，不真的调用 AI）')
    }
  } catch {
    /* 拦截器已提示 */
  }
}

async function doSave() {
  saving.value = true
  try {
    const res = await updateTemplate({
      body_md: form.body_md,
      prompt_system: form.prompt_system,
      prompt_user: form.prompt_user,
      ai_enabled: form.ai_enabled,
      ai_temperature: form.ai_temperature,
      ai_max_tokens: form.ai_max_tokens,
    })
    tpl.value = res
    sections.value = res.sections || []
    // 生成设置单独保存
    const c = await updateTemplateConfig({
      dow: cfg.dow,
      time: cfg.time,
      catchup_days: cfg.catchup_days,
      empty_report: cfg.empty_report,
      notify_self: cfg.notify_self,
      require_star_sections: cfg.require_star_sections,
    })
    Object.assign(cfg, c)
    preview.value = await previewTemplateConfig({ dow: cfg.dow, time: cfg.time, catchup_days: cfg.catchup_days })
    // 保存成功必须**回显新的下次触发时间**（不能只弹"保存成功"）
    ElMessage.success(
      `已保存（模板 v${res.version}）。下次生成：${c.cron_label} · ${c.next_run_at_local}（${c.next_period.start} ~ ${c.next_period.end}）`,
    )
    if (res.warnings?.length) {
      ElMessage.warning(res.warnings.map((w) => w.message).join('；'))
    }
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    const errors = detail?.errors as { message: string }[] | undefined
    if (errors?.length) {
      ElMessage.error(errors.map((x) => x.message).join('；'))
    }
  } finally {
    saving.value = false
  }
}

async function doReset() {
  try {
    await ElMessageBox.confirm('恢复出厂默认模板？当前内容会被替换（版本号继续递增，可在修改历史里看到）。', '确认恢复', {
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    const res = await resetTemplate()
    tpl.value = res
    form.body_md = res.body_md
    form.prompt_system = res.prompt_system
    form.prompt_user = res.prompt_user
    form.ai_enabled = res.ai_enabled
    form.ai_temperature = res.ai_temperature
    form.ai_max_tokens = res.ai_max_tokens
    sections.value = res.sections || []
    ElMessage.success('已恢复出厂默认')
  } catch {
    /* 拦截器已提示 */
  }
}

onMounted(loadAll)
</script>

<style scoped lang="scss">
.tpl-layout {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}
.tpl-editor {
  flex: 1;
  min-width: 0;
}
.tpl-preview {
  width: 420px;
  flex: 0 0 420px;
  height: calc(100vh - 220px);
  display: flex;
  flex-direction: column;
}
.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 8px;
  margin-bottom: 8px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-weight: 600;
  font-size: 13px;
}
.preview-body {
  flex: 1;
  min-height: 0;
}
.panel-tip {
  font-size: 12px;
  margin-bottom: 10px;
}
.sections {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.sec-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  min-width: 130px;
}
.sec-title {
  font-size: 13px;
  font-weight: 500;
}
.req {
  color: var(--el-color-danger);
}
.var-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 12px;
  flex-wrap: wrap;
}
.counter {
  text-align: right;
  font-size: 12px;
  margin-top: 4px;
}
.term-hint {
  display: block;
  font-size: 12px;
  line-height: 1.5;
}
.impact {
  margin-top: 8px;
  padding: 12px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
}
.impact-title {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 8px;
}
.impact-row {
  margin-top: 6px;
  font-size: 13px;
}
</style>
