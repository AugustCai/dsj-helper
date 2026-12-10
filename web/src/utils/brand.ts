/**
 * 系统品牌名（= 侧边栏 / 登录页 / 页面标题显示的系统名称）。
 *
 * 权威来源是后端 `system_config.pref.brand_name`（`GET /system/preferences`，
 * 默认值见 `audit/schemas.py:PreferencesOut.brand_name = "运维支撑平台"`）。
 * 侧边栏 `DefaultLayout.vue` 一直用这个接口，这里把它抽成"带缓存"的唯一入口，
 * 供「复制链接」等不方便从布局拿状态的地方复用（**不要各处再写死"运维支撑平台"**）。
 *
 * 兜底顺序：`pref.system_name`（历史字段，后端当前不返回）→ `pref.brand_name` → '运维支撑平台'。
 */
import { safeGet } from '@/api/http'

/** 后端默认品牌名，也是接口不可用时的兜底文案 */
export const DEFAULT_BRAND_NAME = '运维支撑平台'

interface PreferencesLite {
  system_name?: string
  brand_name?: string
}

/** 缓存（含失效时间）：复制是高频轻动作，不能每次都打接口 */
let cached: { value: string; at: number } | null = null
let inflight: Promise<string> | null = null
const CACHE_TTL = 60_000

/** 同步取上次拿到/上次解析出的品牌名（首次可能只是兜底值） */
export function brandNameCached(): string {
  return cached?.value || DEFAULT_BRAND_NAME
}

/** 取品牌名（带 60s 缓存；接口失败返回上次缓存或兜底值，绝不抛异常） */
export async function fetchBrandName(): Promise<string> {
  if (cached && Date.now() - cached.at < CACHE_TTL) return cached.value
  if (inflight) return inflight
  inflight = safeGet<PreferencesLite>('/system/preferences', undefined, {})
    .then((pref) => {
      const name = (pref?.system_name || pref?.brand_name || '').trim() || DEFAULT_BRAND_NAME
      cached = { value: name, at: Date.now() }
      return name
    })
    .catch(() => brandNameCached())
    .finally(() => {
      inflight = null
    })
  return inflight
}
