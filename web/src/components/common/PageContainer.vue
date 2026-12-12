<template>
  <div class="page">
    <!--
      `embedded`（第 17 轮）：被父页面（系统设置的 Tags）嵌进自己的页头时使用。

      ⚠️ 嵌入模式**只隐藏页头（标题 + 页头那组操作按钮）**，`<slot />` 与子页面自己写在表单里的
      底部按钮照常渲染。历史踩坑：早期这里在底部**又**渲染了一次 `#actions`，而 Notify/Ai/Preference
      三个页面本来就在表单末尾各有一组「重置 + 保存」，于是屏幕上出现**两套保存按钮**（用户实测反馈）。
      结论：嵌入模式**绝不复制** `#actions`。
    -->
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
</style>
