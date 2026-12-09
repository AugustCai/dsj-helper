<template>
  <el-dialog
    v-model="visible"
    title="新建文档"
    width="520px"
    :close-on-click-modal="false"
    destroy-on-close
    @closed="onClosed"
  >
    <el-form :model="form" label-width="84px" @submit.prevent>
      <el-form-item label="文件类型">
        <el-select v-model="form.ext" style="width: 100%" @change="onExtChange">
          <el-option v-for="e in extOptions" :key="e" :label="`.${e}`" :value="e">
            <div class="opt-row">
              <span class="mono">.{{ e }}</span>
              <span class="opt-help">{{ extHelp(e) }}</span>
            </div>
          </el-option>
        </el-select>
        <div class="term-hint">
          只列出「可在线编辑」的文本类型（来自后端文件类型字典）；新建后可在编辑器里直接修改。
        </div>
      </el-form-item>

      <el-form-item label="文件名" :error="nameError">
        <el-input
          ref="nameInput"
          v-model="form.stem"
          :placeholder="placeholder"
          maxlength="120"
          show-word-limit
          @keyup.enter="submit"
        >
          <template #suffix>
            <span class="ext-suffix mono">.{{ form.ext }}</span>
          </template>
        </el-input>
        <div class="term-hint">
          无需输入扩展名，系统会补上 <span class="mono">.{{ form.ext }}</span>；
          实际文件名：<b class="mono name-preview">{{ finalName }}</b>
        </div>
      </el-form-item>

      <el-form-item label="模板">
        <div class="tpl-list">
          <div
            v-for="t in templates"
            :key="t.key"
            class="tpl-item"
            :class="{ active: form.tpl === t.key }"
            @click="pickTemplate(t.key)"
          >
            <div class="tpl-title">{{ t.label }}</div>
            <div class="tpl-desc">{{ t.desc }}</div>
          </div>
        </div>
        <div class="term-hint">
          选择模板后会在创建时写入内容，创建成功即打开编辑器；也可选「空白」自己写。
        </div>
      </el-form-item>

      <el-form-item label="位置">
        <div class="loc">
          <el-icon><FolderOpened /></el-icon>
          <span class="ellipsis">{{ folderLabel }}</span>
        </div>
      </el-form-item>
    </el-form>

    <el-alert
      v-if="conflictTip"
      type="info"
      :closable="false"
      show-icon
      class="mt-8"
      :title="conflictTip"
    />

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" @click="submit">创建</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { FolderOpened } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import { createTextDocument, isDeduplicated, type ProjectDocument } from '@/api/project'
import { useDocKindStore } from '@/stores/docKind'

/**
 * 新建文档（需求 5）。
 *
 * 三条口径：
 * 1. **类型只列 `editable` 档**：扩展名来自 `useDocKindStore().extsOf('editable')`
 *    （后端 `GET /projects/doc-kinds` 是唯一事实来源），**不硬编码** `md/sql/txt` 清单。
 *    默认 `md`；若后端字典里没有 `md` 则取第一个，避免"默认值不在选项里"。
 * 2. **自动补扩展名**：输入 `建表` + 类型 `sql` → `建表.sql`；输入 `建表.sql` → 以输入为准
 *    （并把类型下拉同步为 `sql`，让用户看到"实际会用哪个扩展名"）。
 * 3. **创建 = 上传一份模板内容**（`createTextDocument` → `POST /projects/{id}/documents`）：
 *    后端同名会 `on_conflict=rename` 自动改名 `建表 (2).sql`，这里把**实际文件名**回报给父页面提示。
 *    另需防一个后端行为：**同名同内容的秒传**会直接返回旧文档（不会新建），
 *    此时按文件类型插入一条唯一的时间戳（JSON 用 `_createdAt` 字段，其它用注释语法）再重试一次，
 *    保证"新建"真的是新建；**其它失败**（如 422 已归档 / 413 超限）不重试，直接给出后端原文。
 */
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    projectId: number
    /** 创建位置（`null` = 根目录） */
    folderId: number | null
    /** 当前位置的展示名（面包屑最后一段） */
    folderName?: string
  }>(),
  { folderName: '全部文件' },
)
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 创建成功：`doc` 是后端返回的文档（含实际文件名，可能被自动改名） */
  (e: 'created', doc: ProjectDocument): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const docKind = useDocKindStore()

/** 可编辑扩展名（**去掉点、去重、保持后端顺序**） */
const extOptions = computed<string[]>(() => {
  const raw = docKind.extsOf('editable') || []
  const seen = new Set<string>()
  const out: string[] = []
  for (const e of raw) {
    const x = String(e || '').toLowerCase().replace(/^\./, '')
    if (!x || seen.has(x)) continue
    seen.add(x)
    out.push(x)
  }
  return out
})

