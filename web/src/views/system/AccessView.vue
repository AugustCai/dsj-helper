<template>
  <PageContainer
    title="权限配置"
    sub="菜单 / 页面 / 操作 三层权限：左侧维护菜单树，中间按页面/操作给角色授权，右上可「以此角色预览」侧栏效果"
  >
    <template #actions>
      <el-tag v-if="!status.strict" type="warning" effect="dark" size="small">
        过渡模式（ACCESS_STRICT=off）：新权限暂不拦截，确认授权后请改回 strict
      </el-tag>
      <el-button :icon="Refresh" :loading="loading" @click="loadAll(true)">重载</el-button>
      <el-button v-if="status.can_manage_catalog" :icon="Connection" @click="doSync(true)">检查代码差异</el-button>
      <el-button v-if="status.can_manage_catalog" type="primary" plain :icon="Upload" :loading="syncing" @click="doSync(false)">
        同步到库
      </el-button>
    </template>

    <div class="layout">
      <!-- ============ 左：菜单树 ============ -->
      <div class="card menu-card">
        <div class="card-head">
          <h3 class="card-title">菜单</h3>
          <el-button v-if="status.can_manage_menu" size="small" :icon="Plus" @click="openMenuDialog()">新建</el-button>
        </div>
        <div class="tip text-12 text-3">
          菜单树存在数据库，改完立即生效。内置菜单只能改名/排序/移动，不能删除。
        </div>
        <el-tree
          ref="treeRef"
          :data="menuTreeData"
          node-key="menu_key"
          :props="{ label: 'title', children: 'children' }"
          default-expand-all
          highlight-current
          :expand-on-click-node="false"
          class="menu-tree"
          @node-click="onMenuClick"
        >
          <template #default="{ data }">
            <span class="tree-row" :class="{ dim: data.status === 0 }">
              <el-icon v-if="data.icon" class="tree-icon"><component :is="iconOf(data.icon)" /></el-icon>
              <span class="tree-title">{{ data.title }}</span>
              <el-tag v-if="data.is_group" size="small" type="info" effect="plain">分组</el-tag>
              <el-tag v-else-if="data.page_key" size="small" effect="plain" class="page-tag">{{ data.page_key }}</el-tag>
              <el-tag v-if="data.status === 0" size="small" type="danger" effect="plain">停用</el-tag>
              <el-tag v-if="data.source === 'ui'" size="small" type="warning" effect="plain">自建</el-tag>
              <span v-if="status.can_manage_menu" class="tree-ops" @click.stop>
                <el-link type="primary" :underline="false" @click="openMenuDialog(data as any)">编辑</el-link>
                <el-link
                  v-if="!data.is_builtin"
                  type="danger"
                  :underline="false"
                  @click="removeMenu(data as any)"
                >删除</el-link>
              </span>
            </span>
          </template>
        </el-tree>
        <EmptyState v-if="!menuTreeData.length && !loading" description="暂无菜单" :image-size="60" />
      </div>

      <!-- ============ 右：授权矩阵 ============ -->
      <div class="card grant-card">
        <div class="card-head">
          <h3 class="card-title">页面 / 操作 授权</h3>
          <div class="head-extra">
            <el-select v-model="previewRoleId" placeholder="以此角色预览侧栏" clearable size="small" style="width: 190px" @change="onPreviewChange">
              <el-option v-for="r in roles" :key="r.id" :label="`${r.name}（${r.code}）`" :value="r.id" />
            </el-select>
            <el-button size="small" :disabled="!dirty || !status.can_manage_grant" :loading="saving" type="primary" @click="saveAll">
              保存授权{{ dirty ? '（有改动）' : '' }}
            </el-button>
            <el-button size="small" :disabled="!dirty" @click="reloadGrants">撤销改动</el-button>
          </div>
        </div>

        <el-alert type="info" :closable="false" show-icon class="mt-8">
          {{ catalog.hint || '勾选操作会自动带上其所属页面与菜单；取消页面/菜单会级联取消其下操作。' }}
        </el-alert>

        <el-tabs v-model="tab" class="mt-8">
          <el-tab-pane :label="`按页面（${catalog.pages.length}）`" name="pages" />
          <el-tab-pane :label="`按权限码（${allCodes}）`" name="codes" />
        </el-tabs>

        <!-- 按页面分组：页面一行 + 操作若干行 -->
        <div v-if="tab === 'pages'" v-loading="loading" class="matrix-wrap">
          <div class="matrix">
            <div class="m-head">
              <div class="m-cell name-col">页面 / 操作</div>
              <div v-for="r in roles" :key="r.id" class="m-cell role-col" :class="{ disabled: !status.can_manage_grant }">
                <div class="bold">{{ r.name }}</div>
                <div class="text-3 text-11">{{ r.code }}<span v-if="r.user_count"> · {{ r.user_count }}人</span></div>
              </div>
            </div>

            <div v-for="page in catalog.pages" :key="page.page_key" class="page-block">
              <div class="m-row page-row">
                <div class="m-cell name-col">
                  <el-icon class="mr-4"><component :is="iconOf(page.icon || 'Document')" /></el-icon>
                  <span class="bold">{{ page.name }}</span>
                  <span class="mono text-3 text-11">{{ page.path }}</span>
                  <el-tag v-if="page.hidden_in_menu" size="small" type="info" effect="plain">不进侧栏</el-tag>
                  <span v-if="!page.page_perm" class="text-3 text-11">（人人可见）</span>
                </div>
                <div v-for="r in roles" :key="r.id" class="m-cell role-col">
                  <el-tooltip v-if="page.page_perm" :content="permTip(page.page_perm, r)" placement="top">
                    <el-checkbox
                      :model-value="checked(r.id, page.page_perm.code)"
                      :disabled="!status.can_manage_grant"
                      @change="(v: any) => toggle(r.id, page.page_perm!.code, !!v)"
                    />
                  </el-tooltip>
                  <span v-else class="text-3">—</span>
                </div>
              </div>

              <div v-for="act in page.actions" :key="act.action_key" class="m-row op-row">
                <div class="m-cell name-col indent">
                  <span>{{ act.name }}</span>
                  <span class="mono text-3 text-11">{{ act.code }}</span>
                  <span v-if="act.description" class="text-3 text-11 act-desc">{{ act.description }}</span>
                </div>
                <div v-for="r in roles" :key="r.id" class="m-cell role-col">
                  <el-tooltip v-if="act.perm" :content="permTip(act.perm, r)" placement="top">
                    <el-checkbox
                      :model-value="checked(r.id, act.code)"
                      :disabled="!status.can_manage_grant"
                      @change="(v: any) => toggle(r.id, act.code, !!v)"
                    />
                  </el-tooltip>
                  <span v-else class="text-3">—</span>
                </div>
              </div>
              <div v-if="!page.actions.length" class="m-row op-row">
                <div class="m-cell name-col indent text-3 text-11">该页面没有可配置操作</div>
              </div>
            </div>
          </div>
        </div>

        <!-- 按权限码平铺（高级视图：菜单码 / 页面码 / 操作码 全量） -->
        <div v-else v-loading="loading" class="matrix-wrap">
          <div class="matrix">
            <div class="m-head">
              <div class="m-cell name-col">权限码</div>
              <div v-for="r in roles" :key="r.id" class="m-cell role-col">
                <div class="bold">{{ r.name }}</div>
                <div class="text-3 text-11">{{ r.code }}</div>
              </div>
            </div>
            <template v-for="group in codeGroups" :key="group.group">
              <div class="m-row group-row">
                <div class="m-cell name-col bold">{{ group.group }}</div>
                <div v-for="r in roles" :key="r.id" class="m-cell role-col">
                  <el-checkbox
                    :model-value="groupState(group, r.id).all"
                    :indeterminate="groupState(group, r.id).partial"
                    :disabled="!status.can_manage_grant"
                    @change="(v: any) => toggleGroup(group, r.id, !!v)"
                  />
                </div>
              </div>
              <div v-for="item in group.items" :key="item.code" class="m-row op-row">
                <div class="m-cell name-col indent">
                  <span>{{ item.name }}</span>
                  <span class="mono text-3 text-11">{{ item.code }}</span>
                  <el-tag size="small" effect="plain" :type="item.perm_type === 'menu' ? 'warning' : item.perm_type === 'page' ? 'success' : 'info'">
                    {{ item.perm_type === 'menu' ? '菜单' : item.perm_type === 'page' ? '页面' : '操作' }}
                  </el-tag>
                </div>
                <div v-for="r in roles" :key="r.id" class="m-cell role-col">
                  <el-checkbox
                    :model-value="checked(r.id, item.code)"
                    :disabled="!status.can_manage_grant"
                    @change="(v: any) => toggle(r.id, item.code, !!v)"
                  />
                </div>
              </div>
            </template>
          </div>
        </div>

        <div class="foot text-12 text-3">
          提示：管理员角色（is_admin）恒有全部权限，不受此表约束；授权保存后<b>立即生效</b>（用户无需重新登录）。
        </div>
      </div>
    </div>

    <!-- ============ 菜单编辑弹窗 ============ -->
    <el-dialog v-model="menuDialog" :title="menuEditing ? '编辑菜单' : '新建菜单'" width="560px">
      <el-form ref="menuFormRef" :model="menuForm" label-width="104px">
        <el-form-item label="菜单标识" prop="menu_key" :rules="[{ required: !menuEditing, message: '请输入菜单标识', trigger: 'blur' }]">
          <el-input v-model="menuForm.menu_key" :disabled="!!menuEditing" placeholder="menu.custom.1（已存在的菜单不可改标识）" class="mono" />
          <div class="form-hint">以 <code>menu.</code> 开头；叶子菜单建议 <code>menu.&lt;页面标识&gt;</code></div>
        </el-form-item>
        <el-form-item label="显示名称" prop="title" :rules="[{ required: true, message: '请输入显示名称', trigger: 'blur' }]">
          <el-input v-model="menuForm.title" placeholder="如：值班日报" />
        </el-form-item>
        <el-form-item label="类型">
          <el-radio-group v-model="menuForm.is_group" :disabled="!!menuForm.page_key">
            <el-radio-button :value="false">菜单（指向页面）</el-radio-button>
            <el-radio-button :value="true">分组（可展开）</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="!menuForm.is_group" label="指向页面">
          <el-select v-model="menuForm.page_key" clearable filterable placeholder="选择页面（为空=暂不指向）" style="width: 100%">
            <el-option v-for="p in catalog.pages" :key="p.page_key" :label="`${p.name}（${p.page_key}）`" :value="p.page_key" />
          </el-select>
        </el-form-item>
        <el-form-item label="上级菜单">
          <el-select v-model="menuForm.parent_menu_key" clearable filterable placeholder="无（顶层）" style="width: 100%">
            <el-option v-for="m in groupMenus" :key="m.menu_key" :label="`${m.title}（${m.menu_key}）`" :value="m.menu_key" />
          </el-select>
        </el-form-item>
        <el-form-item label="图标">
          <el-input v-model="menuForm.icon" placeholder="Element Plus 图标名，如 Calendar" />
          <div class="form-hint">留空则用页面自带图标；图标名见 https://element-plus.org/zh-CN/component/icon.html</div>
        </el-form-item>
        <el-form-item label="排序">
          <el-input-number v-model="menuForm.sort" :min="0" :max="9999" />
          <span class="form-hint inline">数字越小越靠上</span>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="menuForm.statusBool" />
          <span class="form-hint inline">停用后不显示，但已授权的权限保留</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="menuDialog = false">取消</el-button>
        <el-button type="primary" :loading="menuSaving" @click="saveMenu">保存</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { Connection, Plus, Refresh, Upload } from '@element-plus/icons-vue'
