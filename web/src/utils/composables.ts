/**
 * 通用组合式：分页列表（含加载态、URL 回填可选）、异步加载态、选项缓存。
 */
import { computed, reactive, ref, shallowRef, watch, type Ref } from 'vue'

import { get, type PageResult } from '@/api/http'
import { cleanParams } from '@/utils/common'

/** 静默拉分页，失败时给出标记（用于页面级"接口未就绪"空态） */
async function pageOrFail<T>(url: string, params: Record<string, unknown>): Promise<PageResult<T> & { __failed?: boolean }> {
  try {
    return await get<PageResult<T>>(url, params, true)
  } catch {
    return { items: [], total: 0, page: 1, page_size: Number(params.page_size) || 20, __failed: true }
  }
}

export interface ListOptions {
  /** 接口地址，如 /resources */
  url: string
  /** 额外固定参数（不参与 URL 同步） */
  fixed?: Record<string, unknown>
  pageSize?: number
  /** 是否在初始化时立即加载 */
  immediate?: boolean
}

export function useListQuery<T = any>(opts: ListOptions) {
  const loading = ref(false)
  const rows = shallowRef<T[]>([])
  const total = ref(0)
  const query = reactive<Record<string, any>>({
    page: 1,
    page_size: opts.pageSize || 20,
  })
  /** 最近一次请求是否失败（页面显示重试/空态） */
  const failed = ref(false)
  let seq = 0

  async function load(): Promise<void> {
    const my = ++seq
    loading.value = true
    failed.value = false
    try {
      const params = cleanParams({ ...opts.fixed, ...query })
      const res = await pageOrFail<T>(opts.url, params)
      if (my !== seq) return // 竞态：丢弃过期响应
      rows.value = res.items || []
      total.value = res.total || 0
      failed.value = res.__failed === true
    } finally {
      if (my === seq) loading.value = false
    }
  }

  function reload() {
    query.page = 1
    return load()
  }

  function onPage(p: number) {
    query.page = p
    return load()
  }

  function onSize(s: number) {
    query.page_size = s
    query.page = 1
    return load()
  }

  /** 当前页是否为空（用于空态判定） */
  const isEmpty = computed(() => !loading.value && rows.value.length === 0)

  if (opts.immediate !== false) load()

  return { loading, rows, total, query, load, reload, onPage, onSize, isEmpty, failed }
}

/** 只加载一次的异步数据（选项列表等），失败静默给默认值 */
export function useAsyncData<T>(loader: () => Promise<T>, fallback: T, immediate = true) {
  const data = ref<T>(fallback as never) as Ref<T>
  const loading = ref(false)
  const loaded = ref(false)
  async function run() {
    loading.value = true
    try {
      data.value = await loader()
    } catch {
      data.value = fallback
    } finally {
      loading.value = false
      loaded.value = true
    }
  }
  if (immediate) run()
  return { data, loading, loaded, run }
}

/** 防抖延迟出现（>300ms 才显示骨架/loading，避免闪烁，docs/11 §4） */
export function useDelayedFlag(flag: Ref<boolean>, delay = 300) {
  const shown = ref(false)
  let t: ReturnType<typeof setTimeout> | null = null
  const stop = () => {
    if (t) clearTimeout(t)
    t = null
  }
  watch(flag, (v) => {
    stop()
    if (v) t = setTimeout(() => (shown.value = true), delay)
    else shown.value = false
  })
  return shown
}

/** 一组 key -> 第一页数据的选项缓存（同一会话内复用） */
const optionCache = new Map<string, unknown>()
export function cachedOptions<T>(key: string, loader: () => Promise<T>): Promise<T> {
  if (optionCache.has(key)) return Promise.resolve(optionCache.get(key) as T)
  return loader().then(
    (v) => {
      optionCache.set(key, v)
      return v
    },
    (e) => {
      throw e
    },
  )
}
export function clearOptionCache() {
  optionCache.clear()
}
