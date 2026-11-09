import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse, PlanRule, PlanRulePayload } from '../types/api'

/**
 * 日常任务规则 API。
 *
 * 规则与实例是两回事：改/删规则只影响**以后**生成的实例，
 * 已经生成出来的计划是真实发生过的安排，不会被连带删掉。
 */
export const planRuleApi = {
  list: async (): Promise<PlanRule[]> => {
    const res = await client.get<ApiResponse<{ rules: PlanRule[] }>>(endpoints.planRuleList)
    return res.data.data?.rules ?? []
  },

  create: async (data: PlanRulePayload): Promise<PlanRule | undefined> => {
    const res = await client.post<ApiResponse<PlanRule>>(endpoints.planRuleCreate, data)
    return res.data.data
  },

  update: async (id: string, data: Partial<PlanRulePayload> & { active?: boolean }) => {
    const res = await client.put<ApiResponse<PlanRule>>(endpoints.planRuleUpdate(id), data)
    return res.data.data
  },

  remove: async (id: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.planRuleDelete(id))
    return res.data
  },
}
