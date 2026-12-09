<template>
  <Teleport to="body">
    <!--
      自定义右键菜单（受控渲染）。**必须用 Teleport 到 body**：
      `.lib-main` 有 `overflow: hidden`，若就地渲染，浮层会被裁在容器里（贴边时只露出一半）。
    -->
    <div
      v-if="visible && items.length"
      ref="rootRef"
      class="doc-ctx"
      role="menu"
      :style="{ left: `${pos.x}px`, top: `${pos.y}px` }"
      @contextmenu.prevent
      @mousedown.stop
    >
      <div
        v-for="(it, idx) in items"
        :key="`${it.action}-${idx}`"
        class="ctx-item"
        :class="{ disabled: it.disabled, danger: it.danger, divided: it.divided }"
        role="menuitem"
        :aria-disabled="it.disabled ? 'true' : 'false'"
        @click.stop="onClick(it)"
      >
        <el-icon v-if="it.icon" class="ctx-ic"><component :is="iconOf(it.icon)" /></el-icon>
        <span v-else class="ctx-ic" />
        <span class="ctx-label">{{ it.label }}</span>
        <!-- 置灰原因（F1：不做无解释的置灰）——悬停整行时在右侧以小字提示 -->
        <span v-if="it.hint && it.disabled" class="ctx-hint ellipsis">{{ it.hint }}</span>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import {
  Clock,
  Delete,
  DocumentAdd,
  Download,
  Edit,
  EditPen,
  Files,
  FolderAdd,
  FolderOpened,
  Rank,
  RefreshLeft,
  Upload,
  View,
} from '@element-plus/icons-vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import type { DocMenuItem } from '@/views/project/components/docContextItems'

/**
 * 文档库右键菜单（受控组件）。
 *
 * 契约（与页面 / 网格 / 文件夹树共用一份）：
 * - `visible` / `x` / `y` / `items` 由**父页面**持有，本组件只负责"画出菜单 + 收点击"；
 * - 点击菜单项 → `select(action)`，由父页面分发到具体 action（复用 `useDocLibrary`）；
 * - **点击菜单外空白 / 滚动 / Esc / 窗口 resize 一律关闭**（与原生菜单一致）。
 *
 * 定位细节：菜单宽度固定 208px，默认从鼠标处向右下展开；若会超出视口则**翻转到鼠标左侧/上方**，
 * 保证贴边右键时菜单仍完整可见（原生右键菜单就是这个行为）。
 */
const props = withDefaults(
  defineProps<{
    visible: boolean
    /** 视口坐标（`clientX/clientY`） */
    x: number
    y: number
    items: DocMenuItem[]
  }>(),
  {},
)
const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'select', action: string): void
}>()

const MENU_W = 208
const MENU_H_PAD = 12

const ICONS: Record<string, unknown> = {
  View,
  EditPen,
  Edit,
  Download,
  Rank,
  Clock,
  Delete,
  RefreshLeft,
  FolderOpened,
  FolderAdd,
  DocumentAdd,
  Upload,
  Files,
}
function iconOf(name: string) {
  return ICONS[name] || View
}

const rootRef = ref<HTMLElement | null>(null)
/** 实际渲染位置（已做翻转 + 视口内收边） */
const pos = ref({ x: 0, y: 0 })

const posKey = computed(() => `${props.x},${props.y},${props.visible}`)

function computePos() {
  const vw = window.innerWidth
  const vh = window.innerHeight
  const h = rootRef.value?.offsetHeight || 240
  // 视口内收边：先按"右下展开"算，越界则翻转
  let left = props.x
  let top = props.y
  if (left + MENU_W > vw - 4) left = Math.max(4, props.x - MENU_W)
  if (top + h > vh - 4) top = Math.max(4, props.y - h)
  pos.value = { x: Math.round(left), y: Math.round(top) }
}

function close() {
  if (props.visible) emit('update:visible', false)
}

function onClick(it: DocMenuItem) {
  if (it.disabled) return
  close()
  emit('select', it.action)
}

function onPointerDown(evt: MouseEvent) {
  const el = rootRef.value
  if (el && evt.target instanceof Node && el.contains(evt.target)) return
  close()
}

function onKeydown(evt: KeyboardEvent) {
  if (evt.key === 'Escape') close()
}

/** 滚动关菜单（包含滚动容器与窗口）：菜单是 `position: fixed`，滚动后会"飘"在原处，必须关掉 */
function onScroll() {
  close()
}

