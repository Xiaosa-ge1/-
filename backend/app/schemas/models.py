
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class ChatReference(BaseModel):
    """本轮对话附带的资料引用（2026-11-16）。

    只传「引用哪一份」，**不传正文**：正文由后端按 `user_id` 取，
    越权和伪造都压在这一层，客户端塞不进一段自己编的内容当资料。

    - `note`：`id` 是笔记 id
    - `document`：`name` 是知识库文件名
    - `file`：`name` 是 `/note/upload/file` 返回的落盘名
    """

    kind: Literal["note", "document", "file"]
    id: str | None = None
    name: str | None = None
    # 仅用于「读不到时怎么称呼它」，真实标题以库里的为准
    title: str | None = None


class QueryRequest(BaseModel):
    """查询请求模型"""
    session_id: str | None = None
    query: str
    # 🔴 语音模式（2026-11-09）：回答会被朗读，所以要更短、更口语。
    # 默认 False ⇒ 页面打字、评测、其他调用方行为完全不变。
    voice: bool = False
    # 用户在对话框里手动选中的技能（如 weekly-report）。选中后强制注入该技能正文，
    # 不再看触发词 —— 用户明说要用，就别让字面匹配改主意。默认 None ⇒ 行为不变。
    skill: str | None = None
    # 本轮附上的资料。**只对这一轮有效**，不写会话历史（详见 chat_context_service）。
    references: list[ChatReference] | None = None


class RAGRequest(BaseModel):
    """RAG检索请求模型"""
    query: str


class DayNoteUpdate(BaseModel):
    """每天的「我的想法」：一天一段，PUT 覆盖写。

    与 AI 生成的「今日小结」是两件事：小结是事实（今天写了什么、复习了几篇），
    想法是判断（为什么没做完、思路要不要改）。两者不共用一个字段。
    """
    content: str = Field(default="", description="用户手写的想法，超长会被截到 2000 字")


class DaySummaryPromptUpdate(BaseModel):
    """「今日小结」提示词的用户覆盖。超长会被截到 4000 字。"""
    content: str = Field(description="用户改写的提示词；保留 {notes}/{fragments}/{plans}/{day} 才拿得到数据")


class SessionResponse(BaseModel):
    """会话响应模型"""
    session_id: str
    history: list[tuple[str, str]]
    # 与 history 中的助手回复一一对应，null 表示该轮没有检索到资料
    assistant_sources: list[list[dict] | None] = []
    # 与 history 一一对应：该轮 Agent 的工具调用（name / args / result，已截断）。
    # 刷新页面后据此回放「它自己查了什么」，不必依赖前端内存态。
    assistant_tool_calls: list[list[dict] | None] = []


class AgentStep(BaseModel):
    """Agent执行步骤模型"""
    thought: str | None = None
    tool: str | None = None
    tool_input: dict | None = None
    tool_output: str | None = None


class RAGResponse(BaseModel):
    """RAG检索响应模型"""
    response: str


class KnowledgeDocument(BaseModel):
    """知识库文档信息模型"""
    id: str
    filename: str
    original_filename: str | None = None
    user_id: str | None = None
    chunk_count: int
    preview: str
    created_at: str | None = None
    # None = 未分类。老接口（/knowledge/list）不填这个字段，值恒为 None
    folder_id: str | None = None
    # 网页来源；本地文件为 None / 'file'
    source_url: str | None = None
    source_kind: str = "file"


class KnowledgeWebCreate(BaseModel):
    """把网页存进知识库。

    `text` 由浏览器窗口抓好的 DOM 正文直接传上来；为空时服务端自己抓。
    """
    url: str
    title: str | None = None
    text: str | None = None
    folder_id: str | None = None


class KnowledgeFolder(BaseModel):
    """知识库文件夹。`parent_id` 为空表示在根下"""
    id: str
    name: str
    parent_id: str | None = None
    sort_order: int = 0
    # 递归统计：含子文件夹里的文档
    document_count: int = 0
    created_at: str | None = None


class KnowledgeFolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    parent_id: str | None = Field(default=None, description="父文件夹，空=建在根下")


class KnowledgeFolderUpdate(BaseModel):
    """改名 / 换父夹。

    `parent_id` 需要区分「没传」和「显式设为 None（移到根）」，
    所以用 `model_fields_set` 判断，而不是给默认值。
    """
    name: str | None = Field(default=None, min_length=1, max_length=60)
    parent_id: str | None = None


