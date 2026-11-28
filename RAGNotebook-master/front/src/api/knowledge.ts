import client from './client'
import { endpoints } from './endpoints'
import type {
  ApiResponse,
  KnowledgeDocument,
  KnowledgeDocumentDetail,
  KnowledgeFolder,
  KnowledgeTreeData,
} from '../types/api'

interface KnowledgeListData {
  documents: KnowledgeDocument[]
  total_count: number
}

export const knowledgeApi = {
  list: async () => {
    const res = await client.get<ApiResponse<KnowledgeListData>>(endpoints.knowledgeList)
    return res.data
  },

  /** 左栏一次取全：文件夹树 + 文档归属 + 未分类数 */
  tree: async () => {
    const res = await client.get<ApiResponse<KnowledgeTreeData>>(endpoints.knowledgeTree)
    return res.data.data
  },

  createFolder: async (name: string, parentId?: string | null) => {
    const res = await client.post<ApiResponse<KnowledgeFolder>>(endpoints.knowledgeFolders, {
      name,
      parent_id: parentId ?? null,
    })
    return res.data.data
  },

  /**
   * 改名 / 换父夹。
   * 🔴 `parent_id` 必须显式传（含 null）：不传等于「不改父夹」，
   * 传 null 才是「移到根下」。两者在界面上都是移动，但语义不同。
   */
  updateFolder: async (id: string, payload: { name?: string; parent_id?: string | null }) => {
    const res = await client.put<ApiResponse<KnowledgeFolder>>(endpoints.knowledgeFolder(id), payload)
    return res.data.data
  },

  deleteFolder: async (id: string) => {
    const res = await client.delete<ApiResponse<{ deleted_folders: number; moved_documents: number }>>(
      endpoints.knowledgeFolder(id),
    )
    return res.data.data
  },

  moveDocument: async (filename: string, folderId: string | null) => {
    const res = await client.post<ApiResponse<{ filename: string; folder_id: string | null }>>(
      endpoints.knowledgeDocFolder,
      { filename, folder_id: folderId },
    )
    return res.data.data
  },

  detail: async (filename: string) => {
    const res = await client.get<ApiResponse<KnowledgeDocumentDetail>>(endpoints.knowledgeDetail, { params: { filename } })
    return res.data
  },

  /**
   * 保存编辑后的正文（2026-11-29）。
   *
   * 后端走的是整篇重切 + 整篇重写，不是段落级 diff —— 每次保存都重算这篇的向量。
   * 文件名不能改：文件夹归属与网页来源都按 (user_id, filename) 对齐。
   */
  updateDocument: async (filename: string, content: string) => {
    const res = await client.put<ApiResponse<{ chunk_count: number; md5: string }>>(
      endpoints.knowledgeDocument,
      { filename, content },
    )
    return res.data
  },

  deleteByFilename: async (filename: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.knowledgeDeleteFilename, { params: { filename } })
    return res.data
  },

  deleteByMd5: async (md5: string) => {
    const res = await client.delete<ApiResponse<null>>(endpoints.knowledgeMd5Delete(md5))
    return res.data
  },

  cleanAll: async () => {
    const res = await client.delete<ApiResponse<null>>(endpoints.cleanVectors)
    return res.data
  },
}
