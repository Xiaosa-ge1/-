import { useEffect } from 'react'
import { Check, ChevronRight, Trash2, X } from 'lucide-react'
import type { Note } from '../../types/api'

interface Props {
  open: boolean
  plans: Note[]
  loading: boolean
  busyId: string | null
  onClose: () => void
  onToggleDone: (plan: Note) => void
  onDelete: (plan: Note) => void
  onMoveToday: (plan: Note) => void
}

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']

/** 2026-11-09 → 11 月 9 日 周一 */
function formatDay(dateStr: string): string {
  const d = new Date(`${dateStr}T00:00:00`)
  if (Number.isNaN(d.getTime())) return dateStr
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 周${WEEKDAYS[d.getDay()]}`
}

/** 距今天的天数，用来把「离现在最近」的日期排在前面（过去和未来都算） */
function distanceFromToday(dateStr: string): number {
  const target = new Date(`${dateStr}T00:00:00`).getTime()
  if (Number.isNaN(target)) return Number.MAX_SAFE_INTEGER
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return Math.abs(Math.round((target - today.getTime()) / 86400000))
}

/**
 * 「其他时间」抽屉（2026-11-16）。
 *
 * 计划页只保留昨天 / 今天 / 明天三天。窗口之外的不是没用了，是不该占着
 * 每天的视线 —— 它们进这里：按离今天由近到远分组，组内未完成在前，
 * 可以勾掉、可以挪回今天、可以删掉。
 *
 * 刻意不做拖拽：这里已经不在时间轴上，「挪到具体某条之后」没有意义。
 */
export default function PlanArchiveDrawer({
  open,
  plans,
  loading,
  busyId,
  onClose,
  onToggleDone,
  onDelete,
  onMoveToday,
}: Props) {
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose])

  if (!open) return null

  const groups = new Map<string, Note[]>()
  for (const plan of plans) {
    const key = plan.plan_date ?? '未定日期'
    const bucket = groups.get(key)
    if (bucket) bucket.push(plan)
    else groups.set(key, [plan])
  }
  const days = [...groups.keys()].sort((a, b) => {
    if (a === '未定日期') return 1
    if (b === '未定日期') return -1
    return distanceFromToday(a) - distanceFromToday(b)
  })

  return (
    <div className="fixed inset-0 z-40 flex justify-end">
      <div className="absolute inset-0 bg-black/20" onClick={onClose} />
      <aside className="relative h-full w-full max-w-[420px] bg-[var(--color-card)] border-l border-[var(--color-border)] flex flex-col">
        <header className="flex items-center justify-between px-5 h-14 border-b border-[var(--color-border)] shrink-0">
          <div>
            <h2 className="text-sm font-medium text-[var(--color-text)]">其他时间的计划</h2>
            <p className="text-[11px] text-[var(--color-text-tertiary)] mt-0.5">
              {plans.length > 0 ? `共 ${plans.length} 条` : '没有更早或更远的计划'}
            </p>
          </div>
          <button
            onClick={onClose}
            title="关闭"
            className="flex items-center justify-center w-8 h-8 rounded-md text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)] transition-colors"
          >
            <X size={16} />
          </button>
        </header>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {loading ? (
            <p className="text-xs text-[var(--color-text-secondary)]">加载中…</p>
          ) : plans.length === 0 ? (
            <p className="text-xs text-[var(--color-text-tertiary)]">这里还是空的。</p>
          ) : (
            days.map((day) => {
              const items = [...(groups.get(day) ?? [])].sort((a, b) => {
                if (a.plan_done !== b.plan_done) return a.plan_done ? 1 : -1
                return (a.plan_start ?? '').localeCompare(b.plan_start ?? '')
              })
              return (
                <section key={day} className="mb-5 last:mb-0">
                  <p className="text-[11px] text-[var(--color-text-placeholder)] mb-2">
                    {day === '未定日期' ? day : formatDay(day)} · {items.filter((i) => i.plan_done).length}/{items.length}
                  </p>
                  <ul className="space-y-1">
                    {items.map((plan) => (
                      <li
                        key={plan.id}
                        className="group flex items-center gap-2 rounded-md px-2 py-1.5 hover:bg-[var(--color-bg-secondary)]"
                      >
                        <button
                          onClick={() => onToggleDone(plan)}
                          title={plan.plan_done ? '取消完成' : '标记完成'}
                          className={`flex items-center justify-center w-4 h-4 shrink-0 rounded border transition-colors ${
                            plan.plan_done
                              ? 'bg-[var(--color-accent)] border-[var(--color-accent)] text-white'
                              : 'border-[var(--color-border)] hover:border-[var(--color-text-tertiary)]'
                          }`}
                        >
                          {plan.plan_done && <Check size={11} />}
                        </button>
                        <span
                          className={`flex-1 min-w-0 truncate text-xs ${
                            plan.plan_done
                              ? 'text-[var(--color-text-placeholder)] line-through'
                              : 'text-[var(--color-text)]'
                          }`}
                        >
                          {plan.title}
                        </span>
                        {!plan.plan_done && (
                          <button
                            onClick={() => onMoveToday(plan)}
                            disabled={busyId === plan.id}
                            title="移到今天"
                            className="flex items-center gap-0.5 text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)] disabled:opacity-40 shrink-0"
                          >
                            移到今天
                            <ChevronRight size={11} />
                          </button>
                        )}
                        <button
                          onClick={() => onDelete(plan)}
                          title="删除"
                          className="shrink-0 text-[var(--color-text-placeholder)] hover:text-[var(--color-danger,#ef4444)] opacity-0 group-hover:opacity-100 transition-opacity"
                        >
                          <Trash2 size={13} />
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              )
            })
          )}
        </div>
      </aside>
    </div>
  )
}
