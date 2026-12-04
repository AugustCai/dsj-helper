<template>
  <div ref="wrap" class="dsj-grid" :class="{ editing, dragging }" :style="{ height: `${containerHeight}px` }">
    <!-- 编辑态网格背景 -->
    <div v-if="editing" class="grid-hint" aria-hidden="true" />

    <div
      v-for="item in displayLayout"
      :key="item.i"
      class="dsj-grid-item"
      :class="{ active: activeItem === item.i, moving: dragState?.i === item.i, 'no-move': !editing }"
      :style="{ transform: `translate3d(${item.x * colWidth}px, ${item.y * rowHeight}px, 0)`, width: `${item.w * colWidth}px`, height: `${item.h * rowHeight}px` }"
    >
      <div class="dsj-grid-item__inner">
        <!-- 拖拽手柄：默认整张卡片拖动；带 data-no-drag 的元素（按钮/菜单）不触发 -->
        <div class="dsj-grid-item__drag" :class="{ enabled: editing }" @pointerdown="onPointerDown($event, item, 'move')">
          <slot name="item" :item="item" />
        </div>
        <div
          v-if="editing"
          class="dsj-grid-item__resize"
          title="拖拽缩放"
          @pointerdown.stop.prevent="onPointerDown($event, item, 'resize')"
        />
      </div>
    </div>

    <slot name="empty" />
  </div>
</template>

<script setup lang="ts">
/**
 * 轻量 12 列拖拽栅格（自研）。
 * 为什么不用 vue-grid-layout 2.4：它是 Vue2 组件（require("vue") + Vue.component 注册），
 * 在 Vue3 下无法渲染。这里用 Pointer Events 实现等价的「拖动 + 右下角缩放 + 自动避让 + 保存就绪回调」。
 *
 * 坐标语义与 vue-grid-layout / docs/08 §4 一致：x(0..11)、y(行)、w(列)、h(行)，行高 40px。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { WidgetLayout } from '@/api/board'

const props = withDefaults(
  defineProps<{
    modelValue: WidgetLayout[]
    editing?: boolean
    cols?: number
    rowHeight?: number
    /** 布局变化（拖动/缩放结束）时触发，用于自动保存 */
    autoSave?: boolean
  }>(),
  { editing: false, cols: 12, rowHeight: 40, autoSave: true },
)

const emit = defineEmits<{
  (e: 'update:modelValue', v: WidgetLayout[]): void
  (e: 'layout-changed', v: WidgetLayout[]): void
  (e: 'move-start', i: string): void
}>()

const wrap = ref<HTMLDivElement>()
const containerWidth = ref(1200)
const activeItem = ref<string | null>(null)
const dragging = ref(false)

const layout = ref<WidgetLayout[]>([])

// 深拷贝 + 规范化（保证 i/x/y/w/h 数值合法）
function normalize(src: WidgetLayout[]): WidgetLayout[] {
  return (src || []).map((it, idx) => ({
    ...it,
    i: String(it.i ?? idx),
    x: clamp(Math.floor(Number(it.x) || 0), 0, props.cols - 1),
    y: Math.max(0, Math.floor(Number(it.y) || 0)),
    w: clamp(Math.floor(Number(it.w) || 4), it.minW ?? 1, props.cols),
    h: Math.max(1, Math.floor(Number(it.h) || 4)),
  }))
}

const mobile = computed(() => containerWidth.value < 720)

// 手机端降级：单列堆叠（docs/08 §4）
const displayLayout = computed<WidgetLayout[]>(() => {
  if (!mobile.value) return layout.value
  let y = 0
  return layout.value.map((it) => {
    const h = it.h
    const out = { ...it, x: 0, y, w: props.cols, h }
    y += h
    return out
  })
})

const colWidth = computed(() => (mobile.value ? containerWidth.value : containerWidth.value / props.cols))

const containerHeight = computed(() => {
  const items = displayLayout.value
  const maxY = items.reduce((m, it) => Math.max(m, it.y + it.h), 0)
  return Math.max(maxY * props.rowHeight + 8, 120)
})

function clamp(v: number, min: number, max: number) {
  return Math.min(Math.max(v, min), max)
}

