export const endpoints = {
  // Auth
  login: '/user/login/',
  logout: '/user/logout/',
  register: '/user/register/',
  profile: '/user/detail/',
  userUpdate: '/user/update/',
  changePassword: '/user/reset-password/',

  // File upload
  uploadFile: '/file/upload/',

  // AI Chat
  agentQueryStream: '/chat/agent/query/stream',
  ragQuery: '/chat/rag/query',

  // Sessions
  getSession: (id: string) => `/chat/session/${id}`,
  deleteSession: (id: string) => `/chat/session/${id}`,
  getAllSessions: '/chat/sessions',
  getUserSessions: (userId: string) => `/chat/sessions/${userId}`,

  // Knowledge Base
  uploadSingleFile: '/knowledge/add/single',
  uploadMultipleFiles: '/knowledge/add/multiple',
  uploadMultipleStream: '/knowledge/add/multiple/stream',
  cleanVectors: '/knowledge/clean',
  knowledgeList: '/knowledge/list',
  knowledgeDetail: '/knowledge/detail',
  knowledgeChunks: '/knowledge/chunks',
  knowledgeImage: (md5: string, filename: string) => `/knowledge/image/${md5}/${filename}`,
  knowledgeMd5List: '/knowledge/md5/list',
  knowledgeMd5Delete: (md5: string) => `/knowledge/md5/delete/${md5}`,
  knowledgeDeleteFilename: '/knowledge/delete/filename',

  // Documents reorder
  reorderDocuments: '/chat/reorder',

  // Notes
  noteCreate: '/note/create',
  noteUpdate: (id: string) => `/note/${id}`,
  noteDelete: (id: string) => `/note/${id}`,
  noteDetail: (id: string) => `/note/${id}`,
  noteList: '/note/list',
  noteSearch: '/note/search',
  noteAutoTag: (id: string) => `/note/${id}/auto-tag`,
  noteRelated: (id: string) => `/note/${id}/related`,
  noteDownload: (id: string) => `/note/${id}/download`,
  notePin: (id: string) => `/note/${id}/pin`,
  noteStats: '/note/stats',
  noteAssistStream: '/note/assist/stream',
  noteAsrTranscribe: '/note/asr/transcribe',
  // 计划（与笔记共用 notes 表，独立页面）
  planList: '/note/plans',
  planCreate: '/note/plans',
  planUpdate: (id: string) => `/note/plans/${id}`,
  planDelete: (id: string) => `/note/plans/${id}`,
  planSchedule: (id: string) => `/note/plans/${id}/schedule`,
  // 日常任务规则（独立表，生成出来的实例仍是普通计划）
  planRuleList: '/note/plan-rules',
  planRuleCreate: '/note/plan-rules',
  planRuleUpdate: (id: string) => `/note/plan-rules/${id}`,
  planRuleDelete: (id: string) => `/note/plan-rules/${id}`,
  // 今日碎片（note_type=fragment，转正后才成为笔记）
  fragmentList: '/note/fragments',
  fragmentCreate: '/note/fragments',
  fragmentPromote: (id: string) => `/note/fragments/${id}/promote`,
  // 每日总结（AI 写一段「今天干了什么」，与做题复习是两回事）
  dailySummary: '/note/summary/daily',

  // Batch operations
  noteBatchDelete: '/note/batch/delete',
  noteBatchDownload: '/note/batch/download',
  noteBatchCategory: '/note/batch/category',
  noteBatchPin: '/note/batch/pin',
  noteCategoryDelete: (category: string) => `/note/category/${encodeURIComponent(category)}`,

  // Review
  reviewToday: '/review/today',
  reviewDone: (id: string) => `/review/done/${id}`,
  reviewQuestion: (id: string) => `/review/question/${id}`,
  reviewSettings: '/review/settings',
  reviewRecompute: (dryRun: boolean) => `/review/settings/recompute?dry_run=${dryRun}`,

  // Note Templates
  noteTemplateList: '/note-template/list',
  noteTemplateCreate: '/note-template/create',
  noteTemplateUpdate: (id: string) => `/note-template/${id}`,
  noteTemplateDelete: (id: string) => `/note-template/${id}`,
  noteTemplateReorder: '/note-template/reorder',
} as const
