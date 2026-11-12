import client from './client'
import { endpoints } from './endpoints'
import type {
  ApiResponse,
  DayNotePayload,
  DailySummary,
  ReviewListData,
  ReviewMarkResult,
  ReviewOverview,
  ReviewQuestionSet,
  ReviewRecomputeResult,
  ReviewSettings,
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

  getQuestion: async (noteId: string) => {
    const res = await client.get<ApiResponse<ReviewQuestionSet>>(endpoints.reviewQuestion(noteId))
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
}