const form = reactive({ stem: '', ext: 'md', tpl: 'markdown' as TemplateKey })
const nameError = ref('')
const submitting = ref(false)
const nameInput = ref<{ focus: () => void } | null>(null)

const folderLabel = computed(() => props.folderName || '全部文件')

/* ------------------------------------------------------------------ 模板 */

type TemplateKey = 'blank' | 'markdown' | 'sql' | 'yaml' | 'shell' | 'json'
interface TplDef {
  key: TemplateKey
  label: string
  desc: string
  /** 该模板的"适用类型"（用于自动选中：选 sql 类型时默认给 SQL 骨架） */
  exts: string[]
  build: (name: string) => string
}

function today(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/** 从文件名取标题（去扩展名），模板里用它做一级标题 */
function titleOf(stem: string): string {
  const s = (stem || '').trim().replace(/\.[A-Za-z0-9]{1,16}$/, '')
  return s || '未命名文档'
}

const TEMPLATES: TplDef[] = [
  {
    key: 'blank',
    label: '空白',
    desc: '什么都不写，打开后自己输入',
    exts: [],
    build: () => '',
  },
  {
    key: 'markdown',
    label: 'Markdown 文档骨架',
    desc: '标题 / 背景 / 步骤 / 验证 / 结论',
    exts: ['md', 'markdown'],
    build: (name) =>
      [
        `# ${titleOf(name)}`,
        '',
        `> 创建于 ${today()}`,
        '',
        '## 一、背景与目标',
        '',
        '- 现状：',
        '- 目标：',
        '',
        '## 二、操作步骤',
        '',
        '1. ',
        '2. ',
        '',
        '## 三、验证方式',
        '',
        '- [ ] ',
        '',
        '## 四、回滚方案',
        '',
        '```bash',
        '# 出问题时如何回退',
        '```',
        '',
        '## 五、结论',
        '',
        '',
      ].join('\n'),
  },
  {
    key: 'sql',
    label: 'SQL 脚本骨架',
    desc: '事务包裹 + 建表 + 注释，可直接执行',
    exts: ['sql'],
    build: (name) =>
      [
        `-- ============================================================`,
        `-- ${titleOf(name)}`,
        `-- 创建时间：${today()}`,
        `-- 说明：执行前请确认库名与表名，建议先在测试库验证`,
        `-- ============================================================`,
        '',
        '-- SET NAMES utf8mb4;',
        '',
        'START TRANSACTION;',
        '',
        '-- 1) 建表（按需修改字段）',
        'CREATE TABLE IF NOT EXISTS `t_demo` (',
        '  `id` BIGINT NOT NULL AUTO_INCREMENT COMMENT \'主键\',',
        '  `name` VARCHAR(128) NOT NULL DEFAULT \'\' COMMENT \'名称\',',
        '  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT \'创建时间\',',
        '  PRIMARY KEY (`id`)',
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='示例表';",
        '',
        '-- 2) 变更语句',
        '-- ALTER TABLE `t_demo` ADD COLUMN `remark` VARCHAR(255) NULL COMMENT \'备注\';',
        '',
        '-- 3) 验证',
        '-- SELECT COUNT(*) FROM `t_demo`;',
        '',
        'COMMIT;',
        '-- ROLLBACK;',
        '',
      ].join('\n'),
  },
  {
    key: 'yaml',
    label: 'YAML 配置骨架',
    desc: '分层配置 + 环境覆盖',
    exts: ['yml', 'yaml'],
    build: (name) =>
      [
        `# ${titleOf(name)}`,
        `# 创建时间：${today()}`,
        '',
        'app:',
        '  name: demo',
        '  env: prod',
        '',
        'server:',
        '  host: 0.0.0.0',
        '  port: 8080',
        '',
        'log:',
        '  level: info',
        '  path: /var/log/app',
        '',
        'overrides:',
        '  # 按环境覆盖上面的值',
        '  test:',
        '    server:',
        '      port: 18080',
        '',
      ].join('\n'),
  },
  {
    key: 'shell',
    label: 'Shell 脚本骨架',
    desc: '严格模式 + 参数校验 + 日志',
    exts: ['sh', 'bash'],
    build: (name) =>
      [
        '#!/usr/bin/env bash',
        `# ${titleOf(name)}`,
        `# 创建时间：${today()}`,
        'set -euo pipefail',
        '',
        'LOG_FILE="${LOG_FILE:-/tmp/$(basename "$0").log}"',
        '',
        'log() { echo "[$(date +%F\\ %T)] $*" | tee -a "$LOG_FILE"; }',
        '',
        'main() {',
        '  log "start"',
        '  # TODO: 在这里写实际逻辑',
        '  log "done"',
        '}',
        '',
        'main "$@"',
        '',
      ].join('\n'),
  },
  {
    key: 'json',
    label: 'JSON 骨架',
    desc: '对象 + 数组示例',
    exts: ['json'],
    build: (name) =>
      JSON.stringify(
        {
          name: titleOf(name),
          createdAt: today(),
          enabled: true,
          items: [{ key: 'demo', value: 1 }],
        },
        null,
        2,
      ) + '\n',
  },
]

/** 只显示"适配当前类型"的模板 + 空白（选 md 时不该看到 SQL 骨架） */
const templates = computed<TplDef[]>(() => {
  const ext = form.ext
  return TEMPLATES.filter((t) => t.key === 'blank' || !t.exts.length || t.exts.includes(ext))
})

function pickTemplate(key: TemplateKey) {
  form.tpl = key
}

function extHelp(ext: string): string {
  const map: Record<string, string> = {
    md: 'Markdown',
    markdown: 'Markdown',
    sql: 'SQL 脚本',
    txt: '纯文本',
    yml: 'YAML 配置',
    yaml: 'YAML 配置',
    json: 'JSON',
    xml: 'XML',
    ini: 'INI 配置',
    conf: '配置文件',
    log: '日志文本',
    sh: 'Shell 脚本',
    py: 'Python',
    js: 'JavaScript',
    ts: 'TypeScript',
    go: 'Go',
    java: 'Java',
    toml: 'TOML',
    properties: 'Java 配置',
    env: '环境变量',
  }
  return map[ext] || ext.toUpperCase()
}

/* ------------------------------------------------------------------ 扩展名同步 */

/** 从输入里拆出「主名 + 扩展名」；`建表.sql` → `{stem:'建表', ext:'sql'}` */
function splitName(raw: string): { stem: string; ext: string } {
  const name = (raw || '').trim()
  const m = /^(.*)\.([A-Za-z0-9]{1,16})$/.exec(name)
  if (!m) return { stem: name, ext: '' }
  return { stem: m[1], ext: m[2].toLowerCase() }
}

/**
 * 用户输入时若带扩展名：把它作为"以输入为准"，并同步类型下拉。
 * （不在 `watch` 里回写 `form.stem`，否则用户打字中间态 `建.` 会被吃掉，光标乱跳。）
 */
function onStemInput() {
  nameError.value = ''
  const { ext } = splitName(form.stem)
  if (ext && extOptions.value.includes(ext) && ext !== form.ext) {
    // 以输入里的扩展名为准，同时把下拉同步过去（让用户看到"实际会用哪个扩展名"）。
    // ⚠️ **不自动改模板**：用户已经选好的模板若被悄悄换掉，创建出来的内容会和预期不符。
    const stillValid = templates.value.some((t) => t.key === form.tpl)
    form.ext = ext
    if (!stillValid) form.tpl = 'blank'
  }
}

watch(
  () => form.stem,
  () => onStemInput(),
)

/** 最终文件名：已输入扩展名以输入为准，否则补当前类型 */
const finalName = computed(() => {
  const { stem, ext } = splitName(form.stem)
  const base = (stem || '').trim()
  if (!base) return ''
  const e = ext || form.ext
  return `${base}.${e}`
})

const placeholder = computed(() => `如：建表（自动补 .${form.ext}）`)

/* ------------------------------------------------------------------ 模板默认值 */

function defaultTemplateFor(ext: string): TemplateKey {
  const hit = TEMPLATES.find((t) => t.exts.includes(ext))
  return hit ? hit.key : 'blank'
}

/** 用户主动改类型：若输入里已带扩展名，就把它替换成新类型（"以用户当前选择为准"） */
function onExtChange(ext: string) {
  nameError.value = ''
  const { stem, ext: typedExt } = splitName(form.stem)
  if (typedExt) form.stem = `${stem}.${ext}`
  // 模板列表会随类型收窄：当前模板不再适用时回到「空白」，而不是偷偷换成另一个骨架
  if (!templates.value.some((t) => t.key === form.tpl)) form.tpl = 'blank'
}

/* ------------------------------------------------------------------ 打开时重置 */

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    // 默认类型：`md`（若字典里没有则取第一个可编辑类型）
    form.ext = extOptions.value.includes('md') ? 'md' : extOptions.value[0] || 'md'
    form.stem = ''
    // 默认给 Markdown 骨架：用户点"创建"就能直接开始写，而不是面对空白页
    form.tpl = defaultTemplateFor(form.ext)
    nameError.value = ''
    submitting.value = false
    setTimeout(() => nameInput.value?.focus(), 50)
  },
)

