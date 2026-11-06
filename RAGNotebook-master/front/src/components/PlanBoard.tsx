import { useEffect, useMemo, useState } from 'react'
import { Check, Plus, Trash2 } from 'lucide-react'
import { planApi } from '../api/plan'
import type { Note } from '../types/api'

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']

function toDateStr(d: Date): string {
  const m = `${d.getMonth() + 1}`.padStart(2, '0')
  const day = `${d.getDate()}`.padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

function addDays(base: Date, days: number): Date {
  const d = new Date(base)
  d.setDate(d.getDate() + days)
  return d
}

/** 日期标题：今天 / 明天 / 昨天 / 2026-11-09 周日 */
function dayLabel(dateStr: string, today: string, tomorrow: string, yesterday: string): string {
  if (dateStr === today) return '今天'
  if (dateStr === tomorrow) return '明天'
  if (dateStr === yesterday) return '昨天'
  const d = new Date(`${dateStr}T00:00:00`)
  if (Number.isNaN(d.getTime())) return dateStr
  return `${dateStr} 周${WEEKDAYS[d.getDay()]}`
}

/**
 * 计划面板 —— 只做计划本身：快速添加、按天分组、勾完成、删除。
 *
 * 刻意不放搜索、分类、关联笔记、置顶这些笔记侧的东西：
 * 计划的生命周期是「当天」，笔记是长期资产，混在一起只会互相干扰。
 */
export default function PlanBoard() {
  const [plans, setPlans] = useState<Note[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const today = useMemo(() => toDateStr(new Date()), [])
  const tomorrow = useMemo(() => toDateStr(addDays(new Date(), 1)), [])
  const yesterday = useMemo(() => toDateStr(addDays(new Date(), -1)), [])

  const [title, setTitle] = useState('')
  const [planDate, setPlanDate] = useState(today)
  // 开始时间可选。留空表示「当天要做，但没定几点」—— 比瞎填一个 09:00 诚实。
  const [planTime, setPlanTime] = useState('')
  const [adding, setAdding] = useState(false)

  // 首次加载：直接在 effect 里发请求，setState 只发生在 then/catch 回调里。
  // （在 effect 里同步 setState 会命中 react-hooks/set-state-in-effect，
  //   也会在卸载后继续 setState —— cancelled 标记两件事一起解决。）
  useEffect(() => {
    let cancelled = false

    planApi
      .list()
      .then((list) => {
        if (cancelled) return
        setPlans(list)
        setError('')
      })
      .catch(() => {
        if (cancelled) return
        setError('计划加载失败，请稍后重试')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [])

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault()
    const text = title.trim()
    if (!text || adding) return

    setAdding(true)
    try {
      const created = await planApi.create({
        title: text,
        plan_date: planDate,
        start: planTime || undefined,
      })
      if (created) {
        // 后端按 plan_date + plan_done + created_at 排序，这里直接重排一次
        setPlans((prev) =>
          [...prev, created].sort((a, b) => {
            const byDate = (a.plan_date ?? '').localeCompare(b.plan_date ?? '')
            if (byDate !== 0) return byDate
            // 没定时间的排当天最后（'99:99' 比任何真实时刻都大）
            return (a.plan_start ?? '99:99').localeCompare(b.plan_start ?? '99:99')
          }),
        )
      }
      setTitle('')
      setError('')
    } catch {
      setError('创建失败，请重试')
    } finally {
      setAdding(false)
    }
  }

  const toggleDone = async (plan: Note) => {
    const next = !plan.plan_done
    // 先动 UI：勾选要立刻有反馈，失败了再回滚
    setPlans((prev) => prev.map((p) => (p.id === plan.id ? { ...p, plan_done: next } : p)))
    try {
      await planApi.update(plan.id, { plan_done: next })
    } catch {
      setPlans((prev) =>
        prev.map((p) => (p.id === plan.id ? { ...p, plan_done: !next } : p)),
      )
      setError('更新失败，请重试')
    }
  }

  const remove = async (plan: Note) => {
    const snapshot = plans
    setPlans((prev) => prev.filter((p) => p.id !== plan.id))
    try {
      await planApi.delete(plan.id)
    } catch {
      setPlans(snapshot)
      setError('删除失败，请重试')
    }
  }

  // 今天 → 未来（近到远）→ 过去（近到远）。过去的日子沉到底部，不占视线。
  const groups = useMemo(() => {
    const map = new Map<string, Note[]>()
    for (const plan of plans) {
      const key = plan.plan_date ?? '未定日期'
      const bucket = map.get(key)
      if (bucket) bucket.push(plan)
      else map.set(key, [plan])
    }
    const rank = (d: string) => (d === today ? 0 : d > today ? 1 : 2)
    return [...map.entries()].sort(([a], [b]) => {
      const ra = rank(a)
      const rb = rank(b)
      if (ra !== rb) return ra - rb
      // 未来升序、过去降序（越近的越靠前）
      return ra === 2 ? b.localeCompare(a) : a.localeCompare(b)
    })
  }, [plans, today])

  const totalDone = plans.filter((p) => p.plan_done).length

  return (
    <div>
      <form onSubmit={handleAdd} className="flex gap-2 mb-2">
        <input
          type="text"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="今天要做什么？回车即添加"
          className="flex-1 px-4 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]"
        />
        <input
          type="date"
          value={planDate}
          onChange={(e) => setPlanDate(e.target.value || today)}
          className="px-3 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] text-sm text-[var(--color-text)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]"
        />
        <input
          type="time"
          value={planTime}
          onChange={(e) => setPlanTime(e.target.value)}
          title="开始时间（可选）"
          className="px-3 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] text-sm text-[var(--color-text)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)] shrink-0"
        />
        <button
          type="submit"
          disabled={!title.trim() || adding}
          className="flex items-center gap-1.5 px-4 py-2 rounded-md bg-[var(--color-accent)] text-white text-sm hover:bg-blue-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed shrink-0"
        >
          <Plus size={16} />
          添加
        </button>
      </form>

      <div className="flex items-center justify-between mb-6 min-h-[20px]">
        <p className="text-xs text-[var(--color-text-placeholder)]">
          {plans.length > 0 && `共 ${plans.length} 条，已完成 ${totalDone} 条`}
        </p>
        {error && <p className="text-xs text-[var(--color-danger,#ef4444)]">{error}</p>}
      </div>

      {loading ? (
        <p className="text-sm text-[var(--color-text-secondary)]">加载中…</p>
      ) : plans.length === 0 ? (
        <div className="py-16 text-center">
          <p className="text-sm text-[var(--color-text-secondary)]">还没有计划</p>
          <p className="text-xs text-[var(--color-text-placeholder)] mt-2">
            在上面写一句「今天要做什么」，选定日期后回车即可
          </p>
        </div>
      ) : (
        groups.map(([day, items]) => {
          const done = items.filter((p) => p.plan_done).length
          const isPast = day !== '未定日期' && day < today
          return (
            <section key={day} className="mb-6">
              <div className="flex items-center gap-2 mb-2">
                <h2
                  className={`text-xs font-medium ${
                    day === today
                      ? 'text-[var(--color-accent)]'
                      : isPast
                        ? 'text-[var(--color-text-placeholder)]'
                        : 'text-[var(--color-text-secondary)]'
                  }`}
                >
                  {dayLabel(day, today, tomorrow, yesterday)}
                </h2>
                <span className="text-[10px] text-[var(--color-text-placeholder)]">
                  {done}/{items.length}
                </span>
                {day === today && (
                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-accent-bg)] text-[var(--color-accent)]">
                    今天
                  </span>
                )}
              </div>

              <ul className="space-y-1">
                {items.map((plan) => (
                  <li
                    key={plan.id}
                    className="group flex items-center gap-3 px-3 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)]"
                  >
                    <button
                      type="button"
                      onClick={() => void toggleDone(plan)}
                      aria-label={plan.plan_done ? '标记为未完成' : '标记为完成'}
                      className={`flex items-center justify-center w-4 h-4 rounded border shrink-0 transition-colors ${
                        plan.plan_done
                          ? 'bg-[var(--color-accent)] border-[var(--color-accent)] text-white'
                          : 'border-[var(--color-border)] hover:border-[var(--color-accent)]'
                      }`}
                    >
                      {plan.plan_done && <Check size={11} />}
                    </button>

                    {plan.plan_start && (
                      <span
                        className={`text-[11px] tabular-nums shrink-0 ${
                          plan.plan_done
                            ? 'text-[var(--color-text-placeholder)] line-through'
                            : 'text-[var(--color-text-secondary)]'
                        }`}
                      >
                        {plan.plan_start}
                        {plan.plan_end ? `-${plan.plan_end}` : ''}
                      </span>
                    )}

                    {plan.plan_priority === 'urgent' && (
                      <span
                        title="紧急"
                        className="text-[10px] px-1 py-0.5 rounded bg-red-500/10 text-red-600 shrink-0"
                      >
                        急
                      </span>
                    )}

                    <span
                      className={`flex-1 text-sm truncate ${
                        plan.plan_done
                          ? 'line-through text-[var(--color-text-placeholder)]'
                          : 'text-[var(--color-text)]'
                      }`}
                      title={plan.title}
                    >
                      {plan.title}
                    </span>

                    <button
                      type="button"
                      onClick={() => void remove(plan)}
                      aria-label="删除计划"
                      className="opacity-0 group-hover:opacity-100 text-[var(--color-text-placeholder)] hover:text-[var(--color-danger,#ef4444)] transition-opacity"
                    >
                      <Trash2 size={14} />
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )
        })
      )}
    </div>
  )
}
