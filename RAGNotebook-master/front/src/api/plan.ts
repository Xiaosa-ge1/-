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
   * 拖动落点。只告诉后端「放到哪天、在哪两条之间」，开始时刻由后端按相邻计划算 ——
   * 算法放前端就是不可测代码，而且前端只有当前窗口的数据，算不准。
   */
  schedule: async (id: string, data: PlanSchedulePayload) => {
    const res = await client.post<ApiResponse<Note>>(endpoints.planSchedule(id), data)
    return res.data.data
  },

  delete: async (id: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.planDelete(id))
    return res.data
  },
}
