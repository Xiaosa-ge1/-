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
  getUserSessions: (userId: string) => `/chat/sessions/${userId}`,

  // Knowledge Base
  uploadSingleFile: '/knowledge/add/single',
  uploadMultipleFiles: '/knowledge/add/multiple',
  uploadMultipleStream: '/knowledge/add/multiple/stream',
  cleanVectors: '/knowledge/clean',
  knowledgeList: '/knowledge/list',
  knowledgeTree: '/knowledge/tree',
  knowledgeFolders: '/knowledge/folders',
  knowledgeFolder: (id: string) => `/knowledge/folders/${id}`,
  knowledgeDocFolder: '/knowledge/document/folder',
  knowledgeDocument: '/knowledge/document',
  knowledgeDetail: '/knowledge/detail',
  knowledgeImage: (md5: string, filename: string) => `/knowledge/image/${md5}/${filename}`,
  knowledgeMd5List: '/knowledge/md5/list',
  knowledgeMd5Delete: (md5: string) => `/knowledge/md5/delete/${md5}`,
  knowledgeDeleteFilename: '/knowledge/delete/filename',

  // Notes
  noteCreate: '/note/create',
  noteUpdate: (id: string) => `/note/${id}`,
  noteDelete: (id: string) => `/note/${id}`,
  noteDetail: (id: string) => `/note/${id}`,
  noteOpened: (id: string) => `/note/${id}/opened`,
  noteList: '/note/list',
  noteTags: '/note/tags',
  noteSearch: '/note/search',
  noteAutoTag: (id: string) => `/note/${id}/auto-tag`,
  noteRelated: (id: string) => `/note/${id}/related`,
  noteDownload: (id: string) => `/note/${id}/download`,
  notePin: (id: string) => `/note/${id}/pin`,
  noteStats: '/note/stats',
  noteAssistStream: '/note/assist/stream',
  noteAssistInstruction: '/note/assist/instruction',
  browserOpen: '/browser/open',
  browserBounds: '/browser/bounds',
  browserState: '/browser/state',
  browserNavigate: '/browser/navigate',
  browserBack: '/browser/back',
  browserForward: '/browser/forward',
  browserReload: '/browser/reload',
  browserHome: '/browser/home',
  browserHistory: '/browser/history',
  browserHistoryItem: (id: string) => `/browser/history/${id}`,
  // 附件：图片/文件都先落盘，正文只存 /media 链接
  noteUploadImage: '/note/upload/image',
  noteUploadFile: '/note/upload/file',
  noteExtract: '/note/extract',
  noteAsrTranscribe: '/note/asr/transcribe',
  // 回收站（2026-11-12）：删除只移入回收站，彻底删除走 trash 下的接口
  noteTrashList: '/note/trash',
  noteTrashRestore: (id: string) => `/note/trash/${id}/restore`,
  noteTrashPurge: (id: string) => `/note/trash/${id}`,
  noteTrashPurgeAll: '/note/trash',
  // 计划（与笔记共用 notes 表，独立页面）
  planList: '/note/plans',
  planCreate: '/note/plans',
  planUpdate: (id: string) => `/note/plans/${id}`,
  planDelete: (id: string) => `/note/plans/${id}`,
  planSchedule: (id: string) => `/note/plans/${id}/schedule`,
  planReorderByTime: '/note/plans/reorder-by-time',
  planReminders: '/note/plans/reminders',
  // 日常任务规则（独立表，生成出来的实例仍是普通计划）
  planRuleList: '/note/plan-rules',
  planRuleCreate: '/note/plan-rules',
  planRuleUpdate: (id: string) => `/note/plan-rules/${id}`,
  planRuleDelete: (id: string) => `/note/plan-rules/${id}`,
  // 今日碎片（note_type=fragment，转正后才成为笔记）
  fragmentList: '/note/fragments',
  fragmentRecent: '/note/fragments/recent',
  fragmentCreate: '/note/fragments',
  fragmentPromote: (id: string) => `/note/fragments/${id}/promote`,

  // Batch operations
  noteBatchDelete: '/note/batch/delete',
  noteBatchDownload: '/note/batch/download',
  noteBatchCategory: '/note/batch/category',
  noteBatchPin: '/note/batch/pin',
  noteCategoryDelete: (category: string) => `/note/category/${encodeURIComponent(category)}`,

  // Memory（Agent 记忆：列表 / 晋升 / 删除 / 审计）
  memoryList: '/memory/list',
  memoryStatus: '/memory/status',
  memoryAudit: '/memory/audit',
  memoryPromote: (id: string) => `/memory/${id}/promote`,
  memoryItem: (id: string) => `/memory/${id}`,

  // Model config（自定义对话模型：多套配置 + 切换 + 自检）
  modelConfigList: '/model-config/list',
  modelConfigCreate: '/model-config',
  modelConfigItem: (id: number) => `/model-config/${id}`,
  modelConfigActivate: (id: number) => `/model-config/${id}/activate`,
  modelConfigTestSaved: (id: number) => `/model-config/${id}/test`,
  modelConfigTestDraft: '/model-config/test',

  // Review
  reviewToday: '/review/today',  reviewDone: (id: string) => `/review/done/${id}`,
  reviewQuestion: (id: string) => `/review/question/${id}`,
  reviewSettings: '/review/settings',
  reviewRecompute: (dryRun: boolean) => `/review/settings/recompute?dry_run=${dryRun}`,
  // 月度总览（复习日历 + 计划完成度，一次请求给两个维度）
  reviewOverview: (month?: string) => `/review/overview${month ? `?month=${month}` : ''}`,
  // 每天手写的「我的想法」——与 AI 的「今日小结」是两件事
  reviewDayNote: (date?: string) => `/review/day-note${date ? `?date=${date}` : ''}`,
  // AI 今日小结；不传 refresh 时命中缓存，不计费
  reviewDaySummary: (date?: string, refresh = false) => {
    const params = new URLSearchParams()
    if (date) params.set('date', date)
    if (refresh) params.set('refresh', 'true')
    const qs = params.toString()
    return `/review/day-summary${qs ? `?${qs}` : ''}`
  },
  // 今日足迹：统计 + 时间线，纯查库不调模型
  reviewFootprint: (date?: string) => `/review/footprint${date ? `?date=${date}` : ''}`,
  // 「今日小结」提示词的用户覆盖（GET 读 / PUT 存 / DELETE 恢复默认）
  reviewSummaryPrompt: '/review/summary-prompt',

  // Note Templates
  noteTemplateList: '/note-template/list',
  noteTemplateCreate: '/note-template/create',
  noteTemplateUpdate: (id: string) => `/note-template/${id}`,
  noteTemplateDelete: (id: string) => `/note-template/${id}`,
  noteTemplateReorder: '/note-template/reorder',

  // Skills —— 技能是「做事的口径」，不是新工具；只改造内置的，不新建
  skillList: '/skill/list',
  skillDetail: (name: string) => `/skill/${name}`,
  skillSave: (name: string) => `/skill/${name}`,
  skillToggle: (name: string) => `/skill/${name}/enabled`,
  skillReset: (name: string) => `/skill/${name}`,
} as const
