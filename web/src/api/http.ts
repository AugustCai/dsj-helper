import axios, { type AxiosError, type AxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'
import { ref } from 'vue'

export interface ApiError {
  code: string
  message: string
  detail?: Record<string, unknown>
  trace_id?: string
}

export const TOKEN_KEY = 'dsj_access_token'

export const http = axios.create({
  baseURL: '/api/v1',
  timeout: 30000,
  withCredentials: true,
})

http.interceptors.request.use((config) => {
  const token = localStorage.getItem(TOKEN_KEY)
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

let redirecting = false

/** 业务错误码 -> 可直接展示的兜底文案（docs/10 §12） */
const CODE_TEXT: Record<string, string> = {
  UNAUTHORIZED: '登录已过期，请重新登录',
  FORBIDDEN: '没有权限执行该操作',
  NOT_FOUND: '数据不存在或无权访问',
  VALIDATION_ERROR: '参数校验失败',
  VERSION_CONFLICT: '数据已被他人修改，请刷新后重试',
  LOCK_HELD: '该任务正被他人编辑',
  LOCK_LOST: '编辑锁已失效',
  RESOURCE_IN_USE: '仍被关联使用，无法删除',
  CHECK_FAILED: '采集失败',
  AI_UNAVAILABLE: 'AI 服务不可用（已降级）',
  SHARE_EXPIRED: '分享已失效',
  RATE_LIMITED: '请求过于频繁，请稍后再试',
  CAPTCHA_EXPIRED: '验证码已过期，请重新输入',
  CAPTCHA_MISMATCH: '验证码填写错误，请重新输入',
}

export function errorMessage(error: unknown): string {
  const e = error as AxiosError<ApiError>
  const data = e?.response?.data
  if (data?.message) return data.message
  if (data?.code && CODE_TEXT[data.code]) return CODE_TEXT[data.code]
  if (e?.message) return e.message
  return '请求失败'
}

/** 静默错误：不发 toast，只 reject，页面自行空态兜底 */
export const isSilent = (error: unknown) =>
  !!(error as { config?: AxiosRequestConfig & { silent?: boolean } })?.config?.silent

/**
 * 从错误响应里取 trace_id（docs/25 P1/P4）。
 *
 * 优先 body，其次 `X-Trace-Id` 响应头——P1 之后两者一定一致，
 * 但老版本后端可能只有头或只有 body，这里都兼容。
 */
export function traceIdOf(error: unknown): string | null {
  const e = error as AxiosError<ApiError>
  const body = e?.response?.data?.trace_id
  if (body) return String(body)
  const header = (e?.response?.headers?.['x-trace-id'] as string | undefined) ?? null
  return header || null
}

/** 把 trace_id 复制到剪贴板（失败静默：不是所有浏览器/内网环境都允许） */
async function copyTrace(trace: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(trace)
      return true
    }
  } catch {
    // 降级：某些内网 HTTP 环境没有 clipboard API 或不被允许
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = trace
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch {
    return false
  }
}

/**
 * 展示「系统错误」提示（docs/25 P4）。
 *
 * 与普通 4xx 提示的关键差别：
 * - **完整 trace_id**（不再截断到 8 位）——运维要拿它去查日志，截断就搜不到了；
 * - **自动复制到剪贴板**并明确告知——用户不需要理解什么是 trace_id，
 *   只管把剪贴板内容发给管理员；
 * - **不自动消失**（`duration: 0`）——4 秒的 toast 来不及看也来不及复制。
 */
async function showSystemError(msg: string, trace: string | null): Promise<void> {
  if (!trace) {
    ElMessage({ type: 'error', message: msg, duration: 0, showClose: true })
    return
  }
  const copied = await copyTrace(trace)
  ElMessage({
    type: 'error',
    duration: 0,
    showClose: true,
    dangerouslyUseHTMLString: false,
    message: `${msg}\n错误编号：${trace}${copied ? '（已复制，请发给管理员）' : '（请截图发给管理员）'}`,
  })
}

/**
 * 该 401 是否属于"会话过期"。
 *
 * 登录接口用户名/密码错误同样返回 401，若一律按会话过期处理：既清 token、又跳登录页，
 * 还会提前 return 绕过下方 toast，导致用户完全看不到"用户名或密码错误"。
 * 因此只有携带了 token 的请求 401 才视为会话过期。
 */
function isSessionExpired(error: AxiosError<ApiError>, status?: number): boolean {
  if (status !== 401) return false
  const code = error.response?.data?.code
  if (code === 'USERNAME_OR_PASSWORD_INCORRECT') return false
  const url = error.config?.url || ''
  if (/\/auth\/(login|refresh|logout)$/.test(url)) return false
  return !!error.config?.headers?.Authorization
}

http.interceptors.response.use(
  (resp) => resp,
  async (error: AxiosError<ApiError>) => {
    const status = error.response?.status
    const msg = errorMessage(error)
    if (isSessionExpired(error, status) && !redirecting) {
      redirecting = true
      localStorage.removeItem(TOKEN_KEY)
      // 区分「系统已更新 / 被管理员强制下线 / 正常过期」，让用户知道为什么要重新登录
      ElMessage.warning(msg || CODE_TEXT.UNAUTHORIZED)
      const back = encodeURIComponent(location.pathname + location.search)
      // 使用 hash 路由（createWebHashHistory）：形如 /#/login，否则登录页无法被正确解析
      if (!location.hash.startsWith('#/login')) location.hash = `#/login?redirect=${back}`
      setTimeout(() => (redirecting = false), 1500)
      return Promise.reject(error)
    }
    if (!(error.config as (AxiosRequestConfig & { silent?: boolean }) | undefined)?.silent) {
      const trace = traceIdOf(error)
      // 5xx / 网络错误：**系统错误**，用户帮不上忙，重点是把 trace_id 交给管理员（docs/25 P4）。
      // - 不自动消失、完整 ID、自动复制（showSystemError）
      // - 无响应（网络断了/后端全挂）时 status 为 undefined，也归入此类
      const isSystemError = !status || status >= 500
      if (isSystemError) {
        await showSystemError(status ? '系统繁忙，请稍后重试' : '无法连接服务器，请检查网络', trace)
      } else {
        // 4xx：业务错误，用户能自己处理（改参数/找权限），提示照旧但带上 ID 便于排查
        ElMessage({
          type: 'error',
          message: trace ? `${msg}（错误编号：${trace}）` : msg,
          duration: 5000,
          showClose: true,
        })
      }
    }
    return Promise.reject(error)
  },
)

function cfg(extra?: Record<string, unknown>): AxiosRequestConfig {
  return (extra || {}) as AxiosRequestConfig
}

export async function get<T = unknown>(url: string, params?: Record<string, unknown>, silent = false): Promise<T> {
  const resp = await http.get<T>(url, cfg({ params, silent }))
  return resp.data
}

export async function post<T = unknown>(url: string, data?: unknown, silent = false): Promise<T> {
  const resp = await http.post<T>(url, data, cfg({ silent }))
  return resp.data
}

export async function put<T = unknown>(url: string, data?: unknown, silent = false): Promise<T> {
  const resp = await http.put<T>(url, data, cfg({ silent }))
  return resp.data
}

/** PATCH：局部更新（如 `PATCH /tasks/{id}` 元信息、`PATCH /tasks/{id}/subtasks/{sid}` 实施步骤） */
export async function patch<T = unknown>(url: string, data?: unknown, silent = false): Promise<T> {
  const resp = await http.patch<T>(url, data, cfg({ silent }))
  return resp.data
}

export async function del<T = unknown>(url: string, params?: Record<string, unknown>, silent = false): Promise<T> {
  const resp = await http.delete<T>(url, cfg({ params, silent }))
  return resp.data
}

/** multipart 上传（Excel 导入、图片附件） */
export async function upload<T = unknown>(url: string, file: File, field = 'file', extra?: Record<string, string>): Promise<T> {
  const fd = new FormData()
  fd.append(field, file)
  for (const [k, v] of Object.entries(extra || {})) fd.append(k, v)
  const resp = await http.post<T>(url, fd, { headers: { 'Content-Type': 'multipart/form-data' } })
  return resp.data
}

/**
 * 从 `Content-Disposition` 解析文件名。
 *
 * ⚠️ **必须先取 `filename*=`（RFC 5987）再退回 `filename=`**。
 * 后端对中文名会双写：`filename="__.txt"; filename*=UTF-8''%E6%B5%8B%E8%AF%95.txt`
 * —— `filename=` 只是给老客户端的 **ASCII 兜底**（中文被换成 `_`）。
 * 历史正则 `/filename\*?=/` 里的 `\*?` 可省，会**先命中** `filename=`，
 * 于是下载下来文件名变成 `__.txt`，和界面上显示的中文名对不上。
 * 正确顺序与浏览器一致：filename* 优先，且解码失败再回退。
 */
function filenameFrom(resp: { headers?: Record<string, unknown> }, fallback: string) {
  const cd = (resp.headers?.['content-disposition'] as string) || ''
  if (!cd) return fallback

  // ① RFC 5987：filename*=UTF-8''%E4%B8%AD%E6%96%87.txt（可能带 charset/lang）
  const ext = /filename\*\s*=\s*([\w-]+)?'[\w-]*'([^;]+)/i.exec(cd)
  if (ext?.[2]) {
    const raw = ext[2].trim().replace(/^"|"$/g, '')
    try {
      return decodeURIComponent(raw)
    } catch {
      // 编码损坏时继续尝试普通 filename=
    }
  }

  // ② 普通 filename="name.txt"（纯 ASCII 才有意义）
  const plain = /filename\s*=\s*("([^"]*)"|([^;]+))/i.exec(cd)
  const name = (plain?.[2] ?? plain?.[3] ?? '').trim()
  if (!name) return fallback
  try {
    return decodeURIComponent(name)
  } catch {
    return name
  }
}

/**
 * 带鉴权下载（导出 Excel / 报告导出）。
 * 直接 window.open 无法带 Authorization 头，故用 blob 方式下载。
 */
export async function download(
  url: string,
  params: Record<string, unknown> | undefined,
  fallbackName: string,
): Promise<void> {
  const resp = await http.get(url, {
    params,
    responseType: 'blob',
    timeout: 120000,
  } as AxiosRequestConfig)
  const blob = resp.data as Blob
  // 后端若返回 JSON（错误），提示出来
  if (blob.type.includes('application/json')) {
    const text = await blob.text()
    try {
      const j = JSON.parse(text)
      ElMessage.error(j?.message || '下载失败')
    } catch {
      ElMessage.error('下载失败')
    }
    return
  }
  const name = filenameFrom(resp, fallbackName)
  const a = document.createElement('a')
  const href = URL.createObjectURL(blob)
  a.href = href
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(href), 4000)
}

