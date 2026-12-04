import type { Directive } from 'vue'

import { useAuthStore } from '@/stores/auth'

/**
 * v-has-perm="'resource:write'" 或 v-has-perm="['a','b']"（任一满足）
 * 无权限时移除元素。
 */
export const permissionDirective: Directive<HTMLElement, string | string[]> = {
  mounted(el, binding) {
    const auth = useAuthStore()
    const perms = Array.isArray(binding.value) ? binding.value : [binding.value]
    const ok = auth.isAdmin || perms.some((p) => auth.permissions.includes(p) || auth.permissions.includes('*'))
    if (!ok) el.parentNode?.removeChild(el)
  },
}