watch(
  () => props.modelValue,
  (v) => {
    layout.value = normalize(v)
  },
  { immediate: true, deep: true },
)

// ---------------- 尺寸测量 ----------------
let ro: ResizeObserver | null = null

function measure() {
  if (wrap.value) containerWidth.value = wrap.value.clientWidth || 1200
}

// ---------------- 拖拽 / 缩放 ----------------
interface DragState {
  i: string
  mode: 'move' | 'resize'
  startX: number
  startY: number
  orig: WidgetLayout
  ghost: { x: number; y: number; w: number; h: number }
}

const dragState = ref<DragState | null>(null)

function onPointerDown(e: PointerEvent, item: WidgetLayout, mode: 'move' | 'resize') {
  if (!props.editing || mobile.value) return
  if (e.button !== 0) return
  // 交互元素不触发拖动（按钮/菜单/输入框），其余区域都可拖动
  const target = e.target as HTMLElement
  if (mode === 'move' && !target.closest('.ws-grip') && target.closest('[data-no-drag],button,a,input,textarea,.el-select,.el-dropdown,.el-checkbox')) return
  const cur = layout.value.find((it) => it.i === item.i)
  if (!cur) return

  e.preventDefault()
  activeItem.value = item.i
  dragState.value = {
    i: item.i,
    mode,
    startX: e.clientX,
    startY: e.clientY,
    orig: { ...cur },
    ghost: { x: cur.x, y: cur.y, w: cur.w, h: cur.h },
  }
  window.addEventListener('pointermove', onPointerMove, { passive: false })
  window.addEventListener('pointerup', onPointerUp)
  emit('move-start', item.i)
}

function onPointerMove(e: PointerEvent) {
  const st = dragState.value
  if (!st) return
  const dx = e.clientX - st.startX
  const dy = e.clientY - st.startY
  if (!dragging.value && Math.abs(dx) + Math.abs(dy) > 3) dragging.value = true
  if (!dragging.value) return
  e.preventDefault()

  const dc = Math.round(dx / colWidth.value)
  const dr = Math.round(dy / props.rowHeight)

  if (st.mode === 'move') {
    st.ghost.x = clamp(st.orig.x + dc, 0, props.cols - st.orig.w)
    // 不能拖到顶部导航区之上
    st.ghost.y = Math.max(0, st.orig.y + dr)
  } else {
    const maxW = Math.min(st.orig.maxW ?? props.cols, props.cols - st.orig.x)
    st.ghost.w = clamp(st.orig.w + dc, st.orig.minW ?? 2, Math.max(st.orig.minW ?? 2, maxW))
    st.ghost.h = clamp(st.orig.h + dr, st.orig.minH ?? 2, st.orig.maxH ?? 40)
  }

  // 实时把 ghost 位置应用到布局，并让被碰撞的组件避让
  const next = layout.value.map((it) => ({ ...it }))
  const me = next.find((it) => it.i === st.i)!
  me.x = st.ghost.x
  me.y = st.ghost.y
  me.w = st.ghost.w
  me.h = st.ghost.h
  layout.value = compact(next)
}

function onPointerUp() {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
  const st = dragState.value
  dragState.value = null
  if (!st || !dragging.value) {
    dragging.value = false
    return
  }
  dragging.value = false
  const sorted = compact(layout.value.map((it) => ({ ...it })))
  layout.value = sorted
  emit('update:modelValue', sorted.map((it) => ({ ...it })))
  if (props.autoSave) emit('layout-changed', sorted)
}

/**
 * 自动避让 + 纵向压紧（与 vue-grid-layout 的 compactVertical 语义一致）：
 * 1) 按 y 排序，依次放到「能容纳它的最小 y」，如果此时与已放置项冲突，则下移到冲突项下方；
 * 2) 反复执行直到收敛，保证不发生重叠。
 */