import * as Icons from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type FormInstance } from 'element-plus'
import { computed, markRaw, onMounted, reactive, ref, type Component } from 'vue'

import {
  createMenu,
  fetchAccessCatalog,
  fetchAccessStatus,
  fetchRolePermissions,
  fetchRoles,
  removeMenu as removeMenuApi,
  saveRolePermissions,
  syncAccess,
  updateMenu,
  type AccessCatalog,
  type AccessMenu,
  type AccessPerm,
  type AccessStatus,
  type RoleBrief,
} from '@/api/access'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import { useAuthStore } from '@/stores/auth'
import { useMenuStore } from '@/stores/menu'

const auth = useAuthStore()
const menuStore = useMenuStore()

const loading = ref(false)
const saving = ref(false)
const syncing = ref(false)
const tab = ref<'pages' | 'codes'>('pages')
const previewRoleId = ref<number | null>(null)

const status = ref<AccessStatus>({
  strict: true,
  can_manage_grant: false,
  can_manage_menu: false,
  can_manage_catalog: false,
  can_preview: false,
  stats: {},
})
const catalog = ref<AccessCatalog>({ menus: [], pages: [], groups: [], hint: '', stats: {} })
const roles = ref<RoleBrief[]>([])
/** 角色 id → 已授权码集合（当前编辑态） */
const grants = reactive<Record<number, Set<string>>>({})
/** 角色 id → 已保存快照（用于 dirty 判断与撤销） */
const savedGrants = reactive<Record<number, string[]>>({})

