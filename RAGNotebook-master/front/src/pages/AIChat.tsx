import { useState, useRef, useEffect, useCallback } from 'react'
import { useParams, useNavigate, useLocation, Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { Send, Sparkles, Bot, User, ChevronDown, ChevronRight, Check, Loader2, FileText, BookOpen, Mic, Square, X, Plus, BookMarked, Paperclip, FilePlus2, ListTodo, Footprints, PenLine } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import rehypeHighlight from 'rehype-highlight'
import rehypeRaw from 'rehype-raw'
import rehypeSanitize from 'rehype-sanitize'
import { useSSE } from '../hooks/useSSE'
import { sessionsApi } from '../api/sessions'
import { notesApi, transcribeAudio } from '../api/notes'
import { fragmentApi } from '../api/fragments'
import Footprint from '../components/review/Footprint'
import { startRecording, type Recording } from '../utils/audio'
import { useThemeStore } from '../stores/useThemeStore'
import { useSessionStore } from '../stores/useSessionStore'
import { groupSources, type SourceGroup } from '../utils/sources'
import { describeTool } from '../utils/agentTools'
import { rehypeCitations } from '../utils/rehypeCitations'
import { stripOuterFence } from '../utils/markdown'
import SkillPicker from '../components/chat/SkillPicker'
import ChatPlusMenu from '../components/chat/ChatPlusMenu'
import ReferencePicker, { type ChatReference } from '../components/chat/ReferencePicker'
import { uploadApi } from '../api/upload'
import type { SkillItem } from '../api/skills'
import {
  cancelVoiceTurn,
  endVoiceSession,
  getVoiceState,
  hasVoiceBridge,
  subscribeVoice,
  type VoiceState,
} from '../utils/voiceBridge'
import type { SourceItem, SuggestionData } from '../types/api'

interface Message {
  role: 'user' | 'assistant'
  content: string
  thinking?: string
  steps?: string[]
  /**
   * 历史消息的工具轨迹（刷新后从后端 `assistant_tool_calls` 回放）。
   * 🔴 此前只存不读：刷新一次，「它自己查了什么」整段消失，只剩一个光秃秃的答案。
   */
  trace?: { label: string; hint: string }[]
  sources?: SourceItem[]
  suggestion?: SuggestionData
  savedAt?: number
  /** 这一条发送时附了哪些资料（只用于气泡下方那行小字；刷新后不保留） */
  attached?: string[]
}

/**
 * 单张来源卡片。
 *
 * 🔴 **同一篇文档的多个块合并成一张**（2026-10-21）：
 * 知识库按章节切块，每块的 title 都是同一个文件名 ——
 * 照原样渲染会出现 5 张一模一样的卡片（实测最坏一条如此），
 * 用户会误以为检索到了 5 份资料，实际只有 1 篇。
 *
 * 多章节时可展开看到具体是哪几段（章节标题取自 snippet 开头）。
 */
/**
 * Agent 动作轨迹（2026-10-21）。
 *
 * 🔴 **为什么必须有这个组件**：
 * Agent 最有辨识度的行为是「它自己决定做什么」—— 自主检索、按 `source_id` 翻全文、
 * 换关键词再检一遍。而这些此前**完全不出现在 SSE 里**，
 * 前端那个思考区又只在 `currentSteps.length > 0` 时显示，
 * 而 Agent 链路不推 stage ⇒ `currentSteps` 恒为空 ⇒ **那个区块从不显示**。
 *
 * 结果就是：功能全在，但用户只看到一个搜索框 ⇒ **「看不出这是 Agent」**。
 *
 * 这里把工具调用按**发生顺序**列出来，并给出人话解释。
 */
function AgentTrace({
  trace,
  thinking,
  expanded,
  onToggle,
  done = false,
  compact = false,
}: {
  trace: { label: string; hint: string }[]
  thinking: string
  expanded: boolean
  onToggle: () => void
  /** 本轮是否已经结束：结束后不能再显示「正在理解你的问题…」 */
  done?: boolean
  compact?: boolean
}) {
  const hasBody = trace.length > 0 || !!thinking
  // 标题说清「这是 Agent 自己做的」，而不是笼统的「思考过程」
  const title = trace.length > 0
    ? `${done ? '已完成' : '我这样查的'} · ${trace.length} 步`
    : (done ? '已完成' : '思考过程')

  return (
    <div className={compact ? '' : 'bg-[var(--color-bg-secondary)] rounded-lg border border-[var(--color-border)] overflow-hidden'}>
      <button
        onClick={onToggle}
        className="flex items-center gap-2 px-4 py-2.5 text-xs text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] w-full text-left"
      >
        {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <Sparkles size={12} className="text-[var(--color-accent)] shrink-0" />
        <span className="font-medium">{title}</span>
        {/* 结束后给一个明确的收尾信号，别再让用户以为还在跑 */}
        {done && (
          <span className="inline-flex items-center gap-0.5 text-[var(--color-text-tertiary)]">
            <Check size={12} />
          </span>
        )}
        {/* 折叠时仍露出动作序列 —— 一眼就知道它干了什么 */}
        {!expanded && trace.length > 0 && (
          <span className="text-[var(--color-text-tertiary)] truncate">
            {trace.map(s => s.label).join(' → ')}
          </span>
        )}
      </button>

      {expanded && hasBody && (
        <div className="px-4 pb-3">
          {trace.length > 0 && (
            <ol className="space-y-1.5">
              {trace.map((step, i) => (
                <li key={`${step.label}-${i}`} className="flex items-start gap-2 text-xs">
                  <span className="shrink-0 w-4 h-4 mt-0.5 rounded-full bg-[var(--color-accent)] text-white text-[10px] leading-4 text-center">
                    {i + 1}
                  </span>
                  <span className="min-w-0">
                    <span className="text-[var(--color-text-primary)]">{step.label}</span>
                    {step.hint && (
                      <span className="text-[var(--color-text-tertiary)]"> · {step.hint}</span>
                    )}
                  </span>
                </li>
              ))}
            </ol>
          )}
          {thinking && (
            <p className="text-xs text-[var(--color-text-secondary)] leading-relaxed whitespace-pre-line mt-2 pt-2 border-t border-[var(--color-border)]">
              {thinking}
            </p>
          )}
        </div>
      )}
    </div>
  )
}

/**
 * 把后端持久化的 tool_calls 还原成轨迹条目。
 *
 * 去重口径与实时流一致：同一工具连续调用（换关键词重试检索）只占一行，
 * 否则「检索 → 再检索 → 再检索」会把轨迹刷成一长串重复项。
 */
function toTrace(toolCalls: { name?: string }[] | null | undefined) {
  if (!toolCalls?.length) return []
  const steps: { label: string; hint: string }[] = []
  for (const call of toolCalls) {
    const d = describeTool(call?.name || '')
    if (steps.length && steps[steps.length - 1].label === d.label) continue
    steps.push(d)
  }
  return steps
}

/**
 * 构造来源卡片的跳转地址。
 *
 * 🔴 **目标是「定位到被引用的那一段」，而不是只跳到文章开头** ——
 * 只跳开头等于让用户自己在长文里找，失去了溯源的意义。
 *
 * · 笔记：`source_id` = `note:<note_id>` ⇒ 直接 `/notes/<id>`（编辑器按 id 打开）
 * · 知识库：`source_id` = `kb:<chunk_id>`（块级，无详情页）⇒ 走
 *   `/knowledge?filename=…&snippet=…`，由该页打开详情抽屉并滚动高亮。
 *   文件名取 title（`build_source_item` 里知识库的 title 就是 original_filename）。
 *
 * 🔴 **`from` 是回程票**（2026-10-28）：带上当前会话路径，目标页的「返回」
 * 才能回到这场对话，而不是把用户丢到笔记/知识库列表。
 * 不带 `from` 时地址与旧版完全一致（保持可分享、可收藏）。
 */
function sourceHref(group: SourceGroup, from?: string): string {
  const first = group.items[0]
  const sourceId = first?.source_id || ''

  if (sourceId.startsWith('note:')) {
    const base = `/notes/${sourceId.slice('note:'.length)}`
    return from ? `${base}?from=${encodeURIComponent(from)}` : base
  }
  // 知识库：用首个块的片段做定位键（同文档多块时定位到最相关的那段）
  const snippet = first?.snippet || ''
  const params = new URLSearchParams({ filename: group.title })
  if (snippet) params.set('snippet', snippet.slice(0, 120))
  if (from) params.set('from', from)
  return `/knowledge?${params.toString()}`
}

function SourceCard({ group }: { group: SourceGroup }) {
  const [open, setOpen] = useState(false)
  const expandable = group.sections.length > 1
  const Icon = group.source_type === 'note' ? FileText : BookOpen
  /**
   * 只在会话页带 `from`。点卡片是**同标签页内跳转**（2026-10-28 起，
   * 原为 `target="_blank"`）—— 这样原文页的「返回」和浏览器返回键
   * 都能回到这场对话，不会出现两个标签页各开一份会话。
   */
  const location = useLocation()
  const from = location.pathname.startsWith('/chat') ? location.pathname : undefined

  /**
   * 引用编号必须显示在卡片上（2026-11-06）。
   *
   * 正文里是上标 `[3]`，但卡片此前不显示编号 —— 用户看到引用却无从核对，
   * 编号等于装饰。同一篇文档的多个块被引用时会有多个编号，最多显示两个。
   */
  const indexes = Array.from(new Set(group.items.map((item) => item.index))).sort((a, b) => a - b)
  const citeLabel = indexes.length === 0
    ? ''
    : indexes.length <= 2
      ? `[${indexes.join(',')}]`
      : `[${indexes.slice(0, 2).join(',')}…]`

  return (
<div className="max-w-[280px]">
      <div className="flex items-center gap-1.5 px-1.5 py-1 rounded-lg bg-[var(--color-card)] border border-[var(--color-border)] text-xs text-[var(--color-text-secondary)]">
        {citeLabel && (
          <span
            className="shrink-0 tabular-nums text-[10px] px-1 rounded bg-[var(--color-hover)] text-[var(--color-text-tertiary)]"
            title={`引用编号：${indexes.join(', ')}`}
          >
            {citeLabel}
          </span>
        )}
        {/* 🔴 卡片本体是链接：跳到原文并定位到被引用的那一段（2026-10-21） */}
        <Link
          to={sourceHref(group, from)}
          title={`打开原文：${group.title}`}
          className="group flex items-center gap-1.5 px-1 py-0.5 min-w-0 flex-1 rounded hover:text-[var(--color-accent)] transition-colors cursor-pointer"
        >
          <Icon size={12} className="shrink-0" />
          <span className="truncate group-hover:underline">{group.title}</span>
        </Link>
        {expandable && (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="shrink-0 flex items-center gap-0.5 px-1 py-0.5 rounded hover:bg-[var(--color-hover)] text-[var(--color-text-tertiary)]"
            aria-label={open ? 'collapse' : 'expand'}
          >
            <span className="tabular-nums">{group.sections.length}</span>
            {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
          </button>
        )}
      </div>
      {open && expandable && (
        <ul className="mt-1 pl-3 border-l border-[var(--color-border)] space-y-0.5">
          {group.sections.map((sec) => (
            <li key={sec} className="text-[11px] text-[var(--color-text-tertiary)] truncate">
              {sec}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/**
 * 空态的四个圆形入口（2026-11-23 改定）。
 *
 * 参考图里是「录音纪要 / 文档解读」这类能力入口 —— 本项目没有对应能力，
 * 不摆假按钮。这里改成真实动作 / 真实页面：
 * - 速记：就地弹输入框，写的是**碎片**，不是新建笔记
 *   （原来的「新建笔记」入口会造一堆无标题笔记，这正是要修的问题）；
 * - 知识库入口撤掉：侧栏本来就有一级「知识库」，重复；
 * - 今日足迹：弹右抽屉，不再跳复习页 —— 想快速回看「今天干了什么」时
 *   不该被整个复习流程拦住。
 */
const emptyEntries = [
  { key: 'quick', icon: PenLine, label: '速记' },
  { key: 'new-note', icon: FilePlus2, labelKey: 'nav.notes', to: '/notes/new' },
  { key: 'plan', icon: ListTodo, labelKey: 'nav.plan', to: '/plan' },
  { key: 'footprint', icon: Footprints, label: '今日足迹' },
] as const

export default function AIChat() {
  const { sessionId } = useParams()
  const navigate = useNavigate()
  const { t } = useTranslation()
  const theme = useThemeStore((s) => s.theme)
  // 标题栏显示当前会话名；侧栏已经拉过列表，这里只读同一份 store
  const sessions = useSessionStore((s) => s.sessions)
  const currentTitle = sessions.find((s) => s.id === sessionId)?.title || ''
  const { start, loading, abort } = useSSE()
  const [input, setInput] = useState('')
  // 本轮手动选中的技能。只对这一条消息生效，发出去就清掉 ——
  // 它表达的是「这次按周报的口径写」，不是「以后都按周报写」，后者是设置页的开关。
  const [activeSkill, setActiveSkill] = useState<SkillItem | null>(null)
  const [skillOpen, setSkillOpen] = useState(false)
  /**
   * 本轮附上的资料（笔记 / 知识库文档 / 临时文件）。
   *
   * 和技能的区别要说清：技能改的是**写法**（按周报的口径组织），
   * 引用改的是**依据**（这一轮看这几份东西）。两者可以叠加。
   *
   * 只对这一条消息生效 —— 发完就清空，也不进会话历史（见 chat_context_service）。
   */
  const [refs, setRefs] = useState<ChatReference[]>([])
  const [plusOpen, setPlusOpen] = useState(false)
  const [refOpen, setRefOpen] = useState(false)
  const [uploading, setUploading] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)
  // ── 语音输入 ──
  // recording：正在录；asrBusy：录音已停、正在上传转写。
  // 转写结果只**填进输入框**，不自动发送 —— ASR 的专有名词错字很常见，
  // 直接发出去会让模型基于错字检索，错误会被下游放大。
  const [recording, setRecording] = useState(false)
  const [asrBusy, setAsrBusy] = useState(false)
  const [inputTip, setInputTip] = useState('')
  const recordingRef = useRef<Recording | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  /** 历史消息的轨迹卡是逐条展开的：不能用当前轮那个全局 showThinking 控制 */
  const [expandedHistory, setExpandedHistory] = useState<Set<number>>(new Set())
  const [currentThinking, setCurrentThinking] = useState('')
  const [currentSteps, setCurrentSteps] = useState<string[]>([])
  /** 本轮轨迹是否已收尾：done 之后不能再挂着「正在理解你的问题…」 */
  const [traceDone, setTraceDone] = useState(false)
  /**
   * 🔴 Agent 的工具调用轨迹（2026-10-21 新增）。
   *
   * 此前 `currentSteps` 只被用来判断「要不要显示思考区」（`length > 0`），
   * 而 Agent 流式链路**根本不推 stage**（只有旧 RAG 链路推）⇒ 它永远是空数组，
   * 那个区块从不显示 —— 这是「看不出这是 Agent」的直接原因。
   */
  const [toolTrace, setToolTrace] = useState<{ label: string; hint: string }[]>([])
  const [showThinking, setShowThinking] = useState(true)
  const [loadingHistory, setLoadingHistory] = useState(false)
  // 桌面端常驻语音：原生侧主动推送状态，这里只负责显示与「停止」
  const [voiceState, setVoiceState] = useState<VoiceState | null>(null)
  // 用户刚张嘴：比「一段说完」早 1 秒左右给出「正在听你说」的反馈
  const [hearing, setHearing] = useState(false)
  const hearingTimerRef = useRef<number | null>(null)
  // 最近一次收到原生推送的时刻：推送在跑时就不让 5 秒兜底轮询覆盖它
  const lastVoicePushRef = useRef(0)
  // 原生侧刚把页面切到语音会话时，跳过这一次历史加载，避免把刚追加的消息洗掉
  const skipHistoryRef = useRef<string | null>(null)
  // 订阅只挂一次：用 ref 读当前会话，避免切会话瞬间漏事件
  const sessionIdRef = useRef<string | undefined>(sessionId)
  useEffect(() => {
    sessionIdRef.current = sessionId
  }, [sessionId])
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef('')
  const rafRef = useRef<number | null>(null)

  /**
   * 「新对话」：侧栏的 + 按钮通过导航 state 通知这里。
   *
   * `/chat/:id` → `/chat` 是**同一个组件实例**，不重建；只改 URL 的话
   * 旧消息会原样留在屏幕上，用户点 + 看起来像没反应（2026-11-17 修）。
   * 处理完把 state 擦掉，避免刷新/回退时又清一次。
   */
  const location = useLocation()
  useEffect(() => {
    const fresh = (location.state as { freshChat?: number } | null)?.freshChat
    if (!fresh) return
    // 正在流式输出时切新对话要先掐断，否则 onResponse 会把正文追加回空会话
    abort()
    // 这是一次性响应「导航事件」，不是渲染期派生状态 —— 没有更合适的落点：
    // 点击发生在侧栏，状态在这里，只能靠导航 state 传过来。
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setMessages([])
    setToolTrace([])
    setCurrentSteps([])
    setCurrentThinking('')
    setTraceDone(true)
    contentRef.current = ''
    navigate(location.pathname, { replace: true, state: null })
  }, [location.state, location.pathname, navigate, abort])

  const flushContent = useCallback(() => {
    setMessages((prev) => {
      const newMsgs = [...prev]
      const last = newMsgs[newMsgs.length - 1]
      if (last?.role === 'assistant') {
        newMsgs[newMsgs.length - 1] = { ...last, content: contentRef.current }
      } else {
        newMsgs.push({ role: 'assistant', content: contentRef.current })
      }
      return newMsgs
    })
  }, [])

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current)
        rafRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (sessionId) {
      // 语音会话刚被采纳时，本地已经追加了消息，别再拉一次历史覆盖掉
      if (skipHistoryRef.current === sessionId) {
        skipHistoryRef.current = null
        return
      }
      setLoadingHistory(true)
      sessionsApi.get(sessionId).then((res) => {
        const data = res.data as {
          history?: [string, string][]
          assistant_sources?: (SourceItem[] | null)[]
          assistant_tool_calls?: ({ name?: string }[] | null)[]
        } | undefined
        if (data?.history) {
          const sources = data.assistant_sources || []
          const toolCalls = data.assistant_tool_calls || []
          let assistantIndex = -1
          setMessages(data.history.flatMap(([query, response]) => {
            assistantIndex += 1
            return [
              { role: 'user' as const, content: query },
              {
                role: 'assistant' as const,
                content: response,
                sources: sources[assistantIndex] || undefined,
                trace: toTrace(toolCalls[assistantIndex]),
              },
            ]
          }))
        }
      }).catch(() => {}).finally(() => setLoadingHistory(false))
    }
  }, [sessionId])

  /**
   * 桌面端常驻语音：状态由原生侧**主动推送**，这里只在推送没到时兜底轮询。
   *
   * 以前是 1.5 秒轮询一次：喊完唤醒词，浮层最多晚 1.5 秒才出现 —— 等于没反馈。
   * 现在 `set_state` 一变就推（`kind: 'state'`），轮询降到 5 秒纯兜底。
   */
  useEffect(() => {
    if (!hasVoiceBridge()) return
    let alive = true
    const tick = () => {
      // 6 秒内收到过推送就以推送为准，避免慢轮询把「处理中」倒回「在听」
      if (Date.now() - lastVoicePushRef.current < 6000) return
      void getVoiceState().then((state) => {
        if (alive && state) setVoiceState(state)
      })
    }
    tick()
    const timer = window.setInterval(tick, 5000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [])

  /**
   * 唤醒发起的对话直接落到本页（2026-11-09）。
   *
   * 原生侧每轮推两个事件：用户提问（拿到 session_id 立刻显示）与完整回答。
   * 首次收到时把页面切到那个会话并跳过历史加载，之后照常追加 —— 这样语音
   * 与打字共用同一条会话记录，建计划/记笔记这类有副作用的指令能当场核对。
   */
  useEffect(() => {
    const unsubscribe = subscribeVoice((event) => {
      lastVoicePushRef.current = Date.now()

      if (event.kind === 'state') {
        setVoiceState((prev) => ({
          state: event.state,
          has_token: prev?.has_token ?? true,
          busy: event.state === 'thinking',
          listening: event.state === 'listening',
        }))
        if (event.state !== 'listening') setHearing(false)
        return
      }

      // 用户刚张嘴：立刻亮「正在听你说」，不用等一整句说完
      if (event.kind === 'speech_start') {
        setHearing(true)
        if (hearingTimerRef.current) window.clearTimeout(hearingTimerRef.current)
        // 兜底：万一这一段被丢弃（噪声 / 没送 Agent），4 秒后也要灭掉
        hearingTimerRef.current = window.setTimeout(() => setHearing(false), 4000)
        return
      }

      if (event.kind === 'user') {
        setHearing(false)
        sessionStorage.setItem('lastSessionId', event.session_id)
        // 语音会话和当前页面不是同一条：清空本地消息再切过去，
        // 否则会把上一场对话和这一场拼在一起
        const adopting = event.session_id !== sessionIdRef.current
        sessionIdRef.current = event.session_id
        if (adopting) {
          skipHistoryRef.current = event.session_id
          navigate(`/chat/${event.session_id}`, { replace: true })
        }
        setCurrentThinking('')
        setToolTrace([])
        setMessages((prev) =>
          adopting ? [{ role: 'user', content: event.text }] : [...prev, { role: 'user', content: event.text }]
        )
        return
      }
      // 用户已经切走别的会话时，这条回答不该插到当前对话里
      if (event.session_id !== sessionIdRef.current) return
      setMessages((prev) => {
        const last = prev[prev.length - 1]
        if (last?.role === 'assistant' && last.content === event.text) return prev
        return [...prev, { role: 'assistant', content: event.text }]
      })
    })

    return () => {
      unsubscribe()
      if (hearingTimerRef.current) window.clearTimeout(hearingTimerRef.current)
    }
  }, [navigate])

  const handleVoiceAction = useCallback(async () => {
    if (voiceState?.state === 'thinking') {
      await cancelVoiceTurn()
    } else {
      await endVoiceSession()
    }
    const state = await getVoiceState()
    setVoiceState(state)
  }, [voiceState?.state])

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, currentThinking, toolTrace])

  useEffect(() => {
    if (!sessionId) {
      const lastId = sessionStorage.getItem('lastSessionId')
      if (lastId) {
        navigate(`/chat/${lastId}`, { replace: true })
      }
    }
  }, [sessionId, navigate])

  // ── 语音输入逻辑 ──
  const inputTipTimer = useRef<number | null>(null)
  const showTip = useCallback((text: string) => {
    setInputTip(text)
    if (inputTipTimer.current) window.clearTimeout(inputTipTimer.current)
    inputTipTimer.current = window.setTimeout(() => setInputTip(''), 4000)
  }, [])

  // ── 空态两个动作入口（2026-11-23）──
  // 速记：就地写碎片，不建笔记；今日足迹：右抽屉。
  const [quickOpen, setQuickOpen] = useState(false)
  const [quickText, setQuickText] = useState('')
  const [quickSaving, setQuickSaving] = useState(false)
  const [footprintOpen, setFootprintOpen] = useState(false)

  const saveQuick = useCallback(async () => {
    const text = quickText.trim()
    if (!text || quickSaving) return
    setQuickSaving(true)
    try {
      await fragmentApi.create(text)
      // 面板不关：连着记两三条是常态（想法总是连着来的）
      setQuickText('')
      toast.success('已记下')
    } catch {
      toast.error('没记上，再试一次')
    } finally {
      setQuickSaving(false)
    }
  }, [quickText, quickSaving])

  // 足迹抽屉：Esc 关闭（和速记面板的键盘习惯保持一致）
  useEffect(() => {
    if (!footprintOpen) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setFootprintOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [footprintOpen])

  const startRec = useCallback(async () => {
    if (recording || asrBusy) return
    try {
      recordingRef.current = await startRecording()
      setRecording(true)
      setInputTip('')
    } catch {
      showTip('无法访问麦克风，请检查浏览器权限')
    }
  }, [recording, asrBusy, showTip])

  const stopRec = useCallback(async () => {
    const rec = recordingRef.current
    if (!rec) return
    recordingRef.current = null
    setRecording(false)
    setAsrBusy(true)
    try {
      const blob = await rec.stop()
      // 约 0.1 秒的 WAV 才 3KB 左右，低于这个基本是误触
      if (blob.size < 4000) {
        showTip('说话时间太短')
        return
      }
      const { text, message } = await transcribeAudio(blob)
      if (text) {
        // 追加而不是覆盖：用户可能已经打了半句
        setInput((prev) => (prev ? `${prev} ${text}` : text))
      } else {
        showTip(message || '没有听清，请再说一遍')
      }
    } catch {
      showTip('语音识别失败，请重试')
    } finally {
      setAsrBusy(false)
    }
  }, [showTip])

  const toggleRecord = useCallback(() => {
    if (recording) void stopRec()
    else void startRec()
  }, [recording, startRec, stopRec])

  // Ctrl/⌘ + Space 开始/结束。用的是**切换制**而不是按住制：
  // 按住制会和输入框抢空格键，切换制更稳。
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.code !== 'Space') return
      e.preventDefault()
      toggleRecord()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [toggleRecord])

  // 离开页面时释放麦克风，别让系统一直显示「正在使用麦克风」
  useEffect(() => () => { recordingRef.current?.cancel() }, [])

  /**
   * 上传一份临时文件。
   *
   * 只把「引用」记下来，**不在这里解析**：正文由后端按 `name` 去读，
   * 解析分派和路径校验跟编辑器「插入附件」共用同一份代码
   * （见 chat_context_service._from_file）。前端再解一遍就等于多一套要维护的逻辑。
   */
  const handlePickFile = useCallback(async (file: File | null | undefined) => {
    if (!file) return
    setUploading(true)
    try {
      const uploaded = await uploadApi.file(file)
      setRefs((prev) =>
        prev.some((r) => r.kind === 'file' && r.name === uploaded.name)
          ? prev
          : [...prev, {
              kind: 'file' as const,
              name: uploaded.name,
              title: uploaded.filename,
              hint: `${Math.max(1, Math.round(uploaded.size / 1024))} KB`,
            }],
      )
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      showTip(detail || '文件没传上去，换一个再试')
    } finally {
      setUploading(false)
    }
  }, [showTip])

  const handleSend = useCallback(async (query: string) => {
    if (!query.trim() || loading) return

    const userMsg: Message = {
      role: 'user',
      content: query,
      attached: refs.length ? refs.map((r) => r.title) : undefined,
    }
    setMessages((prev) => [...prev, userMsg])
    setInput('')
    // 选中的技能和引用都只对这一条生效；留着会让下一条也带上，而用户很可能没注意
    setActiveSkill(null)
    setRefs([])
    setCurrentThinking('')
    setCurrentSteps([])
    setToolTrace([])
    setTraceDone(false)
    setShowThinking(true)
    // 速记面板只属于空态：一开口它就被消息区盖住，状态留着会在
    // 下次「新对话」时莫名弹开
    setQuickOpen(false)

    contentRef.current = ''
    const steps: string[] = []
    let hasResponseStarted = false

    await start(
      '/chat/agent/query/stream',
      { query, session_id: sessionId, skill: activeSkill?.name, references: refs.length ? refs : undefined },
      {
        onThinking: (stage, content) => {
          if (!steps.includes(stage)) steps.push(stage)
          setCurrentSteps([...steps])
          setCurrentThinking(prev => prev ? `${prev}\n${content}` : (content || ''))
        },
        // 🔴 Agent 自主调用的轨迹（2026-10-21）——「它自己决定做什么」的可视化
        onToolCall: (toolName) => {
          const d = describeTool(toolName)
          setToolTrace(prev => (prev.length && prev[prev.length - 1].label === d.label
            ? prev// 同一工具连续调用（如换关键词重试 2 次检索）不重复堆叠
            : [...prev, d]))
        },
        onResponse: (content, sessionId) => {
          if (!hasResponseStarted) {
            hasResponseStarted = true
            // 流式期间保持展开（2026-11-22 改定）：让用户看见 Agent 在干什么；
            // done 之后自动收成收缩栏（见 onDone），点开仍能看到全过程。
          }
          if (sessionId) {
            sessionStorage.setItem('lastSessionId', sessionId)
          }
          contentRef.current += content
          if (rafRef.current === null) {
            rafRef.current = requestAnimationFrame(() => {
              rafRef.current = null
              flushContent()
            })
          }
        },
        onSources: (items) => {
          // sources 事件在正文之后到达，挂到最后一条助手消息上
          setMessages((prev) => {
            const next = [...prev]
            for (let k = next.length - 1; k >= 0; k--) {
              if (next[k].role === 'assistant') {
                next[k] = { ...next[k], sources: items }
                break
              }
            }
            return next
          })
        },
        onSuggestion: (data) => {
          // suggestion 事件在正文之后到达，挂到最后一条助手消息上
          setMessages((prev) => {
            const next = [...prev]
            for (let k = next.length - 1; k >= 0; k--) {
              if (next[k].role === 'assistant') {
                next[k] = { ...next[k], suggestion: data }
                break
              }
            }
            return next
          })
        },
        onDone: (newSessionId) => {
          // 收尾：清掉开场占位文案，轨迹卡改显「已完成」
          setCurrentThinking('')
          setTraceDone(true)
          // 🔴 输出完成后把思考过程折成收缩栏（2026-11-22 用户改定）：
          // 此前 2026-10-21 为了「让用户看见 Agent 干了什么」特意不折叠，
          // 现在折中有度 —— 流式期间保持展开，done 后收成一行，
          // 标题上仍留「已完成 · N 步」和动作序列摘要，点开还能看全过程。
          setShowThinking(false)
          if (rafRef.current !== null) {
            cancelAnimationFrame(rafRef.current)
            rafRef.current = null
          }
          flushContent()
          if (newSessionId) {
            sessionStorage.setItem('lastSessionId', newSessionId)
          }
          if (newSessionId && newSessionId !== sessionId) {
            navigate(`/chat/${newSessionId}`, { replace: true })
          }
        },
        onError: (error) => {
          setCurrentThinking('')
          setTraceDone(true)
          setMessages((prev) => [...prev, { role: 'assistant', content: `Error: ${error}` }])
        },
      }
    )

    // 兜底：流被中断（断网、用户停止）时不会有 done 回调，
    // 这里统一收尾，避免「正在理解你的问题…」永久挂住。
    setCurrentThinking('')
    setTraceDone(true)
    setShowThinking(false)
  }, [loading, sessionId, start, navigate, flushContent, activeSkill, refs])

  // 把某条助手回答沉淀成笔记；失败静默，不能因为存不了就打断对话
  // 🔴 按钮要等 await 回来才变成「已保存」，这期间还能连点 —— 不挡住会存出好几份
  const savingNoteRef = useRef<Set<number>>(new Set())
  const handleSaveNote = useCallback(async (index: number) => {
    const msg = messages[index]
    if (!msg?.suggestion) return
    if (savingNoteRef.current.has(index)) return
    savingNoteRef.current.add(index)
    try {
      await notesApi.create({
        title: msg.suggestion.title,
        content: msg.content,
      })
      setMessages((prev) => {
        const next = [...prev]
        next[index] = { ...next[index], savedAt: Date.now() }
        return next
      })
    } catch {
      // 静默失败
    } finally {
      savingNoteRef.current.delete(index)
    }
  }, [messages])

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend(input)
    }
  }

  const isLoading = loadingHistory || loading
  const hasStreamingAssistant = loading && messages.length > 0 && messages[messages.length - 1].role === 'assistant'

  return (
    <div className="h-full flex flex-col">
      {/* 桌面端常驻语音状态：只有原生层在跑时才出现，不抢焦点 */}
      {voiceState && voiceState.state !== 'idle' && (
        <div className="fixed bottom-28 right-6 z-20 flex items-center gap-2 px-3 py-2 rounded-full border border-[var(--color-border)] bg-[var(--color-card)] shadow-lg text-xs">
          <span
            className={`w-2 h-2 rounded-full ${
              voiceState.state === 'error'
                ? 'bg-red-500'
                : hearing
                  ? 'bg-emerald-400 animate-pulse'
                  : voiceState.state === 'thinking'
                    ? 'bg-amber-500 animate-pulse'
                    : 'bg-emerald-500 animate-pulse'
            }`}
          />
          <span className="text-[var(--color-text-secondary)]">
            {hearing
              ? '语音 · 正在听你说'
              : voiceState.state === 'thinking'
                ? '语音 · 处理中'
                : voiceState.state === 'error'
                  ? '语音 · 识别异常'
                  : '语音 · 在听'}
          </span>
          <button
            onClick={() => void handleVoiceAction()}
            className="px-2 py-0.5 rounded-full border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] transition-colors"
          >
            {voiceState.state === 'thinking' ? '停止' : '结束'}
          </button>
        </div>
      )}
      {/* 会话标题栏：贴主区左边缘，不再跟 770 内容列一起居中（2026-11-19） */}
      <div className="shrink-0 px-8">
        <div className="flex h-12 items-center justify-between gap-3">
          <h2 className="text-[14.5px] font-medium text-[var(--color-text)] truncate">
            {currentTitle || t('nav.chat')}
          </h2>
          {messages.length > 0 && (
            <button
              onClick={() => {
                abort()
                sessionStorage.removeItem('lastSessionId')
                setMessages([])
                setToolTrace([])
                setCurrentThinking('')
                setTraceDone(true)
                contentRef.current = ''
                navigate('/chat')
              }}
              className="shrink-0 flex items-center gap-1 text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)] transition-colors"
            >
              <Plus size={12} />
              {t('chat.newSession')}
            </button>
          )}
        </div>
      </div>
      <div className="flex-1 overflow-y-auto px-6 py-6 flex flex-col">
        {/* flex 链是为了让空态真正垂直居中：min-h-full 依赖父级确定高度，
            在 overflow 容器里用 flex-1 撑开比写百分比稳 */}
        <div className="mx-auto flex w-full max-w-[770px] flex-1 flex-col space-y-6">
          {messages.length === 0 && !isLoading && (
            /* 空态：只有图标、一句话、四个入口。占满可视高度并居中，
               删掉副标题与示例问题后不再靠 py-14 从顶部撑开（2026-11-19） */
            <div className="flex flex-1 flex-col items-center justify-center py-16 text-center">
              <Sparkles size={44} strokeWidth={1.25} className="text-[var(--color-text)]" />
              <h2 className="mt-4 text-[16px] font-medium text-[var(--color-text)]">
                {t('chat.welcome')}
              </h2>
              {/* 四个圆：两个真跳转（新建笔记/计划），两个就地动作（速记/足迹）。
                  知识库不在这里 —— 侧栏已经有一级入口，重复。 */}
              <div className="mt-8 flex justify-center gap-[30px]">
                {emptyEntries.map((entry) => {
                  const Icon = entry.icon
                  const label = 'labelKey' in entry ? t(entry.labelKey) : entry.label
                  const on = entry.key === 'quick' ? quickOpen : entry.key === 'footprint' ? footprintOpen : false
                  return (
                    <button
                      key={entry.key}
                      onClick={() => {
                        if (entry.key === 'quick') {
                          setQuickOpen((v) => !v)
                          setFootprintOpen(false)
                        } else if (entry.key === 'footprint') {
                          setFootprintOpen(true)
                          setQuickOpen(false)
                        } else if ('to' in entry) {
                          navigate(entry.to)
                        }
                      }}
                      className="flex flex-col items-center gap-2 group"
                      title={label}
                    >
                      <span
                        className={`flex h-[50px] w-[50px] items-center justify-center rounded-full transition-colors ${
                          on
                            ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)]'
                            : 'bg-[var(--color-bg-secondary)] text-[var(--color-text-secondary)] group-hover:bg-[var(--color-accent-bg)] group-hover:text-[var(--color-accent)]'
                        }`}
                      >
                        <Icon size={20} strokeWidth={1.5} />
                      </span>
                      <span className="text-[12px] text-[var(--color-text-tertiary)] group-hover:text-[var(--color-text-secondary)] transition-colors">
                        {label}
                      </span>
                    </button>
                  )
                })}
              </div>

              {/* 速记面板：就地写碎片，Enter 记下、Shift+Enter 换行。
                  存的是碎片（note_type=fragment），不建笔记、不进检索、不进复习。 */}
              {quickOpen && (
                <div className="mt-6 w-full max-w-[460px] rounded-xl border border-[var(--color-border)] bg-[var(--color-card)] p-3 text-left shadow-sm">
                  <textarea
                    autoFocus
                    value={quickText}
                    onChange={(event) => setQuickText(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                        event.preventDefault()
                        void saveQuick()
                      }
                      if (event.key === 'Escape') setQuickOpen(false)
                    }}
                    rows={3}
                    placeholder="记一句。Enter 记下，Shift + Enter 换行"
                    className="w-full resize-none bg-transparent px-1 py-1 text-[13px] leading-6 text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none"
                  />
                  <div className="mt-1 flex items-center justify-between">
                    <span className="text-[10px] text-[var(--color-text-placeholder)]">
                      存为碎片，不建笔记
                    </span>
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => setQuickOpen(false)}
                        className="rounded px-2 py-1 text-[11px] text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-secondary)]"
                      >
                        收起
                      </button>
                      <button
                        type="button"
                        onClick={() => void saveQuick()}
                        disabled={!quickText.trim() || quickSaving}
                        className="flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] text-[var(--color-accent)] hover:bg-[var(--color-accent-bg)] disabled:opacity-40"
                      >
                        {quickSaving ? <Loader2 size={11} className="animate-spin" /> : <PenLine size={11} />}
                        记下
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {loadingHistory && (
            <div className="flex justify-center py-4">
              <Loader2 size={20} className="animate-spin text-[var(--color-text-tertiary)]" />
            </div>
          )}

          {messages.map((msg, i) => (
            <div key={i} className={`flex gap-3 ${msg.role === 'user' ? 'justify-end' : ''}`}>
              {msg.role === 'assistant' && (
                <div className="w-8 h-8 rounded-lg bg-[var(--color-accent-bg)] flex items-center justify-center shrink-0">
                  <Bot size={16} className="text-[var(--color-accent)]" />
                </div>
              )}
              <div className={`max-w-[75%] ${msg.role === 'user' ? 'order-first' : ''}`}>
                {msg.role === 'user' ? (
                  <>
                    <div className="px-4 py-2.5 rounded-2xl bg-[var(--color-text)] text-[var(--color-card)] text-sm">
                      {msg.content}
                    </div>
                    {/* 附了哪些资料：不写这一行，用户过两轮就分不清那次回答到底看的是什么 */}
                    {msg.attached && msg.attached.length > 0 && (
                      <p className="mt-1 text-right text-[11px] text-[var(--color-text-tertiary)]">
                        附：{msg.attached.join('、')}
                      </p>
                    )}
                  </>
                ) : (
                  <>
                    {/* 历史轮次的轨迹：刷新页面后仍能看到「它自己查了什么」 */}
                    {msg.trace && msg.trace.length > 0 && (
                      <div className="mb-3">
                        <AgentTrace
                          trace={msg.trace}
                          thinking=""
                          done
                          expanded={expandedHistory.has(i)}
                          onToggle={() => setExpandedHistory((prev) => {
                            const next = new Set(prev)
                            if (next.has(i)) next.delete(i)
                            else next.add(i)
                            return next
                          })}
                        />
                      </div>
                    )}
                    {/* 没有任何工具调用时，结束后不再留一张空轨迹卡；等待中仍显示「正在理解」 */}
                    {i === messages.length - 1 && (toolTrace.length > 0 || (!traceDone && currentSteps.length > 0)) && (
                      <div className="mb-3">
                        <AgentTrace
                          trace={toolTrace}
                          thinking={currentThinking}
                          done={traceDone}
                          expanded={showThinking}
                          onToggle={() => setShowThinking(!showThinking)}
                        />
                      </div>
                    )}
                    <div className={`prose prose-sm max-w-none markdown-body${theme === 'dark' ? ' prose-invert' : ''}`}>
                      {/*
                        🔴 插件顺序不能换（2026-11-05）：
                        ① rehypeRaw       —— 先把模型输出里的内联 HTML 转成 hast；
                        ② rehypeSanitize  —— 紧接着洗掉 iframe/style/on* 等危险标签，
                                             它必须排在 raw 之后、其他插件之前，
                                             否则后续插件生产的节点不受清洗保护；
                        ③ rehypeHighlight —— 语法高亮，要在 sanitize 之后，
                                             否则 hljs-* 类名会被 schema 剥掉；
                        ④ rehypeCitations —— 把 [1] 转上标，必须最后，
                                             它生成的 <sup data-cite> 才不会被 sanitize 清掉。

                        ⚠️ remarkGfm 必需：react-markdown v10 默认只解析 CommonMark，
                        表格 / 删除线 / 任务列表都是 GFM 扩展，不挂这个插件时
                        `| a | b |` 会退化成一段带竖线的纯文本。
                      */}
                      <ReactMarkdown
                        remarkPlugins={[remarkGfm]}
                        rehypePlugins={[rehypeRaw, rehypeSanitize, rehypeHighlight, rehypeCitations]}
                      >
                        {/*
                          剥壳（2026-11-15）：模型偶尔把整段回答包进 ```
                          里面是 `##` 标题和列表，渲染出来是一块深色方块加字面量井号。
                          只在「整篇一个围栏 + 里面像正文」时剥，真有代码的回答不受影响。
                        */}
                        {stripOuterFence(msg.content)}
                      </ReactMarkdown>
                    </div>
                    {msg.sources && msg.sources.length > 0 && (
                      <div className="mt-3 pt-3 border-t border-[var(--color-border)]">
                        <div className="flex items-center gap-1.5 mb-2 text-xs text-[var(--color-text-tertiary)]">
                          <BookOpen size={12} />
                          {t('chat.sources')}
                        </div>
                        <div className="flex flex-wrap gap-2">
                          {groupSources(msg.sources).map((group) => (
                            <SourceCard key={`${group.source_type}::${group.title}`} group={group} />
                          ))}
                        </div>
                      </div>
                    )}
                    {msg.suggestion && (
                      <div className="mt-3 flex items-center gap-3 px-3 py-2.5 rounded-lg bg-[var(--color-card)] border border-[var(--color-border)]">
                        <span className="text-xs text-[var(--color-text-secondary)] flex-1">
                          {t('chat.saveAsNote')}
                        </span>
                        {msg.savedAt ? (
                          <span className="text-xs text-[var(--color-accent)]">{t('chat.savedToNotes')}</span>
                        ) : (
                          <button
                            onClick={() => handleSaveNote(i)}
                            className="flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-[var(--color-accent)] text-white text-xs hover:opacity-90"
                          >
                            <FileText size={12} />
                            {t('chat.saveToNotes')}
                          </button>
                        )}
                      </div>
                    )}
                    {hasStreamingAssistant && i === messages.length - 1 && (
                      <div className="flex gap-1 mt-3">
                        <span className="w-2 h-2 rounded-full bg-[var(--color-accent)] animate-bounce" style={{ animationDelay: '0ms' }} />
                        <span className="w-2 h-2 rounded-full bg-[var(--color-accent)] animate-bounce" style={{ animationDelay: '150ms' }} />
                        <span className="w-2 h-2 rounded-full bg-[var(--color-accent)] animate-bounce" style={{ animationDelay: '300ms' }} />
                      </div>
                    )}
                  </>
                )}
              </div>
              {msg.role === 'user' && (
                <div className="w-8 h-8 rounded-lg bg-[var(--color-bg-tertiary)] flex items-center justify-center shrink-0">
                  <User size={16} className="text-[var(--color-text-secondary)]" />
                </div>
              )}
            </div>
          ))}

          {loading && !hasStreamingAssistant && (
            <div className="flex gap-3">
              <div className="w-8 h-8 rounded-lg bg-[var(--color-accent-bg)] flex items-center justify-center shrink-0">
                <Bot size={16} className="text-[var(--color-accent)]" />
              </div>
              <div className="space-y-2 flex-1">
                {(toolTrace.length > 0 || currentSteps.length > 0) && (
                  <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] overflow-hidden">
                    <AgentTrace
                      trace={toolTrace}
                      thinking={currentThinking}
                      done={traceDone}
                      expanded={showThinking}
                      onToggle={() => setShowThinking(!showThinking)}
                      compact
                    />
                  </div>
                )}
                <div className="flex gap-1">
                  <span className="w-2 h-2 rounded-full bg-[var(--color-accent)] animate-bounce" style={{ animationDelay: '0ms' }} />
                  <span className="w-2 h-2 rounded-full bg-[var(--color-accent)] animate-bounce" style={{ animationDelay: '150ms' }} />
                  <span className="w-2 h-2 rounded-full bg-[var(--color-accent)] animate-bounce" style={{ animationDelay: '300ms' }} />
                </div>
              </div>
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>
      </div>

      {/* 输入区底色跟主内容区一致，气泡框白底浮在灰底上 */}
      <div className="bg-[var(--color-bg)] px-6 pb-5 pt-2">
        <div className="max-w-[770px] mx-auto">
          {inputTip && (
            <p className="mb-2 text-xs text-[var(--color-danger,#ef4444)]">{inputTip}</p>
          )}
          <div className="relative">
            {plusOpen && (
              <ChatPlusMenu
                onPickSkill={() => { setPlusOpen(false); setSkillOpen(true) }}
                onPickReference={() => { setPlusOpen(false); setRefOpen(true) }}
                onPickFile={() => { setPlusOpen(false); fileInputRef.current?.click() }}
                onClose={() => setPlusOpen(false)}
                uploading={uploading}
              />
            )}
            {skillOpen && (
              <SkillPicker
                onPick={(skill) => { setActiveSkill(skill); setSkillOpen(false) }}
                onManage={() => { setSkillOpen(false); navigate('/settings') }}
                onClose={() => setSkillOpen(false)}
              />
            )}
            {refOpen && (
              <ReferencePicker
                picked={refs}
                onPick={(ref) => {
                  setRefs((prev) => prev.some(
                    (r) => r.kind === ref.kind && (r.id ?? r.name) === (ref.id ?? ref.name),
                  ) ? prev : [...prev, ref])
                }}
                onClose={() => setRefOpen(false)}
              />
            )}

            {/* 上传走的是编辑器那套附件接口：同一份落盘目录，没有第二套清理逻辑 */}
            <input
              ref={fileInputRef}
              type="file"
              accept=".pdf,.docx,.pptx,.md,.txt"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0]
                // 清空 value：不然选同一个文件第二次不触发 onChange
                e.target.value = ''
                void handlePickFile(file)
              }}
            />

            <div className="rounded-[18px] border border-[var(--color-border)] bg-[var(--color-bg-secondary)] transition-colors focus-within:border-[var(--color-text-tertiary)]">
              {(activeSkill || refs.length > 0) && (
                <div className="flex flex-wrap gap-1.5 px-3 pt-2.5">
                  {activeSkill && (
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-card)] py-1 pl-2 pr-1 text-xs text-[var(--color-text)]">
                      <BookMarked size={11} className="text-[var(--color-text-secondary)]" />
                      {activeSkill.title}
                      <button
                        onClick={() => setActiveSkill(null)}
                        title="这条不用技能"
                        className="flex h-4 w-4 items-center justify-center rounded-full text-[var(--color-text-tertiary)] hover:bg-[var(--color-border)]"
                      >
                        <X size={10} />
                      </button>
                    </span>
                  )}
                  {refs.map((r) => {
                    const key = `${r.kind}:${r.id ?? r.name}`
                    const Icon = r.kind === 'file' ? Paperclip : FileText
                    return (
                      <span
                        key={key}
                        className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-card)] py-1 pl-2 pr-1 text-xs text-[var(--color-text)]"
                        title={r.kind === 'document' ? '知识库文档' : r.kind === 'file' ? '临时文件' : '笔记'}
                      >
                        <Icon size={11} className="shrink-0 text-[var(--color-text-secondary)]" />
                        <span className="max-w-[180px] truncate">{r.title}</span>
                        <button
                          onClick={() => setRefs((prev) => prev.filter((x) => `${x.kind}:${x.id ?? x.name}` !== key))}
                          title="这一条不附它"
                          className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[var(--color-text-tertiary)] hover:bg-[var(--color-border)]"
                        >
                          <X size={10} />
                        </button>
                      </span>
                    )
                  })}
                </div>
              )}

              <textarea
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={recording ? '正在录音…说完再按一次' : t('chat.input')}
                rows={1}
                className="max-h-[200px] min-h-[64px] w-full resize-none bg-transparent px-4 pb-1.5 pt-3.5 text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none"
              />

              <div className="flex items-center justify-between px-3 pb-2.5 pt-1">
                <button
                  onClick={() => {
                    // 三个面板互斥：同时开着会叠在一起，也说不清点的是哪个
                    setPlusOpen((v) => !v)
                    setSkillOpen(false)
                    setRefOpen(false)
                  }}
                  data-skill-toggle
                  data-chat-plus-toggle
                  title={refs.length ? `附加资料 ${refs.length} 份` : '附加资料或选技能'}
                  className={`relative flex h-8 w-8 items-center justify-center rounded-full border transition-colors ${
                    plusOpen || skillOpen || refOpen || refs.length
                      ? 'border-[var(--color-accent)] bg-[var(--color-accent-bg)] text-[var(--color-accent)]'
                      : 'border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-border)]'
                  }`}
                >
                  <Plus size={14} />
                  {refs.length > 0 && (
                    <span className="absolute -right-1 -top-1 flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-[var(--color-accent)] px-1 text-[9px] font-medium leading-none text-white">
                      {refs.length}
                    </span>
                  )}
                </button>

                <div className="flex items-center gap-1.5">
                  <button
                    onClick={toggleRecord}
                    disabled={asrBusy || loading}
                    title="语音输入（Ctrl + Space）"
                    className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full border transition-colors disabled:opacity-40 ${
                      recording
                        ? 'animate-pulse border-transparent bg-[var(--color-danger,#ef4444)] text-white'
                        : 'border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-border)]'
                    }`}
                  >
                    {asrBusy ? (
                      <Loader2 size={15} className="animate-spin" />
                    ) : recording ? (
                      <Square size={13} />
                    ) : (
                      <Mic size={15} />
                    )}
                  </button>
                  <button
                    onClick={() => handleSend(input)}
                    disabled={!input.trim() || loading}
                    className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--color-text)] text-[var(--color-card)] transition-opacity hover:opacity-85 disabled:opacity-40"
                  >
                    {loading ? <Loader2 size={15} className="animate-spin" /> : <Send size={15} />}
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* 今日足迹抽屉：右侧滑出，不打断当前对话 */}
      {footprintOpen && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-black/30"
          onClick={() => setFootprintOpen(false)}
          role="dialog"
          aria-modal="true"
        >
          <div
            className="h-full w-full max-w-[440px] border-l border-[var(--color-border)] bg-[var(--color-bg)] shadow-xl"
            onClick={(event) => event.stopPropagation()}
          >
            <Footprint variant="panel" onClose={() => setFootprintOpen(false)} />
          </div>
        </div>
      )}
    </div>
  )
}
