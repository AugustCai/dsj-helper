/**
 * 专项文档库控制器（网盘式交互的全部状态与动作）。
 *
 * 拆成 composable 的原因：`ProjectDetailView.vue` 已经要处理 6 个 tab 的数据与能力判定，
 * 若把目录浏览/上传队列/多选/批量/拖拽都塞进页面，页面会变成 2000 行难以维护的面条。
 * 这里只做「文档库」这一段，页面只负责把返回的对象绑到模板上。
 *
 * 三条硬约束（AGENTS.md §4.2 / docs/20 §10.2 / §10.7）：
 * 1. **上传走 `uploadDocument`（multipart + `onUploadProgress`）**，逐个串行、单文件失败不影响其它；
 *    **禁止拖入文件夹**（浏览器不提供目录路径）→ 明确提示"请上传文件"。
 * 2. **下载/预览走鉴权 blob**（`downloadDocument` / `fetchDocumentBlob`），由 `api/project.ts` 封装；
 *    **绝不**把 `/api/v1/...` 写进 `<iframe src>` / `<img src>`。
 * 3. **按钮显隐只看 `capabilities`**：`upload` / `edit` / `delete_doc` / `purge_doc` / `download`。
 *    后端在已归档/已到期时已经把写能力剔除，前端**不要**自己判 `status`。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, reactive, ref, type Ref } from 'vue'

import { errorMessage } from '@/api/http'
import {
  createFolder,
  deleteFolder,
  downloadDocument,
  fetchFolderTree,
  listDocuments,
  listTrash,
  moveDocument,
  purgeDocument,
  restoreDocument,
  trashDocument,
  updateDocument,
  updateFolder,
  uploadDocument,
  type DocKind,
  type DocumentListQuery,
  type FolderTree,
  type ProjectCapability,
  type ProjectDocument,
  type ProjectFolderNode,
  type UploadConflictPolicy,
} from '@/api/project'
import { useDocKindStore } from '@/stores/docKind'
import type { UploadItem } from '@/views/project/components/UploadQueuePanel.vue'
import { canEditDoc, kindOfDoc } from '@/views/project/components/docMeta'

export const PAGE_SIZE = 50

/** `el-table` 插槽的 `row` 是 `DefaultRow`（无字段类型），操作函数按宽松视图收参再取值 */
type DocLike = Partial<ProjectDocument>

export interface SearchState {
  keyword: string
  kind: '' | DocKind
  sort: string
}