/**
 * 下载附件（任务问题描述 / 子任务附件）。
 *
 * **为什么不能直接用 `<a href="/api/v1/files/{id}">`**：文件接口需要 `Authorization: Bearer`，
 * 而浏览器直接跳转/`<img src>` 不会带 token → 后端返回 401 → 前端拦截器跳登录，
 * 用户看到的就是"登录已过期，无法下载"。所以统一走 axios 拿 blob 再触发本地下载。
 *
 * @param fileId  文件 id
 * @param filename 期望的保存文件名（后端有 Content-Disposition 时优先用后端的）
 */
export async function downloadFile(fileId: number, filename?: string): Promise<void> {
  try {
    const resp = await http.get(`/files/${fileId}`, {
      params: { download: 1 },
      responseType: 'blob',
      timeout: 120000,
    } as AxiosRequestConfig)
    const blob = resp.data as Blob
    // 后端错误时返回的是 JSON blob，需要读出来提示
    if (blob.type.includes('application/json')) {
      const text = await blob.text()
      try {
        const j = JSON.parse(text)
        ElMessage.error(j?.message || '下载失败')
      } catch {
        ElMessage.error('下载失败')
      }
      return
    }
    // **界面已知文件名时以界面为准**（用户要求"不要改变附件下载时的文件名称"）：
    // 列表/详情里显示的就是 `f.name`，下载必须同名，不能被响应头的兜底名覆盖。
    const name = filename || filenameFrom(resp, `file-${fileId}`)
    const href = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = href
    a.download = name
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(href), 4000)
  } catch {
    ElMessage.error('下载失败，请稍后重试')
  }
}

