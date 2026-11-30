import { useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'
import { ChevronDown, ChevronRight, FilePlus, Loader2, PenLine } from 'lucide-react'
import { fragmentApi } from '../../api/fragments'
import type { Note } from '../../types/api'

const DAY_MS = 24 * 60 * 60 * 1000

/** 后端给的是 ISO 字符串（`2026-11-16T08:20:00`），取前 10 位就是日期 */
function dayKey(iso: string | undefined): string {
  return (iso || '').slice(0, 10)
}

/**
 * 日期标签：今天 / 昨天 / 11 月 9 日。
 *
 * 只把「今天」「昨天」写成词，再往前一律给日期 ——
 * 「3 天前」这种相对说法在一周后回看时会算错，而日期不会。
 */
function dayLabel(key: string): string {
  if (!key) return '日期未知'
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const target = new Date(`${key}T00:00:00`)
  if (Number.isNaN(target.getTime())) return key

  const diff = Math.round((today.getTime() - target.getTime()) / DAY_MS)
  if (diff === 0) return '今天'
  if (diff === 1) return '昨天'
  const md = `${target.getMonth() + 1} 月 ${target.getDate()} 日`
  return target.getFullYear() === today.getFullYear() ? md : `${target.getFullYear()} 年 ${md}`
}

/** 本地时区的今天，YYYY-MM-DD。与 dayKey 同一格式才能对上分组键 */
function localTodayKey(): string {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

/**
 * 碎片：每天冒出来的念头，还不是笔记。
 *
 * 三条边界（都是刻意的，别在别处「顺手优化」掉）：
 * 1. **在这里能写**。之前只有 Agent 能存碎片，页面上没有入口，
 *    等于「记录」这件事只对用语音/对话的人成立。
 * 2. **按天分组、能往前翻**。原来只查今天，昨天记的那句就再也看不见了 ——
 *    用户的原话是「希望每天的碎片都被记录下来」。
 * 3. **不做「存成一篇笔记」的批量导出**。那会让同一批文字同时存在于碎片和笔记里，
 *    转正后还进向量库，之后搜到的都是重复内容。要留就一条条点「转为笔记」。
 *
 * 4.（2026-11-22）**按天折叠**：原来三十天的碎片全平铺，页面拉到看不见底。
 *    现在默认只展开今天，往前的一天都是收缩栏（显示条数，点开再看）。
 */
export default function FragmentPanel({ onChanged }: { onChanged?: () => void } = {}) {
  const [items, setItems] = useState<Note[]>([])
  const [days, setDays] = useState(30)
  const [loading, setLoading] = useState(true)
  const [text, setText] = useState('')
  const [saving, setSaving] = useState(false)
  const [promotingId, setPromotingId] = useState<string | null>(null)
  /**
   * 展开的日期集合。null = 还没动过，用默认口径（只展开今天）——
   * 不能在数据回来前就初始化，否则今天没碎片时默认集合是空集，
   * 「点开某天」的切换逻辑会分不清「没动过」和「全收起了」。
   */
  const [openDays, setOpenDays] = useState<Set<string> | null>(null)

  const toggleDay = (key: string) => {
    setOpenDays((prev) => {
      const next = new Set(prev ?? [localTodayKey()])
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  useEffect(() => {
    let alive = true
    // 不在这里置 loading：effect 同步体内 setState 会触发级联渲染。
    // 首屏由 useState(true) 兜住，展开更早的记录时由按钮先置位。
    fragmentApi
      .listRecent(days)
      .then((list) => { if (alive) setItems(list) })
      // 碎片加载失败不该影响复习主流程：这一块空着，好过整页报错
      .catch(() => { if (alive) toast.error('碎片加载失败') })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [days])

  /** 接口已按时间倒序，这里只做分组，顺序沿用（新的在前） */
  const groups = useMemo(() => {
    const map = new Map<string, Note[]>()
    for (const fragment of items) {
      const key = dayKey(fragment.created_at)
      const bucket = map.get(key)
      if (bucket) bucket.push(fragment)
      else map.set(key, [fragment])
    }
    return [...map.entries()]
  }, [items])

  const handleSave = async () => {
    const content = text.trim()
    if (!content || saving) return
    setSaving(true)
    try {
      const created = await fragmentApi.create(content)
      // 直接插到最前面：这就是「记下了」的反馈，不再弹 toast 打断
      if (created) setItems((prev) => [created, ...prev])
      setText('')
      // 通知外层（今日足迹的统计要 +1，不然同一页两处数字对不上）
      onChanged?.()
    } catch {
      toast.error('没记上，再试一次')
    } finally {
      setSaving(false)
    }
  }

  const handlePromote = (fragment: Note) => {
    setPromotingId(fragment.id)
    fragmentApi
      .promote(fragment.id)
      .then(() => {
        // 转正后它就不再是碎片了，从这一区移走；笔记列表里会出现
        setItems((prev) => prev.filter((item) => item.id !== fragment.id))
        toast.success('已存为笔记，去笔记列表可以继续补内容')
        onChanged?.()
      })
      .catch(() => toast.error('转为笔记失败，请重试'))
      .finally(() => setPromotingId(null))
  }

  return (
    <div>
      <div className="mb-3 flex items-center justify-between">
        <h2 className="font-heading text-sm font-semibold text-[var(--color-text)]">碎片</h2>
        <span className="text-xs text-[var(--color-text-tertiary)]">
          {items.length > 0 && `近 ${days} 天 ${items.length} 条`}
        </span>
      </div>

      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] p-2">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            // Enter 记下、Shift + Enter 换行：碎片是一句话，不值得为它按两次按钮
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              void handleSave()
            }
          }}
          rows={2}
          placeholder="记一句。Enter 记下，Shift + Enter 换行"
          className="w-full resize-none bg-transparent px-1.5 py-1 text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none"
        />
        <div className="flex justify-end">
          <button
            type="button"
            onClick={handleSave}
            disabled={!text.trim() || saving}
            className="flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] text-[var(--color-accent)] transition-colors hover:bg-[var(--color-accent-bg)] disabled:opacity-40"
          >
            {saving ? <Loader2 size={11} className="animate-spin" /> : <PenLine size={11} />}
            记下
          </button>
        </div>
      </div>

      {loading ? (
        <p className="mt-4 flex items-center gap-2 text-xs text-[var(--color-text-tertiary)]">
          <Loader2 size={12} className="animate-spin" />
          正在读取
        </p>
      ) : groups.length === 0 ? (
        <p className="mt-4 text-xs text-[var(--color-text-tertiary)]">近 {days} 天没有碎片。</p>
      ) : (
        <div className="mt-4 space-y-2">
          {groups.map(([key, list]) => {
            const open = (openDays ?? new Set([localTodayKey()])).has(key)
            return (
              <div key={key || 'unknown'}>
                <button
                  type="button"
                  onClick={() => toggleDay(key)}
                  className="flex w-full items-center gap-1.5 rounded-md px-1 py-1 text-left text-[11px] font-medium text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)]"
                >
                  {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                  {dayLabel(key)}
                  <span className="font-normal text-[var(--color-text-placeholder)]">{list.length} 条</span>
                </button>
                {open && (
                  <ul className="mt-1 space-y-2">
                    {list.map((fragment) => (
                      <li
                        key={fragment.id}
                        className="flex items-start gap-3 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] px-3 py-2.5"
                      >
                        <div className="min-w-0 flex-1">
                          <p className="whitespace-pre-wrap break-words text-sm text-[var(--color-text)]">
                            {fragment.content}
                          </p>
                          <p className="mt-1 text-[11px] text-[var(--color-text-placeholder)]">
                            {(fragment.created_at || '').slice(11, 16)}
                          </p>
                        </div>
                        <button
                          type="button"
                          onClick={() => handlePromote(fragment)}
                          disabled={promotingId === fragment.id}
                          className="flex shrink-0 items-center gap-1 rounded border border-[var(--color-border)] px-2 py-1 text-[11px] text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] disabled:opacity-50"
                        >
                          <FilePlus size={11} />
                          {promotingId === fragment.id ? '转换中…' : '转为笔记'}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )
          })}
        </div>
      )}

      {!loading && days < 365 && (
        <button
          type="button"
          onClick={() => {
            setLoading(true)
            setDays(365)
          }}
          className="mt-4 w-full border-t border-[var(--color-divider)] pt-3 text-left text-[11px] text-[var(--color-text-tertiary)] transition-colors hover:text-[var(--color-accent)]"
        >
          展开更早的记录（近一年）
        </button>
      )}
    </div>
  )
}
