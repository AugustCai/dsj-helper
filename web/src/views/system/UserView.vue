<template>
  <PageContainer title="用户与角色" sub="账号、角色授权与资源交接">
    <el-tabs v-model="tab" class="main-tabs">
      <!-- ===================== 用户管理 ===================== -->
      <el-tab-pane label="用户列表" name="users">
        <div class="toolbar">
          <el-input v-model="q.keyword" placeholder="用户名 / 姓名 / 邮箱" clearable style="width: 220px" :prefix-icon="Search" @keyup.enter="reloadUsers" @clear="reloadUsers" />
          <el-tree-select
            v-model="q.org_id"
            :data="orgTree"
            placeholder="组织"
            clearable
            check-strictly
            :props="{ label: 'name', children: 'children' }" node-key="id"
            style="width: 160px"
            @change="reloadUsers"
          />
          <el-select v-model="q.role_id" placeholder="角色" clearable style="width: 140px" @change="reloadUsers">
            <el-option v-for="r in roles" :key="r.id" :label="r.name" :value="r.id" />
          </el-select>
          <el-select v-model="q.status" placeholder="状态" clearable style="width: 110px" @change="reloadUsers">
            <el-option label="启用" :value="1" />
            <el-option label="禁用" :value="0" />
          </el-select>
          <el-button :icon="Search" @click="reloadUsers">查询</el-button>
          <div class="spacer" />
          <el-button type="primary" :icon="Plus" v-has-perm="'user:manage'" @click="openEdit()">新建用户</el-button>
        </div>

        <div class="card no-pad">
          <el-table v-loading="usersLoading" :data="users" size="default" row-key="id" empty-text="暂无用户">
            <el-table-column label="用户" min-width="200">
              <template #default="{ row }">
                <div class="flex gap-8">
                  <UserAvatar :name="row.display_name" :size="28" />
                  <div>
                    <div class="bold">{{ row.display_name }}</div>
                    <div class="text-3 text-12 mono">{{ row.username }}</div>
                  </div>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="组织" width="150" show-overflow-tooltip>
              <template #default="{ row }">{{ row.org_name || orgName(row.org_id) || '-' }}</template>
            </el-table-column>
            <el-table-column label="角色" min-width="180">
              <template #default="{ row }">
                <el-tag v-for="r in roleNames(row)" :key="r" size="small" effect="plain" :type="r === 'admin' || r === '系统管理员' ? 'danger' : 'info'" class="mr-4">
                  {{ r }}
                </el-tag>
                <span v-if="!roleNames(row).length" class="text-3">-</span>
              </template>
            </el-table-column>
            <el-table-column label="数据范围" width="110">
              <template #default="{ row }">{{ labelOf(DATA_SCOPES, row.data_scope || 'SELF') }}</template>
            </el-table-column>
            <el-table-column label="联系方式" width="180" show-overflow-tooltip>
              <template #default="{ row }">
                <div class="text-2 text-12">{{ row.email || '-' }}</div>
                <div class="text-3 text-12">{{ row.phone || '' }}</div>
              </template>
            </el-table-column>
            <el-table-column label="最近登录" width="140">
              <template #default="{ row }"><RelativeTime :value="row.last_login_at" /></template>
            </el-table-column>
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="row.status === 0 ? 'info' : 'success'">{{ row.status === 0 ? '已禁用' : '启用' }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="200" fixed="right">
              <template #default="{ row }">
                <div class="row-actions">
                  <el-link type="primary" :underline="false" v-has-perm="'user:manage'" @click="openEdit(row)">编辑</el-link>
                  <el-dropdown trigger="click" @command="(c: string) => onUserCmd(c, row)">
                    <el-link :underline="false">更多</el-link>
                    <template #dropdown>
                      <el-dropdown-menu>
                        <el-dropdown-item command="toggle">{{ row.status === 0 ? '启用账号' : '禁用账号' }}</el-dropdown-item>
                        <el-dropdown-item command="reset">重置密码</el-dropdown-item>
                        <el-dropdown-item v-if="row.id !== auth.user?.id" command="forceLogout">强制下线</el-dropdown-item>
                        <el-dropdown-item command="handover">资源与任务交接</el-dropdown-item>
                        <el-dropdown-item command="audit">查看操作日志</el-dropdown-item>
                        <el-dropdown-item v-if="row.username !== 'admin'" command="delete" divided>删除用户</el-dropdown-item>
                      </el-dropdown-menu>
                    </template>
                  </el-dropdown>
                </div>
              </template>
            </el-table-column>
          </el-table>
          <div class="pager">
            <span class="pager-tip">共 {{ usersTotal }} 个账号</span>
            <el-pagination
              v-model:current-page="q.page"
              v-model:page-size="q.page_size"
              :total="usersTotal"
              :page-sizes="[20, 50, 100]"
              layout="sizes, prev, pager, next"
              background
              @current-change="loadUsers"
              @size-change="reloadUsers"
            />
          </div>
        </div>
      </el-tab-pane>

      <!-- ===================== 角色管理 ===================== -->
      <!-- 授权不在本页做：统一在「权限配置」(/system/access)——
           那里才有勾操作自动补页面/菜单的级联、菜单树维护与角色预览。
           本 tab 只负责角色本身的增删改（名称/标识/数据范围）。 -->
      <el-tab-pane label="角色管理" name="roles">
        <div class="card">
          <div class="card-head">
            <div class="flex gap-8">
              <h3 class="card-title">角色</h3>
              <el-tag size="small" effect="plain" type="info">{{ roles.length }} 个</el-tag>
            </div>
            <div class="head-extra">
              <el-link type="primary" :underline="false" @click="$router.push('/system/access')">
                去「权限配置」给角色授权（菜单 / 页面 / 操作）→
              </el-link>
              <el-button size="small" :icon="Refresh" @click="reloadRoles">重载</el-button>
              <el-button size="small" :icon="Plus" v-has-perm="'role:manage'" @click="openRole()">新建角色</el-button>
            </div>
          </div>

          <el-alert type="info" :closable="false" show-icon class="mt-8">
            角色决定<b>权限</b>（能看哪些页面、能做什么操作），授权请在
            <el-link type="primary" :underline="false" @click="$router.push('/system/access')">权限配置</el-link>
            里按页面/操作勾选；数据范围（本人/本组/全部）在角色上配置。
          </el-alert>

          <el-table :data="roles" v-loading="rolesLoading" class="mt-12" row-key="id">
            <el-table-column prop="name" label="角色名" min-width="140" />
            <el-table-column prop="code" label="标识" width="140">
              <template #default="{ row }"><span class="mono text-12">{{ row.code }}</span></template>
            </el-table-column>
            <el-table-column label="数据范围" width="120">
              <template #default="{ row }">
                <el-tag size="small" effect="plain">{{ labelOf(DATA_SCOPES, row.data_scope) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="用户数" width="90">
              <template #default="{ row }">{{ row.user_count ?? 0 }} 人</template>
            </el-table-column>
            <el-table-column label="已授权" width="100">
              <template #default="{ row }">
                <el-link
                  type="primary"
                  :underline="false"
                  @click="$router.push('/system/access')"
                >{{ (row.permission_codes || []).length }} 项</el-link>
              </template>
            </el-table-column>
            <el-table-column label="类型" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="row.is_builtin ? 'warning' : 'info'" effect="plain">
                  {{ row.is_builtin ? '内置' : '自定义' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="description" label="说明" min-width="200" show-overflow-tooltip />
            <el-table-column label="操作" width="170" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" v-has-perm="'role:manage'" @click="openRole(row)">编辑</el-button>
                <el-button
                  v-if="!row.is_builtin"
                  link
                  type="danger"
                  v-has-perm="'role:manage'"
                  @click="removeRole(row)"
                >删除</el-button>
              </template>
            </el-table-column>
            <template #empty><EmptyState description="暂无角色" :image-size="60" /></template>
          </el-table>
        </div>
      </el-tab-pane>
    </el-tabs>

    <!-- 用户编辑抽屉 -->
    <el-drawer v-model="editVisible" :title="editing ? '编辑用户' : '新建用户'" size="520px" :close-on-click-modal="false">
      <el-form ref="formRef" :model="form" :rules="formRules" label-width="96px">
        <el-form-item label="用户名" prop="username">
          <el-input v-model="form.username" :disabled="!!editing" placeholder="登录账号，字母数字下划线" />
        </el-form-item>
        <el-form-item label="姓名" prop="display_name"><el-input v-model="form.display_name" /></el-form-item>
        <el-form-item v-if="!editing" label="初始密码" prop="password">
          <el-input v-model="form.password" type="password" show-password placeholder="至少 8 位" />
        </el-form-item>
        <el-form-item label="组织">
          <el-tree-select
            v-model="form.org_id"
            :data="orgTree"
            placeholder="选择组织"
            clearable
            check-strictly
            :props="{ label: 'name', children: 'children' }" node-key="id"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="角色" prop="role_ids">
          <el-select v-model="form.role_ids" multiple placeholder="选择角色（可多选）" style="width: 100%">
            <el-option v-for="r in roles" :key="r.id" :label="r.name" :value="r.id" />
          </el-select>
          <div class="form-hint">角色决定权限点；多角色取并集</div>
        </el-form-item>
        <el-form-item label="数据范围">
          <!-- 数据范围属于**角色**（sys_role.data_scope），用户这里是各角色取最宽的只读聚合值。
               历史上做成可编辑单选框 → 改了后端根本没有该字段 → 静默不生效（v1.12 修复）。 -->
          <el-tag type="info" effect="plain">{{ labelOf(DATA_SCOPES, form.data_scope) }}</el-tag>
          <div class="form-hint">
            数据范围由<b>角色</b>决定（多角色取最宽）。要改请到「角色管理」编辑对应角色的数据范围。
          </div>
        </el-form-item>
        <el-form-item label="邮箱">
          <el-input v-model="form.email" placeholder="用于通知" />
        </el-form-item>
        <el-form-item label="手机">
          <el-input v-model="form.phone" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
          <span class="form-hint inline">禁用后无法登录，其资源与任务保留</span>
        </el-form-item>
        <el-alert v-if="editing" type="info" :closable="false" show-icon
          title="人员离职/转岗请使用「资源与任务交接」把负责资源、计划、待办任务转移给他人" class="mt-8" />
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveUser">保存</el-button>
      </template>
    </el-drawer>

    <!-- 重置密码 -->
    <el-dialog v-model="pwdVisible" title="重置密码" width="420px">
      <el-form label-width="90px">
        <el-form-item label="用户"><span class="mono">{{ pwdUser?.username }}</span> · {{ pwdUser?.display_name }}</el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="newPwd" show-password placeholder="至少 8 位" />
        </el-form-item>
      </el-form>
      <el-alert type="warning" :closable="false" show-icon title="重置后该用户需用新密码重新登录，请线下告知本人" />
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="doResetPwd">确定重置</el-button>
      </template>
    </el-dialog>

    <!-- 交接 -->
    <el-dialog v-model="handoverVisible" title="资源与任务交接" width="520px">
      <el-alert type="info" :closable="false" show-icon class="mb-12"
        :title="`把 ${handoverUser?.display_name || ''} 名下资源、巡检计划、待办任务转交给指定成员`" />
      <el-form label-width="100px">
        <el-form-item label="接收人">
          <el-select v-model="handoverTo" filterable placeholder="选择接收人" style="width: 100%">
            <el-option
              v-for="u in users.filter((x) => x.id !== handoverUser?.id)"
              :key="u.id"
              :label="`${u.display_name} · ${u.username}`"
              :value="u.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="交接范围">
          <el-checkbox-group v-model="handoverScopes">
            <el-checkbox value="resources">负责的资源</el-checkbox>
            <el-checkbox value="plans">巡检计划</el-checkbox>
            <el-checkbox value="tasks">待办任务</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="完成后">
          <el-radio-group v-model="handoverDisable">
            <el-radio :value="false">保留账号</el-radio>
            <el-radio :value="true">同时禁用该账号</el-radio>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="handoverVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" :disabled="!handoverTo" @click="doHandover">执行交接</el-button>
      </template>
    </el-dialog>

    <!-- 角色编辑 -->
    <el-dialog v-model="roleVisible" :title="roleEditing ? '编辑角色' : '新建角色'" width="460px">
      <el-form ref="roleFormRef" :model="roleForm" :rules="roleRules" label-width="80px">
        <el-form-item label="角色名" prop="name"><el-input v-model="roleForm.name" placeholder="如：数据运维" /></el-form-item>
        <el-form-item label="标识" prop="code">
          <el-input v-model="roleForm.code" :disabled="!!roleEditing" class="mono" placeholder="如 data_ops" />
          <div class="form-hint">
            {{ roleEditing ? '标识创建后不可修改' : '小写字母开头，可含小写字母/数字/下划线；admin、leader、operator 为内置标识' }}
          </div>
        </el-form-item>
        <el-form-item label="数据范围" prop="data_scope">
          <el-select v-model="roleForm.data_scope" style="width: 100%">
            <el-option v-for="s in DATA_SCOPES" :key="s.value" :label="s.label" :value="s.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="说明"><el-input v-model="roleForm.description" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="roleVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveRole">保存</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { Plus, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { del, post, put, safeGet, safePage } from '@/api/http'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { queryToForm } from '@/utils/common'
import { DATA_SCOPES, labelOf } from '@/utils/constants'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const tab = ref<'users' | 'roles'>((route.query.tab as any) || 'users')

// ---------------- 组织 / 角色选项 ----------------
const orgTree = ref<any[]>([])
const roles = ref<any[]>([])

const rolesLoading = ref(false)

async function loadOptions() {
  rolesLoading.value = true
  const [orgs, rs] = await Promise.all([
    safeGet<any>('/orgs', { tree: true }, []),
    safeGet<any>('/roles', undefined, []),
  ]).finally(() => {
    rolesLoading.value = false
  })
  orgTree.value = Array.isArray(orgs) ? orgs : (orgs as any)?.items || []
  const list = Array.isArray(rs) ? rs : (rs as any)?.items || []
  roles.value = list.map((r: any) => ({ ...r, code: r.code || r.role_code }))
}

function orgName(id?: number) {
  if (!id) return ''
  let name = ''
  const walk = (nodes: any[]) => {
    for (const n of nodes) {
      if (n.id === id) name = n.name
      if (n.children) walk(n.children)
    }
  }
  walk(orgTree.value)
  return name
}

// ---------------- 用户列表 ----------------
// 查询条件与后端 `GET /users` 入参对齐：状态用 `status`（1/0），角色用 `role_code`
const q = reactive<any>({ page: 1, page_size: 20, keyword: '', org_id: undefined, role_id: undefined, status: undefined })
const users = ref<any[]>([])
const usersTotal = ref(0)
const usersLoading = ref(false)

async function loadUsers() {
  usersLoading.value = true
  try {
    const params: Record<string, any> = {
      page: q.page,
      page_size: q.page_size,
      keyword: q.keyword || undefined,
      org_id: q.org_id ?? undefined,
      status: q.status ?? undefined,
    }
    const role = roles.value.find((r: any) => r.id === q.role_id)
    if (role?.code) params.role_code = role.code
    const res = await safePage<any>('/users', JSON.parse(JSON.stringify(params)))
    users.value = res.items || []
    usersTotal.value = res.total || 0
  } finally {
    usersLoading.value = false
  }
}

function reloadUsers() {
  q.page = 1
  loadUsers()
}

function roleNames(row: any) {
  if (Array.isArray(row.roles)) return row.roles.map((r: any) => (typeof r === 'string' ? r : r.name))
  if (Array.isArray(row.role_names)) return row.role_names
  if (row.role_name) return [row.role_name]
  return []
}

// ---------------- 用户编辑 ----------------
const editVisible = ref(false)
const editing = ref<any>(null)
const saving = ref(false)
const formRef = ref<FormInstance>()
const form = reactive<any>({
  username: '',
  display_name: '',
  password: '',
  org_id: undefined,
  role_ids: [] as number[],
  data_scope: 'SELF',
  email: '',
  phone: '',
  enabled: true,
})
const formRules: FormRules = {
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    { pattern: /^[a-zA-Z0-9_]{3,32}$/, message: '3-32 位字母、数字或下划线', trigger: 'blur' },
  ],
  display_name: [{ required: true, message: '请输入姓名', trigger: 'blur' }],
  password: [{ min: 8, message: '至少 8 位', trigger: 'blur' }],
  role_ids: [{ required: true, message: '请至少选择一个角色', trigger: 'change' }],
}

function openEdit(row?: any) {
  editing.value = row || null
  Object.assign(form, {
    username: row?.username || '',
    display_name: row?.display_name || '',
    password: '',
    org_id: row?.org_id,
    role_ids: row ? (row.role_ids || (row.roles || []).map((r: any) => (typeof r === 'object' ? r.id : r))) : [],
    data_scope: row?.data_scope || 'SELF',
    email: row?.email || '',
    phone: row?.phone || '',
    enabled: row ? row.status !== 0 : true,
  })
  editVisible.value = true
  formRef.value?.clearValidate?.()
}

async function saveUser() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    /* ⚠️ 字段必须与后端 `UserUpdateIn` 对齐（v1.12 修复）：
     * 后端只认 `role_codes: string[]`，而表单里是 `role_ids: number[]`（角色 id）。
     * 历史上直接把 `{...form}` 原样提交 → 后端 `role_codes` 为 None → **静默跳过角色更新**，
     * 接口仍回 200，前端提示"保存成功"，但角色其实没变（真实踩到：cairz 改组长不生效）。
     * 这里显式把 role_ids 换成 role_codes，并剔除后端不认识的字段。
     */
    const roleCodes = (form.role_ids || [])
      .map((id: number) => roles.value.find((r: any) => r.id === id)?.code)
      .filter((c: any): c is string => Boolean(c))
    const payload: any = {
      display_name: form.display_name,
      email: form.email || null,
      phone: form.phone || null,
      org_id: form.org_id ?? null,
      role_codes: roleCodes,
      // 后端状态字段是 status（1 启用 / 0 禁用），不是 enabled
      status: form.enabled ? 1 : 0,
    }
    if (editing.value) {
      await put(`/users/${editing.value.id}`, payload)
    } else {
      payload.username = form.username
      payload.password = form.password
      await post('/users', payload)
    }
    ElMessage.success('已保存')
    editVisible.value = false
    loadUsers()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

async function onUserCmd(cmd: string, row: any) {
  if (cmd === 'toggle') {
    try {
      /* ⚠️ 后端字段是 `status`（1 启用 / 0 禁用），不是 `enabled`。
       * 历史上提交 `{enabled: ...}` 被 Pydantic 静默忽略 → 提示已启用/禁用但实际没变（v1.12 修复）。 */
      const nextStatus = row.status === 0 ? 1 : 0
      await put(`/users/${row.id}`, { status: nextStatus })
      ElMessage.success(nextStatus === 1 ? '已启用' : '已禁用')
      loadUsers()
    } catch {
      /* toast */
    }
    return
  }
  if (cmd === 'reset') {
    pwdUser.value = row
    newPwd.value = ''
    pwdVisible.value = true
    return
  }
  if (cmd === 'forceLogout') {
    try {
      await ElMessageBox.confirm(
        `确定强制「${row.display_name || row.username}」下线吗？该用户当前登录状态将立即失效，需要重新登录。`,
        '强制下线',
        { confirmButtonText: '强制下线', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    try {
      await post(`/users/${row.id}/force-logout`)
      ElMessage.success('已强制下线')
    } catch {
      /* toast */
    }
    return
  }
  if (cmd === 'handover') {
    handoverUser.value = row
    handoverTo.value = undefined
    handoverScopes.value = ['resources', 'plans', 'tasks']
    handoverDisable.value = false
    handoverVisible.value = true
    return
  }
  if (cmd === 'audit') {
    // hash 路由下必须走 router.push（window.open('/system/audit') 会丢掉 # 前缀、整页 404）；
    // 审计日志已并入「系统日志」的 audit tab，按行筛选的操作人参数是 `user_id`
    router.push({ path: '/system/logs', query: { tab: 'audit', user_id: String(row.id) } })
    return
  }
  if (cmd === 'delete') {
    try {
      const { value } = await ElMessageBox.prompt(`删除用户不可恢复。请输入用户名「${row.username}」确认`, '删除用户', {
        confirmButtonText: '删除',
        inputValidator: (v: string) => (v === row.username ? true : '输入不一致'),
      })
      void value
      await del(`/users/${row.id}`)
      ElMessage.success('已删除')
      loadUsers()
    } catch {
      /* 取消 */
    }
  }
}

// ---------------- 重置密码 ----------------
const pwdVisible = ref(false)
const pwdUser = ref<any>(null)
const newPwd = ref('')

async function doResetPwd() {
  if (!newPwd.value || newPwd.value.length < 8) return ElMessage.warning('新密码至少 8 位')
  saving.value = true
  try {
    await post(`/users/${pwdUser.value.id}/reset-password`, { password: newPwd.value })
    ElMessage.success('密码已重置')
    pwdVisible.value = false
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

// ---------------- 交接 ----------------
const handoverVisible = ref(false)
const handoverUser = ref<any>(null)
const handoverTo = ref<number>()
const handoverScopes = ref<string[]>(['resources', 'plans', 'tasks'])
const handoverDisable = ref(false)

async function doHandover() {
  saving.value = true
  try {
    await post(`/users/${handoverUser.value.id}/handover`, {
      to_user_id: handoverTo.value,
      scopes: handoverScopes.value,
      disable_source: handoverDisable.value,
    })
    ElMessage.success('交接完成')
    handoverVisible.value = false
    loadUsers()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

// ---------------- 角色列表（授权请在「权限配置」页做） ----------------
/**
 * 本页**不再做权限授权**。
 *
 * 历史上有两套授权入口（本页的"角色与权限"矩阵 + 「权限配置」页），走的是两套后端逻辑：
 * 本页直接写 `sys_role_permission`（**没有级联**），而三层权限要求"勾操作必须同时有页面码+菜单码"。
 * 结果两个入口互相覆盖，勾了操作却看不到菜单 —— 这正是本轮要修的 bug。
 * 现在授权统一在 `/system/access`：级联 + 防锁死 + 角色预览都在那里，本页只保留角色自身信息。
 */
async function reloadRoles() {
  await loadOptions()
}

// ---------------- 角色编辑 ----------------
const roleVisible = ref(false)
const roleEditing = ref<any>(null)
const roleFormRef = ref<FormInstance>()
const roleForm = reactive<any>({ name: '', code: '', data_scope: 'SELF', description: '' })
// 与后端 RoleCreateIn 对齐：code 小写字母开头、2-32 位，内置标识不可占用
const BUILTIN_ROLE_CODES = ['admin', 'leader', 'operator']
const roleRules: FormRules = {
  name: [
    { required: true, message: '请输入角色名', trigger: 'blur' },
    { max: 64, message: '最多 64 个字符', trigger: 'blur' },
  ],
  code: [
    { required: true, message: '请输入角色标识', trigger: 'blur' },
    {
      pattern: /^[a-z][a-z0-9_]{1,31}$/,
      message: '小写字母开头，含小写字母/数字/下划线，长度 2-32',
      trigger: 'blur',
    },
    {
      // 内置标识只能"新建时禁止"，**编辑时必须放行** ——
      // 编辑内置角色（组长/运维人员等）时 code 本来就是 admin/leader/operator，
      // 无条件拦会让用户根本改不了内置角色的名称/说明/数据范围（真实踩到）。
      // 编辑态 code 输入框已是 disabled，不会出现"改标识"的路径。
      validator: (_r: any, v: string, cb: (e?: Error) => void) => {
        if (roleEditing.value) return cb()
        return BUILTIN_ROLE_CODES.includes((v || '').trim())
          ? cb(new Error('admin、leader、operator 为内置标识，请换一个'))
          : cb()
      },
      trigger: 'blur',
    },
  ],
  data_scope: [{ required: true, message: '请选择数据范围', trigger: 'change' }],
}

function openRole(r?: any) {
  roleEditing.value = r || null
  Object.assign(roleForm, {
    name: r?.name || '',
    code: r?.code || r?.role_code || '',
    data_scope: r?.data_scope || 'SELF',
    description: r?.description || '',
  })
  roleFormRef.value?.clearValidate()
  roleVisible.value = true
}

async function saveRole() {
  if (!roleFormRef.value) return
  const ok = await roleFormRef.value.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    const payload: any = {
      name: roleForm.name.trim(),
      data_scope: roleForm.data_scope,
      description: roleForm.description || null,
    }
    if (roleEditing.value) await put(`/roles/${roleEditing.value.id}`, payload)
    else await post('/roles', { ...payload, code: roleForm.code.trim().toLowerCase() })
    ElMessage.success(roleEditing.value ? '已保存' : '角色已创建，请在右侧权限矩阵勾选权限后保存')
    roleVisible.value = false
    // 新建后 roles 里会多一个角色，权限矩阵按 id 合并，不会丢已有勾选
    await reloadRoles()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

async function removeRole(r: any) {
  try {
    await ElMessageBox.confirm(
      `确定删除角色「${r.name}」？该角色下的权限配置会一并删除，此操作不可撤销。`,
      '删除角色',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await del(`/roles/${r.id}`)
    ElMessage.success('角色已删除')
    await reloadRoles()
  } catch {
    /* toast（409：内置角色 / 仍有用户绑定） */
  }
}

function resetPasswordInput() {
  newPwd.value = ''
}

onMounted(async () => {
  queryToForm({ ...route.query } as any, ['keyword'], q)
  await loadOptions()
  await loadUsers()
  resetPasswordInput()
})
</script>

<style scoped lang="scss">
.no-pad { padding: 0; }
.mr-4 { margin-right: 4px; }
.main-tabs :deep(.el-tabs__header) { margin-bottom: 12px; }
.role-layout { display: grid; grid-template-columns: 260px minmax(0, 1fr); gap: 16px; align-items: start; }
.role-list { padding: 12px; }
.role-item {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 10px 12px; border-radius: 6px; cursor: pointer;
  &:hover { background: #f7f9fc; }
  &.active { background: var(--dsj-primary-soft); }
  .ri-main { min-width: 0; }
}
.matrix-card { min-width: 0; }
.matrix-tip { margin-top: -4px; line-height: 18px; }
.form-hint.inline { margin-left: 8px; }
@media (max-width: 1200px) { .role-layout { grid-template-columns: minmax(0, 1fr); } }
</style>
