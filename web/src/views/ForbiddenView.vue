<template>
  <div class="forbidden">
    <div class="card">
      <el-result icon="warning" title="403 无访问权限" :sub-title="sub">
        <template #extra>
          <el-button type="primary" @click="$router.push('/workbench')">回工作台</el-button>
          <el-button @click="$router.back()">返回上一页</el-button>
        </template>
      </el-result>
      <div v-if="from" class="text-3 text-12 center">受限地址：{{ from }}　如需权限请联系管理员</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()
const from = computed(() => (route.query.from as string) || '')
const sub = computed(() => '当前账号没有该页面的访问权限，请联系管理员分配角色。')
</script>

<style scoped>
.forbidden { padding: 40px 16px; display: flex; justify-content: center; }
.card { width: 560px; padding: 8px 24px 20px; }
.center { text-align: center; }
</style>