function iconOf(name: string): Component {
  const c = (Icons as unknown as Record<string, Component>)[name]
  return markRaw(c || Icons.Menu)
}

const menuTreeData = computed(() => {
  const byKey = new Map<string, any>()
  const roots: any[] = []
  const sorted = [...catalog.value.menus].sort((a, b) => a.sort - b.sort || a.menu_key.localeCompare(b.menu_key))
  for (const m of sorted) byKey.set(m.menu_key, { ...m, children: [] })
  for (const node of byKey.values()) {
    const parent = node.parent_menu_key ? byKey.get(node.parent_menu_key) : null
    if (parent) parent.children.push(node)
    else roots.push(node)
  }
  return roots
})

const groupMenus = computed(() => catalog.value.menus.filter((m) => m.is_group))

/** 「按权限码」视图：把菜单/页面/操作码按分组平铺 */
const codeGroups = computed(() => {
  const items: { code: string; name: string; group: string; perm_type: string }[] = []
  const seen = new Set<string>()
  const push = (p: AccessPerm | null | undefined) => {
    if (!p || seen.has(p.code)) return
    seen.add(p.code)
    items.push({ code: p.code, name: p.name, group: permGroupOf(p), perm_type: p.perm_type })
  }
  for (const m of catalog.value.menus) push(m.perm)
  for (const pg of catalog.value.pages) {
    push(pg.page_perm)
    for (const a of pg.actions) push(a.perm)
  }
  const order = catalog.value.groups || []
  const buckets = new Map<string, typeof items>()
  for (const it of items) {
    if (!buckets.has(it.group)) buckets.set(it.group, [])
    buckets.get(it.group)!.push(it)
  }
  return [...buckets.entries()]
    .sort((a, b) => {
      const ia = order.indexOf(a[0])
      const ib = order.indexOf(b[0])
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
    })
    .map(([group, list]) => ({ group, items: list }))
})

