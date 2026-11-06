export interface ApiResponse<T = unknown> {
  code: number
  message: string
  data: T
}

export interface UserInfo {
  id?: string
  user_id?: string
  uuid?: string
  username: string
  email: string
  phone?: string
  gender?: string
  bio?: string
  avatar?: string
  date_joined?: string
  is_active?: boolean
}

export interface LoginResponse {
  token: string
  user: UserInfo
}

export interface Note {
  id: string
  user_id: string
  title: string
  content: string
  tags: string[]
  category: string
  is_pinned: boolean
  /** note=笔记 / plan=计划。计划与笔记共用同一张表 */
  note_type?: string
  /** 计划的归属日期 YYYY-MM-DD，笔记为 null */
  plan_date?: string | null
  /** 计划是否完成，笔记恒为 false */
  plan_done?: boolean
  /** 时段 "HH:MM"，笔记为 null。end 可空表示只有开始时间 */
  plan_start?: string | null
  plan_end?: string | null
  /** normal / urgent */
  plan_priority?: string
  created_at: string
  updated_at: string
}

export interface PlanListResponse {
  plans: Note[]
}

export interface PlanPayload {
  title: string
  plan_date?: string
  content?: string
  start?: string
  end?: string
  priority?: 'normal' | 'urgent'
}

export interface NoteListResponse {
  notes: Note[]
  total_count: number
}

export interface NoteTemplate {
  id: string
  user_id: string
  name: string
  icon: string
  category: string
  title: string
  content: string
  tags: string[]
  is_default: boolean
  created_at: string
  updated_at: string
}

export interface NoteStats {
  total: number
  categories: { category: string; count: number }[]
  uncategorized: number
}

export interface DeleteCategoryResponse {
  deleted_count: number
}

export interface ChatSession {
  id: string
  user_id?: string
  title: string
  metadata?: Record<string, unknown>
  created_at: string
  updated_at: string
}

export interface ChatMessage {
  id: number
  session_id: string
  role: 'user' | 'assistant'
  content: string
  metadata?: Record<string, unknown>
  created_at: string
}

export interface KnowledgeDocument {
  id: string
  user_id: string
  md5: string
  filename: string
  file_size: number
  file_type: string
  status: string
  chunk_count: number
  created_at: string
}

export interface KnowledgeChunk {
  chunk_id: string
  index: number
  content: string
  page: number
  images: string[]
}

export interface KnowledgeDocumentDetail {
  id: string
  user_id: string
  md5: string
  filename: string
  chunk_count: number
  content: string
  images: string[]
  created_at: string | null
  chunks: KnowledgeChunk[]
}

export interface RelatedFragment {
  id: string
  title: string
  content_preview: string
  content: string
  similarity: number
  source: 'knowledge_base' | 'note'
}

export interface BatchIdsRequest {
  ids: string[]
}

export interface BatchCategoryRequest {
  ids: string[]
  category: string
}

export interface ReviewItem {
  review_id: string
  note_id: string
  title: string
  content_preview: string
  tags: string[]
  category: string
  review_count: number
  last_reviewed_at: string | null
  interval_days: number
}

export interface ReviewQuestion {
  question: string
  choices: string[]
  answer: string
}

/**
 * `POST /review/done/{note_id}` 的返回体。
 * 后端成功/失败都返回 200，靠 `success` 区分——前端不看这个就会「标记失败也显示已完成」。
 */
export interface ReviewMarkResult {
  success: boolean
  message?: string
  title?: string
  review_count?: number
  interval_days?: number
  next_review_at?: string
}

export interface ReviewListData {
  reviews: ReviewItem[]
  total_count: number
}

export interface SourceItem {
  index: number
  source_id: string
  source_type: 'note' | 'knowledge_base'
  title: string
  /**
   * 证据正文片段。
   *
   * ⚠️ 后端**一直**在传（`parse_sources_from_text` 解析出来的），
   * 此前前端类型没声明它 ⇒ 章节信息白白丢掉。
   * 知识库块的 snippet 开头就是章节标题（`## 8. 实践建议`），
   * 用于区分「同一篇文档的不同块」。
   */
  snippet?: string
}

export interface SuggestionData {
  action: string
  title: string
  content_preview: string
}

export interface SSEMessage {
  type: 'thinking' | 'response' | 'done' | 'error' | 'sources' | 'suggestion' | 'tool_call'
  content?: string
  /**
   * 🔴 工具调用事件（2026-10-21 新增）。
   *
   * Agent 最有辨识度的行为是「它自己决定调什么工具」，
   * 但此前这些**完全不在 SSE 里** ⇒ 前端无从展示，
   * 用户只看到一个搜索框 ⇒ **「看不出这是 Agent」**。
   *
   * 同一条回答里会按实际发生顺序推送多次（如「检索 → 取全文 → 换词再检」）。
   */
  tool_name?: string
  session_id?: string
  stage?: string
  details?: Record<string, unknown>
  items?: SourceItem[]
  action?: string
  title?: string
  content_preview?: string
}

export interface KnowledgeSSEMessage {
  // ⚠️ `error` 与 `slicing_completed` / `writing` 是后端真实发出的类型
  // （见 backend/app/router/knowledge_service.py 的 SSEEvent 构造），
  // 此前这个联合类型漏了它们，导致前端**无法**对上传失败做任何处理 ——
  // `useSSE` 只能原样透传给页面，页面无从区分成功与失败。
  event_type:
    | 'processing'
    | 'completed'
    | 'finish'
    | 'error'
    | 'slicing_completed'
    | 'writing'
  filename?: string
  progress?: number
  current?: number
  total?: number
  message?: string
  /** 🔴 失败的具体原因（如「不支持 .doc，请另存为 .docx」）。必须透给用户，不能只说「失败」 */
  error_message?: string
  md5?: string
  knowledge_id?: string
  status?: string
  step?: string
  failed_count?: number
  success_count?: number
}
