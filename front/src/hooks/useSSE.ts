import { useRef, useState, useCallback } from 'react'
import type { SSEMessage, KnowledgeSSEMessage, SourceItem, SuggestionData } from '../types/api'

type SSECallback = {
  onThinking?: (stage: string, content?: string, details?: Record<string, unknown>) => void
  /**
   * 🔴 Agent 调用了某个工具（2026-10-21 新增）。
   * 这是「Agent 自主性」最直接的可视化信号 —— 让用户看见它自己决定了动作。
   */
  onToolCall?: (toolName: string) => void
  onResponse?: (content: string, sessionId?: string) => void
  onSources?: (items: SourceItem[], sessionId?: string) => void
  onSuggestion?: (data: SuggestionData, sessionId?: string) => void
  onDone?: (sessionId?: string) => void
  onError?: (error: string) => void
  onKnowledgeProgress?: (data: KnowledgeSSEMessage) => void
}

export function useSSE() {
  const abortRef = useRef<AbortController | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const start = useCallback(
    async (url: string, body: Record<string, unknown> | FormData, callbacks: SSECallback) => {
      setLoading(true)
      setError(null)
      abortRef.current = new AbortController()

      try {
        const token = localStorage.getItem('jwt_token')
        const isFormData = body instanceof FormData

        const response = await fetch(url, {
          method: 'POST',
          headers: {
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
            ...(isFormData ? {} : { 'Content-Type': 'application/json' }),
          },
          body: isFormData ? body : JSON.stringify(body),
          signal: abortRef.current.signal,
        })

        if (!response.ok) {
          callbacks.onError?.(`HTTP ${response.status}`)
          setError(`HTTP ${response.status}`)
          setLoading(false)
          return
        }

        const reader = response.body?.getReader()
        if (!reader) {
          callbacks.onError?.('No response body')
          setError('No response body')
          setLoading(false)
          return
        }

        const decoder = new TextDecoder()
        let buffer = ''

        // Response buffer: accumulate chunks and flush in batches
        const responseBuffer: string[] = []
        let lastSessionId: string | undefined
        const RESPONSE_FLUSH_THRESHOLD = 3

        const flushResponse = () => {
          if (responseBuffer.length === 0) return
          const content = responseBuffer.join('')
          responseBuffer.length = 0
          callbacks.onResponse?.(content, lastSessionId)
        }

        while (true) {
          const { done, value } = await reader.read()
          if (done) break

          buffer += decoder.decode(value, { stream: true })
          const lines = buffer.split('\n')
          buffer = lines.pop() || ''

          for (const line of lines) {
            if (line.startsWith('data: ')) {
              try {
                const data = JSON.parse(line.slice(6))

                // Handle knowledge SSE format
                if (data.event_type) {
                  const kmsg = data as KnowledgeSSEMessage
                  callbacks.onKnowledgeProgress?.(kmsg)
                  // 🔴 `event_type === 'error'` 此前**没有任何处理**，只被
                  // onKnowledgeProgress 带过后直接 continue 掉——
                  // 于是后端 `processor` / `_sync_slice_file` 辛苦拼出来的
                  // `error_message`（例如「不支持 .doc，请另存为 .docx」）
                  // **被整条丢弃**，用户只能看到文件状态变成「失败」，
                  // 拿不到任何原因。
                  // 这里补上：把 error_message 透给 onError，
                  // 让调用方能展示「为什么失败」而不只是「失败了」。
                  if (kmsg.event_type === 'error') {
                    callbacks.onError?.(kmsg.error_message || kmsg.message || '文件处理失败')
                    setError(kmsg.error_message || kmsg.message || '文件处理失败')
                  }
                  if (data.event_type === 'finish') {
                    callbacks.onDone?.()
                  }
                  continue
                }

                // Handle chat SSE format
                const msg = data as SSEMessage
                switch (msg.type) {
                  case 'thinking':
                    flushResponse()
                    callbacks.onThinking?.(msg.stage || '', msg.content, msg.details as Record<string, unknown> | undefined)
                    break
                  case 'tool_call':
                    // 🔴 工具调用插在正文之前（它发生在思考期间）⇒ 先把缓冲的正文吐出去
                    flushResponse()
                    if (msg.tool_name) callbacks.onToolCall?.(msg.tool_name)
                    break
                  case 'response':
                    if (msg.session_id) lastSessionId = msg.session_id
                    responseBuffer.push(msg.content || '')
                    if (responseBuffer.length >= RESPONSE_FLUSH_THRESHOLD) {
                      flushResponse()
                    }
                    break
                  case 'sources':
                    // 先把已缓冲的正文吐出去，保证「正文 -> 来源」的展示顺序
                    flushResponse()
                    if (msg.session_id) lastSessionId = msg.session_id
                    callbacks.onSources?.(msg.items || [], msg.session_id)
                    break
                  case 'suggestion':
                    flushResponse()
                    if (msg.session_id) lastSessionId = msg.session_id
                    callbacks.onSuggestion?.(
                      {
                        action: msg.action || '',
                        title: msg.title || '',
                        content_preview: msg.content_preview || '',
                      },
                      msg.session_id,
                    )
                    break
                  case 'done':
                    flushResponse()
                    callbacks.onDone?.(msg.session_id)
                    break
                  case 'error':
                    flushResponse()
                    callbacks.onError?.(msg.content || 'Unknown error')
                    setError(msg.content || 'Unknown error')
                    break
                }
              } catch {
                // skip malformed JSON lines
              }
            }
          }
        }
      } catch (err: unknown) {
        if (err instanceof Error && err.name !== 'AbortError') {
          callbacks.onError?.(err.message)
          setError(err.message)
        }
      } finally {
        setLoading(false)
      }
    },
    []
  )

  const abort = useCallback(() => {
    abortRef.current?.abort()
    setLoading(false)
  }, [])

  return { start, abort, loading, error }
}
