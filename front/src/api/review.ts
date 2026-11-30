import client from './client'
import { endpoints } from './endpoints'
import type {
  ApiResponse,
  DayNotePayload,
  DailySummary,
  FootprintData,
  ReviewListData,
  ReviewMarkResult,
  ReviewOverview,
  ReviewQuestionSet,
  ReviewRecomputeResult,
  ReviewSettings,
  SummaryPrompt,
} from '../types/api'

export const reviewApi = {
  today: async () => {
    const res = await client.get<ApiResponse<ReviewListData>>(endpoints.reviewToday)
    return res.data.data
  },

  /**
   * 标记已回顾。
   * `correct` / `total` 会写进 review_logs 流水，日历靠它算出「那天做了几题」。
   * 不传也对（只记篇数），但传了成果卡才能和月历对上。
   */
  markDone: async (
    noteId: string,
    scores?: { correct: number; total: number },
    source: 'quiz' | 'manual' = 'quiz',
  ) => {
    const params = new URLSearchParams()
    if (scores) {
      params.set('correct', String(scores.correct))
      params.set('total', String(scores.total))
    }
    params.set('source', source)
    const res = await client.post<ApiResponse<ReviewMarkResult>>(
      `${endpoints.reviewDone(noteId)}?${params.toString()}`,
    )
    return res.data
  },

  /**
   * 取一组回顾题。
   *
   * 🔴 单独给 90 秒超时（2026-11-29）：出题是一次完整的模型调用，
   * 实测单篇 20-24 秒，遇上排队或长笔记就会压线；全局的 30 秒会把
   * 「模型慢」误报成「生成失败」，而这期间后端其实已经成功返回了。
   */
  getQuestion: async (noteId: string) => {
    const res = await client.get<ApiResponse<ReviewQuestionSet>>(
      endpoints.reviewQuestion(noteId),
      { timeout: 90000 },
    )
    return res.data.data
  },

  getSettings: async () => {
    const res = await client.get<ApiResponse<ReviewSettings>>(endpoints.reviewSettings)
    return res.data.data
  },

  updateSettings: async (payload: Partial<Omit<ReviewSettings, 'is_custom'>>) => {
    const res = await client.put<ApiResponse<ReviewSettings>>(endpoints.reviewSettings, payload)
    return res.data.data
  },

  recompute: async (dryRun: boolean) => {
    const res = await client.post<ApiResponse<ReviewRecomputeResult>>(
      endpoints.reviewRecompute(dryRun),
    )
    return res.data.data
  },

  /** 月度总览：复习日历 + 计划完成度，一次请求拿两个维度 */
  overview: async (month?: string) => {
    const res = await client.get<ApiResponse<ReviewOverview>>(endpoints.reviewOverview(month))
    return res.data.data
  },

  getDayNote: async (date?: string) => {
    const res = await client.get<ApiResponse<DayNotePayload>>(endpoints.reviewDayNote(date))
    return res.data.data
  },

  saveDayNote: async (content: string, date?: string) => {
    const res = await client.put<ApiResponse<DayNotePayload>>(endpoints.reviewDayNote(date), {
      content,
    })
    return res.data.data
  },

  /** AI 今日小结。默认读缓存；`refresh=true` 才重新生成 */
  getDaySummary: async (date?: string, refresh = false) => {
    const res = await client.get<ApiResponse<DailySummary>>(
      endpoints.reviewDaySummary(date, refresh),
    )
    return res.data.data
  },

  /** 今日足迹：统计 + 时间线。纯查库，不会因为模型慢而卡住 */
  getFootprint: async (date?: string) => {
    const res = await client.get<ApiResponse<FootprintData>>(endpoints.reviewFootprint(date))
    return res.data.data
  },

  getSummaryPrompt: async () => {
    const res = await client.get<ApiResponse<SummaryPrompt>>(endpoints.reviewSummaryPrompt)
    return res.data.data
  },

  saveSummaryPrompt: async (content: string) => {
    const res = await client.put<ApiResponse<{ saved: boolean; content?: string; message?: string }>>(
      endpoints.reviewSummaryPrompt,
      { content },
    )
    return res.data
  },

  resetSummaryPrompt: async () => {
    const res = await client.delete<ApiResponse<{ content: string; is_custom: boolean }>>(
      endpoints.reviewSummaryPrompt,
    )
    return res.data.data
  },
}
