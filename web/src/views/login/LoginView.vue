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
        <el-form ref="formRef" :model="form" :rules="rules" label-position="top" @keyup.enter="onSubmit">
          <el-form-item label="用户名" prop="username">
            <el-input v-model="form.username" size="large" placeholder="请输入用户名" :prefix-icon="User" />
          </el-form-item>
          <el-form-item label="密码" prop="password">
            <el-input
              v-model="form.password"
              size="large"
              type="password"
              show-password
              placeholder="请输入密码"
              :prefix-icon="Lock"
            />
          </el-form-item>
          <el-form-item v-if="needCaptcha" label="验证码" prop="captcha">
            <el-input v-model="form.captcha" size="large" placeholder="输入计算结果" />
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

import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const formRef = ref<FormInstance>()
const loading = ref(false)
const needCaptcha = ref(false)
const form = reactive({ username: '', password: '', captcha: '' })

const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

async function onSubmit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  loading.value = true
  try {
    const res = await auth.login(form.username, form.password)
    if (res.must_change_password) {
      ElMessage.warning('首次登录或密码已被重置，请先修改密码')
      router.replace('/profile?tab=pwd')
      return
    }
    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/workbench'
    router.replace(redirect)
  } catch (e) {
    needCaptcha.value = true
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
  .logo { width: 56px; height: 56px; border-radius: 14px; background: #fff; padding: 6px; }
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
}
.footer { margin-top: 20px; color: var(--dsj-text-3); font-size: 12px; }
@media (max-width: 900px) {
  .brand-side { display: none; }
}
</style>