function onClosed() {
  form.stem = ''
  nameError.value = ''
}

/* ------------------------------------------------------------------ 提交 */

const conflictTip = ref('')

/** 生成唯一内容（防后端"同名同内容秒传"把新建变成打开旧文件） */
function contentWithNonce(body: string): string {
  const stamp = new Date().toISOString()
  // 文本类型都用注释语法插入时间戳；统一用 `#` 对 md/yaml/sh/sql(--) 都安全的情形：
  // 这里按文件类型选注释符，避免把时间戳写进 JSON 结构里
  const ext = splitName(finalName.value).ext || form.ext
  const line = (() => {
    if (ext === 'json') return `// 创建时间：${stamp}`
    if (ext === 'sql') return `-- 创建时间：${stamp}`
    if (ext === 'md' || ext === 'markdown') return `<!-- 创建时间：${stamp} -->`
    if (['yml', 'yaml', 'sh', 'py', 'bash', 'toml', 'properties', 'env', 'conf', 'cfg', 'ini'].includes(ext)) {
      return `# 创建时间：${stamp}`
    }
    if (ext === 'html' || ext === 'htm' || ext === 'xml') return `<!-- 创建时间：${stamp} -->`
    return stamp
  })()
  if (ext === 'json') {
    // JSON 不能直接插注释：包一层合法 JSON 的 `_createdAt` 字段
    try {
      const obj = body.trim() ? JSON.parse(body) : {}
      const merged = obj && typeof obj === 'object' && !Array.isArray(obj) ? { ...obj, _createdAt: stamp } : { data: obj, _createdAt: stamp }
      return JSON.stringify(merged, null, 2) + '\n'
    } catch {
      return `{\n  "_createdAt": ${JSON.stringify(stamp)}\n}\n`
    }
  }
  return `${body}${body.endsWith('\n') || !body ? '' : '\n'}${line}\n`
}