function compact(items: WidgetLayout[]) {
  const sorted = [...items].sort((a, b) => a.y - b.y || a.x - b.x)
  const placed: WidgetLayout[] = []
  const hit = (a: WidgetLayout, b: WidgetLayout) =>
    a.i !== b.i && !(a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y)

  for (const it of sorted) {
    let y = 0
    for (let guard = 0; guard < 500; guard++) {
      it.y = y
      const conflict = placed.find((p) => hit(it, p))
      if (!conflict) break
      y = conflict.y + conflict.h
    }
    placed.push(it)
  }
  placed.sort((a, b) => a.y - b.y || a.x - b.x)
  return placed
}

// ---------------- 对外暴露：追加一个新组件、删除后重排 ----------------
function nextSlot(w = 4, h = 6): { x: number; y: number } {
  const items = layout.value
  if (!items.length) return { x: 0, y: 0 }
  const maxY = items.reduce((m, it) => Math.max(m, it.y + it.h), 0)
  // 最后一行是否还放得下
  const lastRow = items.filter((it) => it.y + it.h > maxY - 1)
  const usedRight = Math.max(...lastRow.map((it) => it.x + it.w), 0)
  if (usedRight + w <= props.cols) return { x: usedRight, y: Math.min(...lastRow.map((it) => it.y)) }
  return { x: 0, y: maxY }
}

function relayout() {
  const sorted = compact(layout.value.map((it) => ({ ...it })))
  layout.value = sorted
  emit('update:modelValue', sorted.map((it) => ({ ...it })))
  emit('layout-changed', sorted)
}

defineExpose({ nextSlot, relayout, mobile })

let mountTimer: ReturnType<typeof setTimeout> | null = null
onMounted(() => {
  measure()
  ro = new ResizeObserver(measure)
  if (wrap.value) ro.observe(wrap.value)
  window.addEventListener('resize', measure)
  mountTimer = setTimeout(measure, 120)
})

onBeforeUnmount(() => {
  ro?.disconnect()
  window.removeEventListener('resize', measure)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
  if (mountTimer) clearTimeout(mountTimer)
})
</script>

<style scoped>
.dsj-grid {
  position: relative;
  width: 100%;
  transition: height 0.15s ease;
}
.dsj-grid-item {
  position: absolute;
  top: 0;
  left: 0;
  padding: 6px;
  transition: transform 0.18s cubic-bezier(0.2, 0.8, 0.2, 1), width 0.18s ease, height 0.18s ease;
  will-change: transform;
  z-index: 1;
}
.dsj-grid-item.moving {
  transition: none;
  z-index: 5;
}
.dsj-grid-item.active {
  z-index: 6;
}
.dsj-grid-item__inner {
  position: relative;
  width: 100%;
  height: 100%;
  border-radius: 8px;
  overflow: hidden;
}
.dsj-grid-item__drag {
  width: 100%;
  height: 100%;
}
.dsj-grid-item__drag.enabled {
  cursor: grab;
}
.dsj-grid-item__drag.enabled:active {
  cursor: grabbing;
}
.dsj-grid-item__resize {
  position: absolute;
  right: 0;
  bottom: 0;
  width: 18px;
  height: 18px;
  cursor: nwse-resize;
  z-index: 3;
  border-bottom-right-radius: 8px;
  background: linear-gradient(
    135deg,
    transparent 0 50%,
    var(--dsj-primary, #2f6bff) 50% 58%,
    transparent 58% 70%,
    var(--dsj-primary, #2f6bff) 70% 78%,
    transparent 78%
  );
  opacity: 0.55;
}
.dsj-grid-item__resize:hover {
  opacity: 1;
}
.dsj-grid-item.active .dsj-grid-item__inner {
  box-shadow: 0 0 0 2px var(--dsj-primary, #2f6bff), var(--dsj-shadow);
}
.grid-hint {
  position: absolute;
  inset: 0;
  pointer-events: none;
  border-radius: 8px;
  /* 12 列网格虚线提示；行高 40px + 卡片 padding 一致 */
  background-image:
    linear-gradient(to right, rgba(47, 107, 255, 0.09) 1px, transparent 1px),
    linear-gradient(to bottom, rgba(47, 107, 255, 0.07) 1px, transparent 1px);
  background-size: calc(100% / 12) 46px;
  background-position: 0 0;
  z-index: 0;
}
</style>
