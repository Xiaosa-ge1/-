import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse, DailySummary } from '../types/api'

/**
 * 每日总结 API。
 *
 * 与「每日回顾」的分工：回顾是做题巩固（问「记没记住」），
 * 总结是回看产出（问「今天干了什么」）。
 */
export const summaryApi = {
  /** 生成某天的总结，不传 date 就是今天。每次调用都会真的跑一次模型 */
  daily: async (date?: string) => {
    const res = await client.post<ApiResponse<DailySummary>>(endpoints.dailySummary, null, {
      params: date ? { date } : undefined,
    })
    return res.data.data
  },
}
