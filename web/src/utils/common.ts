/**
 * 通用小工具：本地记忆、防抖、URL 查询同步。
 */

/** 读 localStorage JSON（坏了就返回默认值） */
export function storageGet<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return fallback
    return JSON.parse(raw) as T
  } catch {
    return fallback
  }
}

export function storageSet(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* quota / privacy mode：忽略 */
  }
}

export function debounce<T extends (...args: never[]) => void>(fn: T, wait = 300) {
  let timer: ReturnType<typeof setTimeout> | null = null
  return (...args: Parameters<T>) => {
    if (timer) clearTimeout(timer)
    timer = setTimeout(() => fn(...args), wait)
  }
}

/** 把对象里的 undefined / '' / [] 去掉，避免请求带上空筛选 */
export function cleanParams(obj: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(obj)) {
    if (v === undefined || v === null || v === '') continue
    if (Array.isArray(v)) {
      if (!v.length) continue
      out[k] = v.join(',')
      continue
    }
    out[k] = v
  }
  return out
}

/** route.query -> 表单对象（只取给定 key，数组取第一个） */
export function queryToForm<T extends Record<string, unknown>>(query: Record<string, unknown>, keys: string[], form: T): T {
  for (const k of keys) {
    const v = query[k]
    if (v === undefined || v === null || v === '') continue
    const val = Array.isArray(v) ? v[0] : v
    const cur = form[k]
    if (typeof cur === 'number') (form as Record<string, unknown>)[k] = Number(val)
    else if (typeof cur === 'boolean') (form as Record<string, unknown>)[k] = val === 'true'
    else (form as Record<string, unknown>)[k] = val
  }
  return form
}

/** 表单 -> route.query（只写非空键，去掉分页以外的噪声） */
export function formToQuery(form: Record<string, unknown>, keys: string[]): Record<string, string> {
  const q: Record<string, string> = {}
  for (const k of keys) {
    const v = form[k]
    if (v === undefined || v === null || v === '') continue
    if (Array.isArray(v)) {
      if (v.length) q[k] = v.join(',')
      continue
    }
    q[k] = String(v)
  }
  return q
}

/** 简单下载文本（前端生成 CSV 用于导出表格当前页） */
export function downloadText(filename: string, text: string, mime = 'text/csv;charset=utf-8') {
  const bom = '\ufeff'
  const blob = new Blob([bom + text], { type: mime })
  const a = document.createElement('a')
  const href = URL.createObjectURL(blob)
  a.href = href
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(href), 3000)
}

/**
 * 下载前端生成的图片（dataURL）。
 *
 * 为什么不能复用别的下载函数：
 * - `api/http.ts` 的 `downloadFile(fileId)` 是**按文件 id 请求 `/files/{id}`** 的，dataURL 没有 fileId；
 * - `downloadText()` 只接受**文本**，传 dataURL 会被当文本下载成乱码。
 *
 * 典型用途：任务导图「导出 PNG」（`chart.getDataURL({ pixelRatio: 2 })`）。
 */
export function downloadDataUrl(filename: string, dataUrl: string) {
  const a = document.createElement('a')
  a.href = dataUrl
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
}

/** 数组 -> CSV（处理逗号/引号/换行） */
export function toCsv(rows: Record<string, unknown>[], columns: { key: string; label: string }[]): string {
  const esc = (v: unknown) => {
    const s = v === null || v === undefined ? '' : String(v)
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
  }
  const head = columns.map((c) => esc(c.label)).join(',')
  const body = rows.map((r) => columns.map((c) => esc(r[c.key])).join(',')).join('\n')
  return `${head}\n${body}`
}
