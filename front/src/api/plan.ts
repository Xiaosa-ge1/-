import client from './client'
import { endpoints } from './endpoints'
import type {
  ApiResponse,
  Note,
  PlanListResponse,
  PlanPayload,
  PlanSchedulePayload,
} from '../types/api'

/** 更新计划的字段。`duration: 0` 表示清空时长，不传表示不改 */
export interface PlanUpdatePayload {
  title?: string
  content?: string
  plan_date?: string
  plan_done?: boolean
  start?: string
  duration?: number
  break_min?: number
  priority?: 'normal' | 'urgent'
  /** 提醒开关与时刻；remind_at 传空串表示清空（回退开始时间） */
  remind?: boolean
  remind_at?: string
  /** 是否同时出现在笔记列表（同一行数据，计划页照旧可见可编辑） */
  plan_in_note?: boolean
}

/** 一条待提醒：计划闹钟或长期未回顾的笔记 */
export interface ReminderItem {
  kind: 'plan' | 'review'
  id: string
  title: string
  detail: string
  plan_date: string | null
}

/**
 * 计划 API —— 与笔记共用 notes 表，但走独立端点。
 * 计划不进笔记列表、不进语义检索，所以这里不带分类/搜索参数。
 */
export const planApi = {
  list: async (params?: { date_from?: string; date_to?: string }) => {
    const res = await client.get<ApiResponse<PlanListResponse>>(endpoints.planList, { params })
    return res.data.data?.plans ?? []
  },

  create: async (data: PlanPayload) => {
    const res = await client.post<ApiResponse<Note>>(endpoints.planCreate, data)
    return res.data.data
  },

  update: async (id: string, data: PlanUpdatePayload) => {
    const res = await client.put<ApiResponse<Note>>(endpoints.planUpdate(id), data)
    return res.data.data
  },

  /**
   * 拖动落点（2026-11-27 起只改顺序）。
   * 只告诉后端「放到哪天、在哪两条之间」，开始时间一律不动 ——
   * 没定时间的拖完还是没定，也不会把后面那条往后推。
   */
  schedule: async (id: string, data: PlanSchedulePayload) => {
    const res = await client.post<ApiResponse<Note>>(endpoints.planSchedule(id), data)
    return res.data.data
  },

  /** 把某一天的顺序按开始时间重排（用户显式点按钮才做） */
  reorderByTime: async (planDate: string) => {
    const res = await client.post<ApiResponse<{ count: number }>>(
      endpoints.planReorderByTime,
      { plan_date: planDate },
    )
    return res.data.data
  },

  /** 到点未提醒的计划。浏览器模式每 60 秒拉一次兜底 */
  reminders: async () => {
    const res = await client.get<ApiResponse<{ items: ReminderItem[] }>>(endpoints.planReminders)
    return res.data.data?.items ?? []
  },

  delete: async (id: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.planDelete(id))
    return res.data
  },
}
