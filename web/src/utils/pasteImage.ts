/**
 * 从粘贴事件里提取图片（问题描述框 Ctrl+V 贴图 → 进「问题描述附件」）。
 *
 * 为什么单独抽出来：新建运维任务 / 新建专项任务 / 任务详情「问题描述」三处
 * 文本框都要支持粘图，粘贴数据的读取与命名只应有一份实现。
 *
 * 约定：
 * - 只认 **图片**（`image/*`），其它剪贴板内容（文本、文件路径）一律不拦，交回浏览器默认行为；
 * - 读 `clipboardData.items` 优先，回退 `clipboardData.files`（旧浏览器/部分输入法只有 files）；
 * - 剪贴板里的截图通常没有有意义的名字（`image.png`），这里统一重命名为
 *   `粘贴图片-YYYYMMDD-HHmmss-N.<ext>`，附件列表里一眼能看出是粘贴的截图；
 * - 调用方拿到非空数组后自行 `evt.preventDefault()` 并交给 `AttachmentUploader.uploadFiles()`。
 */

let pasteSeq = 0

/** MIME → 扩展名（只覆盖常见截图/图片格式，未知一律 png） */
function extFromMime(mime: string, fallbackName?: string): string {
  const m = (mime || '').toLowerCase()
  if (m === 'image/jpeg' || m === 'image/jpg') return 'jpg'
  if (m === 'image/png') return 'png'
  if (m === 'image/gif') return 'gif'
  if (m === 'image/webp') return 'webp'
  if (m === 'image/bmp') return 'bmp'
  if (m === 'image/svg+xml') return 'svg'
  const dot = (fallbackName || '').lastIndexOf('.')
  if (dot > 0) return fallbackName!.slice(dot + 1).toLowerCase()
  return 'png'
}

function stampNow(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}

function rawImagesFrom(clipboardData: DataTransfer | null): File[] {
  if (!clipboardData) return []
  const out: File[] = []
  const items = clipboardData.items
  if (items && items.length) {
    for (const it of Array.from(items)) {
      if (it.kind !== 'file') continue
      const f = it.getAsFile()
      if (!f) continue
      const mime = it.type || f.type || ''
      if (!mime.startsWith('image/')) continue
      out.push(f)
    }
  }
  if (!out.length && clipboardData.files && clipboardData.files.length) {
    for (const f of Array.from(clipboardData.files)) {
      if ((f.type || '').startsWith('image/')) out.push(f)
    }
  }
  return out
}

/**
 * 取出本次粘贴里的图片文件（已重命名为可读文件名）。
 * 没有图片 → 返回空数组，调用方应当**不**拦截默认粘贴（文本照常贴进输入框）。
 */
export function extractClipboardImages(evt: ClipboardEvent): File[] {
  const raws = rawImagesFrom(evt.clipboardData)
  if (!raws.length) return []
  const stamp = stampNow()
  return raws.map((f) => {
    const ext = extFromMime(f.type || '', f.name)
    const name = `粘贴图片-${stamp}-${++pasteSeq}.${ext}`
    try {
      return new File([f], name, { type: f.type || 'image/png' })
    } catch {
      // 极老浏览器不支持 File 构造器：退回原始文件（后端仍按 mime 识别为图片）
      return f
    }
  })
}
