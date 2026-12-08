import { computed } from 'vue'

import type { NavNode } from '@/api/access'

/**
 * 面包屑：根据**服务端菜单树** + 路由 path 计算 [父级, 当前]。
 *
 * 详情页（如 `/resource/123`）不在菜单里，退回"父路径前缀匹配"
 * （如 `/resource/list`），最后再退回路由 `meta.title`。
 */
export function useBreadcrumb(menu: NavNode[], path: string, metaTitle?: string) {
  const flat: { node: NavNode; parent?: NavNode }[] = []
  for (const n of menu) {
    if (n.children?.length) for (const c of n.children) flat.push({ node: c, parent: n })
    else flat.push({ node: n })
  }
  const current = computed(() => {
    // 1) 精确匹配
    const exact = flat.find((f) => f.node.path === path)
    if (exact) return exact
    // 2) 前缀匹配（详情页：/resource/123 → /resource/list）
    const prefix = flat
      .filter((f) => !!f.node.path && path.startsWith(f.node.path + '/'))
      .sort((a, b) => (b.node.path || '').length - (a.node.path || '').length)[0]
    if (prefix) return prefix
    // 3) 无匹配：仅显示 meta.title
    return metaTitle ? { node: { path, title: metaTitle } as NavNode } : null
  })
  const items = computed(() => {
    const c = current.value
    if (!c) return []
    const list: { title: string; path?: string }[] = []
    if (c.parent) list.push({ title: c.parent.title, path: c.parent.path || undefined })
    list.push({ title: c.node.title, path: c.node.path || undefined })
    return list
  })
  return { items }
}
