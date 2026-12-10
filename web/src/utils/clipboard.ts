/**
 * 剪贴板工具（**全项目唯一复制入口**，不要再各处手写 `navigator.clipboard`）。
 *
 * ⚠️ 背景（真实踩坑）：正式环境是**内网 HTTP**（AGENTS.md §1「部署：内网 HTTP（不使用 HTTPS）」/ §5 第 9 条）。
 * `navigator.clipboard` 只在**安全上下文**（HTTPS 或 localhost / 127.0.0.1）下可用，
 * 走 `http://<内网 IP>` 时 `navigator.clipboard` 为 `undefined` 或 `writeText` 直接 reject
 * → 原来"任务列表→复制链接"在开发机（localhost）可用、在正式环境点了没反应/只弹地址。
 *
 * 所以这里分两级：
 *   1) 安全上下文：用异步 Clipboard API（写成功即返回 true）；
 *   2) 非安全上下文 / API 被拒：**同步**走隐藏 `<textarea>` + `document.execCommand('copy')`。
 * 第 2 级必须**尽量同步**执行：Chrome 只在用户手势（点击）的同步调用栈及其后很短窗口内
 * 允许 `execCommand('copy')`，若先 await 一个失败的 writeText 再兜底，可能已经失去手势授权。
 *
 * 约定：本模块**永不抛异常**，只用返回的 `boolean` 表示成功与否（调用方失败时提示用户手动复制）。
 */

/** 兜底：隐藏 textarea + execCommand('copy')。**同步实现**（保住用户手势），失败返回 false。 */
function copyByTextarea(text: string): boolean {
  if (typeof document === 'undefined') return false
  const el = document.createElement('textarea')
  el.value = text
  // 只读 + 不可聚焦到视口外：iOS/移动端不会弹键盘、不会滚走页面
  el.setAttribute('readonly', 'readonly')
  el.setAttribute('aria-hidden', 'true')
  el.style.position = 'fixed'
  el.style.top = '0'
  el.style.left = '0'
  el.style.width = '1px'
  el.style.height = '1px'
  el.style.padding = '0'
  el.style.border = 'none'
  el.style.outline = 'none'
  el.style.boxShadow = 'none'
  el.style.background = 'transparent'
  el.style.opacity = '0'
  el.style.fontSize = '12px'
  el.style.zIndex = '999999'
  // 记录原选区（含焦点元素），复制完还原，避免把用户正在编辑的光标位置弄丢
  const active = document.activeElement as HTMLElement | null
  const sel = document.getSelection()
  const saved: Range[] = []
  if (sel) {
    for (let i = 0; i < sel.rangeCount; i++) saved.push(sel.getRangeAt(i).cloneRange())
  }
  let ok = false
  try {
    document.body.appendChild(el)
    el.focus({ preventScroll: true })
    el.select()
    el.setSelectionRange(0, text.length)
    ok = document.execCommand('copy')
  } catch {
    ok = false
  } finally {
    el.remove()
    try {
      if (sel) {
        sel.removeAllRanges()
        saved.forEach((r) => sel.addRange(r))
      }
      active?.focus?.({ preventScroll: true })
    } catch {
      /* 还原选区失败不影响复制结果 */
    }
  }
  return ok
}

/**
 * 复制文本到剪贴板。**永不抛异常**。
 *
 * @returns 是否复制成功（false 时调用方应提示用户手动复制）
 */
export function copyText(text: string): Promise<boolean> {
  const value = text ?? ''
  if (!value) return Promise.resolve(false)
  // 安全上下文才用异步 API；非安全上下文它要么不存在、要么 await 后拒绝，
  // 先 await 会丢用户手势，所以这里**同步判定 + 同步兜底**。
  const canUseAsyncApi =
    typeof window !== 'undefined' &&
    !!window.isSecureContext &&
    !!navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  if (!canUseAsyncApi) return Promise.resolve(copyByTextarea(value))

  // 同步先尝试 textarea（HTTP 反而不走这里）—— 安全上下文优先用异步 API，
  // 但必须保证失败后仍能兜底且不抛出。
  try {
    return navigator.clipboard.writeText(value).then(
      () => true,
      () => copyByTextarea(value),
    )
  } catch {
    return Promise.resolve(copyByTextarea(value))
  }
}

/** 多行文本统一换行符：Windows 记事本/微信只认 `\r\n`，`\n` 会粘成一行 */
export function toCrlf(text: string): string {
  return text.replace(/\r\n/g, '\n').replace(/\r/g, '\n').replace(/\n/g, '\r\n')
}

/**
 * 复制多行文本。非安全上下文走 textarea 兜底时**同时写入 `\r\n` 版本**：
 * `<textarea>` 的值只认 `\n`，但复制出去到 Win 端聊天工具/记事本是按 `\r\n` 才换行；
 * Chromium/Firefox 在 `execCommand('copy')` 时会保留 textarea 里的 `\r\n`，
 * 所以直接放 `\r\n` 版本即可（Unix 端粘贴时多余 `\r` 不可见）。
 */
export function copyMultiline(lines: string[]): Promise<boolean> {
  return copyText(toCrlf(lines.filter((l) => l !== null && l !== undefined).join('\n')))
}
