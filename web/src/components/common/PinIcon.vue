<template>
  <svg
    class="pin-icon"
    :class="{ on: filled }"
    viewBox="0 0 24 24"
    :style="sizeStyle"
    :fill="filled ? 'currentColor' : 'none'"
    stroke="currentColor"
    stroke-width="2"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <!-- 图钉（pushpin）：第一版造型 —— 梯形圆头 + 针身 -->
    <path d="M9 4h6l-1 7 3 3v1H7v-1l3-3-1-7z" />
    <line x1="12" y1="15" x2="12" y2="21" />
  </svg>
</template>

<script setup lang="ts">
import { computed } from 'vue'

/**
 * 图钉图标（pushpin）—— **第一版造型**。
 *
 * 为什么自己写：`@element-plus/icons-vue` 的 293 个图标里**没有图钉**
 * （只有 Flag 旗标 / Collection 收藏 / Magnet 磁铁这些近义但不精确的）。
 * 「置顶」这个动作在中文界面里配图钉最直观，所以这里内联一个 SVG，
 * 不新增依赖、也不引图标字体。
 *
 * **造型口径**：用户明确要求用回第一版（梯形圆头 + 针身），
 * 不要改成圆头/圆点那版。曾试过"标准图钉"（circle+line+三角），用户选了回退。
 *
 * **尺寸口径**：不传 `size` 时**跟随字体大小**（1em），这样外部 CSS 的 `font-size`
 * 能直接控制大小 —— 不要把尺寸写成 SVG 的 width/height **内联属性**，
 * 内联属性优先级高于 CSS 类，会让 CSS 里的 font-size 失效（踩过）。
 */
const props = withDefaults(
  defineProps<{
    /** 是否已置顶：true=实心，false=描边 */
    filled?: boolean
    /** 显式尺寸（px 数字或 CSS 长度）；不传则跟随 font-size */
    size?: number | string | null
  }>(),
  { filled: false, size: null },
)

const sizeStyle = computed(() => {
  if (props.size == null) {
    // 跟随父级字号：CSS 里的 font-size 直接生效
    return { width: '1em', height: '1em' }
  }
  const v = typeof props.size === 'number' ? `${props.size}px` : props.size
  return { width: v, height: v }
})
</script>

<style scoped>
.pin-icon {
  display: inline-block;
  vertical-align: -0.15em;
  flex: none;
}
</style>
