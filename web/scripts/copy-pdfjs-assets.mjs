#!/usr/bin/env node
/**
 * 把 pdfjs-dist 的运行时资源拷到 `web/public/pdfjs/`（构建前跑一次）。
 *
 * **为什么需要**：`PdfViewer.vue` 用 pdfjs 自己画 PDF，但三类资源**不在 JS bundle 里**：
 * - `cmaps/`（169 个）：中文/日文/韩文 PDF 的字体映射，**不给就显示方块**（"CMap not found"）；
 * - `standard_fonts/`（16 个）：PDF 未内嵌的 14 种标准字体（Helvetica/Times…）；
 * - `wasm/`（7 个）：JPX（JPEG 2000）与 JBIG2 扫描件的解码器。
 *
 * **为什么拷到 `public/` 而不是构建时由插件处理**：内网部署**禁止 CDN**（AGENTS §5.9），
 * 这些文件必须作为本站静态资源随 `dist/` 一起交付；放 `public/` 是最简单、最不依赖构建插件的方式，
 * `npm run build` 会原样复制到 `dist/pdfjs/`。**不要**把它们打进 JS chunk（体积大且无法按需取）。
 *
 * 幂等：已存在且数量一致就跳过；`pdfjs-dist` 升级后数量变化会自动重拷。
 */
import { cpSync, existsSync, mkdirSync, readdirSync, rmSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = dirname(fileURLToPath(import.meta.url))
const src = join(root, '..', 'node_modules', 'pdfjs-dist')
const dest = join(root, '..', 'public', 'pdfjs')

/** 目录名 → 期望的文件数下限（低于它视为不完整，重拷） */
const ASSETS = { cmaps: 100, standard_fonts: 10, wasm: 3 }

if (!existsSync(src)) {
  console.error('[copy-pdfjs-assets] 找不到 node_modules/pdfjs-dist，请先 npm install')
  process.exit(1)
}

let copied = 0
for (const [name, minCount] of Object.entries(ASSETS)) {
  const from = join(src, name)
  const to = join(dest, name)
  if (!existsSync(from)) {
    console.warn(`[copy-pdfjs-assets] 跳过 ${name}（源目录不存在）`)
    continue
  }
  const want = readdirSync(from).length
  const have = existsSync(to) ? readdirSync(to).length : 0
  if (have >= minCount && have === want) {
    console.log(`[copy-pdfjs-assets] ${name} 已是最新（${have} 个），跳过`)
    continue
  }
  if (existsSync(to)) rmSync(to, { recursive: true, force: true })
  mkdirSync(to, { recursive: true })
  cpSync(from, to, { recursive: true })
  copied += 1
  console.log(`[copy-pdfjs-assets] 已拷贝 ${name}（${want} 个）`)
}

console.log(`[copy-pdfjs-assets] 完成，${copied} 个目录有更新 → ${dest}`)
