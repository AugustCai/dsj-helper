<template>
  <PageContainer title="通知配置" sub="预警发生时通过企业微信 / 钉钉 / 邮件推送给相关人员" :embedded="embedded">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">重载</el-button>
      <el-button type="primary" :loading="saving" :disabled="!canEdit" @click="saveAll">保存配置</el-button>
    </template>

    <div class="settings-layout">
      <!-- 渠道导航 -->
      <div class="settings-nav">
        <div v-for="c in channels" :key="c.key" class="nav-item" :class="{ active: active === c.key }" @click="active = c.key">
          <el-icon><component :is="c.icon" /></el-icon>
          <span>{{ c.label }}</span>
          <el-tag v-if="enabledOf(c.key)" size="small" type="success" effect="plain" class="ml-auto">启用</el-tag>
        </div>
        <el-divider style="margin: 8px 0" />
        <div class="nav-item" :class="{ active: active === 'rules' }" @click="active = 'rules'">
          <el-icon><Setting /></el-icon><span>推送规则</span>
        </div>
      </div>

      <!-- 表单区 -->
      <div class="card form-card" v-loading="loading">
        <!-- 企业微信 -->
        <template v-if="active === 'wecom'">
          <div class="card-head">
            <h3 class="card-title">企业微信机器人</h3>
            <el-switch v-model="cfg.wecom.enabled" :disabled="!canEdit" />
          </div>
          <el-form label-width="120px">
            <el-form-item label="Webhook 地址" required>
              <el-input v-model="cfg.wecom.webhook" placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..." class="mono" />
              <div class="form-hint">群机器人 Webhook，消息以 Markdown 卡片发送</div>
            </el-form-item>
            <el-form-item label="加签密钥">
              <el-input v-model="cfg.wecom.secret" type="password" show-password placeholder="可选：机器人安全设置的加签 secret" />
            </el-form-item>
            <el-form-item label="@所有人">
              <el-switch v-model="cfg.wecom.mention_all" :disabled="!canEdit" />
              <span class="form-hint inline">仅 P1 预警时 @所有人</span>
            </el-form-item>
            <el-form-item label="@手机号">
              <el-select v-model="cfg.wecom.mention_mobiles" multiple filterable allow-create default-first-option placeholder="可选" style="width: 100%" />
            </el-form-item>
            <el-form-item label="消息模板">
              <el-input v-model="cfg.wecom.template" type="textarea" :rows="4" class="mono" />
              <div class="form-hint">可用变量：{{ '{alert_no}' }} {{ '{title}' }} {{ '{resource}' }} {{ '{severity}' }} {{ '{time}' }}</div>
            </el-form-item>
          </el-form>
        </template>

        <!-- 钉钉 -->
        <template v-else-if="active === 'dingtalk'">
          <div class="card-head">
            <h3 class="card-title">钉钉机器人</h3>
            <el-switch v-model="cfg.dingtalk.enabled" :disabled="!canEdit" />
          </div>
          <el-form label-width="120px">
            <el-form-item label="Webhook 地址" required>
              <el-input v-model="cfg.dingtalk.webhook" placeholder="https://oapi.dingtalk.com/robot/send?access_token=..." class="mono" />
            </el-form-item>
            <el-form-item label="加签 secret">
              <el-input v-model="cfg.dingtalk.secret" type="password" show-password placeholder="SEC...（安全设置选加签时需要）" />
            </el-form-item>
            <el-form-item label="@手机号">
              <el-select v-model="cfg.dingtalk.at_mobiles" multiple filterable allow-create default-first-option placeholder="可选" style="width: 100%" />
            </el-form-item>
            <el-form-item label="@所有人">
              <el-switch v-model="cfg.dingtalk.at_all" :disabled="!canEdit" />
            </el-form-item>
          </el-form>
        </template>

        <!-- 邮件 -->
        <template v-else-if="active === 'smtp'">
          <div class="card-head">
            <h3 class="card-title">SMTP 邮件</h3>
            <el-switch v-model="cfg.smtp.enabled" :disabled="!canEdit" />
          </div>
          <el-form label-width="120px">
            <el-form-item label="SMTP 服务器" required>
              <div class="host-row">
                <el-input v-model="cfg.smtp.host" placeholder="smtp.example.com" style="flex: 1" />
                <el-input-number v-model="cfg.smtp.port" :min="1" :max="65535" style="width: 120px" />
              </div>
            </el-form-item>
            <el-form-item label="加密方式">
              <el-radio-group v-model="cfg.smtp.encryption">
                <el-radio-button value="none">无</el-radio-button>
                <el-radio-button value="ssl">SSL</el-radio-button>
                <el-radio-button value="tls">STARTTLS</el-radio-button>
              </el-radio-group>
            </el-form-item>
            <el-form-item label="账号">
              <el-input v-model="cfg.smtp.username" placeholder="发件邮箱账号" autocomplete="off" />
            </el-form-item>
            <el-form-item label="密码 / 授权码">
              <el-input v-model="cfg.smtp.password" type="password" show-password :placeholder="cfg.smtp.password_set ? '已设置，留空表示不修改' : 'SMTP 密码或授权码'" />
            </el-form-item>
            <el-form-item label="发件人">
              <el-input v-model="cfg.smtp.from_name" placeholder="运维支撑平台" />
              <el-input v-model="cfg.smtp.from_address" placeholder="noreply@example.com" class="mt-8" />
            </el-form-item>
            <el-form-item label="收件人默认值">
              <el-select v-model="cfg.smtp.default_to" multiple filterable allow-create default-first-option placeholder="未指定处理人时的兜底收件人" style="width: 100%" />
            </el-form-item>
          </el-form>
        </template>

        <!-- 站内信 -->
        <template v-else-if="active === 'inapp'">
          <div class="card-head">
            <h3 class="card-title">站内信</h3>
            <el-switch v-model="cfg.inapp.enabled" :disabled="!canEdit" />
          </div>
          <el-alert type="info" :closable="false" show-icon title="站内信为系统内置能力：预警会推送到处理人的通知中心（顶栏铃铛），30 秒轮询刷新。" />
          <el-form label-width="120px" class="mt-12">
            <el-form-item label="推送对象">
              <el-checkbox-group v-model="cfg.inapp.audience">
                <el-checkbox value="owner">资源负责人</el-checkbox>
                <el-checkbox value="leader">负责人上级</el-checkbox>
                <el-checkbox value="admin">系统管理员</el-checkbox>
              </el-checkbox-group>
            </el-form-item>
            <el-form-item label="静默时段">
              <el-time-picker
                v-model="cfg.inapp.quiet_hours"
                is-range
                range-separator="至"
                start-placeholder="开始"
                end-placeholder="结束"
                format="HH:mm"
                value-format="HH:mm"
              />
              <div class="form-hint">静默时段内不推送（仍记录预警），次日汇总发送</div>
            </el-form-item>
          </el-form>
        </template>

        <!-- 推送规则 -->
        <template v-else>
          <div class="card-head"><h3 class="card-title">推送规则</h3></div>
          <el-form label-width="120px">
            <el-form-item label="触发级别">
              <el-checkbox-group v-model="cfg.rules.severities">
                <el-checkbox value="P1">P1</el-checkbox>
                <el-checkbox value="P2">P2</el-checkbox>
                <el-checkbox value="P3">P3</el-checkbox>
              </el-checkbox-group>
            </el-form-item>
            <el-form-item label="推送渠道">
              <el-checkbox-group v-model="cfg.rules.channels">
                <el-checkbox value="wecom">企业微信</el-checkbox>
                <el-checkbox value="dingtalk">钉钉</el-checkbox>
                <el-checkbox value="smtp">邮件</el-checkbox>
                <el-checkbox value="inapp">站内信</el-checkbox>
              </el-checkbox-group>
            </el-form-item>
            <el-form-item label="聚合间隔">
              <el-input-number v-model="cfg.rules.aggregate_minutes" :min="0" :max="1440" />
              <span class="text-3 unit">分钟（0=不聚合，立即推送）</span>
            </el-form-item>
            <el-form-item label="重复抑制">
              <el-input-number v-model="cfg.rules.suppress_minutes" :min="0" />
              <span class="text-3 unit">分钟内同一资源同类预警只推一次</span>
            </el-form-item>
            <el-form-item label="恢复通知">
              <el-switch v-model="cfg.rules.notify_recovered" :disabled="!canEdit" />
              <span class="form-hint inline">资源恢复时发送"已恢复"通知</span>
            </el-form-item>
          </el-form>
        </template>

        <!-- 测试发送 -->
        <div v-if="active !== 'rules'" class="test-panel">
          <el-divider content-position="left">测试发送</el-divider>
          <div class="test-row">
            <el-input v-model="testTarget" :placeholder="testPlaceholder" style="width: 260px" />
            <el-button :loading="testing" :disabled="!canEdit" @click="doTest">发送测试消息</el-button>
          </div>
          <div v-if="testResult" class="test-result" :class="testResult.ok ? 'ok' : 'fail'">
            <el-icon><CircleCheckFilled v-if="testResult.ok" /><CircleCloseFilled v-else /></el-icon>
            <div>
              <div class="bold">{{ testResult.ok ? '测试消息已发送' : '发送失败' }}</div>
              <div class="text-12">{{ testResult.message }}</div>
            </div>
          </div>
        </div>

        <div class="form-footer">
          <el-button @click="load">重置</el-button>
          <el-button type="primary" :loading="saving" :disabled="!canEdit" @click="saveAll">保存配置</el-button>
        </div>
      </div>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { Bell, CircleCheckFilled, CircleCloseFilled, ChatDotRound, Message, Refresh, Setting } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { post, put, safeGet } from '@/api/http'
