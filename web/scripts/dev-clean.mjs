#!/usr/bin/env node
/**
 * 清掉 Vite 的开发期缓存，再启动 dev server（`npm run dev:clean`）。
 *
 * **为什么需要**：Vite 的 dev server 有两处会"记住旧代码"的地方：
 * 1. `node_modules/.vite/deps/`：预构建（pre-bundle）的依赖产物，**变更依赖或换 Node 版本后必须重建**；
 * 2. `node_modules/.vite` 里同时存着模块图（module graph）——长期不重启的 dev server
 *    在 HMR 失效（例如改了 `<script setup>` 的 props 签名、或直接改文件时 watcher 丢了事件）时，
 *    会继续返回**旧模块内容**，表现为"我明明改了，页面还是老的"。
 *
 * **真实踩坑（2026-12-11）**：dev server 从 12-10 启动一直没重启，源码里 `accept="image/*"`
 * 早已删掉，但 `GET /src/components/task/AddProgressDialog.vue` 返回的编译结果里**还带着它**，
 * 于是一直看到旧的「截图」上传。重启 dev server 后恢复正常。
 *
 * 本脚本只删 Vite 的缓存目录（不碰 `dist/`、不碰依赖本体），然后转交给 `vite` 启动。
 */
import { existsSync, rmSync } from 'node:fs'
import { spawn } from 'node:child_process'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const web = join(here, '..')
const cacheDirs = [join(web, 'node_modules', '.vite')]

let removed = 0
for (const dir of cacheDirs) {
  if (!existsSync(dir)) {
    console.log(`[dev-clean] 跳过（不存在）：${dir}`)
    continue
  }
  rmSync(dir, { recursive: true, force: true })
  removed += 1
  console.log(`[dev-clean] 已删除缓存：${dir}`)
}

console.log(`[dev-clean] 共清理 ${removed} 个缓存目录，重新预构建依赖…`)

/**
 * 先跑 pdfjs 资源拷贝（与 `npm run dev` 一致），再启 vite。
 *
 * ⚠️ Windows 上 `spawn('npm')` 会因 `npm.cmd` 的 shell 解析问题失败（EPERM/EINVAL），
 * 所以这里直接调用 **node + 脚本路径**，不经过 npm 外壳；同理 vite 走 `node_modules/vite/bin/vite.js`。
 */
const steps = [
  [process.execPath, [join(here, 'copy-pdfjs-assets.mjs')]],
  [process.execPath, [join(web, 'node_modules', 'vite', 'bin', 'vite.js'), ...process.argv.slice(2)]],
]

function run(cmd, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { cwd: web, stdio: 'inherit' })
    child.on('error', reject)
    child.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`${cmd} 退出码 ${code}`))))
  })
}

try {
  for (const [cmd, args] of steps) await run(cmd, args)
} catch (err) {
  console.error(`[dev-clean] 失败：${err.message}`)
  process.exit(1)
}