async function submit() {
  if (submitting.value) return
  nameError.value = ''
  const name = finalName.value
  const { stem } = splitName(form.stem)
  if (!stem.trim()) {
    nameError.value = '请输入文件名'
    nameInput.value?.focus()
    return
  }
  if (/[/\\]/.test(stem)) {
    nameError.value = '文件名不能包含 / 或 \\'
    return
  }
  if (!extOptions.value.includes(splitName(name).ext)) {
    nameError.value = `不支持的类型「.${splitName(name).ext}」，请从下拉里选择`
    return
  }

  const tpl = TEMPLATES.find((t) => t.key === form.tpl) || TEMPLATES[0]
  const content = tpl.build(name)

  submitting.value = true
  conflictTip.value = ''
  try {
    let doc = await createTextDocument(props.projectId, name, content, { folderId: props.folderId })
    // 秒传：同名同内容已存在 → 后端直接返回旧文档。补一个时间戳再传一次，保证是"新建"
    if (isDeduplicated(doc)) {
      doc = await createTextDocument(props.projectId, name, contentWithNonce(content), { folderId: props.folderId })
    }
    // 同名自动改名要说清楚"实际建成了什么"（用户以为是 `建表.sql`，实际是 `建表 (2).sql`）
    if (doc?.name && doc.name !== name) {
      ElMessage.warning(`已存在同名文件，实际创建为「${doc.name}」`)
    } else {
      ElMessage.success(`已创建「${doc?.name || name}」`)
    }
    visible.value = false
    emit('created', doc)
  } catch (e) {
    // 常见：422 PROJECT_ARCHIVED / 413 超限 / 409 同名过多——错误 message 已由后端给出
    conflictTip.value = `创建失败：${errorMessage(e)}`
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped lang="scss">
/* F1：下拉双列（术语 + 一句话说明），与文档库其它下拉一致 */
.opt-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.opt-help { color: var(--dsj-text-3); font-size: 12px; }
.term-hint {
  font-size: 12px;
  color: var(--dsj-text-3);
  line-height: 18px;
  margin-top: 2px;
}
.name-preview { color: var(--dsj-text-1); }
.ext-suffix { color: var(--dsj-text-3); font-size: 12px; }

.tpl-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  width: 100%;
}
.tpl-item {
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  padding: 8px 10px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s, box-shadow 0.15s;
  &:hover { border-color: var(--dsj-primary); }
  &.active {
    border-color: var(--dsj-primary);
    background: var(--dsj-primary-soft);
    box-shadow: 0 0 0 1px var(--dsj-primary) inset;
  }
  .tpl-title { font-size: 13px; font-weight: 600; }
  .tpl-desc { font-size: 12px; color: var(--dsj-text-3); margin-top: 2px; line-height: 16px; }
}
.loc {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--dsj-text-2);
  min-width: 0;
}
</style>
