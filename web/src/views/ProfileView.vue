<template>
  <PageContainer title="个人中心">
    <div class="grid">
      <div class="card">
        <h3 class="card-title">基本信息</h3>
        <el-descriptions :column="1" border>
          <el-descriptions-item label="用户名">{{ auth.user?.username }}</el-descriptions-item>
          <el-descriptions-item label="姓名">{{ auth.user?.display_name }}</el-descriptions-item>
          <el-descriptions-item label="组织">{{ auth.user?.org_name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="角色">{{ auth.roles.join('、') || '-' }}</el-descriptions-item>
          <el-descriptions-item label="数据范围">{{ scopeText }}</el-descriptions-item>
          <el-descriptions-item label="邮箱">{{ auth.user?.email || '-' }}</el-descriptions-item>
          <el-descriptions-item label="手机">{{ auth.user?.phone || '-' }}</el-descriptions-item>
        </el-descriptions>
      </div>
      <div class="card">
        <h3 class="card-title">修改密码</h3>
        <el-form :model="pwd" label-width="90px" style="max-width: 420px">
          <el-form-item label="原密码"><el-input v-model="pwd.old" type="password" show-password /></el-form-item>
          <el-form-item label="新密码"><el-input v-model="pwd.new1" type="password" show-password /></el-form-item>
          <el-form-item label="确认密码"><el-input v-model="pwd.new2" type="password" show-password /></el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="saving" @click="savePwd">保存</el-button>
          </el-form-item>
        </el-form>
      </div>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref } from 'vue'

import { useRoute, useRouter } from 'vue-router'

import { changePassword } from '@/api/auth'
import PageContainer from '@/components/common/PageContainer.vue'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()
const scopeText = computed(() => ({ SELF: '仅本人负责的资源', TEAM: '本组范围', ALL: '全部数据' })[auth.dataScope])
const pwd = reactive({ old: '', new1: '', new2: '' })
const saving = ref(false)

async function savePwd() {
  if (!pwd.new1 || pwd.new1.length < 8) return ElMessage.warning('新密码至少 8 位')
  if (pwd.new1 !== pwd.new2) return ElMessage.warning('两次输入不一致')
  saving.value = true
  try {
    await changePassword(pwd.old, pwd.new1)
    auth.mustChangePassword = false
    // 登出后 store 是新建的，但改密后要确保 me 里的标志也同步，避免下次刷新又被拦
    if (auth.user) auth.user.must_change_password = false
    ElMessage.success('密码已修改')
    pwd.old = pwd.new1 = pwd.new2 = ''
    // 首次登录被强制带到改密页时，改完要回到原本想去的页面（否则用户会觉得"卡住了"）
    const redirect = (route.query.redirect as string) || '/workbench'
    const target = redirect.startsWith('/') && !redirect.startsWith('/profile') ? redirect : '/workbench'
    await router.replace(target)
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
@media (max-width: 1100px) { .grid { grid-template-columns: 1fr; } }
</style>
