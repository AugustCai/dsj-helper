<template>
  <!--
    站内通知卡片（第 12 轮）：固定右上角、不自动消失、必须手动关闭。

    为什么不用 `ElNotification`：Element 的 Notification 会在 `duration` 到期后自动收起，
    而用户明确要求「必须手动关闭」；它也不方便做「同一业务对象合并成一张卡 + 还有 N 条」的折叠。
    这里自绘卡片，行为完全可控（z-index 在抽屉之下、不挡顶栏操作）。
  -->
  <teleport to="body">
    <!--
      ⚠️ 这里**不用 `transition-group`**：它要求子节点全部参与列表进出场，
      而下面还有一个"折叠提示"是条件渲染的非列表项，两者混用会让 Vue 在 patch 时
      把整棵子树判为不需要更新（实测：容器渲染出来了、`cards` 里也有数据，但一张卡都不出现，
      且控制台没有任何报错）。改用普通容器 + 单项 `Transition`，行为简单可预期。
    -->
    <div class="notify-cards">
      <Transition v-for="c in cards" :key="c.key" name="nc" appear>
        <div class="nc-card" :class="`lv-${c.level}`" role="alert" aria-live="polite">
          <div class="nc-head">
            <el-icon class="nc-icon"><BellFilled /></el-icon>
            <span class="nc-biz">{{ bizLabel(c.biz_type) }}</span>
            <span v-if="c.count > 1" class="nc-count">共 {{ c.count }} 条</span>
            <span class="nc-time">{{ fromNow(c.created_at) }}</span>
            <el-tooltip content="关闭这条提醒" placement="top">
              <el-button text class="nc-close" :icon="Close" @click="emit('dismiss', c.key)" />
            </el-tooltip>
          </div>

          <div class="nc-title" :title="c.title" @click="emit('open', c.key)">{{ c.title }}</div>
          <div v-if="c.content" class="nc-body" @click="emit('open', c.key)">{{ c.content }}</div>

          <div class="nc-foot">
            <el-button size="small" text type="primary" @click="emit('dismiss', c.key)">知道了</el-button>
            <el-button v-if="c.link" size="small" type="primary" plain @click="emit('open', c.key)">
              查看详情
            </el-button>
          </div>
        </div>
      </Transition>

      <!-- 超出 MAX_CARDS 的部分折叠成一行，避免糊屏；点开进抽屉看完整列表 -->
      <!--
        超出 MAX_CARDS 的部分：**队列里还排着**，用户关掉上面的卡片后会一张张自动补位。
        这行只是告知"还有多少在排队"，不是死路 —— 点它进抽屉看完整列表。
      -->
      <div v-if="folded > 0" class="nc-more" @click="emit('more')">
        还有 {{ folded }} 条待提醒 · 关掉上面的卡片会依次显示 · 点此查看全部
      </div>
    </div>
  </teleport>
</template>

<script setup lang="ts">
import { BellFilled, Close } from '@element-plus/icons-vue'

import { bizLabel, type NotifyCard } from '@/utils/notifyCards'
import { fromNow } from '@/utils/format'

withDefaults(
  defineProps<{
    cards: NotifyCard[]
    /** 超出展示上限、被折叠的条数 */
    folded?: number
  }>(),
  { folded: 0 },
)

const emit = defineEmits<{
  (e: 'dismiss', key: string): void
  (e: 'open', key: string): void
  (e: 'more'): void
}>()
</script>

<style scoped lang="scss">
.notify-cards {
  position: fixed;
  top: calc(var(--dsj-header-height, 56px) + 8px);
  right: 16px;
  z-index: 2001; /* 高于内容区、低于 el-drawer(2002+)：抽屉打开时卡片不会盖住抽屉 */
  width: 340px;
  max-width: calc(100vw - 32px);
  display: flex;
  flex-direction: column;
  gap: 10px;
  pointer-events: none; /* 空白区域不挡页面点击 */
}

.nc-card {
  pointer-events: auto;
  background: #fff;
  border: 1px solid var(--dsj-border-soft, #eef0f3);
  border-left: 3px solid var(--dsj-primary, #2f6bff);
  border-radius: 8px;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;

  &.lv-warning { border-left-color: var(--dsj-warning, #e6a23c); }
  &.lv-danger { border-left-color: var(--dsj-danger, #dc2626); }
}

.nc-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--dsj-text-3, #8a919f);
  .nc-icon { font-size: 13px; color: var(--dsj-primary, #2f6bff); }
  .nc-biz { color: var(--dsj-text-2, #5b6472); font-weight: 500; }
  .nc-count {
    padding: 0 6px;
    height: 18px;
    line-height: 18px;
    border-radius: 9px;
    background: var(--dsj-primary-soft, #eef2ff);
    color: var(--dsj-primary, #2f6bff);
    font-size: 11px;
  }
  .nc-time { margin-left: auto; }
  .nc-close { margin-left: 2px; padding: 2px; height: 20px; width: 20px; }
}

.nc-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--dsj-text-1, #1f2329);
  line-height: 18px;
  cursor: pointer;
  /* 标题最多两行，超出省略（卡片不能被长标题撑爆） */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  &:hover { color: var(--dsj-primary, #2f6bff); }
}

.nc-body {
  font-size: 12px;
  line-height: 18px;
  color: var(--dsj-text-2, #5b6472);
  cursor: pointer;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.nc-foot {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}

.nc-more {
  pointer-events: auto;
  text-align: center;
  font-size: 12px;
  color: var(--dsj-primary, #2f6bff);
  background: #fff;
  border: 1px dashed var(--dsj-border, #dcdfe6);
  border-radius: 8px;
  padding: 6px 10px;
  cursor: pointer;
  &:hover { background: var(--dsj-primary-soft, #eef2ff); }
}

/* 进入/退出动画：从右侧滑入；**没有自动消失**，只有用户点关闭才走 leave */
.nc-enter-active,
.nc-leave-active { transition: all 0.22s ease; }
.nc-enter-from,
.nc-leave-to { opacity: 0; transform: translateX(20px); }
.nc-move { transition: transform 0.22s ease; }
</style>
