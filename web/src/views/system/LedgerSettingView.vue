<template>
  <PageContainer title="台账设置" sub="给已有台账页面挂「只读动态 Tab」：绑定数据源 + 一条只读 SQL + 中文列映射">
    <div class="card placeholder">
      <el-alert type="info" :closable="false" show-icon title="定义层已就绪，配置界面在下一步接入">
        <div class="lines">
          <div>· 数据表：<code>ledger_dynamic_def</code> / <code>ledger_dynamic_col</code>（迁移 <code>0021</code>）</div>
          <div>· 操作码：<code>ledger_dynamic:read / write / delete / verify</code>（默认只授管理员）</div>
          <div>· 查看端不新增页面/菜单：动态台账继承宿主台账页面的权限</div>
        </div>
      </el-alert>
      <div class="hint text-3">
        本页在配置表单与试跑接口就绪后可用；在此之前不会显示任何台账配置，也不会影响已有台账页面。
      </div>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import PageContainer from '@/components/common/PageContainer.vue'
</script>

<style scoped>
.placeholder { padding: 16px 20px; }
.lines { margin-top: 6px; line-height: 1.9; }
.hint { margin-top: 12px; font-size: 12px; }
</style>