class KnowledgeDocMove(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    folder_id: str | None = Field(default=None, description="目标文件夹，空=未分类")


class KnowledgeDocUpdate(BaseModel):
    """编辑文档正文（2026-11-29）。

    走的是**整篇重切 + 整篇重写**，不是段落级 diff。这是拍板过的 A 方案：
    切分器与检索链路都不动，代价是每次保存都重算整篇文档的向量。

    文件名不变：`kb_documents` 的归属记录按 (user_id, filename) 对齐，
    只要名字不变，编辑后文件夹归属、网页来源都还在。
    """
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, description="编辑后的完整正文")


class KnowledgeTreeResponse(BaseModel):
    """左栏一次取全：文件夹树 + 文档（带归属）+ 未分类数"""
    folders: list[KnowledgeFolder]
    documents: list[KnowledgeDocument]
    unfiled_count: int


class KnowledgeListResponse(BaseModel):
    """知识库文档列表响应模型"""
    documents: list[KnowledgeDocument]
    total_count: int


class ChunkDetail(BaseModel):
    """
    文档切片详情（含对应图片）。
    images 字段保存该切片所涉及的所有图片URL，前端可据此在切片旁边展示图片。
    """
    chunk_id: str
    index: int
    content: str
    page: int | None = None
    images: list[str] = []


class KnowledgeDocumentDetail(BaseModel):
    """
    知识库文档详情响应模型。
    相比旧版本新增了 chunks（切片级详情，包含每段文本对应的图片）和 images（文档全量图片列表）字段，
    前端可以在文档详情页同时展示文本和图片。
    """
    id: str
    filename: str
    user_id: str | None = None
    chunk_count: int
    content: str
    chunks: list[ChunkDetail] = []
    images: list[str] = []
    created_at: str | None = None


class ChunkInfo(BaseModel):
    """
    文档切片信息模型。
    images 字段保存该切片关联的图片URL，前端在"查看切片"页面中可以按切片展示对应的图片。
    """
    chunk_id: str
    index: int
    content: str
    metadata: dict
    images: list[str] = []


class DocumentChunksResponse(BaseModel):
    """文档切片列表响应模型"""
    filename: str
    total_chunks: int
    chunks: list[ChunkInfo]


class MD5Record(BaseModel):
    """MD5记录模型"""
    md5: str
    filename: str | None = None
    original_filename: str | None = None
    upload_time: str | None = None


class MD5ListResponse(BaseModel):
    """MD5记录列表响应模型"""
    records: list[MD5Record]
    total_count: int


class NoteCreate(BaseModel):
    """创建笔记请求模型"""
    title: str
    content: str
    category: str | None = None
    tags: list[str] | None = None
    # None = 交给用户的「复习默认规则」判定；显式传 True/False 时以显式值为准。
    # 不能给 bool 默认值：那样无法区分「用户没传」和「用户明确传了 False」。
    review_enabled: bool | None = None
    review_question_count: int | None = Field(default=None, ge=1, le=10)


class NoteUpdate(BaseModel):
    """更新笔记请求模型（所有字段可选）"""
    title: str | None = None
    content: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    is_pinned: bool | None = None
    # 关掉后不再出现在每日回顾（已有 review_record 一并删除）
    review_enabled: bool | None = None
    review_question_count: int | None = Field(default=None, ge=1, le=10)
    # 计划专属：是否同时出现在笔记列表。笔记上无意义，传了也不影响查询。
    plan_in_note: bool | None = None


