/**
 * 任务导图 API（docs/21）。
 *
 * 后端 `GET /tasks/map` 返回**已经算好的**树：进度、逾期、颜色语义全部由后端给，
 * 前端只做「数据 → ECharts option」的映射，**不得自行推算百分比或逾期**。
 */
import { get } from '@/api/http'

/** 非叶节点（L1~L4）：`done` 是**已关闭数量** */
export interface MapNode {
  id: string
  label: string
  total: number
  open: number
  resolved: number
  done: number
  overdue: number
  progress: number
  children: (MapNode | MapLeaf)[]
  // 以下按层级可选
  help?: string
  code?: string
  priority?: string
  status?: string
  // L4 状态节点专用：leaf_limit 截断（**与顶层 truncated 不是一回事**）
  leaf_truncated?: boolean
  leaf_total?: number
}

/** 叶子（L5）：`done` 是**布尔**（是否已关闭），与 MapNode 的同名字段含义不同 */
export interface MapLeaf {
  id: string
  label: string
  task_id: number
  task_no: string
  status: string
  status_label: string
  help?: string
  priority: string
  progress: number
  due_at: string | null
  overdue: boolean
  pinned: boolean
  assignee_name: string
  category_path: string
  done: boolean
}

export interface MapKpi {
  total: number
  open: number
  resolved: number
  closed: number
  overdue: number
  p1_open: number
  progress: number
}

export interface TaskMapData {
  scope: 'mine' | 'all'
  range: 'active' | 'month' | 'quarter' | 'custom'
  period: { start?: string; end?: string }
  generated_at: string
  /** 顶层 `max_tasks` 整体截断（KPI 也不全） */
  truncated: boolean
  kpi: MapKpi
  root: MapNode
}

export interface TaskMapQuery {
  scope?: 'mine' | 'all'
  range?: 'active' | 'month' | 'quarter' | 'custom'
  start?: string
  end?: string
  task_type?: 'all' | 'ops' | 'project'
  leaf_limit?: number
  max_tasks?: number
}

/** 拉取任务导图数据 */
export function getTaskMap(query: TaskMapQuery = {}) {
  return get<TaskMapData>('/tasks/map', query as Record<string, unknown>)
}

/** 类型守卫：区分叶子与分支节点（叶子一定有 `task_id`） */
export function isLeaf(n: MapNode | MapLeaf): n is MapLeaf {
  return (n as MapLeaf).task_id !== undefined
}
