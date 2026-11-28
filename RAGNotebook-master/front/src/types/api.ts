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
  /** 时段 "HH:MM"，笔记为 null。end 由 start + plan_duration 现算，不是存储字段 */
  plan_start?: string | null
  plan_end?: string | null
  /** 预计时长（分钟）。结束时刻由它推算，没有「结束时间」这个输入项 */
  plan_duration?: number | null
  /** 这条做完之后的缓冲（分钟），只参与拖动排程，列表里不显示 */
  plan_break?: number
  /** 🔴 已停用（2026-11-27）：不再写入，旧数据可能还有值，前端不再展示 */
  plan_deferred_from?: string | null
  /** 同一天内的手动顺序。拖动只改这个，不再改开始时间 */
  plan_order?: number | null
  /** 到点提醒：没设开始时间的计划也能开，靠独立的 remind_at */
  plan_remind?: boolean
  plan_remind_at?: string | null
  plan_reminded_at?: string | null
  /** 计划是否同时出现在笔记列表（用户自己开的开关，默认关） */
  plan_in_note?: boolean
  /** 用户最后一次打开正文的时间（null = 从未打开） */
  last_opened_at?: string | null
  /** normal / urgent */
  plan_priority?: string
  /** 是否参与每日回顾。新建时按设置页的「分类默认规则」判定，之后逐篇可改 */
  review_enabled?: boolean
  /** 本篇目标题数；null = 跟随设置页的全局默认 */
  review_question_count?: number | null
  /** 回收站：null/缺省 = 正常；非空 = 移入回收站的时间 */
  deleted_at?: string | null
  /**
   * 正文已落库、但向量还在后台生成。
   * 后端仍返回，前端**不读**（2026-11-15）：索引是内部概念，而且语义检索
   * 为空时已有字面兜底，不存在「等半分钟才能搜到」，提示只会让用户不敢用。
   */
  indexing?: boolean
  created_at: string
  updated_at: string
}

/** 每日总结：AI 写的一段话 + 当天素材统计 */
export interface DailySummary {
  summary: string
  generated: boolean
  date: string
  counts: {
    notes: number
    plans: number
    plans_done: number
    fragments: number
  }
  /** 无素材或生成失败时的提示语，成功时为 "" */
  message: string
  /** true = 直接读的缓存，本次没调模型 */
  cached?: boolean
}

/** 某天复习了几篇、几题、对几题 */
export interface ReviewDayStat {
  date: string
  notes: number
  questions: number
  correct: number
}

/** 某天计划总数与完成数。total 已包含「当天被拖走」的计划 */
export interface PlanDayStat {
  date: string
  total: number
  done: number
}

/**
 * 月度总览。复习只认 `review_logs` 流水；计划完成度的分母包含
 * 被拖到别的日子的计划（用户 2026-11-12 定：拖走也算当天没完成）。
 */
export interface ReviewOverview {
  month: string
  /** 最早一条复习流水的日期；null 表示还没有任何记录 */
  since: string | null
  review: {
    days: ReviewDayStat[]
    active_days: number
    total_notes: number
    avg_per_day: number
    streak: number
    longest_streak: number
  }
  plan: {
    days: PlanDayStat[]
    today_total: number
    today_done: number
    month_total: number
    month_done: number
    month_rate: number | null
    full_days: number
  }
}

/** 某天手写的想法 */
export interface DayNotePayload {
  date: string
  content: string
  updated_at?: string | null
}

export interface PlanListResponse {
  plans: Note[]
}

export interface PlanPayload {
  title: string
  plan_date?: string
  content?: string
  start?: string
  /** 预计时长（分钟）。结束时刻由后端按 start + duration 算，前端不发 end */
  duration?: number
  /** 做完之后的缓冲分钟数 */
  break_min?: number
  priority?: 'normal' | 'urgent'
  /** 到点提醒。没开始时间也能开，但必须给 remind_at */
  remind?: boolean
  remind_at?: string
}

/** 拖动落点：只说放到哪天、在哪两条之间。顺序由 plan_order 承担，不动时间 */
export interface PlanSchedulePayload {
  plan_date: string
  after_id?: string
  before_id?: string
}