class NoteResponse(BaseModel):
    """笔记响应模型"""
    id: str
    user_id: str
    title: str
    content: str
    tags: list[str] | None = None
    category: str | None = None
    is_pinned: bool = False
    # 计划与笔记共用一张表：这三个字段在笔记上分别是 "note" / None / False
    note_type: str = "note"
    plan_date: str | None = None
    plan_done: bool = False
    plan_start: str | None = None
    # 🔴 只出不进：由 plan_start + plan_duration 现算，前端拿它渲染区间、导出 .ics，
    #    但它不是存储字段 —— 传进来也不会落库（PlanCreate/PlanUpdate 里的 end 是另一回事）。
    plan_end: str | None = None
    plan_priority: str = "normal"
    # 预计时长与结束后的缓冲；结束时刻由这两个推出来，不再单独填
    plan_duration: int | None = None
    plan_break: int = 0
    # 🔴 已停用（2026-11-27）：不再写入，保留只为旧数据可读
    plan_deferred_from: str | None = None
    # 同一天内的手动顺序。拖动只改这个，不再改开始时间。
    plan_order: int | None = None
    # 到点提醒：没设开始时间的计划也能开，靠独立的 remind_at
    plan_remind: bool = False
    plan_remind_at: str | None = None
    plan_reminded_at: str | None = None
    # 计划是否同时出现在笔记列表（用户自己开的开关）
    plan_in_note: bool = False
    # 用户最后一次打开正文的时间（NULL = 从未打开）
    last_opened_at: str | None = None
    # 是否参与每日回顾（做题巩固）。新建时按用户默认规则判定，逐篇可改。
    review_enabled: bool = False
    # 本篇目标题数；NULL 表示用全局默认，响应里保持 NULL 让前端显示「跟随默认」
    review_question_count: int | None = None
    # 回收站：NULL = 正常笔记；非空 = 移入回收站的时间（ISO 字符串）
    deleted_at: str | None = None
    # 🔴 只出不进：正文已落库，但向量还在后台生成（一篇 2000 字约 30~75 秒）。
    #    这段时间里语义检索必然搜不到这篇 —— 前端据此提示「稍后才能搜到」，
    #    而不是让用户以为保存失败。进程重启会清空该状态。
    indexing: bool = False
    created_at: str | None = None
    updated_at: str | None = None


class PlanCreate(BaseModel):
    """创建计划请求模型。

    `plan_date` 省略时按今天算 —— 用户说「明天提醒我做 X」时模型可以显式传日期，
    说「记一下今天要干 X」时不传也能落到正确的一天。

    时段与紧急度（2026-11-06 加）：
    - `start` / `end` 是 **"HH:MM" 字符串**，不是 `time` 对象。原因是语音/对话
      传进来的永远是「九点半」这种自然语言解析后的文本，用字符串少一层转换，
      而 MySQL 的 TIME 列接受 `09:30` / `09:30:00` 两种写法。
    - `priority` 只允许 normal / urgent，避免模型自由发挥出 `high`、`P0` 之类。

    时长（2026-11-07 加）：
    - `duration` 是**唯一真源**，结束时刻由它算。
    - `end` 留给 Agent：模型听到的是区间（「九点到十点半开会」），不是时长，
      所以入口仍收 `end`，服务层立刻折算成 `duration` 存下来。
      前端不再发 `end`。
    """
    title: str
    plan_date: date | None = None
    content: str = ""
    start: str | None = None
    end: str | None = None
    duration: int | None = None
    break_min: int | None = None
    priority: Literal["normal", "urgent"] = "normal"
    # 到点提醒（2026-11-27）：没设开始时间也能开，靠独立的 remind_at
    remind: bool = False
    remind_at: str | None = None


class PlanUpdate(BaseModel):
    """更新计划：勾完成 / 改标题 / 挪日期 / 改时长（全部可选）。

    🔴 `start` / `duration` / `break_min` 传 **空串** 表示「清空」，传 `None` 表示「不改」。
    这不是好设计，但在既有实现在 `str | None` 类型下已经是既定约定
    （见 `update_plan` 里的 `if payload.start is not None`），改成三态代价更大。
    """

    title: str | None = None
    content: str | None = None
    plan_date: date | None = None
    plan_done: bool | None = None
    start: str | None = None
    end: str | None = None
    duration: int | None = None
    break_min: int | None = None
    priority: Literal["normal", "urgent"] | None = None
    # 提醒开关与时刻：remind_at 传空串表示清空时刻。开启时两者都空则拒绝。
    remind: bool | None = None
    remind_at: str | None = None
    # 是否同时出现在笔记列表（同一行数据，计划页照旧可见可编辑）
    plan_in_note: bool | None = None


class PlanReorderByTimeRequest(BaseModel):
    """把某一天的顺序按时间重排（前端「按时间重排」按钮）。"""

    plan_date: date


class ReminderItem(BaseModel):
    """一条待提醒：计划闹钟，或长期未回顾的笔记。

    统一结构，桌面壳（托盘气泡）和网页（轮询 + toast）走同一个出口。
    """

    kind: Literal["plan", "review"]
    id: str
    title: str
    detail: str = ""
    plan_date: str | None = None


class PlanScheduleRequest(BaseModel):
    """拖动落点：只描述「放到哪一天的哪个位置」。

    🔴 2026-11-27 起**不再计算开始时刻**。用户明确要求「拖动只改顺序，别动我的时间」：
    没定时间的拖完还是没定，也不会把后面那条往后推。顺序由 `plan_order` 承担。
    """

    plan_date: date
    after_id: str | None = None
    before_id: str | None = None


