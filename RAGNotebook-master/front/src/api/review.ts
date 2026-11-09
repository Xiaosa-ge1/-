import client from './client'
import { endpoints } from './endpoints'
import type {
  ApiResponse,
  ReviewListData,
  ReviewMarkResult,
  ReviewQuestionSet,
  ReviewRecomputeResult,
  ReviewSettings,
} from '../types/api'

export const reviewApi = {
  today: async () => {
    const res = await client.get<ApiResponse<ReviewListData>>(endpoints.reviewToday)
    return res.data.data
  },

  markDone: async (noteId: string) => {
    const res = await client.post<ApiResponse<ReviewMarkResult>>(endpoints.reviewDone(noteId))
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
}
