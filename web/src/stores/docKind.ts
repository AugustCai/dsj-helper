import { defineStore } from 'pinia'

import { fetchDocKinds, type DocKind, type DocKindsPayload } from '@/api/project'

/**
 * 文件类型三档字典（docs/20 §5.1 / 契约 §5）。
 *
 * **唯一事实来源是后端 `GET /projects/doc-kinds`**：前端**绝不硬编码扩展名列表**
 * （历史教训：前端另写一份，后端把某个格式从"可预览"挪到"仅下载"，界面上依然给预览按钮，
 * 用户点了报错）。本 store 只做"拉一次 + 缓存 1 小时 + 按算法查表"。
 *
 * 判定算法（契约 §5，**必须照抄**）：
 * 1. 取小写文件名**最后一段扩展名**（`a.tar.gz` → `gz`）；
 * 2. 在 `binary_only` 里 → `binary`；
 * 3. 依次查 `kind_order` 的 `kinds[kind]`，命中即返回；
 * 4. 都不在 → `binary`。
 *
 * 用法：
 * ```ts
 * const dk = useDocKindStore()
 * await dk.ensureLoaded()
 * dk.kindOf('台账.xlsx')   // 'preview'
 * dk.renderOf('xlsx')      // 'server_html'
 * dk.limits.upload_limit_mb
 * dk.lock.ttl_seconds      // 90，心跳 30s
 * ```
 */
const CACHE_TTL_MS = 60 * 60 * 1000 // 1 小时（后端字典是静态常量，缓存久一点无妨）
//: 缓存键。**改版时必须升这个号**：后端改了「某扩展名的渲染方式」后，
//: 浏览器里残留的旧字典会让前端按旧口径判定（真实踩坑：docx 后端已改成 server_html，
//: 但前端缓存里还是 client_mammoth → 界面上 docx 一直显示"不支持在线预览"）。
const CACHE_KEY = 'dsj_doc_kinds_v3'
/** 历史缓存键：升级后主动清掉，避免占着 localStorage 且让人误以为"还有旧数据" */
const LEGACY_CACHE_KEYS = ['dsj_doc_kinds_v1', 'dsj_doc_kinds_v2']

/** 拉取失败/未加载时的兜底（**不是扩展名清单**，只是一份中性的空字典，避免页面白屏） */
const EMPTY: DocKindsPayload = {
  version: 0,
  kind_order: ['editable', 'preview', 'legacy', 'binary'],
  kinds: { editable: [], preview: [], legacy: [], binary: [] },
  binary_only: [],
  render: {},
  edit_limits: { max_bytes: 2 * 1024 * 1024, max_lines: 50000 },
  preview_limits: { server_render_max_bytes: 20 * 1024 * 1024, csv_max_rows: 2000, sheet_max_rows: 5000, sheet_max_cols: 100 },
  upload_limit_mb: 200,
  upload_batch_max: 20,
  folder: { max_depth: 5, max_count: 500 },
  version_keep: 50,
  trash_days: 30,
  lock: { ttl_seconds: 90, heartbeat_seconds: 30 },
  features: { html_preview: false, lo_convert: false, pdf_js: false, docx_client: false, pptx_client: false, xlsx_client: false },
}

interface Persisted {
  at: number
  payload: DocKindsPayload
  /** 写入时的后端字典版本（`payload.version`）；与最新响应不一致时缓存作废 */
  v?: number
}