const allCodes = computed(() => codeGroups.value.reduce((n, g) => n + g.items.length, 0))

function permGroupOf(p: AccessPerm): string {
  // 页面/操作码按所属页面分组（后端 list_catalog 已按页面组织，这里只需就近取）
  for (const pg of catalog.value.pages) {
    if (pg.page_perm?.code === p.code) return pg.module_key
    if (pg.actions.some((a) => a.code === p.code)) return pg.module_key
  }
  for (const m of catalog.value.menus) if (m.perm?.code === p.code) return 'menu'
  return '其他'
}

const dirty = computed(() =>
  roles.value.some((r) => {
    const cur = [...(grants[r.id] || [])].sort().join(',')
    const saved = [...(savedGrants[r.id] || [])].sort().join(',')
    return cur !== saved
  }),
)

function checked(roleId: number, code: string) {
  return grants[roleId]?.has(code) || false
}

function permTip(p: AccessPerm, r: RoleBrief) {
  return `${r.name} → ${p.name}（${p.code}）`
}

function toggle(roleId: number, code: string, on: boolean) {
  if (!grants[roleId]) grants[roleId] = new Set()
  if (on) grants[roleId].add(code)
  else grants[roleId].delete(code)
  // 让 dirty 这类依赖 Set 的 computed 能感知变化（Vue 对 Set 的原地修改变更追踪不可靠）
  grants[roleId] = new Set(grants[roleId])
}

function groupState(group: { group: string; items: { code: string }[] }, roleId: number) {
  const codes = group.items.map((i) => i.code)
  const set = grants[roleId] || new Set<string>()
  const hit = codes.filter((c) => set.has(c)).length
  return { all: hit > 0 && hit === codes.length, partial: hit > 0 && hit < codes.length }
}

function toggleGroup(group: { group: string; items: { code: string }[] }, roleId: number, on: boolean) {
  for (const item of group.items) toggle(roleId, item.code, on)
}

// ---------------------------------------------------------------- 数据加载
async function loadRoles() {
  roles.value = await fetchRoles().catch(() => [] as RoleBrief[])
}

