<template>
  <div class="login-wrap">
    <div class="brand-side">
      <div class="brand-inner">
        <img src="/favicon.svg" alt="logo" class="logo" />
        <h1>运维支撑平台</h1>
        <p>多数据源巡检 · 智能预警 · AI 运维任务 · 可视化看板</p>
        <ul>
          <li>多数据源统一巡检（MySQL / PostgreSQL / Doris / Libra）</li>
          <li>未更新与数据波动双类预警，精准通知到负责人</li>
          <li>预警一分钟转任务，AI 生成定式文档，可分享协同</li>
        </ul>
      </div>
    </div>
    <div class="form-side">
      <el-card class="login-card" shadow="never">
        <h2>登录</h2>
        <p class="tip">使用平台账号登录，如无账号请联系管理员</p>
        <el-form ref="formRef" :model="form" :rules="rules" label-position="top" @submit.prevent>
          <el-form-item label="用户名" prop="username">
            <el-input
              v-model="form.username"
              size="large"
              placeholder="请输入用户名"
              :prefix-icon="User"
              @keyup.enter="onSubmit"
            />
          </el-form-item>
          <el-form-item label="密码" prop="password">
            <el-input
              v-model="form.password"
              size="large"
              type="password"
              show-password
              placeholder="请输入密码"
              :prefix-icon="Lock"
              @keyup.enter="onSubmit"
            />
          </el-form-item>
          <el-form-item v-if="needCaptcha" label="验证码" prop="captcha">
            <div class="captcha-row">
              <el-input
                v-model="form.captcha"
                size="large"
                placeholder="请输入图中字符"
                maxlength="6"
                autocomplete="off"
                @keyup.enter="onSubmit"
              />
              <img
                v-if="captchaImage"
                :src="captchaImage"
                class="captcha-img"
                alt="验证码，点击刷新"
                title="看不清？点击刷新"
                @click="refreshCaptcha(true)"
              />
              <div v-else class="captcha-img captcha-loading" @click="refreshCaptcha(true)">点击加载</div>
            </div>
          </el-form-item>
          <el-button type="primary" size="large" class="submit" :loading="loading" @click="onSubmit">登 录</el-button>
        </el-form>
      </el-card>
      <div class="footer">© 运维支撑平台 · 内网访问</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Lock, User } from '@element-plus/icons-vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { getCaptcha } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const formRef = ref<FormInstance>()
const loading = ref(false)
const needCaptcha = ref(false)
const captchaId = ref('')
const captchaImage = ref('')
const form = reactive({ username: '', password: '', captcha: '' })

const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

/**
 * 拉取图形验证码（后端返回 SVG data URI，无需再发图片请求）。
 *
 * @param byUser 是否由用户点击图片触发。用户主动换图时必须提示"已换图"，
 *   否则输入框被清空、图片又变了，用户会以为自己点错了或以为是"过期"。
 */
async function refreshCaptcha(byUser = false) {
  captchaImage.value = ''
  try {
    const res = await getCaptcha()
    captchaId.value = res.captcha_id
    captchaImage.value = res.image
    form.captcha = ''
    if (byUser) ElMessage.info('已更换验证码，请按新图输入')
  } catch {
    // 拉取失败时保留"点击加载"，由用户重试，避免登录被卡死
  }
}

function enableCaptcha() {
  if (!needCaptcha.value) needCaptcha.value = true
  void refreshCaptcha()
}

async function onSubmit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  if (needCaptcha.value && !form.captcha.trim()) {
    ElMessage.warning('请输入验证码')
    return
  }
  loading.value = true
  try {
    const res = await auth.login(
      form.username,
      form.password,
      needCaptcha.value ? { captcha_id: captchaId.value, captcha: form.captcha.trim() } : undefined,
    )
    if (res.must_change_password) {
      ElMessage.warning('首次登录或密码已被重置，请先修改密码')
      // 带上原目标，改密完成后由 ProfileView 跳回去
      const back = (route.query.redirect as string) || '/workbench'
      router.replace({ path: '/profile', query: { tab: 'pwd', redirect: back } })
      return
    }
    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/workbench'
    router.replace(redirect)
  } catch (e) {
    // 错误文案已由 http.ts 拦截器统一 toast；这里只根据后端标记决定是否显示验证码
    const data = (e as { response?: { data?: { code?: string; detail?: { need_captcha?: boolean } } } })?.response?.data
    if (data?.detail?.need_captcha) {
      // 验证码一次性消费：无论填错还是过期，这张图都已作废，必须换新图。
      // 后端已用不同文案区分"填错"（CAPTCHA_MISMATCH）与"过期"（CAPTCHA_EXPIRED），
      // 这里不再叠加提示，避免两条 toast 互相盖住。
      enableCaptcha()
    } else if (data?.code === 'USERNAME_OR_PASSWORD_INCORRECT') {
      // 密码错但已填了验证码：这张图也已被消费，同步换图，否则下次必定"已过期"
      form.captcha && void refreshCaptcha()
    }
  } finally {
    loading.value = false
  }
}
</script>

<style scoped lang="scss">
.login-wrap {
  display: flex;
  height: 100%;
  background: #f5f7fa;
}
.brand-side {
  flex: 1.2;
  background: linear-gradient(135deg, #2f6bff 0%, #1a3fae 100%);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 48px;
}
.brand-inner {
  max-width: 520px;
  .logo {
    width: 60px;
    height: 60px;
    border-radius: 15px;
    /* 标识自带蓝色圆角底，放在登录页蓝色渐变背景上需要一圈浅描边 + 投影托开 */
    box-shadow:
      0 0 0 1px rgba(255, 255, 255, 0.35),
      0 14px 30px -12px rgba(4, 18, 64, 0.55);
  }
  h1 { font-size: 30px; margin: 20px 0 8px; font-weight: 600; }
  p { opacity: 0.9; font-size: 15px; margin: 0 0 28px; }
  ul { padding-left: 18px; line-height: 2; opacity: 0.92; font-size: 14px; }
}
.form-side {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 24px;
}
.login-card {
  width: 380px;
  border-radius: 12px;
  padding: 8px 12px;
  h2 { margin: 8px 0 4px; font-size: 22px; }
  .tip { color: var(--dsj-text-3); font-size: 12px; margin: 0 0 20px; }
  .submit { width: 100%; margin-top: 8px; }
  .captcha-row { display: flex; gap: 10px; width: 100%; align-items: center; }
  .captcha-img {
    flex: 0 0 auto;
    width: 120px;
    height: 40px;
    border-radius: 6px;
    border: 1px solid var(--dsj-border, #dcdfe6);
    cursor: pointer;
    user-select: none;
    background: #f5f7fa;
    object-fit: cover;
  }
  .captcha-loading {
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 12px;
    color: var(--dsj-text-3);
  }
}
.footer { margin-top: 20px; color: var(--dsj-text-3); font-size: 12px; }
@media (max-width: 900px) {
  .brand-side { display: none; }
}
</style>
