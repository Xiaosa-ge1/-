import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse } from '../types/api'

export interface OpenBrowserResult {
  /** desktop = 已开原生窗口；unsupported = 当前是浏览器模式 */
  mode: 'desktop' | 'unsupported'
}

export const browserApi = {
  open: async (url: string) => {
    const res = await client.post<ApiResponse<OpenBrowserResult>>(endpoints.browserOpen, { url })
    return res.data.data
  },
}