async function reloadGrants() {
  await Promise.all(
    roles.value.map(async (r) => {
      const res = await fetchRolePermissions(r.id).catch(() => null)
      const codes = res?.permission_codes || []
      grants[r.id] = new Set(codes)
      savedGrants[r.id] = [...codes]
    }),
  )
}

async function loadAll(force = false) {
  loading.value = true
  try {
    const [st, cat] = await Promise.all([fetchAccessStatus(), fetchAccessCatalog().catch(() => null)])
    if (st) status.value = st
    if (cat) catalog.value = cat
    if (force || !roles.value.length) await loadRoles()
    await reloadGrants()
  } finally {
    loading.value = false
  }
}

// ---------------------------------------------------------------- 保存授权
async function saveAll() {
  if (!status.value.can_manage_grant) {
    ElMessage.warning('缺少「角色与授权」权限（role:manage），无法保存')
    return
  }
  saving.value = true
  try {
    const autoChecked: string[] = []
    const warnings: string[] = []
    for (const r of roles.value) {
      const cur = [...(grants[r.id] || [])]
      const saved = savedGrants[r.id] || []
      if ([...cur].sort().join(',') === [...saved].sort().join(',')) continue
      const res = await saveRolePermissions(r.id, cur)
      autoChecked.push(...(res.auto_checked || []))
      if (res.warning) warnings.push(`${r.name}：${res.warning}`)
    }
    await reloadGrants()
    // 授权变化会影响自己的菜单：立即重拉服务端菜单，让改动"看得见"
    await menuStore.refresh()
    await auth.reloadPermissions()
    const tip = autoChecked.length
      ? `已保存；自动补上了 ${[...new Set(autoChecked)].length} 个所属页面/菜单权限`
      : '已保存，相关用户立即生效'
    ElMessage.success(tip)
    for (const w of warnings) ElMessage.warning(w)
  } catch {
    /* 拦截器已提示（含 409「最后一个权限管理员不可剥夺」） */
  } finally {
    saving.value = false
  }
}

// ---------------------------------------------------------------- 角色预览
async function onPreviewChange(roleId: number | null) {
  if (roleId && !status.value.can_preview) {
    ElMessage.warning('缺少「角色预览」权限（access:preview）')
    previewRoleId.value = null
    return
  }
  await menuStore.preview(roleId || null)
  ElMessage.info(roleId ? '侧栏已按该角色渲染（预览中）' : '已退出预览')
}

// ---------------------------------------------------------------- 菜单维护
const treeRef = ref<any>()
const menuDialog = ref(false)
const menuSaving = ref(false)
const menuEditing = ref<AccessMenu | null>(null)
const menuFormRef = ref<FormInstance>()
const menuForm = reactive<any>({
  menu_key: '',
  title: '',
  is_group: false,
  page_key: null,
  parent_menu_key: null,
  icon: '',
  sort: 100,
  statusBool: true,
})

function onMenuClick() {
  /* 仅选中高亮，无展开动作 */
}

function openMenuDialog(row?: AccessMenu) {
  menuEditing.value = row || null
  Object.assign(menuForm, {
    menu_key: row?.menu_key || 'menu.',
    title: row?.title || '',
    is_group: !!row?.is_group,
    page_key: row?.page_key || null,
    parent_menu_key: row?.parent_menu_key || null,
    icon: row?.icon || '',
    sort: row?.sort ?? 100,
    statusBool: row ? row.status === 1 : true,
  })
  menuDialog.value = true
  menuFormRef.value?.clearValidate?.()
}

async function saveMenu() {
  const ok = await menuFormRef.value?.validate().catch(() => false)
  if (!ok) return
  menuSaving.value = true
  try {
    const payload: any = {
      title: menuForm.title.trim(),
      is_group: !!menuForm.is_group,
      page_key: menuForm.is_group ? null : menuForm.page_key || null,
      parent_menu_key: menuForm.parent_menu_key || null,
      icon: menuForm.icon || null,
      sort: Number(menuForm.sort) || 0,
      status: menuForm.statusBool ? 1 : 0,
    }
    if (menuEditing.value) {
      await updateMenu(menuEditing.value.menu_key, payload)
    } else {
      await createMenu({ ...payload, menu_key: (menuForm.menu_key || '').trim() })
    }
    ElMessage.success('已保存')
    menuDialog.value = false
    catalog.value = (await fetchAccessCatalog()) || catalog.value
    await menuStore.refresh()
  } catch {
    /* 拦截器已提示 */
  } finally {
    menuSaving.value = false
  }
}