export function useDocLibrary(projectId: Ref<number>, caps: Ref<ProjectCapability[]>) {
  const docKind = useDocKindStore()
  const has = (c: ProjectCapability) => caps.value.includes(c)
  const canUpload = computed(() => has('upload'))
  const canEdit = computed(() => has('edit'))
  const canDelete = computed(() => has('delete_doc'))
  const canPurge = computed(() => has('purge_doc'))
  const canDownload = computed(() => has('download'))

  /* ================================================================== 文件夹树 */
  const tree = ref<FolderTree | null>(null)
  const treeLoading = ref(false)
  const folderId = ref<number | null>(null)

  async function loadTree() {
    treeLoading.value = true
    try {
      tree.value = await fetchFolderTree(projectId.value)
      // 当前选中的文件夹被删了（别人删的）→ 回到根目录，避免"选中项不存在"
      if (folderId.value != null && !findFolder(folderId.value)) folderId.value = null
    } catch {
      tree.value = null
    } finally {
      treeLoading.value = false
    }
  }

  function findFolder(id: number): ProjectFolderNode | null {
    const walk = (list: ProjectFolderNode[]): ProjectFolderNode | null => {
      for (const n of list) {
        if (n.id === id) return n
        const hit = walk(n.children || [])
        if (hit) return hit
      }
      return null
    }
    return walk(tree.value?.folders || [])
  }

  /** 当前文件夹路径（面包屑用；根目录返回 `[]`） */
  const folderPath = computed<ProjectFolderNode[]>(() => {
    const id = folderId.value
    if (id == null) return []
    const path: ProjectFolderNode[] = []
    const walk = (list: ProjectFolderNode[], trail: ProjectFolderNode[]): boolean => {
      for (const n of list) {
        if (n.id === id) {
          path.push(...trail, n)
          return true
        }
        if (n.children?.length && walk(n.children, [...trail, n])) return true
      }
      return false
    }
    walk(tree.value?.folders || [], [])
    return path
  })

  const currentFolder = computed<ProjectFolderNode | null>(() => {
    const p = folderPath.value
    return p.length ? p[p.length - 1] : null
  })

  /** 当前目录的直接子文件夹 */
  const subFolders = computed<ProjectFolderNode[]>(() => {
    if (folderId.value == null) return tree.value?.folders || []
    return currentFolder.value?.children || []
  })

  const treeTruncated = computed(() => !!tree.value?.truncated)

  /* ================================================================== 文档列表 */
  const docs = ref<ProjectDocument[]>([])
  const total = ref(0)
  const page = ref(1)
  const loading = ref(false)
  const loadError = ref('')
  const search = reactive<SearchState>({ keyword: '', kind: '', sort: '-updated_at' })
  const selected = ref<ProjectDocument[]>([])

  function currentQuery(): DocumentListQuery {
    const q: DocumentListQuery = {
      page: page.value,
      page_size: PAGE_SIZE,
      sort: search.sort || undefined,
    }
    if (search.keyword.trim()) q.keyword = search.keyword.trim()
    if (search.kind) q.kind = search.kind
    if (search.keyword.trim() || search.kind) {
      // 搜索跨文件夹（在专项内全局搜），并保持在当前文件夹时仍能过滤出结果
      if (folderId.value != null) q.folder_id = folderId.value
      else q.root_only = true
    } else if (folderId.value != null) {
      q.folder_id = folderId.value
    } else {
      q.root_only = true
    }
    return q
  }

  async function loadDocs() {
    loading.value = true
    loadError.value = ''
    try {
      const res = await listDocuments(projectId.value, currentQuery())
      docs.value = res.items || []
      total.value = res.total ?? docs.value.length
      // 分页/筛选后清空选择，避免"选中的行已不在列表里"却还能批量操作
      setSelectedIds([])
    } catch (e) {
      docs.value = []
      total.value = 0
      // 静默兜底会把"接口挂了"伪装成"没有文档"，这里必须显式区分（docs/http.ts 的告警）
      loadError.value = errorMessage(e)
    } finally {
      loading.value = false
    }
  }

  async function reloadAll() {
    await Promise.all([loadTree(), loadDocs()])
  }

  function selectFolder(id: number | null) {
    folderId.value = id
    page.value = 1
    void loadDocs()
  }

  function doSearch() {
    page.value = 1
    void loadDocs()
  }

  function onPage(p: number) {
    page.value = p
    void loadDocs()
  }

  const isSearching = computed(() => !!search.keyword.trim() || !!search.kind)

  /* ================================================================== 上传队列 */
  const uploadQueue = ref<UploadItem[]>([])
  const uploading = ref(false)
  /** 上传目标（拖拽到某个文件夹/上传按钮所在目录） */
  const uploadTarget = ref<number | null>(null)
  const conflictPolicy = ref<UploadConflictPolicy>('rename')
  let uidSeed = 0
  /** uid → File（非响应式：File 是浏览器对象，塞进 reactive 很重） */
  const fileMap = new Map<string, File>()

  function nextUid() {
    uidSeed += 1
    return `u${Date.now()}_${uidSeed}`
  }

  const activeUpload = computed(() => uploading.value)
  const hasFailedUploads = computed(() => uploadQueue.value.some((i) => i.status === 'failed'))

  /** 加入队列（`folderId` 缺省 = 当前目录） */
  function enqueue(files: File[], folderIdOverride?: number | null) {
    const limitBytes = docKind.uploadLimitBytes
    const batchMax = docKind.uploadBatchMax || 20
    const target = folderIdOverride === undefined ? folderId.value : folderIdOverride
    let list = files
    if (list.length > batchMax) {
      ElMessage.warning(`单次最多上传 ${batchMax} 个文件，已只取前 ${batchMax} 个`)
      list = list.slice(0, batchMax)
    }
    const items: UploadItem[] = []
    for (const f of list) {
      const uid = nextUid()
      if (f.size > limitBytes) {
        items.push({
          uid,
          name: f.name,
          size: f.size,
          folderId: target,
          status: 'failed',
          percent: 0,
          error: `文件超过单文件上限 ${docKind.uploadLimitMb} MB`,
        })
        continue
      }
      items.push({ uid, name: f.name, size: f.size, folderId: target, status: 'queued', percent: 0 })
    }
    // 文件对象放在非响应式 Map 里（File 是浏览器对象，放进 reactive 会很重）
    items.forEach((it, idx) => {
      if (it.status === 'queued') fileMap.set(it.uid, list[idx])
    })
    // 新一轮上传：清掉上一轮已完成的条目（失败的保留，方便重试）
    uploadQueue.value = [...uploadQueue.value.filter((i) => i.status !== 'done'), ...items]
    uploadTarget.value = target
    void runQueue()
  }

  /** 串行执行队列（逐个上传，单文件失败不影响其它） */
  async function runQueue() {
    if (uploading.value) return
    uploading.value = true
    try {
      for (;;) {
        const next = [...uploadQueue.value].reverse().find((i) => i.status === 'queued')
        if (!next) break
        const file = fileMap.get(next.uid)
        if (!file) {
          next.status = 'failed'
          next.error = '文件已失效，请重新选择'
          continue
        }
        next.status = 'uploading'
        next.percent = 0
        try {
          const created = await uploadDocument(projectId.value, file, {
            folderId: next.folderId,
            onConflict: conflictPolicy.value,
            onUploadProgress: (pct) => {
              next.percent = Math.max(next.percent, Math.min(99, pct))
            },
          })
          next.percent = 100
          next.status = 'done'
          next.dedup = Boolean((created as unknown as { deduplicated?: boolean })?.deduplicated)
          fileMap.delete(next.uid)
        } catch (e) {
          next.status = 'failed'
          next.error = errorMessage(e)
        }
      }
    } finally {
      uploading.value = false
    }
    // 有成功的就刷新列表（失败的留在队列里等着重试）
    if (uploadQueue.value.some((i) => i.status === 'done')) {
      await Promise.all([loadDocs(), loadTree()])
    }
    const failed = uploadQueue.value.filter((i) => i.status === 'failed').length
    if (failed) ElMessage.warning(`${failed} 个文件上传失败，可在上传队列里重试`)
  }

  function retryUpload(uid: string) {
    const it = uploadQueue.value.find((i) => i.uid === uid)
    if (!it || it.status !== 'failed') return
    if (!fileMap.has(uid)) {
      ElMessage.warning('原文件已失效，请重新拖入/选择上传')
      return
    }
    it.status = 'queued'
    it.error = ''
    it.percent = 0
    void runQueue()
  }

  function retryAllFailed() {
    let n = 0
    for (const it of uploadQueue.value) {
      if (it.status === 'failed' && fileMap.has(it.uid)) {
        it.status = 'queued'
        it.error = ''
        it.percent = 0
        n++
      }
    }
    if (!n) {
      ElMessage.warning('没有可重试的文件（原文件已失效，请重新拖入）')
      return
    }
    void runQueue()
  }

  function skipUpload(uid: string) {
    const it = uploadQueue.value.find((i) => i.uid === uid)
    if (!it) return
    if (it.status === 'uploading') {
      // axios 没有直接的 abort 通道（uploadDocument 未暴露 signal），这里只标记为"已取消"，
      // 请求会继续在后台完成，完成后不再计入队列展示——**必须说明**，不能让用户以为真的中断了
      it.status = 'canceled'
      ElMessage.info('已从队列移除；已发出的请求会在后台完成，可稍后刷新列表查看')
    } else {
      it.status = 'canceled'
    }
  }

  function removeUpload(uid: string) {
    uploadQueue.value = uploadQueue.value.filter((i) => i.uid !== uid)
    fileMap.delete(uid)
  }

  function clearFinishedUploads() {
    uploadQueue.value = uploadQueue.value.filter((i) => i.status !== 'done' && i.status !== 'canceled')
  }

  /* ================================================================== 选择 / 批量 */
  /**
   * 选中态有**两个视图共享**（需求 1/4）：
   * - `selection`：选中的**文档对象**（保留一轮"最近一次在列表里看到的顺序"，批量操作按它串行）；
   * - `selectedIds`：文档 id 集合，列表（el-table 的 selection 一定要回填 `:reserve-selection`）与
   *   网格卡片（卡片自己不带 selection 列）都用它判断"这张卡是不是选中的"。
   *
   * 为什么要 id 集合：网格视图没有 el-table 的 selection 列，若只看 `selected` 数组，
   * 切换视图后勾选会"看不见但还在"，批量操作时用户完全不知道会删哪些。
   * `setSelectedIds` 是唯一写入口，保证两个状态永远一致（不会出现"选中 3 个、操作 2 个"）。
   */
  const selectedIds = ref<number[]>([])
  function setSelectedIds(ids: number[]) {
    const uniq = Array.from(new Set(ids.filter((n) => typeof n === 'number')))
    selectedIds.value = uniq
    // 保留对象顺序：已选中的按新顺序在前，其余（不在当前列表里）丢掉
    const byId = new Map<number, ProjectDocument>()
    for (const d of docs.value) byId.set(d.id, d)
    for (const d of selected.value) if (uniq.includes(d.id) && !byId.has(d.id)) byId.set(d.id, d)
    selected.value = uniq.map((id) => byId.get(id)).filter((d): d is ProjectDocument => !!d)
  }

  const allSelected = computed({
    get: () => docs.value.length > 0 && selected.value.length === docs.value.length,
    set: (v: boolean) => {
      setSelectedIds(v ? docs.value.map((d) => d.id) : [])
    },
  })
  const indeterminate = computed(() => selected.value.length > 0 && selected.value.length < docs.value.length)

  /** el-table 的 `selection-change`（列表视图） */
  function onSelectionChange(rows: ProjectDocument[]) {
    setSelectedIds(rows.map((r) => r.id))
  }

  /** 网格视图的勾选框 */
  function toggleDocById(id: number, checked: boolean) {
    if (checked) setSelectedIds([...selectedIds.value, id])
    else setSelectedIds(selectedIds.value.filter((x) => x !== id))
  }

  const isDocSelected = (id: number) => selectedIds.value.includes(id)

  function clearSelection() {
    setSelectedIds([])
  }

  /** 供页面在 `reloadAll` 之后回填 el-table 勾选（`toggleRowSelection`） */
  function selectedRows(): ProjectDocument[] {
    return [...selected.value]
  }

  /* ================================================================== 下载 */
  async function downloadOne(doc: DocLike) {
    if (!canDownload.value) {
      ElMessage.warning('当前没有下载权限')
      return
    }
    try {
      await downloadDocument(doc.id as number, doc.name)
    } catch (e) {
      ElMessage.error(`下载「${doc.name}」失败：${errorMessage(e)}`)
    }
  }

  /** 批量下载：**逐个串行**（并发会触发浏览器多文件拦截，也会打满带宽） */
  async function downloadSelected() {
    if (!selected.value.length) return
    if (!canDownload.value) {
      ElMessage.warning('当前没有下载权限')
      return
    }
    const list = [...selected.value]
    const tip = list.length > 3 ? `将逐个下载 ${list.length} 个文件，浏览器可能提示"是否允许下载多个文件"。` : `将下载 ${list.length} 个文件。`
    ElMessage.info(tip)
    let ok = 0
    const failed: string[] = []
    for (const d of list) {
      try {
        await downloadDocument(d.id as number, d.name)
        ok++
      } catch (e) {
        failed.push(`${d.name}：${errorMessage(e)}`)
      }
    }
    if (failed.length) ElMessage.warning(`${ok} 个已开始下载，${failed.length} 个失败：${failed[0]}`)
  }

  /* ================================================================== 重命名 / 删除 / 恢复 */
  async function renameDoc(doc: DocLike) {
    let name = doc.name
    try {
      const res = await ElMessageBox.prompt('新的文件名（含扩展名）', '重命名', {
        inputValue: doc.name,
        inputValidator: (v: string) => {
          const t = (v || '').trim()
          if (!t) return '文件名不能为空'
          if (/[/\\]/.test(t)) return '文件名不能包含 / 或 \\'
          return true
        },
        confirmButtonText: '保存',
        cancelButtonText: '取消',
      })
      name = (res.value || '').trim()
    } catch {
      return
    }
    if (name === doc.name) return
    try {
      await updateDocument(doc.id as number, { name })
      ElMessage.success('已重命名')
      await Promise.all([loadDocs(), loadTree()])
    } catch (e) {
      ElMessage.error(`重命名失败：${errorMessage(e)}`)
    }
  }

  async function trashOne(doc: DocLike) {
    if (!canDelete.value) {
      ElMessage.warning('当前没有删除权限')
      return
    }
    try {
      await trashDocument(doc.id as number)
      ElMessage.success(`「${doc.name}」已移入回收站（${docKind.trashDays} 天内可恢复）`)
      await Promise.all([loadDocs(), loadTree()])
    } catch (e) {
      ElMessage.error(`移入回收站失败：${errorMessage(e)}`)
    }
  }

  async function trashSelected() {
    if (!selected.value.length) return
    const n = selected.value.length
    try {
      await ElMessageBox.confirm(`将 ${n} 个文档移入回收站（${docKind.trashDays} 天内可恢复）。是否继续？`, '移入回收站', {
        type: 'warning',
        confirmButtonText: '移入回收站',
        cancelButtonText: '取消',
      })
    } catch {
      return
    }
    const list = [...selected.value]
    let ok = 0
    const failed: string[] = []
    for (const d of list) {
      try {
        await trashDocument(d.id as number)
        ok++
      } catch (e) {
        failed.push(`${d.name}：${errorMessage(e)}`)
      }
    }
    if (failed.length) ElMessage.warning(`${ok} 个已移入回收站，${failed.length} 个失败：${failed[0]}`)
    else ElMessage.success(`已把 ${ok} 个文档移入回收站`)
    await Promise.all([loadDocs(), loadTree()])
  }

  async function purgeOne(doc: DocLike) {
    if (!canPurge.value) {
      ElMessage.warning('只有负责人 / 专项管理员可以彻底删除')
      return
    }
    let input = ''
    try {
      const res = await ElMessageBox.prompt(
        `彻底删除不可恢复（含全部历史版本）。请输入文件名「${doc.name}」以确认：`,
        '彻底删除',
        {
          type: 'warning',
          confirmButtonText: '彻底删除',
          cancelButtonText: '取消',
          inputPlaceholder: doc.name,
          inputValue: '',
          inputValidator: (v: string) => ((v || '').trim() === doc.name ? true : '文件名不一致'),
        },
      )
      input = (res.value || '').trim()
    } catch {
      return
    }
    try {
      await purgeDocument(doc.id as number, input)
      ElMessage.success('已彻底删除')
      await Promise.all([loadDocs(), loadTree()])
    } catch (e) {
      ElMessage.error(`彻底删除失败：${errorMessage(e)}`)
    }
  }

  /** 从回收站恢复（列表里正常文档不会调用） */
  async function restoreOne(doc: DocLike) {
    try {
      await restoreDocument(doc.id as number)
      ElMessage.success('已恢复')
      await Promise.all([loadDocs(), loadTree()])
    } catch (e) {
      ElMessage.error(`恢复失败：${errorMessage(e)}`)
    }
  }

  /* ================================================================== 文件夹操作 */
  async function createFolderNamed(name: string, parentId: number | null) {
    const n = name.trim()
    if (!n) return false
    try {
      await createFolder(projectId.value, { name: n, parent_id: parentId })
      ElMessage.success(`已创建文件夹「${n}」`)
      await Promise.all([loadTree(), loadDocs()])
      return true
    } catch (e) {
      ElMessage.error(`新建文件夹失败：${errorMessage(e)}`)
      return false
    }
  }

  async function renameFolder(node: ProjectFolderNode, name: string) {
    const n = name.trim()
    if (!n || n === node.name) return false
    try {
      await updateFolder(node.id, { name: n })
      ElMessage.success('已重命名')
      await Promise.all([loadTree(), loadDocs()])
      return true
    } catch (e) {
      ElMessage.error(`重命名失败：${errorMessage(e)}`)
      return false
    }
  }

  async function removeFolder(node: ProjectFolderNode) {
    if (!canDelete.value && !canEdit.value) {
      ElMessage.warning('当前没有删除文件夹的权限')
      return
    }
    try {
      await ElMessageBox.confirm(
        `删除文件夹「${node.name}」？若文件夹非空，系统会要求二次确认后连同内容一起移入回收站。`,
        '删除文件夹',
        { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    try {
      await deleteFolder(node.id)
      ElMessage.success('文件夹已删除')
      await Promise.all([loadTree(), loadDocs()])
      return
    } catch (e) {
      const code = (e as { response?: { data?: { code?: string } } })?.response?.data?.code
      if (code === 'FOLDER_NOT_EMPTY') {
        try {
          await ElMessageBox.confirm(`文件夹「${node.name}」非空，继续删除会连同内部文件一起移入回收站。是否继续？`, '文件夹非空', {
            type: 'warning',
            confirmButtonText: '强制删除',
          })
        } catch {
          return
        }
        try {
          await deleteFolder(node.id, true)
          ElMessage.success('文件夹已强制删除')
          await Promise.all([loadTree(), loadDocs()])
        } catch (e2) {
          ElMessage.error(`删除失败：${errorMessage(e2)}`)
        }
        return
      }
      ElMessage.error(`删除失败：${errorMessage(e)}`)
    }
  }

  /**
   * 把文件夹移动到另一个文件夹（排除自身子树；后端 422 `CYCLE_MOVE` 兜底）。
   *
   * 拖拽移动（需求 4）与弹窗移动共用本函数：
   * - 目标是自己或自己的子孙 → **前端先拦**（不浪费一次 422）；后端仍会二次校验；
   * - 后端返回 422 `CYCLE_MOVE` → 换成用户能懂的话（"不能把文件夹移到它自己的子文件夹里"）。
   */
  async function moveFolderTo(node: ProjectFolderNode, targetId: number | null) {
    if (node.parent_id === targetId) {
      ElMessage.info('目标位置与当前相同')
      return false
    }
    if (targetId != null && isSelfOrDescendant(node, targetId)) {
      ElMessage.warning(`不能把文件夹「${node.name}」移到它自己或它的子文件夹里`)
      return false
    }
    try {
      await updateFolder(node.id, { parent_id: targetId })
      ElMessage.success(`文件夹「${node.name}」已移动`)
      await Promise.all([loadTree(), loadDocs()])
      return true
    } catch (e) {
      ElMessage.error(moveErrorText(e, '移动文件夹'))
      return false
    }
  }

  /** `targetId` 是否落在 `node` 自己/子孙里（用树数据判，不查后端） */
  function isSelfOrDescendant(node: ProjectFolderNode, targetId: number): boolean {
    if (node.id === targetId) return true
    const walk = (n: ProjectFolderNode): boolean => {
      for (const c of n.children || []) {
        if (c.id === targetId || walk(c)) return true
      }
      return false
    }
    return walk(node)
  }

  /** 移动失败的人话文案（`CYCLE_MOVE` / 同名冲突 / 其它走 `errorMessage`） */
  function moveErrorText(e: unknown, prefix: string): string {
    const code = (e as { response?: { data?: { code?: string } } })?.response?.data?.code
    if (code === 'CYCLE_MOVE') return '不能把文件夹移动到它自己的子文件夹里'
    if (code === 'NAME_CONFLICT') return `${prefix}失败：目标文件夹里已有同名文件或文件夹`
    return `${prefix}失败：${errorMessage(e)}`
  }

  /* ================================================================== 拖拽移动（需求 4） */
  /**
   * 正在拖拽的集合（保存在页面内存中，随拖拽结束清空）。
   * - `source`：`'list' | 'grid'`，记录拖拽从哪个视图发起（仅用于诊断/后续扩展）；
   * - 若拖起的行在勾选集合里 → 拖**整批勾选**（网盘通行行为：先勾 3 个再拖其中一个 = 移动这 3 个），
   *   否则只拖这一个。这个规则与 `DocGrid` 的 `dragPayload` 一致。
   * - 它**不参与**列表渲染依赖：只有 `draggingDocIds/draggingFolderIds` 这两个 computed 被模板读取。
   */
  const dragState = reactive<{ active: boolean; source: 'list' | 'grid' | null; docs: ProjectDocument[]; folders: ProjectFolderNode[] }>({
    active: false,
    source: null,
    docs: [],
    folders: [],
  })

  /** 开始拖：由列表行 / 网格卡片的 `dragstart` 调用 */
  function beginDrag(source: 'list' | 'grid', payload: { docs?: ProjectDocument[]; folders?: ProjectFolderNode[] }) {
    const docsIn = payload.docs || []
    const foldersIn = payload.folders || []
    const docs =
      docsIn.length === 1 && selectedIds.value.includes(docsIn[0].id) && selectedIds.value.length > 1
        ? selected.value.filter((d) => selectedIds.value.includes(d.id))
        : docsIn
    dragState.active = true
    dragState.source = source
    dragState.docs = docs
    dragState.folders = foldersIn
  }

  function endDrag() {
    dragState.active = false
    dragState.source = null
    dragState.docs = []
    dragState.folders = []
  }

  /** 拖拽中的文档 id / 文件夹 id（网格卡片半透明、列表行高亮用） */
  const draggingDocIds = computed(() => (dragState.active ? dragState.docs.map((d) => d.id) : []))
  const draggingFolderIds = computed(() => (dragState.active ? dragState.folders.map((f) => f.id) : []))

  /**
   * 拖拽移动：**先把"拖了什么、拖到哪"算清楚，再由页面弹确认框**。
   * 本函数只做参数整理与预检（同位置、空集合），不弹窗、不发请求——
   * 因为"批量移动要确认"是产品交互，放在页面里更直观。
   */
  function planDragMove(docsToMove: ProjectDocument[], foldersToMove: ProjectFolderNode[], target: ProjectFolderNode | null):
    | { docs: ProjectDocument[]; folders: ProjectFolderNode[]; targetId: number | null; targetName: string }
    | null {
    const targetId = target ? target.id : null
    const docs = docsToMove.filter((d) => (d.folder_id ?? null) !== targetId)
    const folders = foldersToMove.filter((f) => f.id !== targetId && f.parent_id !== targetId)
    if (!docs.length && !folders.length) return null
    return { docs, folders, targetId, targetName: target ? target.name : '全部文件' }
  }

  /** 执行拖拽移动（确认后调用）：文档逐个 `moveDocument`，文件夹 `updateFolder(parent_id)` */
  async function applyDragMove(plan: { docs: ProjectDocument[]; folders: ProjectFolderNode[]; targetId: number | null; targetName: string }) {
    const { docs: docList, folders: folderList, targetId } = plan
    let ok = 0
    const failed: string[] = []
    for (const d of docList) {
      try {
        await moveDocument(d.id, targetId)
        ok++
      } catch (e) {
        failed.push(`「${d.name}」${moveErrorText(e, '移动')}`)
      }
    }
    for (const f of folderList) {
      // 已在前端判过的非法移动（如移到自己的子树）也要计入失败，避免"说移动了 n 个"但实际没动
      if (targetId != null && (f.id === targetId || isSelfOrDescendant(f, targetId))) {
        failed.push(`「${f.name}」不能移到它自己或它的子文件夹里`)
        continue
      }
      try {
        await updateFolder(f.id, { parent_id: targetId })
        ok++
      } catch (e) {
        failed.push(`「${f.name}」${moveErrorText(e, '移动')}`)
      }
    }
    clearSelection()
    await Promise.all([loadDocs(), loadTree()])
    if (failed.length) {
      ElMessage.warning(`${ok} 项已移动，${failed.length} 项失败：${failed[0]}`)
      return false
    }
    ElMessage.success(`已把 ${ok} 项移动到「${plan.targetName}」`)
    return true
  }

  /* ================================================================== 批量移动 */

  /** 移动单个/批量文档 -> 目标文件夹（**逐个串行**调 `moveDocument`，单条失败不影响其它） */
  async function moveDocsTo(list: ProjectDocument[], targetId: number | null) {
    if (!list.length) return
    if (targetId != null && list.every((d) => (d.folder_id ?? null) === targetId)) {
      ElMessage.info('目标文件夹与当前位置相同')
      return
    }
    let ok = 0
    const failed: string[] = []
    for (const d of list) {
      // 已在目标目录的文件直接跳过（否则后端可能给出"同名冲突"这种无意义报错）
      if ((d.folder_id ?? null) === targetId) {
        ok++
        continue
      }
      try {
        await moveDocument(d.id, targetId)
        ok++
      } catch (e) {
        failed.push(`${d.name}：${errorMessage(e)}`)
      }
    }
    if (failed.length) ElMessage.warning(`${ok} 个已移动，${failed.length} 个失败：${failed[0]}`)
    else ElMessage.success(`已移动 ${ok} 个文档`)
    await Promise.all([loadDocs(), loadTree()])
  }

  async function moveSelected(targetId: number | null) {
    const list = [...selected.value]
    if (!list.length) return
    if (targetId != null && list.every((d) => (d.folder_id ?? null) === targetId)) {
      ElMessage.info('目标文件夹与当前位置相同')
      return
    }
    let ok = 0
    const failed: string[] = []
    for (const d of list) {
      try {
        await moveDocument(d.id as number, targetId)
        ok++
      } catch (e) {
        failed.push(`${d.name}：${errorMessage(e)}`)
      }
    }
    if (failed.length) ElMessage.warning(`${ok} 个已移动，${failed.length} 个失败：${failed[0]}`)
    else ElMessage.success(`已移动 ${ok} 个文档`)
    await Promise.all([loadDocs(), loadTree()])
  }

  /* ================================================================== 回收站计数（菜单徽标） */
  const trashCount = ref<number | null>(null)
  async function loadTrashCount() {
    if (!canDelete.value) {
      trashCount.value = null
      return
    }
    try {
      const res = await listTrash(projectId.value, { page: 1, page_size: 1 })
      trashCount.value = res.total || 0
    } catch {
      trashCount.value = null
    }
  }

  function kindOfName(name: string): DocKind {
    return docKind.kindOf(name)
  }

  return {
    // 能力
    canUpload,
    canEdit,
    canDelete,
    canPurge,
    canDownload,
    // 树
    tree,
    folderTree: tree,
    treeLoading,
    treeTruncated,
    folderId,
    folderPath,
    currentFolder,
    subFolders,
    findFolder,
    loadTree,
    selectFolder,
    // 列表
    docs,
    total,
    page,
    pageSize: PAGE_SIZE,
    loading,
    loadError,
    search,
    isSearching,
    loadDocs,
    reloadAll,
    doSearch,
    onPage,
    // 选择
    selected,
    selectedIds,
    setSelectedIds,
    isDocSelected,
    toggleDocById,
    selectedRows,
    allSelected,
    indeterminate,
    onSelectionChange,
    clearSelection,
    // 上传
    uploadQueue,
    uploading: activeUpload,
    hasFailedUploads,
    enqueue,
    retryUpload,
    retryAllFailed,
    skipUpload,
    removeUpload,
    clearFinishedUploads,
    conflictPolicy,
    // 操作
    downloadOne,
    downloadSelected,
    renameDoc,
    trashOne,
    trashSelected,
    purgeOne,
    restoreOne,
    createFolderNamed,
    renameFolder,
    removeFolder,
    moveFolderTo,
    moveDocsTo,
    moveSelected,
    planDragMove,
    applyDragMove,
    isSelfOrDescendant,
    dragState,
    beginDrag,
    endDrag,
    draggingDocIds,
    draggingFolderIds,
    loadTrashCount,
    trashCount,
    kindOfName,
    canEditDoc,
    kindOfDoc,
  }
}
