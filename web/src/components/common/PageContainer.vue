<template>
  <div class="page">
    <div class="page-header">
      <div class="title-wrap">
        <div class="title-row">
          <el-button v-if="back" class="back" text :icon="ArrowLeft" @click="goBack" />
          <h1>{{ title }}</h1>
          <slot name="badge" />
        </div>
        <div v-if="sub" class="sub">{{ sub }}</div>
      </div>
      <div class="actions"><slot name="actions" /></div>
    </div>
    <slot />
  </div>
</template>

<script setup lang="ts">
import { ArrowLeft } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'

const props = defineProps<{ title: string; sub?: string; back?: boolean | string }>()
const router = useRouter()

function goBack() {
  if (typeof props.back === 'string') router.push(props.back)
  else if (window.history.length > 1) router.back()
  else router.push('/workbench')
}
</script>

<style scoped>
.title-wrap { min-width: 0; }
.title-row { display: flex; align-items: center; gap: 8px; }
.back { margin-left: -8px; }
</style>
