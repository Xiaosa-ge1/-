import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse, ReviewListData, ReviewMarkResult, ReviewQuestion } from '../types/api'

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
    const res = await client.get<ApiResponse<ReviewQuestion>>(endpoints.reviewQuestion(noteId))
    return res.data.data
  },
}
