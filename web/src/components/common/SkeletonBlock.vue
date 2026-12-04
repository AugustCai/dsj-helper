<template>
  <div class="skeleton-block">
    <el-skeleton :loading="loading" :rows="rows" animated>
      <template #default><slot /></template>
    </el-skeleton>
  </div>
</template>

<script setup lang="ts">
withDefaults(defineProps<{ loading?: boolean; rows?: number }>(), { loading: true, rows: 4 })
</script>

<style scoped>
.skeleton-block { padding: 8px 0; }
</style>
