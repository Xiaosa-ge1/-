import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse } from '../types/api'

export interface OpenBrowserResult {
  /** desktop = 已嵌入主窗口；unsupported = 当前是浏览器模式 */
  mode: 'desktop' | 'unsupported'
}

export interface BrowserBoundsPayload {
  x: number
  y: number
  width: number
  height: number
  /** window.devicePixelRatio，后端乘它换成设备像素 */
  dpr: number
  visible: boolean
}

export interface BrowserState {
  mode?: 'desktop' | 'unsupported'
  url: string
  title: string
  can_back: boolean
  can_forward: boolean
  visible: boolean
}

export interface BrowserHistoryItem {
  id: string
  url: string
  title: string
  visit_count: number
  visited_at: string | null
}

/**
 * 内置浏览器。
 *
 * 🔴 位置由前端上报（`bounds`）：网页是**原生控件**，React 挪不动它，
 * 只能告诉后端「现在这一块区域在哪」，后端按矩形摆放。
 */
export const browserApi = {
  open: async (url: string) => {
    const res = await client.post<ApiResponse<OpenBrowserResult>>(endpoints.browserOpen, { url })
    return res.data.data
  },

  bounds: async (payload: BrowserBoundsPayload) => {
    await client.post<ApiResponse<{ ok: boolean }>>(endpoints.browserBounds, payload)
  },

  state: async () => {
    const res = await client.get<ApiResponse<BrowserState>>(endpoints.browserState)
    return res.data.data
  },

  navigate: async (url: string) => {
    await client.post<ApiResponse<{ ok: boolean }>>(endpoints.browserNavigate, { url })
  },

  back: async () => {
    await client.post<ApiResponse<{ ok: boolean }>>(endpoints.browserBack, {})
  },

  forward: async () => {
    await client.post<ApiResponse<{ ok: boolean }>>(endpoints.browserForward, {})
  },

  reload: async () => {
    await client.post<ApiResponse<{ ok: boolean }>>(endpoints.browserReload, {})
  },

  /** 回首页 = 隐藏原生视图，网页本身不销毁 */
  home: async () => {
    await client.post<ApiResponse<{ ok: boolean }>>(endpoints.browserHome, {})
  },

  history: async () => {
    const res = await client.get<ApiResponse<{ items: BrowserHistoryItem[] }>>(endpoints.browserHistory)
    return res.data.data?.items ?? []
  },

  removeHistory: async (id: string) => {
    await client.delete<ApiResponse<{ deleted: boolean }>>(endpoints.browserHistoryItem(id))
  },

  clearHistory: async () => {
    await client.delete<ApiResponse<{ deleted: number }>>(endpoints.browserHistory)
  },
}
