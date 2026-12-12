import { execSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { defineConfig } from 'vite'

const webRoot = dirname(fileURLToPath(import.meta.url))
const repoRoot = dirname(webRoot)

/**
 * 本次打包的**真实版本信息**（侧栏左下角展示 + 注入 `__APP_VERSION__`）。
 *
 * 为什么放在 vite.config 里而不是单独的 .mjs：`vite.config.ts` 由 esbuild 打成 CJS，
 * 直接 import 本地 `.mjs` 会被当成 CJS 解析、在 shebang 处报 `Syntax error "!"`（踩过）。
 *
 * **版本号从哪来（优先级从高到低）**：
 * 1. `APP_VERSION` / `VITE_APP_VERSION` 环境变量 —— 离线构建脚本与 `docker build --build-arg` 传；
 * 2. `deploy/.env.example` 的 `VERSION=` —— **部署侧权威版本**（`install.sh` 就照它找镜像）；
 * 3. `web/package.json` 的 `version` —— 兜底。
 *
 * ⚠️ **不要在模板里写死版本号**：写死的那份（原先是 `v1.0`）必然与镜像标签/离线包名对不上，
 * 用户报障时说不清装的是哪一版。
 */
function normalizeVersion(v: string | undefined): string {
  return (v || '').trim().replace(/^v/i, '')
}

function fileVersion(relPath: string, pattern: RegExp): string {
  const p = join(repoRoot, relPath)
  if (!existsSync(p)) return ''
  const m = pattern.exec(readFileSync(p, 'utf8'))
  return m ? m[1].trim() : ''
}

function gitCommit(): string {
  try {
    const commit = execSync('git rev-parse --short HEAD', {
      cwd: repoRoot,
      stdio: ['ignore', 'pipe', 'ignore'],
    })
      .toString()
      .trim()
    // 工作区有未提交改动 → 标记 dirty，避免把"带脏改动的构建"误认为干净发版
    const dirty = execSync('git status --porcelain --untracked-files=no', {
      cwd: repoRoot,
      stdio: ['ignore', 'pipe', 'ignore'],
    })
      .toString()
      .trim()
    return dirty ? `${commit}-dirty` : commit
  } catch {
    return 'unknown'
  }
}

function buildAppInfo() {
  const version =
    normalizeVersion(process.env.APP_VERSION) ||
    normalizeVersion(process.env.VITE_APP_VERSION) ||
    normalizeVersion(fileVersion('deploy/.env.example', /^VERSION=(.*)$/m)) ||
    normalizeVersion(fileVersion('package.json', /"version"\s*:\s*"([^"]+)"/)) ||
    '0.0.0'
  return {
    version,
    // 容器内通常没有 .git，`APP_COMMIT` 由构建参数传入；传不到时保持 unknown 而不是伪装成某个提交
    commit: process.env.APP_COMMIT || process.env.VITE_APP_COMMIT || gitCommit(),
    buildTime: process.env.APP_BUILD_TIME || new Date().toISOString(),
  }
}

const appInfo = buildAppInfo()
console.log(`[app-version] v${appInfo.version} (commit ${appInfo.commit})`)

export default defineConfig({
  plugins: [
    vue(),
    AutoImport({
      imports: ['vue', 'vue-router', 'pinia'],
      resolvers: [ElementPlusResolver()],
      dts: 'src/auto-imports.d.ts',
      eslintrc: { enabled: false },
    }),
    Components({
      resolvers: [ElementPlusResolver()],
      dts: 'src/components.d.ts',
      dirs: ['src/components'],
      extensions: ['vue'],
    }),
  ],
  define: {
    // 整对象注入（键名必须是 `__APP_VERSION__`，与 src/env.d.ts 的声明一致）：
    // 改为常量字面量而非运行时拼装，构建产物里就是死值，不会因缺少环境变量变成 undefined
    __APP_VERSION__: JSON.stringify(appInfo),
  },
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      // 默认指向 8000；本机 8000 被别的实例占用时可用环境变量覆盖：
      //   VITE_API_TARGET=http://127.0.0.1:8001 npm run dev
      '/api': {
        target: process.env.VITE_API_TARGET || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
    watch: {
      // Windows + 新版 Node 下，编辑器原子写入产生的 `.xxx.tmpdir/` 临时目录
      // 会被 chokidar 尝试监听并抛 EBUSY，直接让 Vite 进程崩溃。忽略它们。
      ignored: ['**/*.tmpdir/**', '**/.*.tmp', '**/*.tmp'],
    },
  },
  build: {
    outDir: 'dist',
    chunkSizeWarningLimit: 2000,
    rollupOptions: {
      output: {
        manualChunks: {
          vue: ['vue', 'vue-router', 'pinia'],
          element: ['element-plus', '@element-plus/icons-vue'],
          charts: ['echarts', 'vue-echarts'],
          editor: ['md-editor-v3'],
        },
      },
    },
  },
})
