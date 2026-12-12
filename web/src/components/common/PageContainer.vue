<template>
  <div class="page">
    <!-- `embedded`：被父页面（如系统设置的 Tags）包进自己的页头时，不再渲染第二层标题与操作按钮，
         只把子页面自己的 `#actions` 通过插槽抛给父级，避免"两层标题 + 两套保存按钮"的错位。 -->
    <template v-if="!embedded">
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
    </template>
    <slot />
    <div v-if="embedded" class="embedded-actions"><slot name="actions" /></div>
  </div>
</template>

<script setup lang="ts">
import { ArrowLeft } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'

const props = defineProps<{ title: string; sub?: string; back?: boolean | string; embedded?: boolean }>()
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
/* 嵌入模式：页面自己的操作按钮沉到底部，不抢父页面页头 */
.embedded-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 12px; }
.embedded-actions:empty { display: none; }
</style>
