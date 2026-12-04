// 开发辅助：用 Vite 把指定 .vue 文件编译一次（只做语法/SFC 编译检查，不执行），用于发现"懒加载页面未被主构建覆盖"的语法错误。
import { readFileSync } from 'node:fs'
import { transformWithEsbuild } from 'vite'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true }, logLevel: 'error', appType: 'custom' })
const files = process.argv.slice(2)
let bad = 0

async function check(code, id) {
  const { descriptor, errors } = parse(code, { filename: id })
  if (errors.length) throw new Error(errors.map((e) => e.message).join('; '))
  const script = compileScript(descriptor, { id, inlineTemplate: false })
  await transformWithEsbuild(script.content, id.replace(/\.vue$/, '.ts'), { loader: 'ts', target: 'es2022' })
  const tpl = compileTemplate({ source: descriptor.template?.content || '', filename: id, id, compilerOptions: { bindingMetadata: script.bindings } })
  if (tpl.errors.length) throw new Error(tpl.errors.map((e) => String(e)).join('; '))
}
for (const f of files) {
  try {
    const abs = new URL(f.startsWith('/') ? `.${f}` : f, `file://${process.cwd()}/`).pathname
    const code = readFileSync(abs, 'utf8')
    await check(code, abs)
    console.log('OK  ', f)
  } catch (e) {
    bad++
    console.log('FAIL', f, '-', String(e.message || e).split('\n').slice(0, 6).join(' | ').slice(0, 600))
  }
}
console.log(`checked ${files.length}, failed ${bad}`)
await server.close()
process.exit(bad ? 1 : 0)
