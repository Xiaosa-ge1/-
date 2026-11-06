import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse, Note, PlanListResponse, PlanPayload } from '../types/api'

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

  update: async (
    id: string,
    data: { title?: string; content?: string; plan_date?: string; plan_done?: boolean },
  ) => {
    const res = await client.put<ApiResponse<Note>>(endpoints.planUpdate(id), data)
    return res.data.data
  },

  delete: async (id: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.planDelete(id))
    return res.data
  },
}