class PlanRuleCreate(BaseModel):
    """日常任务的重复规则。

    `repeat_type` 决定用哪个字段：
    - daily   → 忽略 weekday / day_of_month
    - weekly  → `weekday` 必填，0=周一 … 6=周日
    - monthly → `day_of_month` 必填，1-31；当月没有这一天时落到月末
    """
    title: str
    content: str = ""
    repeat_type: Literal["daily", "weekly", "monthly"]
    weekday: int | None = None
    day_of_month: int | None = None
    start: str | None = None
    duration: int | None = None
    break_min: int | None = None
    priority: Literal["normal", "urgent"] = "normal"


class PlanRuleUpdate(BaseModel):
    """改规则。所有字段可选，不传表示不改；`active=False` 是停用。"""
    title: str | None = None
    content: str | None = None
    repeat_type: Literal["daily", "weekly", "monthly"] | None = None
    weekday: int | None = None
    day_of_month: int | None = None
    start: str | None = None
    duration: int | None = None
    break_min: int | None = None
    priority: Literal["normal", "urgent"] | None = None
    active: bool | None = None


class PlanRuleResponse(BaseModel):
    id: str
    title: str
    content: str = ""
    repeat_type: str
    weekday: int | None = None
    day_of_month: int | None = None
    start: str | None = None
    duration: int | None = None
    break_min: int = 0
    priority: str = "normal"
    active: bool = True
    last_generated: str | None = None


class NoteListResponse(BaseModel):
    """笔记列表响应模型"""
    notes: list[NoteResponse]
    total_count: int


class RelatedNoteItem(BaseModel):
    """关联笔记项模型"""
    id: str
    title: str
    content_preview: str
    similarity: float
    source: str  # 来源：knowledge_base 或 note


class BatchIdsRequest(BaseModel):
    """批量操作请求模型（按 ID 列表）"""
    ids: list[str]


class BatchCategoryRequest(BaseModel):
    """批量更新分类请求模型"""
    ids: list[str]
    category: str


class BatchPinRequest(BaseModel):
    """批量置顶请求模型"""
    ids: list[str]
    is_pinned: bool


class NoteTemplateCreate(BaseModel):
    """创建笔记模板请求模型"""
    name: str
    icon: str = "FileText"
    category: str = ""
    title: str = ""
    content: str = ""
    tags: list[str] = []


class NoteTemplateUpdate(BaseModel):
    """更新笔记模板请求模型"""
    name: str | None = None
    icon: str | None = None
    category: str | None = None
    title: str | None = None
    content: str | None = None
    tags: list[str] | None = None


class NoteTemplateResponse(BaseModel):
    """笔记模板响应模型"""
    id: str
    user_id: str
    name: str
    icon: str
    category: str
    title: str
    content: str
    tags: list[str] | None = None
    is_default: bool = False
    sort_order: int = 0
    created_at: str | None = None
    updated_at: str | None = None


class NoteTemplateReorder(BaseModel):
    """笔记模板重新排序请求模型"""
    ids: list[str]


class ReviewSettingsResponse(BaseModel):
    """用户的复习默认规则。没配置过时返回内置默认（不落库，零迁移成本）。"""
    enabled_categories: list[str] = Field(default_factory=list)
    enabled_tags: list[str] = Field(default_factory=list)
    enabled_keywords: list[str] = Field(default_factory=list)
    default_question_count: int = 3
    is_custom: bool = False


class ReviewSettingsUpdate(BaseModel):
    """改规则：只传要改的字段。空列表是合法值（等于「这类都不加入」）。"""
    enabled_categories: list[str] | None = None
    enabled_tags: list[str] | None = None
    enabled_keywords: list[str] | None = None
    default_question_count: int | None = Field(default=None, ge=1, le=10)


class ReviewRecomputeResult(BaseModel):
    """按当前规则补齐已有笔记的结果/预览。"""
    dry_run: bool
    matched: int = 0          # 命中规则的笔记数
    would_enable: int = 0     # 当前关闭、将被打开的
    overdue_spread: int = 0   # 到期日会被重新分散到未来 7 天的
    enabled: int = 0          # 实际打开数（预览时为 0）
    spread: int = 0           # 实际分散数
    sample: list[str] = Field(default_factory=list)