function readCache(): Persisted | null {
  try {
    const raw = localStorage.getItem(CACHE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Persisted
    if (!parsed?.payload || !parsed?.at) return null
    if (Date.now() - parsed.at > CACHE_TTL_MS) return null
    // 结构校验：老缓存可能缺 `render`/`binary_only` 等新字段（升级兼容），缺了就作废重拉
    const p = parsed.payload
    if (!p.kinds || !p.render || p.version === undefined) return null
    return parsed
  } catch {
    return null
  }
}

function writeCache(payload: DocKindsPayload) {
  try {
    for (const k of LEGACY_CACHE_KEYS) localStorage.removeItem(k)
    localStorage.setItem(CACHE_KEY, JSON.stringify({ at: Date.now(), payload, v: payload.version } satisfies Persisted))
  } catch {
    /* localStorage 满/隐私模式：缓存失效不影响功能 */
  }
}

/** 取小写扩展名（最后一段；无扩展名返回空串） */
export function extOf(filename: string | null | undefined): string {
  const name = (filename || '').trim()
  const dot = name.lastIndexOf('.')
  if (dot <= 0 || dot === name.length - 1) return ''
  return name.slice(dot + 1).toLowerCase()
}

export const useDocKindStore = defineStore('docKind', {
  state: () => ({
    payload: null as DocKindsPayload | null,
    loadedAt: 0 as number,
    loading: false as boolean,
    /** 最近一次拉取失败的文案（页面可显示"类型字典加载失败，已用缓存"横幅） */
    error: '' as string,
    /** 派生索引：扩展名 → 档位（避免每次判定都扫 4 个数组） */
    _index: null as Map<string, DocKind> | null,
    _binaryOnly: null as Set<string> | null,
  }),
  getters: {
    /** 是否已拿到后端字典（false 时 `kindOf` 一律降级为 `binary`，不会误给"可编辑"） */
    ready: (s) => !!s.payload,
    limits: (s): DocKindsPayload => s.payload || EMPTY,
    /** 编辑锁配置 `{ttl_seconds, heartbeat_seconds}` */
    lock: (s) => (s.payload || EMPTY).lock,
    editLimits: (s) => (s.payload || EMPTY).edit_limits,
    previewLimits: (s) => (s.payload || EMPTY).preview_limits,
    uploadLimitMb: (s) => (s.payload || EMPTY).upload_limit_mb,
    uploadBatchMax: (s) => (s.payload || EMPTY).upload_batch_max,
    /** 单文件上限（字节） */
    uploadLimitBytes: (s) => (s.payload || EMPTY).upload_limit_mb * 1024 * 1024,
    folderLimits: (s) => (s.payload || EMPTY).folder,
    trashDays: (s) => (s.payload || EMPTY).trash_days,
    versionKeep: (s) => (s.payload || EMPTY).version_keep,
  },
  actions: {
    /** 建索引（只在 payload 变化时调用） */
    _buildIndex() {
      const p = this.payload
      if (!p) {
        this._index = null
        this._binaryOnly = null
        return
      }
      const idx = new Map<string, DocKind>()
      for (const kind of p.kind_order || []) {
        for (const ext of p.kinds?.[kind] || []) {
          const e = String(ext).toLowerCase().replace(/^\./, '')
          if (e && !idx.has(e)) idx.set(e, kind)
        }
      }
      this._index = idx
      this._binaryOnly = new Set((p.binary_only || []).map((e) => String(e).toLowerCase().replace(/^\./, '')))
    },

    /** 应用一份字典（拉取成功 / 读缓存 都走这里） */
    _apply(payload: DocKindsPayload, loadedAt = Date.now()) {
      this.payload = payload
      this.loadedAt = loadedAt
      this.error = ''
      this._buildIndex()
    },

    /**
     * 确保字典已加载（1 小时内命中缓存直接返回）。
     *
     * 并发调用会合并成一个请求；**失败不抛**（页面用 `ready` 判断降级），
     * 因为这里失败不该阻断文档列表——只是不给"可编辑/可预览"按钮而已。
     */
    async ensureLoaded(force = false): Promise<DocKindsPayload> {
      const fresh = this.payload && Date.now() - this.loadedAt < CACHE_TTL_MS
      if (fresh && !force) return this.payload as DocKindsPayload
      if (this.loading) {
        // 等正在进行的请求（轮询式等待，避免再存一个 promise 字段）
        for (let i = 0; i < 100 && this.loading; i++) await new Promise((r) => setTimeout(r, 50))
        if (this.payload) return this.payload
      }
      const cached = readCache()
      if (cached && !force && !this.payload) this._apply(cached.payload, cached.at)

      this.loading = true
      try {
        const data = await fetchDocKinds()
        this._apply(data)
        writeCache(data)
        return data
      } catch (e) {
        // 接口失败：保留缓存（若有），并标记降级；**不 toast**（拦截器已提示过）
        this.error = (e as Error)?.message || '文件类型字典加载失败'
        if (!this.payload) this._apply(EMPTY, 0)
        return this.payload as DocKindsPayload
      } finally {
        this.loading = false
      }
    },

    /** 按文件名判定档位（契约 §5 算法） */
    kindOf(filename: string | null | undefined): DocKind {
      const ext = extOf(filename)
      if (!ext) return 'binary'
      if (this._binaryOnly?.has(ext)) return 'binary'
      const hit = this._index?.get(ext)
      if (hit) return hit
      return 'binary'
    },

    /** 按扩展名判定档位（可传 `xlsx` 或 `.xlsx`） */
    kindOfExt(ext: string | null | undefined): DocKind {
      const e = String(ext || '').toLowerCase().replace(/^\./, '')
      return this.kindOf(`x.${e}`)
    },

    /** 渲染方式（`native` / `editable` / `server_html` / `client_mammoth` / `none`） */
    renderOf(ext: string | null | undefined): string {
      const e = String(ext || '').toLowerCase().replace(/^\./, '')
      return (this.payload || EMPTY).render[e] || 'none'
    },

    /** 某档位的可选扩展名（筛选用） */
    extsOf(kind: DocKind): string[] {
      return (this.payload || EMPTY).kinds?.[kind] || []
    },

    /** 是否为已知格式（未知格式 = 仅下载） */
    isKnown(ext: string | null | undefined): boolean {
      const e = String(ext || '').toLowerCase().replace(/^\./, '')
      return !!e && (!!this._index?.has(e) || !!this._binaryOnly?.has(e))
    },
  },
})