watch(posKey, async (v) => {
  if (!props.visible) {
    detach()
    return
  }
  attach()
  // 先按鼠标位置渲染，再测量高度做翻转（避免闪烁：首帧在鼠标处，次帧修正）
  pos.value = { x: props.x, y: props.y }
  await nextTick()
  computePos()
  void v
})

/**
 * 二次点击空白关闭：`mousedown` 的捕获监听能挡住"点菜单外"，但**右键**是 `contextmenu`，
 * 目标元素上的 `@contextmenu.prevent` 会 `stopPropagation`，不会走到窗口监听。
 * 所以这里在**窗口捕获阶段**监听 `contextmenu`：目标不在菜单内 → 关闭。
 * （父页面随后会用新坐标重新打开，表现为"菜单跟着鼠标走"，正是原生菜单的行为。）
 */
function onContextMenu(evt: MouseEvent) {
  const el = rootRef.value
  if (el && evt.target instanceof Node && el.contains(evt.target)) return
  close()
}

let attached = false
function attach() {
  if (attached) return
  attached = true
  // `capture: true` 才能收到任意滚动容器的 scroll 事件（scroll 不冒泡）
  window.addEventListener('mousedown', onPointerDown, true)
  window.addEventListener('contextmenu', onContextMenu, true)
  window.addEventListener('wheel', onScroll, { capture: true, passive: true })
  window.addEventListener('scroll', onScroll, true)
  window.addEventListener('keydown', onKeydown, true)
  window.addEventListener('resize', onScroll)
}
function detach() {
  if (!attached) return
  attached = false
  window.removeEventListener('mousedown', onPointerDown, true)
  window.removeEventListener('contextmenu', onContextMenu, true)
  window.removeEventListener('wheel', onScroll, true)
  window.removeEventListener('scroll', onScroll, true)
  window.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('resize', onScroll)
}

onBeforeUnmount(detach)
</script>

<style scoped lang="scss">
/* 放在 body 下的浮层：不要用 scoped 变量约束 Element 图标尺寸，直接对齐 tokens */
.doc-ctx {
  position: fixed;
  z-index: 3000; /* 高于 el-dialog(2000+) 之外不需要，但必须高于表格 fixed 列(2) 与遮罩 */
  width: 208px;
  padding: 6px 0;
  background: var(--dsj-surface);
  border-radius: 10px;
  border: 1px solid var(--dsj-border-soft);
  box-shadow:
    0 6px 16px rgba(17, 24, 39, 0.08),
    0 12px 32px rgba(17, 24, 39, 0.12);
  user-select: none;
  animation: ctx-in 0.12s ease-out;
  overflow: hidden;
}

@keyframes ctx-in {
  from { opacity: 0; transform: scale(0.97); }
  to { opacity: 1; transform: scale(1); }
}

.ctx-item {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  margin: 0 4px;
  padding: 0 8px;
  border-radius: 6px;
  font-size: 13px;
  color: var(--dsj-text-1);
  cursor: pointer;
  transition: background 0.12s, color 0.12s;

  .ctx-ic {
    flex-shrink: 0;
    width: 16px;
    font-size: 14px;
    color: var(--dsj-text-2);
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .ctx-label { white-space: nowrap; }
  .ctx-hint {
    margin-left: auto;
    max-width: 96px;
    font-size: 11px;
    color: var(--dsj-text-3);
    display: none;
  }

  &.divided { margin-top: 5px; position: relative; }
  &.divided::before {
    content: '';
    position: absolute;
    left: 4px;
    right: 4px;
    top: -3px;
    height: 1px;
    background: var(--dsj-border-soft);
  }

  &.danger .ctx-ic,
  &.danger .ctx-label { color: var(--dsj-danger); }

  &:hover:not(.disabled) {
    background: var(--dsj-primary-soft);
    .ctx-ic, .ctx-label { color: var(--dsj-primary); }
    .ctx-hint { display: block; }
  }
  &.danger:hover:not(.disabled) {
    background: #fef2f2;
    .ctx-ic, .ctx-label { color: var(--dsj-danger); }
  }

  &.disabled {
    cursor: not-allowed;
    opacity: 0.42;
    &:hover .ctx-hint { display: block; }
  }
  &.disabled.danger .ctx-ic,
  &.disabled.danger .ctx-label { color: var(--dsj-text-2); }

  &:active:not(.disabled) { background: #dae3ff; }
}
</style>