/** 日常任务的重复规则（独立表，不是计划实例） */
export interface PlanRule {
  id: string
  title: string
  content: string
  repeat_type: 'daily' | 'weekly' | 'monthly'
  weekday?: number | null
  day_of_month?: number | null
  start?: string | null
  duration?: number | null
  break_min: number
  priority: string
  active: boolean
  last_generated?: string | null
}

export interface PlanRulePayload {
  title: string
  content?: string
  repeat_type: 'daily' | 'weekly' | 'monthly'
  weekday?: number
  day_of_month?: number
  start?: string
  duration?: number
  break_min?: number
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
  user_id?: string | null
  filename: string
  original_filename?: string | null
  chunk_count: number
  preview?: string
  created_at: string | null
  /** null / 不传 = 未分类 */
  folder_id?: string | null
  /** 网页来源；本地文件为空 */
  source_url?: string | null
  source_kind?: 'file' | 'web'
}

/** 知识库文件夹。parent_id 为空表示在根下 */
export interface KnowledgeFolder {
  id: string
  name: string
  parent_id: string | null
  sort_order: number
  /** 递归统计：含子文件夹里的文档 */
  document_count: number
  created_at?: string | null
}

/** 左栏一次取全：文件夹树 + 文档（带归属）+ 未分类数 */
export interface KnowledgeTreeData {
  folders: KnowledgeFolder[]
  documents: KnowledgeDocument[]
  unfiled_count: number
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
  /** 支撑这道题的笔记原文片段，用来判断题目是不是真的紧扣内容 */
  evidence: string
}

/** `GET /review/question/{id}` 的返回：一组题，而不是一道 */
export interface ReviewQuestionSet {
  questions: ReviewQuestion[]
  requested: number
  generated: number
  error: string | null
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

/** 用户级复习默认规则。规则只决定新建笔记，改它不会重算已有笔记 */
export interface ReviewSettings {
  enabled_categories: string[]
  enabled_tags: string[]
  enabled_keywords: string[]
  default_question_count: number
  is_custom: boolean
}

/** 今日足迹的一条流水 */
export interface FootprintItem {
  kind: 'note' | 'fragment' | 'plan' | 'review'
  /** HH:MM；计划没填时段时是空串，排最后 */
  at: string
  title?: string
  text?: string
  note_id?: string
  question_count?: number
}

export interface FootprintData {
  date: string
  counts: {
    notes: number
    /** 今天改过、但不是今天新建的笔记数（只计数，不进时间线） */
    notes_edited: number
    fragments: number
    plans: number
    plans_done: number
    reviews: number
  }
  timeline: FootprintItem[]
}

/** 「今日小结」提示词：content 为用户版本（没有则默认），default 永远内置版 */
export interface SummaryPrompt {
  content: string
  default: string
  is_custom: boolean
}

/** 按当前规则补齐已有笔记的预览/执行结果 */
export interface ReviewRecomputeResult {
  dry_run: boolean
  matched: number
  would_enable: number
  overdue_spread: number
  enabled: number
  spread: number
  sample: string[]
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

/** Agent 记忆条目（user_memories）。见 docs/archive/memory-system-plan.md */
export interface MemoryItem {
  id: string
  /** l1 = 常驻（拼进提示词），l2 = 经验库（按需召回） */
  scope: 'l1' | 'l2'
  kind: string
  /** 这条用来避免什么 —— 面板上作主标题 */
  purpose: string
  content: string
  /** T0 系统事实 / T1 你说过 / T2 推理结论 / T3 外部来源 */
  trust_level: string
  /** high / medium / low */
  volatility: string
  status: string
  read_count: number
  system_version?: string | null
  evidence_refs?: Array<{ type: string; id: string }>
  valid_to?: string | null
  recorded_at?: string | null
  last_used_at?: string | null
  last_verified_at?: string | null
}

export interface MemoryAuditReport {
  scanned: number
  degraded: number
  promoted: number
  demoted: number
  reasons: Record<string, number>
  /** 只在 deep=true 时出现；skipped=disabled 表示后端没开语义核验 */
  deep?: {
    skipped?: string
    checked: number
    contradicted: number
    unknown: number
  }
}
