<template>
  <div class="nf card">
    <el-result icon="warning" title="404" sub-title="页面不存在或链接已失效">
      <template #extra>
        <el-button type="primary" @click="$router.push('/workbench')">返回首页</el-button>
      </template>
    </el-result>
  </div>
</template>

<script setup lang="ts">
import PageContainer from '@/components/common/PageContainer.vue'
void PageContainer
</script>

<style scoped>
.nf { max-width: 640px; margin: 48px auto; }
</style>