import PageContainer from '@/components/common/PageContainer.vue'


import { useAuthStore } from '@/stores/auth'

// 第 17 轮：并入「系统设置」后由父页面渲染页头，子页面只渲染内容（见 PageContainer 的 embedded）
withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })

const auth = useAuthStore()
const canEdit = computed(() => auth.has('system:config') || auth.isAdmin)

const channels = [
  { key: 'wecom', label: '企业微信', icon: ChatDotRound },
  { key: 'dingtalk', label: '钉钉', icon: Message },
  { key: 'smtp', label: '邮件 SMTP', icon: Bell },
  { key: 'inapp', label: '站内信', icon: Bell },
] as const
type ChannelKey = typeof channels[number]['key'] | 'rules'
const active = ref<ChannelKey>('wecom')

const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const testTarget = ref('')
const testResult = ref<any>(null)

const defaults = () => ({
  wecom: { enabled: false, webhook: '', secret: '', mention_all: false, mention_mobiles: [] as string[], template: '**[{severity}] {title}**\n> 资源：{resource}\n> 单号：{alert_no}\n> 时间：{time}' },
  dingtalk: { enabled: false, webhook: '', secret: '', at_mobiles: [] as string[], at_all: false },
  smtp: {
    enabled: false,
    host: '',
    port: 465,
    encryption: 'ssl',
    username: '',
    password: '',
    password_set: false,
    from_name: '运维支撑平台',
    from_address: '',
    default_to: [] as string[],
  },
  inapp: { enabled: true, audience: ['owner'] as string[], quiet_hours: ['22:00', '08:00'] as string[] },
  rules: {
    severities: ['P1', 'P2'] as string[],
    channels: ['wecom', 'inapp'] as string[],
    aggregate_minutes: 0,
    suppress_minutes: 30,
    notify_recovered: true,
  },
})

