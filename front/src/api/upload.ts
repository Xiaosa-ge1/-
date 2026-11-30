import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse } from '../types/api'

/**
 * 笔记附件 —— 图片与文件的上传/解析。
 *
 * 🔴 所有附件都**先落盘再引用**：正文里只存 `/media/...` 的 URL。
 * `notes.content` 是 MySQL 的 TEXT 列，把图片 base64 塞进去会直接写库失败；
 * 而且 base64 会让语义检索拿到几万字符的无意义串。
 */

export interface UploadedImage {
  url: string
  name: string
  size: number
  width: number
  height: number
  /** 视觉模型生成的一句话描述，写进 Markdown 的 alt 位 */
  alt: string
}

export interface UploadedFile {
  url: string
  name: string
  /** 上传时的原始文件名，用于展示 */
  filename: string
  size: number
  ext: string
}

export interface ExtractResult {
  text: string
  chars: number
  truncated: boolean
  message: string
}

function wrap(file: File) {
  const form = new FormData()
  form.append('file', file)
  return form
}

export const uploadApi = {
  image: async (file: File): Promise<UploadedImage> => {
    const res = await client.post<ApiResponse<UploadedImage>>(
      endpoints.noteUploadImage,
      wrap(file),
      { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 60_000 },
    )
    return res.data.data
  },

  file: async (file: File): Promise<UploadedFile> => {
    const res = await client.post<ApiResponse<UploadedFile>>(
      endpoints.noteUploadFile,
      wrap(file),
      { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 120_000 },
    )
    return res.data.data
  },

  /** 把已上传的附件解析成纯文本（走已存的文件，不再传一次） */
  extract: async (name: string, maxChars?: number): Promise<ExtractResult> => {
    const res = await client.post<ApiResponse<ExtractResult>>(
      endpoints.noteExtract,
      { name, ...(maxChars ? { max_chars: maxChars } : {}) },
      // PDF 解析可能要十几秒，默认 30s 的全局超时不够
      { timeout: 180_000 },
    )
    return res.data.data
  },
}
