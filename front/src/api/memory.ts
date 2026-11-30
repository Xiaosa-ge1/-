import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse, MemoryAuditReport, MemoryItem } from '../types/api'

type MemoryListData = { items: MemoryItem[]; total: number }

export const memoryApi = {
  list: async (status?: string) => {
    const url = status ? `${endpoints.memoryList}?status=${status}` : endpoints.memoryList
    const res = await client.get<ApiResponse<MemoryListData>>(url)
    return res.data.data
  },

  /** 手动晋升到常驻层；外部来源（T3）后端会拒绝，这里把原因透出来 */
  promote: async (id: string) => {
    const res = await client.post<ApiResponse<{ ok: boolean; reason?: string }>>(endpoints.memoryPromote(id))
    return { ...res.data.data, message: res.data.message }
  },

  /** 人工修订。改完后端会把 stale 拉回 active（动手改 = 已确认） */
  update: async (id: string, patch: { purpose?: string; content?: string; volatility?: string }) => {
    const res = await client.put<ApiResponse<{ ok: boolean; reason?: string }>>(
      endpoints.memoryItem(id),
      patch,
    )
    return { ...res.data.data, message: res.data.message }
  },

  remove: async (id: string) => {
    const res = await client.delete<ApiResponse<{ deleted: boolean }>>(endpoints.memoryItem(id))
    return res.data.data
  },

  /** 手动跑一轮审计。报告不落库，只有这一次的返回值。
   *  `deep=true` 才会调模型核对结论（后端默认关，见 MEMORY_DEEP_AUDIT） */
  audit: async (deep = false) => {
    const url = deep ? `${endpoints.memoryAudit}?deep=true` : endpoints.memoryAudit
    const res = await client.post<ApiResponse<MemoryAuditReport>>(url)
    return res.data.data
  },
}
