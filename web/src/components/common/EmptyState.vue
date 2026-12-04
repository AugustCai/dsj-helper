<template>
  <div class="empty">
    <el-empty :description="description || '暂无数据'" :image-size="imageSize">
      <slot />
    </el-empty>
  </div>
</template>

<script setup lang="ts">
withDefaults(defineProps<{ description?: string; imageSize?: number }>(), { description: '', imageSize: 72 })
</script>

<style scoped>
.empty { padding: 12px 0; }
</style>
