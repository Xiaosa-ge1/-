import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import {
  House,
  Loader2,
  PanelLeft,
  Search,
  X,
} from 'lucide-react'
import { browserApi, type BrowserHistoryItem } from '../api/browser'
import { hostOf, resolveTarget } from '../utils/browserUrl'

function timeOf(value: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const now = new Date()
  const sameDay = date.toDateString() === now.toDateString()
  if (sameDay) {
    return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
  }
  return `${date.getMonth() + 1}-${date.getDate()}`
}

/** 首页的标记：六瓣花，跟参考图那种绿点一致，但用主题色 */
function Mark() {
  return (
    <svg width="38" height="38" viewBox="0 0 24 24" aria-hidden className="shrink-0">
      {[0, 60, 120].map((angle) => (
        <rect
          key={angle}
          x="11.1"
          y="2.4"
          width="1.8"
          height="19.2"
          rx="0.9"
          fill="var(--color-accent)"
          transform={`rotate(${angle} 12 12)`}
          opacity="0.9"
        />
      ))}
    </svg>
  )
}

export default function Browser() {
  /** home = 只显示搜索页（原生视图隐藏）；page = 网页占着内容区 */
  const [mode, setMode] = useState<'home' | 'page'>('home')
  const [query, setQuery] = useState('')
  const [drawer, setDrawer] = useState(false)
  const [history, setHistory] = useState<BrowserHistoryItem[]>([])
  const [busy, setBusy] = useState(false)
  const [confirmClear, setConfirmClear] = useState(false)
  const stageRef = useRef<HTMLDivElement>(null)

  /**
   * 把内容区矩形报给后端。
   *
   * 🔴 必须一直上报（首页也报），因为网页是原生控件，React 挪不动它：
   * 只能提前把「这块区域在哪」告诉后端，等打开网页时直接按这个矩形摆放。
   *
   * 🔴 观察器只装一次，靠 sendRef 触发重报。不能在依赖变化时走 cleanup ——
   * cleanup 里的「隐藏」和下一轮的「显示」是两个网络请求，先后顺序不保证，
   * 反了就会把视图卡在隐藏状态。
   */
  const modeRef = useRef(mode)
  const sendRef = useRef<() => void>(() => {})

  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    let timer = 0

    const send = () => {
      const rect = el.getBoundingClientRect()
      void browserApi
        .bounds({
          x: rect.left,
          y: rect.top,
          width: rect.width,
          height: rect.height,
          dpr: window.devicePixelRatio || 1,
          visible: modeRef.current === 'page',
        })
        .catch(() => { /* 浏览器模式（无桌面壳）会 503，忽略即可 */ })
    }
    const schedule = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(send, 40)
    }
    sendRef.current = schedule

    const observer = new ResizeObserver(schedule)
    observer.observe(el)
    window.addEventListener('resize', schedule)
    schedule()

    return () => {
      window.clearTimeout(timer)
      observer.disconnect()
      window.removeEventListener('resize', schedule)
      // 只有卸载才隐藏：离开这一页，别让原生视图压在别的页面上
      void browserApi
        .bounds({ x: 0, y: 0, width: 0, height: 0, dpr: 1, visible: false })
        .catch(() => {})
    }
  }, [])

  // 首页/网页切换、抽屉开合都会改矩形，补一次上报。
  // modeRef 在这里更新：send 读的是「上报那一刻」的模式，不是绑定时的。
  useEffect(() => {
    modeRef.current = mode
    sendRef.current()
  }, [mode, drawer])

  const loadHistory = useCallback(async () => {
    try {
      setHistory(await browserApi.history())
    } catch {
      /* 历史拉不到不影响浏览 */
    }
  }, [])

  useEffect(() => {
    if (!drawer) return
    let alive = true
    browserApi
      .history()
      .then((items) => {
        if (alive) setHistory(items)
      })
      .catch(() => { /* 历史拉不到不影响浏览 */ })
    return () => {
      alive = false
    }
  }, [drawer])

  const open = useCallback(
    async (raw: string) => {
      const target = resolveTarget(raw)
      if (!target || busy) return
      setBusy(true)
      try {
        const result = await browserApi.open(target)
        if (result?.mode === 'unsupported') {
          window.open(target, '_blank', 'noopener')
          toast('当前是浏览器模式，已用系统浏览器打开')
          return
        }
        setMode('page')
        setQuery('')
        setDrawer(false)
        // 页面加载完成后历史才写进去，晚一拍再拉
        window.setTimeout(() => void loadHistory(), 1200)
      } catch {
        toast.error('打开失败，请重试')
      } finally {
        setBusy(false)
      }
    },
    [busy, loadHistory],
  )

  const goHome = useCallback(async () => {
    try {
      await browserApi.home()
    } catch {
      /* 视图本来就没开，忽略 */
    }
    setMode('home')
  }, [])

  const removeItem = async (id: string) => {
    setHistory((prev) => prev.filter((item) => item.id !== id))
    try {
      await browserApi.removeHistory(id)
    } catch {
      void loadHistory()
    }
  }

  const clearAll = async () => {
    if (!confirmClear) {
      setConfirmClear(true)
      window.setTimeout(() => setConfirmClear(false), 3000)
      return
    }
    setConfirmClear(false)
    try {
      await browserApi.clearHistory()
      setHistory([])
    } catch {
      toast.error('清空失败，请重试')
    }
  }

  return (
    <div className="flex h-full overflow-hidden">
      {/* 细轨：网页是原生控件，按钮浮不到它上面，开关只能待在这里 */}
      <div className="flex w-9 shrink-0 flex-col items-center gap-1 border-r border-[var(--color-divider)] py-3">
        <button
          type="button"
          onClick={() => setDrawer((open) => !open)}
          title={drawer ? '收起浏览记录' : '浏览记录'}
          className={`flex h-7 w-7 items-center justify-center rounded-md transition-colors ${
            drawer
              ? 'bg-[var(--color-bg-secondary)] text-[var(--color-text)]'
              : 'text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)]'
          }`}
        >
          <PanelLeft size={16} />
        </button>
        <button
          type="button"
          onClick={() => void goHome()}
          disabled={mode === 'home'}
          title="首页"
          className="flex h-7 w-7 items-center justify-center rounded-md text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)] disabled:opacity-35 disabled:hover:bg-transparent"
        >
          <House size={16} />
        </button>
      </div>

      {/* 浏览记录 */}
      {drawer && (
        <aside className="flex w-60 shrink-0 flex-col border-r border-[var(--color-divider)] bg-[var(--color-card)]">
          <div className="flex items-center justify-between px-3 pb-2 pt-3">
            <span className="text-xs font-medium text-[var(--color-text-secondary)]">最近浏览</span>
            <button
              type="button"
              onClick={() => void clearAll()}
              className={`rounded px-1.5 py-0.5 text-[11px] transition-colors ${
                confirmClear
                  ? 'bg-red-500/10 text-red-600'
                  : 'text-[var(--color-text-placeholder)] hover:text-[var(--color-text-secondary)]'
              }`}
            >
              {confirmClear ? '确认清空' : '清空'}
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-1.5 pb-2">
            {history.length === 0 ? (
              <p className="px-2 py-8 text-center text-[11px] text-[var(--color-text-placeholder)]">
                还没有浏览记录
              </p>
            ) : (
              history.map((item) => (
                <div
                  key={item.id}
                  className="group flex items-start gap-2 rounded-md px-2 py-1.5 hover:bg-[var(--color-bg-secondary)]"
                >
                  <button
                    type="button"
                    onClick={() => void open(item.url)}
                    className="min-w-0 flex-1 text-left"
                  >
                    <p className="truncate text-[12.5px] text-[var(--color-text)]" title={item.title || item.url}>
                      {item.title || hostOf(item.url)}
                    </p>
                    <p className="mt-0.5 truncate text-[10.5px] text-[var(--color-text-placeholder)]">
                      {hostOf(item.url)}
                      {item.visited_at ? ` · ${timeOf(item.visited_at)}` : ''}
                    </p>
                  </button>
                  <button
                    type="button"
                    onClick={() => void removeItem(item.id)}
                    title="删除这条记录"
                    className="mt-0.5 shrink-0 rounded p-0.5 text-[var(--color-text-placeholder)] opacity-0 transition-opacity hover:text-red-500 group-hover:opacity-100"
                  >
                    <X size={12} />
                  </button>
                </div>
              ))
            )}
          </div>
        </aside>
      )}

      {/* 内容区：网页视图会盖在这块上面 */}
      <div className="relative min-w-0 flex-1">
        <div ref={stageRef} className="absolute inset-0" />
        {mode === 'home' && (
          <div className="absolute inset-0 overflow-hidden">
            {/* 两团极淡的渐变当装饰，不抢搜索框 */}
            <div
              aria-hidden
              className="pointer-events-none absolute left-1/2 top-[38%] h-[520px] w-[720px] -translate-x-1/2 -translate-y-1/2 rounded-full opacity-[0.18] blur-3xl"
              style={{ background: 'radial-gradient(circle, var(--color-accent) 0%, transparent 68%)' }}
            />
            <div className="flex h-full flex-col items-center justify-center pb-16">
              <div className="flex items-center gap-2.5">
                <Mark />
                <span className="text-[22px] font-medium tracking-[0.08em] text-[var(--color-text)]">浏览</span>
              </div>

              <form
                className="mt-8 w-[min(560px,78%)]"
                onSubmit={(event) => {
                  event.preventDefault()
                  void open(query)
                }}
              >
                <div className="flex h-12 items-center gap-3 rounded-full border border-[var(--color-border)] bg-[var(--color-card)] px-5 shadow-[0_1px_2px_rgba(0,0,0,0.04)] transition-colors focus-within:border-[var(--color-accent)]">
                  <input
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder="搜索或输入网址"
                    autoFocus
                    spellCheck={false}
                    className="min-w-0 flex-1 bg-transparent text-[14px] text-[var(--color-text)] outline-none placeholder:text-[var(--color-text-placeholder)]"
                  />
                  <button
                    type="submit"
                    disabled={busy || !query.trim()}
                    title="搜索"
                    className="shrink-0 text-[var(--color-text-tertiary)] transition-colors hover:text-[var(--color-accent)] disabled:opacity-40"
                  >
                    {busy ? <Loader2 size={17} className="animate-spin" /> : <Search size={17} />}
                  </button>
                </div>
              </form>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
