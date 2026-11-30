import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse, DeleteCategoryResponse, Note, NoteListResponse, NoteStats, RelatedFragment } from '../types/api'

export type AssistAction =
  | 'expand'
  | 'summarize'
  | 'polish'
  | 'study_summary'
  | 'study_qa'
  | 'study_cloze'

/** 润色要求：`instruction` 是当前生效的值，`default` 用于「恢复默认」 */
export interface AssistInstruction {
  instruction: string
  default: string
  is_custom: boolean
}

export async function getAssistInstruction(): Promise<AssistInstruction> {
  const res = await client.get<ApiResponse<AssistInstruction>>(endpoints.noteAssistInstruction)
  return res.data.data
}

export async function saveAssistInstruction(instruction: string) {
  const res = await client.put<ApiResponse<{ saved: boolean; instruction: string }>>(
    endpoints.noteAssistInstruction,
    { instruction },
  )
  return res.data
}

export async function resetAssistInstruction(): Promise<AssistInstruction> {
  const res = await client.delete<ApiResponse<AssistInstruction>>(endpoints.noteAssistInstruction)
  return res.data.data
}

/**
 * 写作辅助的流式调用。
 *
 * 用原生 fetch 而不是 axios：浏览器里 axios 拿不到流式响应体（`responseType: 'stream'`
 * 只在 Node 端有效），必须自己读 `ReadableStream`。
 *
 * 服务端每帧是 `data: {"delta": "..."}`，结束发 `data: {"done": true}`，
 * 出错发 `data: {"error": "..."}`。这里按空行切帧，逐块回调。
 */
export async function assistStream(
  content: string,
  action: AssistAction,
  onDelta: (text: string) => void,
  signal?: AbortSignal,
): Promise<string> {
  const token = localStorage.getItem('jwt_token')
  const res = await fetch(endpoints.noteAssistStream, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ content, action }),
    signal,
  })

  if (!res.ok || !res.body) {
    throw new Error(`写作助手请求失败（HTTP ${res.status}）`)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let full = ''

  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })

      let sep = buffer.indexOf('\n\n')
      while (sep >= 0) {
        const frame = buffer.slice(0, sep)
        buffer = buffer.slice(sep + 2)

        for (const line of frame.split('\n')) {
          if (!line.startsWith('data:')) continue
          const raw = line.slice(5).trim()
          if (!raw) continue
          let payload: { delta?: string; done?: boolean; error?: string }
          try {
            payload = JSON.parse(raw)
          } catch {
            continue
          }
          if (payload.error) throw new Error(payload.error)
          if (payload.delta) {
            full += payload.delta
            onDelta(payload.delta)
          }
        }
        sep = buffer.indexOf('\n\n')
      }
    }
  } finally {
    reader.releaseLock()
  }

  return full
}

/**
 * 语音转文字。
 *
 * 走原生 fetch + FormData：axios 也能传，但这里不需要拦截器的 401 跳转逻辑，
 * 而且能顺便拿到非 2xx 的原始 message（后端业务错误放在 message 里）。
 */
export async function transcribeAudio(
  blob: Blob,
): Promise<{ text: string; message?: string }> {
  const token = localStorage.getItem('jwt_token')
  const form = new FormData()
  form.append('file', blob, 'audio.wav')

  const res = await fetch(endpoints.noteAsrTranscribe, {
    method: 'POST',
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: form,
  })
  if (!res.ok) {
    throw new Error(`语音识别请求失败（HTTP ${res.status}）`)
  }

  const body = (await res.json()) as {
    data?: { text?: string } | null
    message?: string
  }
  return {
    text: body?.data?.text ?? '',
    message: body?.message,
  }
}

export const notesApi = {
  list: async (params: { page?: number; page_size?: number; category?: string; tag?: string; sort_by?: string }) => {
    const res = await client.get<ApiResponse<NoteListResponse>>(endpoints.noteList, { params })
    return res.data
  },

  /** 用户用过的全部标签（按使用次数倒序）：筛选、联想、复习规则共用 */
  getTags: async () => {
    const res = await client.get<ApiResponse<{ items: { name: string; count: number }[]; total: number }>>(
      endpoints.noteTags,
    )
    return res.data.data
  },

  get: async (id: string) => {
    const res = await client.get<ApiResponse<Note>>(endpoints.noteDetail(id))
    return res.data
  },

  /**
   * 上报「用户打开了这篇」。只用于判断「长期没打开」，
   * Agent 内部读正文不走这里，失败也不打扰用户。
   */
  markOpened: async (id: string) => {
    await client.post(endpoints.noteOpened(id))
  },

  create: async (data: {
    title: string
    content: string
    category?: string
    tags?: string[]
    review_enabled?: boolean
    review_question_count?: number | null
  }) => {
    const res = await client.post<ApiResponse<Note>>(endpoints.noteCreate, data)
    return res.data
  },

  update: async (id: string, data: Partial<Note>) => {
    const res = await client.put<ApiResponse<Note>>(endpoints.noteUpdate(id), data)
    return res.data
  },

  delete: async (id: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.noteDelete(id))
    return res.data
  },

  stats: async () => {
    const res = await client.get<ApiResponse<NoteStats>>(endpoints.noteStats)
    return res.data
  },

  search: async (query: string) => {
    const res = await client.get<ApiResponse<NoteListResponse>>(endpoints.noteSearch, { params: { q: query } })
    return res.data
  },

  related: async (id: string) => {
    const res = await client.get<ApiResponse<RelatedFragment[]>>(endpoints.noteRelated(id))
    return res.data
  },

  download: async (id: string) => {
    const res = await client.get<Blob>(endpoints.noteDownload(id), { responseType: 'blob' })
    return res.data
  },

  batchDelete: async (ids: string[]) => {
    const res = await client.post<ApiResponse<null>>(endpoints.noteBatchDelete, { ids })
    return res.data
  },

  batchDownload: async (ids: string[]) => {
    const res = await client.post<Blob>(endpoints.noteBatchDownload, { ids }, { responseType: 'blob' })
    return res.data
  },

  batchUpdateCategory: async (ids: string[], category: string) => {
    const res = await client.put<ApiResponse<null>>(endpoints.noteBatchCategory, { ids, category })
    return res.data
  },

  batchPin: async (ids: string[], is_pinned: boolean) => {
    const res = await client.put<ApiResponse<null>>(endpoints.noteBatchPin, { ids, is_pinned })
    return res.data
  },

  deleteCategory: async (category: string) => {
    const res = await client.delete<ApiResponse<DeleteCategoryResponse>>(endpoints.noteCategoryDelete(category))
    return res.data
  },

  pin: async (id: string) => {
    const res = await client.put<ApiResponse<Note>>(endpoints.notePin(id))
    return res.data
  },

  // ---- 回收站 ----
  // 删除接口本身没变（POST/DELETE /note/:id），语义已经改成「移入回收站」，
  // 所以这里的注释和提示文案要跟着改，不然用户以为删了就没了。

  trashList: async (params: { page?: number; page_size?: number }) => {
    const res = await client.get<ApiResponse<NoteListResponse>>(endpoints.noteTrashList, { params })
    return res.data
  },

  restore: async (id: string) => {
    const res = await client.post<ApiResponse<null>>(endpoints.noteTrashRestore(id))
    return res.data
  },

  purge: async (id: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.noteTrashPurge(id))
    return res.data
  },

  purgeAll: async () => {
    const res = await client.delete<ApiResponse<null>>(endpoints.noteTrashPurgeAll)
    return res.data
  },
}
