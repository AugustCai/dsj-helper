import { computed } from 'vue'

import type { MenuNode } from '@/router'

/**
 * 面包屑：根据菜单树 + 路由 meta 计算 [父级, 当前]。
 * 详情页（如 /resource/123）不在菜单里，退回父级路径匹配。
 */
export function useBreadcrumb(menu: MenuNode[], path: string, metaTitle?: string) {
  const flat: { node: MenuNode; parent?: MenuNode }[] = []
  for (const n of menu) {
    if (n.children?.length) for (const c of n.children) flat.push({ node: c, parent: n })
    else flat.push({ node: n })
  }
  const current = computed(() => {
    // 1) 精确匹配
    const exact = flat.find((f) => f.node.path === path)
    if (exact) return exact
    // 2) 前缀匹配（详情页）
    const prefix = flat
      .filter((f) => path.startsWith(f.node.path + '/'))
      .sort((a, b) => b.node.path.length - a.node.path.length)[0]
    if (prefix) return prefix
    // 3) 无匹配：仅显示 meta.title
    return metaTitle ? { node: { path, title: metaTitle } as MenuNode } : null
  })
  const items = computed(() => {
    const c = current.value
    if (!c) return []
    const list: { title: string; path?: string }[] = []
    if (c.parent) list.push({ title: c.parent.title, path: c.node ? c.parent.path : undefined })
    list.push({ title: c.node.title, path: c.node.path })
    return list
  })
  return { items }
}
