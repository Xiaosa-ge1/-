import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse, Note } from '../types/api'

interface FragmentListResponse {
  fragments: Note[]
}

/**
 * 今日碎片 API。
 *
 * 碎片是「今天冒出来的念头」，`note_type='fragment'`，**还不是笔记**：
 * 不进笔记列表、不进语义检索、不进复习队列。
 * 只有 `promote` 之后才改类型为 note、写向量、补建回顾记录。
 */
export const fragmentApi = {
  /** 取某天记的碎片，不传 date 就是今天 */
  list: async (date?: string) => {
    const res = await client.get<ApiResponse<FragmentListResponse>>(endpoints.fragmentList, {
      params: date ? { date } : undefined,
    })
    return res.data.data?.fragments ?? []
  },

  /**
   * 最近 N 天的碎片，倒序（最新在前）。
   *
   * 和 `list()` 的区别不是参数而是**用途**：`list()` 服务「今天记了什么」，
   * 这一个服务「上周三我记的那句是什么」。后者才是「每天都被记录下来」。
   */
  listRecent: async (days = 30) => {
    const res = await client.get<ApiResponse<FragmentListResponse>>(endpoints.fragmentRecent, {
      params: { days },
    })
    return res.data.data?.fragments ?? []
  },

  create: async (text: string) => {
    const res = await client.post<ApiResponse<Note>>(endpoints.fragmentCreate, { text })
    return res.data.data
  },

  /** 转成正式笔记：这一步之后它才出现在笔记列表、才能被检索到 */
  promote: async (id: string) => {
    const res = await client.post<ApiResponse<Note>>(endpoints.fragmentPromote(id))
    return res.data.data
  },
}