async function removeMenu(row: AccessMenu) {
  try {
    await ElMessageBox.confirm(
      `确定删除菜单「${row.title}」？删除后该菜单对所有角色消失（对应权限码一并删除），不可撤销。`,
      '删除菜单',
      { type: 'warning', confirmButtonText: '删除' },
    )
  } catch {
    return
  }
  try {
    await removeMenuReq(row.menu_key)
    ElMessage.success('已删除')
    catalog.value = (await fetchAccessCatalog()) || catalog.value
    await menuStore.refresh()
  } catch {
    /* 拦截器已提示 */
  }
}

// 本地 removeMenu(row) 是"带确认框的删除动作"，api 版本导入时已别名为 removeMenuApi，
// 二者名字不再冲突（历史上同名导致 TS2440 + 递归误调风险）
async function removeMenuReq(menuKey: string) {
  await removeMenuApi(menuKey)
}

// ---------------------------------------------------------------- 代码 → 库 同步
async function doSync(dryRun: boolean) {
  syncing.value = true
  try {
    const res = await syncAccess(dryRun)
    if (dryRun) {
      const lines = [
        `权限码：${(res.new_perm_codes || []).length}`,
        `菜单：${(res.new_menus || []).length}`,
        `页面：${(res.new_pages || []).length}`,
        `操作：${(res.new_actions || []).length}`,
      ].join('　')
      const detail = [
        ...(res.new_menus || []).map((x) => `菜单 ${x}`),
        ...(res.new_pages || []).map((x) => `页面 ${x}`),
        ...(res.new_actions || []).map((x) => `操作 ${x}`),
        ...(res.new_perm_codes || []).map((x) => `码 ${x}`),
      ]
      ElMessageBox.alert(detail.length ? `<pre style="max-height:320px;overflow:auto">${detail.join('\n')}</pre>` : '库与代码一致，无需同步', lines, {
        dangerouslyUseHTMLString: true,
      })
    } else {
      ElMessage.success('已同步到库（只增不删）')
      await loadAll(true)
      await menuStore.refresh()
    }
  } catch {
    /* 拦截器已提示 */
  } finally {
    syncing.value = false
  }
}

onMounted(() => loadAll())
</script>

<style scoped lang="scss">
.layout {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
@media (max-width: 1100px) {
  .layout { grid-template-columns: 1fr; }
}
.menu-card, .grant-card { padding: 12px 16px 16px; }
.tip { margin: 4px 0 8px; line-height: 18px; }
.menu-tree {
  --el-tree-node-hover-bg-color: #f5f8ff;
  max-height: calc(100vh - 260px);
  overflow: auto;
}
.tree-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  min-width: 0;
  &.dim { opacity: 0.55; }
}
.tree-icon { font-size: 14px; color: var(--dsj-text-2); }
.tree-title { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.page-tag { font-family: ui-monospace, monospace; font-size: 11px; }
.tree-ops {
  margin-left: auto;
  display: none;
  gap: 8px;
  font-size: 12px;
  white-space: nowrap;
}
.menu-tree :deep(.el-tree-node__content:hover) .tree-ops { display: inline-flex; }
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.head-extra { display: flex; align-items: center; gap: 8px; }
.matrix-wrap { max-height: calc(100vh - 380px); overflow: auto; }
.matrix { border: 1px solid var(--dsj-border-soft); border-radius: var(--dsj-radius); overflow: hidden; }
.m-head, .m-row { display: flex; align-items: center; }
.m-head { background: #fafbfc; border-bottom: 1px solid var(--dsj-border-soft); position: sticky; top: 0; z-index: 2; }
.m-cell { padding: 8px 12px; min-height: 40px; display: flex; align-items: center; gap: 8px; }
.name-col { flex: 1; min-width: 260px; }
.role-col {
  width: 150px; justify-content: center; text-align: center; flex-direction: column;
  &.disabled { opacity: 0.6; }
}
.page-row {
  background: #f7f9fc;
  border-top: 1px solid var(--dsj-border-soft);
}
.op-row { border-top: 1px solid #f7f8fa; }
.op-row:hover { background: #fafbff; }
.indent { padding-left: 28px; }
.act-desc { max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.group-row { background: #eef2fb; border-top: 1px solid var(--dsj-border-soft); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.foot { margin-top: 10px; line-height: 18px; }
</style>
