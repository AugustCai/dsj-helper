/**
 * 复制到剪贴板（docs/25 §6.4.1 / §7.3.1）——**全站唯一实现**。
 *
 * ## 为什么要三级降级
 *
 * 本项目**内网 HTTP 部署，不使用 HTTPS**。而 `navigator.clipboard` 只在**安全上下文**
 * （HTTPS 或 localhost）可用；在 `http://10.x.x.x` 下它是 `undefined`。
 * 如果各页面各写一份 `navigator.clipboard.writeText()`，内网环境下「复制全文」按钮会**静默失效**
 * ——用户点了没反应，也没有报错。
 *
 * 三级顺序：
 * 1. `navigator.clipboard.writeText()`（安全上下文，体验最好）；
 * 2. `document.execCommand('copy')` + 临时 `<textarea>`（HTTP 下唯一可行路径）；
 * 3. 都失败 → **返回 false**，由调用方弹出「只读文本框」让用户手动 Ctrl+C
 *    （不能只提示一句"复制失败"，那等于让用户没法完成工作）。
 *
 * 调用约定：**所有复制都必须走 `copyText()`**，不要在页面里直接调 clipboard API。
 */

export type CopyResult = 'clipboard' | 'execCommand' | 'failed'

function _fallbackExecCommand(text: string): boolean {
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    // 必须留在文档流里且可见，否则部分浏览器不生效；用定位移出视口避免页面跳动
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.top = '0'
    ta.style.left = '-9999px'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    const selection = document.getSelection()
    const saved = selection && selection.rangeCount > 0 ? selection.getRangeAt(0) : null
    ta.select()
    ta.setSelectionRange(0, text.length)
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    if (saved && selection) {
      selection.removeAllRanges()
      selection.addRange(saved)
    }
    return ok
  } catch {
    return false
  }
}

/**
 * 复制文本。返回实际使用的通道（`failed` 时需要调用方提供手动复制兜底）。
 *
 * 注意：`navigator.clipboard.writeText` 是异步且可能被浏览器拒绝（无用户手势 / 权限拒绝），
 * 所以**必须 await**，不能"调用了就当成功"。
 */
export async function copyText(text: string): Promise<CopyResult> {
  if (!text) return 'failed'
  const nav = navigator as Navigator & { clipboard?: Clipboard }
  if (nav.clipboard && typeof nav.clipboard.writeText === 'function') {
    try {
      await nav.clipboard.writeText(text)
      return 'clipboard'
    } catch {
      // 权限被拒 / 非安全上下文降级 → 继续走 execCommand
    }
  }
  return _fallbackExecCommand(text) ? 'execCommand' : 'failed'
}

/** 当前环境是否可能支持 `navigator.clipboard`（仅用于调试提示，不要据此禁用按钮）。 */
export function clipboardApiAvailable(): boolean {
  const nav = navigator as Navigator & { clipboard?: Clipboard }
  return Boolean(nav.clipboard && typeof nav.clipboard.writeText === 'function' && window.isSecureContext)
}