export interface PageResult<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  pages?: number
}

/** 空分页结果（接口缺失/失败时的兜底，避免页面白屏） */
export function emptyPage<T>(pageSize = 20): PageResult<T> {
  return { items: [], total: 0, page: 1, page_size: pageSize }
}

/**
 * 静默拉取，失败返回兜底值。
 *
 * ⚠️ **静默兜底的陷阱**：它把「接口挂了」伪装成「没有数据」。
 * 在预警/巡检类页面上这是最危险的一类误导——用户看到「当前没有未处理预警，
 * 一切正常」，实际是后端 500 或网络断了。
 *
 * 因此失败时会：
 * 1. 记录最后一次失败（`lastSafeError`），供全局横幅/调试查看；
 * 2. 若传了 `onFail` 回调，交给页面自行渲染「加载失败 + 重试」而不是空态。
 *
 * 需要区分「空数据」与「加载失败」的页面**必须传 `onFail`**
 * （或者直接用 `get` + try/catch，见 ResourceDetailView 的 PageError 用法）。
 */
export const lastSafeError = ref<{ url: string; message: string; at: number } | null>(null)

export async function safeGet<T>(
  url: string,
  params: Record<string, unknown> | undefined,
  fallback: T,
  onFail?: (err: unknown) => void,
): Promise<T> {
  try {
    return await get<T>(url, params, true)
  } catch (err) {
    lastSafeError.value = { url, message: errorMessage(err), at: Date.now() }
    onFail?.(err)
    return fallback
  }
}

/** 静默拉取分页，失败返回空页 */
export async function safePage<T>(url: string, params?: Record<string, unknown>): Promise<PageResult<T>> {
  return safeGet<PageResult<T>>(url, params, emptyPage<T>(Number(params?.page_size) || 20))
}
