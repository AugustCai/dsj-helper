import { get } from './http'

/**
 * 建单「提出人」的历史候选（第 11 轮）。
 *
 * 用户需求原话：「任务的提出人优化，加载之前任务填过的反馈人，可以选可以填」。
 * 后端按 `reporter_name` 聚合最近用过的反馈人，同一姓名带出**最新一次**的所属/联系方式。
 */
export interface ReporterCandidate {
  /** 反馈人姓名（聚合键；三方人员没有系统账号） */
  name: string
  /** 最近一次填写的所属 */
  org?: string | null
  /** 最近一次填写的联系方式 */
  contact?: string | null
  /** 若是系统用户，则带出 user_id（可回填关联） */
  user_id?: number | null
  /** 历史出现次数 */
  times?: number
  last_used_at?: string | null
  last_task_id?: number
}

/**
 * 拉取提出人历史候选。**失败返回空数组**（只是辅助，不该阻塞建单）。
 *
 * `scope=mine`（默认）只统计自己建过的任务；`all` 需要组内/全部数据范围，
 * 越权时后端 403 —— 这里按"空候选"处理并**不提示**，因为用户是在建单路上，
 * 弹一个"无权查看全量历史"只会打断他。
 */
export async function fetchReporterCandidates(params?: {
  keyword?: string
  scope?: 'mine' | 'all'
  limit?: number
}): Promise<ReporterCandidate[]> {
  try {
    const res = await get<{ items?: ReporterCandidate[] }>('/tasks/reporter-candidates', params as any, true)
    const list = Array.isArray(res) ? (res as any) : res?.items
    return Array.isArray(list) ? list.filter((i: any) => i && String(i.name || '').trim()) : []
  } catch {
    return []
  }
}
