#!/usr/bin/env node
/**
 * 重启前端 dev server（`npm run restart`）：**先杀掉占用端口的旧进程，再干净启动**。
 *
 * **为什么需要**：Vite 的 HMR 并非万能，下列情况它不会生效、页面会一直显示旧代码：
 * - 长期不重启的 dev server（模块图缓存旧内容，见 `dev-clean.mjs` 顶部的真实踩坑）；
 * - 改的是被 `unplugin-vue-components` / `unplugin-auto-import` 自动注册的东西；
 * - 新增/删除文件（尤其 `components/` 下的自动注册组件）。
 * 而 Windows 上换端口重开一个 server 只会得到"两个服务在跑"，你以为在看新的，其实看的是旧的。
 *
 * 本脚本：
 * 1. 找到**监听目标端口**的进程并结束（只杀这一个端口上的，不动别的 node 进程）；
 * 2. 顺带清掉 Vite 的 `.vite` 缓存（等价于 `dev:clean`）；
 * 3. 用同一端口重新启动，输出实际监听地址。
 *
 * 用法：`node scripts/dev-restart.mjs [--port 5173]`
 */
import { execFileSync, spawn } from 'node:child_process'
import { existsSync, rmSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const web = join(here, '..')

/** 解析 `--port`（默认 5173，与 AGENTS §2.3 一致） */
function argValue(flag, fallback) {
  const i = process.argv.indexOf(flag)
  if (i >= 0 && process.argv[i + 1]) return process.argv[i + 1]
  return fallback
}
const PORT = String(argValue('--port', '5173'))
const HOST = argValue('--host', '127.0.0.1')

// ---------------------------------------------------------------- 1. 杀掉占用端口的进程
/**
 * 找出监听该端口的 PID。
 *
 * 用 `netstat -ano` 而不是 `Get-NetTCPConnection`：后者只在 Windows PowerShell 可用，
 * 且沙箱里偶发拿不到；netstat 在 Windows 全版本都有，输出格式稳定（`TCP  地址:端口  ...  PID`）。
 */
function pidOnPort(port) {
  let out = ''
  try {
    out = execFileSync('netstat', ['-ano'], { encoding: 'utf8', windowsHide: true })
  } catch {
    return []
  }
  const pids = new Set()
  for (const line of out.split(/\r?\n/)) {
    // 只匹配 TCP 且状态为 LISTENING 的行
    if (!/\bLISTENING\b/i.test(line)) continue
    const cols = line.trim().split(/\s+/)
    const local = cols[1] || ''
    const pid = cols[cols.length - 1] || ''
    if (!local.endsWith(`:${port}`)) continue
    if (/^\d+$/.test(pid) && pid !== '0') pids.add(Number(pid))
  }
  return [...pids]
}

const victims = pidOnPort(PORT)
if (victims.length) {
  for (const pid of victims) {
    try {
      execFileSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true })
      console.log(`[restart] 已结束占用 :${PORT} 的进程 PID=${pid}`)
    } catch (err) {
      console.warn(`[restart] 结束 PID=${pid} 失败：${err.message}`)
    }
  }
  // 给系统一点时间释放端口
  await new Promise((r) => setTimeout(r, 1500))
} else {
  console.log(`[restart] :${PORT} 上没有监听进程，直接启动`)
}

// ---------------------------------------------------------------- 2. 清缓存
const viteCache = join(web, 'node_modules', '.vite')
if (existsSync(viteCache)) {
  rmSync(viteCache, { recursive: true, force: true })
  console.log('[restart] 已清理 Vite 缓存 node_modules/.vite')
}

// ---------------------------------------------------------------- 3. 启动
const steps = [
  [process.execPath, [join(here, 'copy-pdfjs-assets.mjs')]],
  [process.execPath, [join(web, 'node_modules', 'vite', 'bin', 'vite.js'), '--host', HOST, '--port', PORT]],
]

function run(cmd, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { cwd: web, stdio: 'inherit' })
    child.on('error', reject)
    child.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`${cmd} 退出码 ${code}`))))
  })
}

console.log(`[restart] 启动 dev server → http://${HOST}:${PORT}`)
try {
  for (const [cmd, args] of steps) await run(cmd, args)
} catch (err) {
  console.error(`[restart] 失败：${err.message}`)
  process.exit(1)
}