const cfg = reactive<any>(defaults())

const enabledOf = (key: string) => !!(cfg as any)[key]?.enabled

const testPlaceholder = computed(() => {
  if (active.value === 'smtp') return '收件邮箱（留空用默认收件人）'
  if (active.value === 'wecom' || active.value === 'dingtalk') return '可选备注，如：测试消息'
  return '可选备注'
})

function mergeCfg(data: any) {
  const base = defaults()
  if (!data) return base
  const pick = (key: string) => {
    const v = data[key]
    return v && typeof v === 'object' ? v : {}
  }
  return {
    wecom: { ...base.wecom, ...pick('wecom') },
    dingtalk: { ...base.dingtalk, ...pick('dingtalk') },
    smtp: { ...base.smtp, ...pick('smtp'), password: '' },
    inapp: { ...base.inapp, ...pick('inapp') },
    rules: { ...base.rules, ...pick('rules') },
  }
}

async function load() {
  loading.value = true
  try {
    const res = await safeGet<any>('/system/notify-config', undefined, null)
    Object.assign(cfg, mergeCfg(res))
    // 兼容后端直接平铺字段
    if (res && !res.wecom) {
      Object.assign(cfg.wecom, {
        enabled: !!res.wecom_enabled,
        webhook: res.wecom_webhook || '',
        secret: '',
        mention_all: !!res.wecom_mention_all,
        template: res.wecom_template || cfg.wecom.template,
      })
      Object.assign(cfg.smtp, {
        enabled: !!res.smtp_enabled,
        host: res.smtp_host || '',
        port: res.smtp_port || 465,
        username: res.smtp_username || '',
        from_address: res.smtp_from || '',
        password_set: !!res.smtp_password_set,
      })
    }
    cfg.smtp.password_set = !!(res?.smtp?.password_set ?? res?.smtp_password_set)
  } finally {
    loading.value = false
  }
}

function payload() {
  const body: any = JSON.parse(JSON.stringify(cfg))
  // 密码留空 = 不修改
  if (!body.smtp.password) delete body.smtp.password
  if (!body.wecom.secret) delete body.wecom.secret
  if (!body.dingtalk.secret) delete body.dingtalk.secret
  return body
}

async function saveAll() {
  saving.value = true
  try {
    await put('/system/notify-config', payload())
    ElMessage.success('通知配置已保存')
    await load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

async function doTest() {
  testing.value = true
  testResult.value = null
  try {
    const res = await post<any>(`/system/notify-config/test`, {
      channel: active.value,
      target: testTarget.value || undefined,
    }, true)
    testResult.value = { ok: res?.ok !== false && res?.success !== false, message: res?.message || '发送成功' }
  } catch (e: any) {
    testResult.value = { ok: false, message: e?.response?.data?.message || e?.message || '发送失败' }
  } finally {
    testing.value = false
  }
}

onMounted(load)
</script>

<style scoped lang="scss">
.form-card { padding-bottom: 0; }
.form { max-width: 760px; }
.host-row { display: flex; gap: 8px; width: 100%; }
.unit { margin-left: 8px; }
.form-hint.inline { margin-left: 8px; }
.ml-auto { margin-left: auto; }
.test-panel { margin-top: 8px; }
.test-row { display: flex; gap: 8px; align-items: center; }
.test-result {
  margin-top: 10px; display: flex; gap: 8px; align-items: flex-start;
  padding: 10px 12px; border-radius: var(--dsj-radius); font-size: 13px;
  &.ok { background: #f0fdf4; border: 1px solid #bbf7d0; color: #15803d; }
  &.fail { background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; }
}
.form-footer { position: sticky; bottom: 0; margin: 16px -16px -16px; }
@media (max-width: 1024px) { .form-footer { margin: 16px -16px -16px; } }
</style>
