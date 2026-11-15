/**
 * Agent 工具调用 → 用户能看懂的动作。
 *
 * 🔴 **为什么需要这层映射**：SSE 推的是代码里的工具名
 * （`search_knowledge_tool`），直接显示给用户等于泄露实现细节。
 * 而「它自己决定去检索 / 去翻全文 / 去标记回顾」正是 Agent 最有辨识度的部分，
 * 值得被看见 —— 但要说人话。
 */
const TOOL_LABELS: Record<string, { label: string; hint: string }> = {
  search_knowledge_tool: {
    label: '检索资料',
    hint: '在你的笔记与知识库里查找相关内容',
  },
  get_document_detail_tool: {
    label: '读取全文',
    hint: '片段不够，取整篇原文确认',
  },
  get_note_stats_tool: {
    label: '查看笔记统计',
    hint: '统计你的笔记数量与分布',
  },
  get_today_reviews_tool: {
    label: '查看今日回顾',
    hint: '读取今天该复习的内容',
  },
  mark_reviewed_tool: {
    label: '标记已回顾',
    hint: '把条目标记为已完成',
  },
  get_related_notes_tool: {
    label: '查找相关笔记',
    hint: '基于当前笔记找相似内容',
  },
  create_note_tool: {
    label: '新建笔记',
    hint: '把内容沉淀成笔记',
  },
  // 改 / 删 / 合并都要先 find_notes 定位，四个一起补才不出现「执行操作」
  find_notes_tool: {
    label: '查找笔记',
    hint: '按标题、分类或时间筛选你要动的那几篇',
  },
  update_note_tool: {
    label: '修改笔记',
    hint: '改标题，或在原文后面补充内容',
  },
  delete_note_tool: {
    label: '删除笔记',
    hint: '删掉你点名的那一篇',
  },
  merge_notes_tool: {
    label: '合并笔记',
    hint: '把几篇合成一篇，原笔记默认保留',
  },
  what_time_is_now: {
    label: '查询时间',
    hint: '获取当前时间',
  },
  // 记忆三件套（2026-11-14）：不补的话轨迹里只显示无说明的「执行操作」，
  // 用户看不出它到底在记、在回忆，还是在删。
  remember_tool: {
    label: '记住经验',
    hint: '把这次踩到的坑存进长期记忆',
  },
  recall_tool: {
    label: '回忆经验',
    hint: '翻看以前攒下的结论',
  },
  forget_tool: {
    label: '忘记记忆',
    hint: '删掉一条不再成立的结论',
  },
  // 技能：不是取数，是把「这件事按什么口径做」的说明书取进来
  load_skill_tool: {
    label: '加载技能',
    hint: '取一份做事的口径',
  },
  // 外部网页：走 MCP 浏览器，唯一一个数据不来自本地库的工具，
  // 所以要说清「去外面读」，否则用户会以为笔记里本来就有这段内容
  browse_webpage: {
    label: '读取网页',
    hint: '打开链接并提取正文',
  },
}

/** 未知工具不丢弃 —— 后端加工具后前端不至于显示空白 */
const FALLBACK = { label: '执行操作', hint: '' }

/**
 * 工具名 → 展示文案。
 * @param toolName SSE 推来的工具名（可能带 `_tool` 后缀，也可能没有）
 */
export function describeTool(toolName: string): { label: string; hint: string } {
  if (!toolName) return FALLBACK
  const key = toolName.replace(/_tool$/, '')
  return TOOL_LABELS[key] ?? TOOL_LABELS[toolName] ?? FALLBACK
}