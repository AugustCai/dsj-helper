<template>
  <el-tooltip v-if="value" :content="abs" placement="top">
    <span class="text-2 rel">{{ rel }}</span>
  </el-tooltip>
  <span v-else class="text-3">-</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { fmtTimeSec, fromNow } from '@/utils/format'

const props = defineProps<{ value?: string | null }>()
const abs = computed(() => fmtTimeSec(props.value))
const rel = computed(() => fromNow(props.value))
</script>

<style scoped>
.rel { white-space: nowrap; }
</style>
