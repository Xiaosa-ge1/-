import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  CheckCircle2,
  FileText,
  GraduationCap,
  PenLine,
  RefreshCw,
  Settings2,
  X,
} from 'lucide-react'

import { reviewApi } from '../../api/review'
import type { DailySummary, FootprintData, FootprintItem } from '../../types/api'

/**
 * 今日足迹（2026-11-23）。
 *
 * 一块组件两种形态，**不复制两套 UI**：
 * - `inline`：每日回顾页内嵌，替换原来的「今日小结 + 我的想法」两块；
 * - `panel`：AI 对话页点圆入口弹出的右抽屉。
 *
 * 三条刻意的边界：
 * 1. **足迹是事实，不调模型**。笔记/碎片/计划/复习都是查库得到的；
 *    那一句 AI 小结单独拉、单独失败 —— 模型超时不能让整页空白。
 * 2. **「写想法」是个按钮，不是常驻大框**。用户原话：想写了就写，
 *    不要那种显式的大框。没内容时只有一行灰按钮，点开才是输入框。
 * 3. **改过的旧笔记不进时间线**，只在统计里给数字 —— 改个错字占一行是噪音。
 */
export default function Footprint({
  variant = 'inline',
  onClose,
  refreshKey = 0,
}: {
  variant?: 'inline' | 'panel'
  onClose?: () => void
  /** 外部数据变化时自增，用来重拉足迹（复习页标记完复习后要立刻看到） */
  refreshKey?: number
}) {
  const navigate = useNavigate()
  const [data, setData] = useState<FootprintData | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')

  const [summary, setSummary] = useState<DailySummary | null>(null)
  const [summaryLoading, setSummaryLoading] = useState(true)

  // 「我的想法」：默认收起，点按钮才出现输入框
  const [note, setNote] = useState('')
  const [savedNote, setSavedNote] = useState('')
  const [composing, setComposing] = useState(false)
  const [savingNote, setSavingNote] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  // 足迹单独一个 effect：`refreshKey` 变了（标记完一篇复习）只重拉流水，
  // 不能连带重拉「我的想法」—— 那会把用户正在编辑的输入框覆盖掉。
  useEffect(() => {
    let alive = true
    reviewApi
      .getFootprint()
      .then((result) => { if (alive) setData(result) })
      .catch(() => { if (alive) setLoadError('足迹没加载出来，稍后再看一次。') })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [refreshKey])

  // 想法与 AI 一句话只在挂载时取一次（小结走当天缓存，不重复计费）
  useEffect(() => {
    let alive = true
    reviewApi
      .getDayNote()
      .then((payload) => {
        if (!alive) return
        setNote(payload.content)
        setSavedNote(payload.content)
      })
      .catch(() => { /* 想法读不到不影响足迹 */ })

    reviewApi
      .getDaySummary()
      .then((result) => { if (alive) setSummary(result) })
      .catch(() => { if (alive) setSummary(null) })
      .finally(() => { if (alive) setSummaryLoading(false) })

    return () => { alive = false }
  }, [])

  useEffect(() => {
    if (composing) textareaRef.current?.focus()
  }, [composing])

  const regenerate = useCallback(async () => {
    setSummaryLoading(true)
    try {
      setSummary(await reviewApi.getDaySummary(undefined, true))
    } catch {
      setSummary(null)
    } finally {
      setSummaryLoading(false)
    }
  }, [])

  const saveNote = useCallback(async () => {
    if (note.trim() === savedNote.trim()) {
      setComposing(false)
      return
    }
    setSavingNote(true)
    try {
      const payload = await reviewApi.saveDayNote(note)
      setSavedNote(payload.content)
      setNote(payload.content)
      setComposing(false)
    } catch {
      /* 保存失败不清空：用户刚打的字丢了比提示更糟 */
    } finally {
      setSavingNote(false)
    }
  }, [note, savedNote])

  const counts = data?.counts
  const timeline = data?.timeline ?? []
  const empty = !loading && timeline.length === 0

  const dateLabel = (() => {
    if (!data?.date) return '今天'
    const today = new Date()
    const iso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
    if (data.date === iso) return '今天'
    const [, m, d] = data.date.split('-')
    return `${Number(m)} 月 ${Number(d)} 日`
  })()

  const openNote = (item: FootprintItem) => {
    if (!item.note_id) return
    onClose?.()
    navigate(`/notes/${item.note_id}`)
  }

  return (
    <section
      className={
        variant === 'panel'
          ? 'flex h-full flex-col overflow-y-auto px-5 py-5'
          : 'bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] px-5 py-4'
      }
    >
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-baseline gap-2">
          <h2 className="font-heading text-sm font-semibold text-[var(--color-text)]">今日足迹</h2>
          <span className="text-[11px] text-[var(--color-text-tertiary)]">{dateLabel}</span>
        </div>
        {variant === 'panel' && (
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)]"
            title="关闭"
          >
            <X size={15} />
          </button>
        )}
      </div>

      {loading ? (
        <div className="space-y-2 py-2">
          <div className="h-3 w-1/2 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
          <div className="h-3 w-4/5 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
          <div className="h-3 w-2/3 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
        </div>
      ) : loadError ? (
        <p className="py-2 text-xs text-[var(--color-text-tertiary)]">{loadError}</p>
      ) : (
        <>
          {/* ── 统计：拆成「产出 / 完成」两组 ──
              原来四格平铺，读不出「写了多少」和「做完多少」的区别；
              分组之后右列窄一点也站得住。 */}
          <div className="mt-1 space-y-3">
            <div>
              <p className="mb-1.5 text-[10px] tracking-wide text-[var(--color-text-placeholder)]">产出</p>
              <div className="grid grid-cols-2 gap-1.5">
                <Stat value={counts?.notes ?? 0} label="篇笔记" extra={counts?.notes_edited ? `改过 ${counts.notes_edited}` : ''} />
                <Stat value={counts?.fragments ?? 0} label="条碎片" />
              </div>
            </div>
            <div className="border-t border-[var(--color-divider)] pt-3">
              <p className="mb-1.5 text-[10px] tracking-wide text-[var(--color-text-placeholder)]">完成</p>
              <div className="grid grid-cols-2 gap-1.5">
                <Stat value={counts?.plans_done ?? 0} label={`/ ${counts?.plans ?? 0} 计划`} />
                <Stat value={counts?.reviews ?? 0} label="篇复习" />
              </div>
            </div>
          </div>

          {/* ── AI 一句话：单独失败、单独重试 ── */}
          <div className="mt-3 rounded-md border border-[var(--color-border)] px-3 py-2.5">
            <div className="mb-1 flex items-center justify-between">
              <span className="text-[10px] tracking-wide text-[var(--color-text-placeholder)]">一句话</span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void regenerate()}
                  disabled={summaryLoading}
                  className="flex items-center gap-1 text-[11px] text-[var(--color-text-tertiary)] transition-colors hover:text-[var(--color-accent)] disabled:opacity-40"
                >
                  <RefreshCw size={10} />
                  重新生成
                </button>
                <button
                  type="button"
                  onClick={() => { onClose?.(); navigate('/settings#summary-prompt') }}
                  className="flex items-center gap-1 text-[11px] text-[var(--color-text-tertiary)] transition-colors hover:text-[var(--color-accent)]"
                  title="改提示词：决定这一句话怎么写"
                >
                  <Settings2 size={10} />
                  调整写法
                </button>
              </div>
            </div>
            {summaryLoading ? (
              <p className="text-[11px] text-[var(--color-text-placeholder)]">正在写…</p>
            ) : (
              <p className="text-[12px] leading-6 text-[var(--color-text-secondary)]">
                {summary?.summary || summary?.message || '今天还没有可写的。'}
              </p>
            )}
          </div>

          {/* ── 时间线 ── */}
          {empty ? (
            <p className="mt-4 text-xs text-[var(--color-text-tertiary)]">
              今天还没有记录。写篇笔记、记句碎片，这里就会长出来。
            </p>
          ) : (
            <ul className="mt-4 space-y-2.5">
              {timeline.map((item, index) => (
                <li key={`${item.kind}-${index}`} className="flex items-start gap-2.5 text-[12px]">
                  <span className="w-9 shrink-0 pt-0.5 text-right text-[11px] tabular-nums text-[var(--color-text-placeholder)]">
                    {item.at || '—'}
                  </span>
                  <span className="mt-0.5 shrink-0 text-[var(--color-text-tertiary)]">
                    {item.kind === 'note' && <FileText size={13} />}
                    {item.kind === 'fragment' && <PenLine size={13} />}
                    {item.kind === 'plan' && <CheckCircle2 size={13} />}
                    {item.kind === 'review' && <GraduationCap size={13} />}
                  </span>
                  {item.kind === 'note' ? (
                    <button
                      type="button"
                      onClick={() => openNote(item)}
                      className="min-w-0 flex-1 text-left text-[var(--color-text)] transition-colors hover:text-[var(--color-accent)]"
                    >
                      写了《{item.title}》
                    </button>
                  ) : item.kind === 'fragment' ? (
                    <span className="min-w-0 flex-1 text-[var(--color-text-secondary)]">{item.text}</span>
                  ) : item.kind === 'plan' ? (
                    <span className="min-w-0 flex-1 text-[var(--color-text-secondary)]">完成：{item.title}</span>
                  ) : (
                    <span className="min-w-0 flex-1 text-[var(--color-text-secondary)]">
                      复习《{item.title}》
                      {item.question_count ? <span className="text-[var(--color-text-tertiary)]"> · {item.question_count} 题</span> : null}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}

          {/* ── 我的想法：按钮 → 输入框，不用常驻大框 ── */}
          <div className="mt-4 border-t border-[var(--color-divider)] pt-3">
            {composing ? (
              <>
                <textarea
                  ref={textareaRef}
                  value={note}
                  onChange={(event) => setNote(event.target.value)}
                  onBlur={() => void saveNote()}
                  onKeyDown={(event) => {
                    if (event.key === 'Escape') {
                      setNote(savedNote)
                      setComposing(false)
                    }
                    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
                      event.preventDefault()
                      void saveNote()
                    }
                  }}
                  rows={3}
                  maxLength={2000}
                  placeholder="今天为什么没做完，思路要不要改…"
                  className="w-full resize-y rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-3 py-2 text-[12px] leading-6 text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:border-[var(--color-accent)] focus:outline-none"
                />
                <div className="mt-1.5 flex items-center justify-between">
                  <span className="text-[11px] text-[var(--color-text-tertiary)]">
                    {savingNote ? '保存中…' : '失焦保存 · Ctrl/⌘+Enter 保存'}
                  </span>
                  <button
                    type="button"
                    // 阻止 blur 抢先保存，再由这里显式保存并收起 —— 否则「保存中」
                    // 和「收起把文本还原成旧值」会打架，失败时用户刚打的字还会消失
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => void saveNote()}
                    className="text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]"
                  >
                    收起
                  </button>
                </div>
              </>
            ) : savedNote.trim() ? (
              <button
                type="button"
                onClick={() => setComposing(true)}
                className="group flex w-full items-start gap-2 text-left"
                title="编辑想法"
              >
                <span className="mt-1 h-full w-0.5 shrink-0 self-stretch rounded bg-[var(--color-border)]" />
                <span className="min-w-0 flex-1 whitespace-pre-wrap text-[12px] leading-6 text-[var(--color-text-secondary)]">
                  {savedNote}
                </span>
                <PenLine size={12} className="mt-1.5 shrink-0 text-[var(--color-text-placeholder)] group-hover:text-[var(--color-accent)]" />
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setComposing(true)}
                className="flex items-center gap-1.5 rounded-md px-1.5 py-1 text-[11.5px] text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text-secondary)]"
              >
                <PenLine size={12} />
                写想法
              </button>
            )}
          </div>
        </>
      )}
    </section>
  )
}

function Stat({ value, label, extra }: { value: number; label: string; extra?: string }) {
  return (
    <div className="min-w-0 rounded bg-[var(--color-bg-secondary)] px-2.5 py-1.5">
      <p className="text-[17px] font-semibold leading-tight tabular-nums text-[var(--color-text)]">{value}</p>
      <p className="mt-0.5 truncate text-[10px] tracking-wide text-[var(--color-text-tertiary)]">
        {label}
        {extra && <span className="ml-1 text-[var(--color-text-placeholder)]">{extra}</span>}
      </p>
    </div>
  )
}
