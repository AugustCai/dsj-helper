<template>
  <PageContainer title="系统偏好" sub="全局配置项，保存后立即生效" :embedded="embedded">
    <div class="card" style="max-width: 760px">
      <el-form :model="form" label-width="140px" v-loading="loading">
        <el-form-item label="系统名称">
          <el-input v-model="form.brand_name" placeholder="显示在登录页与侧边栏" />
        </el-form-item>
        <el-form-item label="Logo 地址">
          <el-input v-model="form.logo_url" placeholder="可填内网图片地址，留空使用默认" />
        </el-form-item>
        <el-form-item label="业务时区">
          <el-select v-model="form.timezone" style="width: 240px">
            <el-option label="Asia/Shanghai（北京时间）" value="Asia/Shanghai" />
            <el-option label="UTC" value="UTC" />
          </el-select>
          <div class="hint">影响"自然日"统计口径与巡检日聚合</div>
        </el-form-item>
        <el-divider content-position="left">数据保留</el-divider>
        <el-form-item label="检查明细保留(天)">
          <el-input-number v-model="form.retain_snapshot_days" :min="7" :max="365" />
          <div class="hint">inspect_snapshot 保留天数，分区按此滚动清理</div>
        </el-form-item>
        <el-form-item label="任务记录保留(天)">
          <el-input-number v-model="form.retain_job_days" :min="7" :max="180" />
        </el-form-item>
        <el-form-item label="通知记录保留(天)">
          <el-input-number v-model="form.retain_notify_days" :min="7" :max="180" />
        </el-form-item>
        <el-form-item label="审计日志保留(天)">
          <el-input-number v-model="form.retain_audit_days" :min="30" :max="1095" />
        </el-form-item>
        <el-divider content-position="left">列表</el-divider>
        <el-form-item label="默认每页条数">
          <el-input-number v-model="form.default_page_size" :min="10" :max="200" :step="10" />
        </el-form-item>
        <el-form-item label="资源列表每页">
          <el-input-number v-model="form.resources_page_size" :min="10" :max="200" :step="10" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="saving" @click="save">保存</el-button>
          <el-button @click="load">重置</el-button>
        </el-form-item>
      </el-form>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import { get, put } from '@/api/http'
import PageContainer from '@/components/common/PageContainer.vue'

// 第 17 轮：并入「系统设置」后由父页面渲染页头，子页面只渲染内容（见 PageContainer 的 embedded）
withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })



const loading = ref(false)
const saving = ref(false)
const form = reactive<any>({
  brand_name: '运维支撑平台',
  logo_url: '',
  timezone: 'Asia/Shanghai',
  retain_snapshot_days: 90,
  retain_job_days: 30,
  retain_notify_days: 90,
  retain_audit_days: 365,
  default_page_size: 20,
  resources_page_size: 50,
})

async function load() {
  loading.value = true
  try {
    const res = await get<any>('/system/preferences', undefined, true).catch(() => null)
    if (res) Object.assign(form, res)
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    await put('/system/preferences', form)
    ElMessage.success('已保存')
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.hint { color: var(--dsj-text-3); font-size: 12px; margin-top: 4px; width: 100%; }
</style>
