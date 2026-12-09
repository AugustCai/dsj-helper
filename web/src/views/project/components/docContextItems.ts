/**
 * 文档库右键菜单的**菜单项构造**（纯函数，无副作用、不弹窗、不请求）。
 *
 * 拆成独立文件的原因：列表行、网格卡片、文件夹、空白区域四种右键目标都要出菜单，
 * 若在三个组件里各写一份 `v-if`，能力口径很快会漂移（例如某处忘了判 `download`）。
 * 这里**只负责"能做什么 + 为什么不能做"**，真正执行仍复用 `useDocLibrary` 的 action 函数
 * （`Design.md` 的"显隐只看 capabilities"约束：菜单项是否出现/置灰，全部由这里判）。
 *
 * 能力 → 菜单（docs/20 §4.3，**不判 `status`**，已归档/已到期后端已把写能力剔除）：
 * - `edit`        → 重命名 / 移动到… / 新建文件夹
 * - `upload`      → 上传文件 / 新建文档
 * - `download`    → 预览 / 下载
 * - `delete_doc`  → 移入回收站 / 删除文件夹
 * - `purge_doc`   → 彻底删除（仅回收站）
 */
import type { ProjectCapability, ProjectDocument } from '@/api/project'
import { canEditDoc, canPreviewDoc, extLabel, kindOfDoc } from '@/views/project/components/docMeta'

/** 菜单项 id（页面 `switch` 分发到具体 action） */
export type DocMenuAction =
  | 'open'
  | 'preview'
  | 'edit'
  | 'download'
  | 'rename'
  | 'move'
  | 'versions'
  | 'trash'
  | 'purge'
  | 'restore'
  | 'new-folder'
  | 'new-doc'
  | 'upload'
  | 'open-folder'

/** 一条菜单项；`disabled` 配 `hint` 说明"为什么是灰的"（F1：不做无解释的置灰） */
export interface DocMenuItem {
  action: DocMenuAction
  label: string
  /** Element Plus 图标组件名（组件里解析为 `<component :is>`） */
  icon?: string
  disabled?: boolean
  hint?: string
  danger?: boolean
  /** 与上一条之间加分隔线（按"查看 / 修改 / 危险操作"分组） */
  divided?: boolean
}

export interface MenuCaps {
  canEdit: boolean
  canUpload: boolean
  canDownload: boolean
  canDelete: boolean
  canPurge: boolean
}

export function toMenuCaps(caps: ProjectCapability[]): MenuCaps {
  const has = (c: ProjectCapability) => caps.includes(c)
  return {
    canEdit: has('edit'),
    canUpload: has('upload'),
    canDownload: has('download'),
    canDelete: has('delete_doc'),
    canPurge: has('purge_doc'),
  }
}

const DIV = { divided: true } as const

/**
 * 文件菜单。
 *
 * 顺序对齐成熟网盘（阿里云盘 / 百度网盘）：「打开预览 → 编辑 → 下载」是高频，
 * 「重命名 / 移动」次之，「进回收站 / 彻底删除」永远在最下面并用红色区分。
 */
export function buildDocMenu(doc: Partial<ProjectDocument>, caps: MenuCaps): DocMenuItem[] {
  const items: DocMenuItem[] = []
  const inTrash = doc.in_trash === true
  const kind = kindOfDoc(doc)
  const ext = extLabel(doc)

  /* ---- ① 查看 ---- */
  if (canPreviewDoc(doc)) {
    items.push({
      action: 'preview',
      label: '预览',
      icon: 'View',
      disabled: !caps.canDownload,
      hint: caps.canDownload ? undefined : '没有预览/下载权限',
    })
  }
  if (!inTrash) {
    const editable = canEditDoc(doc)
    items.push({
      action: 'edit',
      label: '编辑',
      icon: 'EditPen',
      disabled: !editable || !caps.canEdit,
      hint: !editable ? `「${ext}」不支持在线编辑，请下载后编辑` : caps.canEdit ? undefined : '没有编辑权限',
    })
  }
  items.push({
    action: 'download',
    label: '下载',
    icon: 'Download',
    disabled: !caps.canDownload,
    hint: caps.canDownload ? undefined : '没有下载权限',
  })

  /* ---- ② 修改 ---- */
  if (!inTrash) {
    items.push(
      {
        action: 'rename',
        label: '重命名',
        icon: 'Edit',
        disabled: !caps.canEdit,
        hint: caps.canEdit ? undefined : '没有编辑权限',
        ...DIV,
      },
      {
        action: 'move',
        label: '移动到…',
        icon: 'Rank',
        disabled: !caps.canEdit,
        hint: caps.canEdit ? undefined : '没有编辑权限',
      },
      { action: 'versions', label: '历史版本', icon: 'Clock' },
    )
  }

  /* ---- ③ 危险操作 ---- */
  if (inTrash) {
    items.push(
      { action: 'restore', label: '恢复', icon: 'RefreshLeft', ...DIV },
      {
        action: 'purge',
        label: '彻底删除',
        icon: 'Delete',
        danger: true,
        disabled: !caps.canPurge,
        hint: caps.canPurge ? '不可恢复，包含全部历史版本' : '仅负责人 / 专项管理员可彻底删除',
      },
    )
  } else {
    items.push({
      action: 'trash',
      label: '移入回收站',
      icon: 'Delete',
      danger: true,
      divided: true,
      disabled: !caps.canDelete,
      hint: caps.canDelete ? '可在回收站恢复' : '没有删除权限',
    })
  }

  // `kind` 目前没有直接用于菜单文案，但保留判定结果便于后续按档位增减项（如 binary 不给"预览"）
  void kind
  return items
}

/** 文件夹菜单：打开 / 重命名 / 删除（对齐网盘） */
export function buildFolderMenu(caps: MenuCaps): DocMenuItem[] {
  return [
    { action: 'open-folder', label: '打开', icon: 'FolderOpened' },
    {
      action: 'rename',
      label: '重命名',
      icon: 'Edit',
      divided: true,
      disabled: !caps.canEdit,
      hint: caps.canEdit ? undefined : '没有编辑权限',
    },
    {
      action: 'trash',
      label: '删除',
      icon: 'Delete',
      danger: true,
      disabled: !caps.canDelete,
      hint: caps.canDelete ? '非空文件夹会二次确认，内容一起进回收站' : '没有删除权限',
    },
  ]
}

export interface BlankMenuOptions {
  /** 「新建文档」不可用的原因（如类型字典加载失败 / 可编辑类型为空）；不传即可用 */
  newDocDisabledHint?: string
}

/**
 * 表格 / 网格**空白区域**菜单：新建文件夹 / 新建文档 / 上传文件。
 *
 * 空白区右键在成熟网盘里就是"在这个目录里新建"，所以这几项永远排最前。
 */
export function buildBlankMenu(caps: MenuCaps, opts: BlankMenuOptions = {}): DocMenuItem[] {
  return [
    {
      action: 'new-folder',
      label: '新建文件夹',
      icon: 'FolderAdd',
      disabled: !caps.canEdit,
      hint: caps.canEdit ? undefined : '没有编辑权限',
    },
    {
      action: 'new-doc',
      label: '新建文档',
      icon: 'DocumentAdd',
      disabled: !caps.canEdit || !!opts.newDocDisabledHint,
      hint: caps.canEdit ? opts.newDocDisabledHint : '没有编辑权限',
    },
    {
      action: 'upload',
      label: '上传文件',
      icon: 'Upload',
      disabled: !caps.canUpload,
      hint: caps.canUpload ? undefined : '没有上传权限',
    },
  ]
}
