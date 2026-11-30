import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse } from '../types/api'

export interface ModelConfigItem {
  id: number
  name: string
  base_url: string
  /** 打码后的密钥，服务端从不返回明文 */
  api_key_masked: string
  model: string
  is_active: boolean
  send_thinking: boolean
  thinking: boolean
  send_sampling: boolean
  health: 'ok' | 'no_tool_call' | 'auth_failed' | 'bad_request' | 'unreachable' | 'error' | 'unknown'
  health_detail: string
}

export interface ModelConfigDraft {
  name?: string
  base_url: string
  api_key?: string
  model: string
  send_thinking?: boolean
  thinking?: boolean
  send_sampling?: boolean
}

export const modelConfigApi = {
  list: async () => {
    const res = await client.get<ApiResponse<{ items: ModelConfigItem[]; active_id: number | null }>>(
      endpoints.modelConfigList,
    )
    return res.data.data
  },

  create: async (body: ModelConfigDraft) => {
    const res = await client.post<ApiResponse<ModelConfigItem>>(endpoints.modelConfigCreate, body)
    return { item: res.data.data, message: res.data.message }
  },

  update: async (id: number, body: Partial<ModelConfigDraft>) => {
    const res = await client.patch<ApiResponse<ModelConfigItem>>(endpoints.modelConfigItem(id), body)
    return { item: res.data.data, message: res.data.message }
  },

  remove: async (id: number) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.modelConfigItem(id))
    return res.data.message
  },

  activate: async (id: number) => {
    const res = await client.post<ApiResponse<ModelConfigItem>>(endpoints.modelConfigActivate(id))
    return res.data
  },

  /** 用已存的密钥测：表单里不重填也能测 */
  testSaved: async (id: number) => {
    const res = await client.post<ApiResponse<{ health: string; detail: string }>>(
      endpoints.modelConfigTestSaved(id),
    )
    return { data: res.data.data, message: res.data.message }
  },

  /** 新建前测：密钥还没入库，由表单带上 */
  testDraft: async (body: ModelConfigDraft) => {
    const res = await client.post<ApiResponse<{ health: string; detail: string }>>(
      endpoints.modelConfigTestDraft,
      body,
    )
    return { data: res.data.data, message: res.data.message }
  },
}
