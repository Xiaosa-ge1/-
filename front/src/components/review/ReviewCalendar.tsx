import { useEffect, useMemo, useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'

import { reviewApi } from '../../api/review'
import type { PlanDayStat, ReviewDayStat, ReviewOverview } from '../../types/api'

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']

/** `YYYY-MM` 加减月份，跨年交给 Date 处理 */
function shiftMonth(month: string, delta: number): string {
  const [year, mon] = month.split('-').map(Number)
  const d = new Date(year, mon - 1 + delta, 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function currentMonth(): string {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function todayStr(): string {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/**
 * 合并着色（2026-11-29 改版）。
 *
 * 原来是「复习 / 计划」两个 Tab 各看一维，用户要来回切才能知道某天到底干了多少。
 * 现在一格里算「复习篇数 + 计划完成条数」，颜色深浅就是当天的总产出。
 * 有安排但一条没动的日子仍给空心，和「那天什么都没排」区分开。
 */
function combinedHeat(review: ReviewDayStat | undefined, plan: PlanDayStat | undefined): string {
  const notes = review?.notes ?? 0
  const done = plan?.done ?? 0
  const total = notes + done

  if (total === 0) return (plan?.total ?? 0) > 0 ? 'review-heat-outline' : 'review-heat-0'
  if (total <= 2) return 'review-heat-1'
  if (total <= 4) return 'review-heat-2'
  if (total <= 6) return 'review-heat-3'
  return 'review-heat-4'
}

interface Props {
  /** 父级复习完一篇 / 记了碎片后 +1，用来刷新今天那一格 */
  refreshKey?: number
}

export default function ReviewCalendar({ refreshKey = 0 }: Props) {
  const [month, setMonth] = useState(currentMonth)
  const [data, setData] = useState<ReviewOverview | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    // 这里不置 loading：在 effect 同步体里 setState 会触发级联渲染
    // （react-hooks/set-state-in-effect）。翻月时由事件处理器先置位，
    // 数据刷新（refreshKey）则静默进行，不闪骨架。
    reviewApi
      .overview(month)
      .then((next) => {
        if (alive) setData(next)
      })
      .catch(() => {
        if (alive) setData(null)
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [month, refreshKey])

  const reviewMap = useMemo(
    () => new Map((data?.review.days ?? []).map((d) => [d.date, d])),
    [data],
  )
  const planMap = useMemo(() => new Map((data?.plan.days ?? []).map((d) => [d.date, d])), [data])

  const [year, mon] = month.split('-').map(Number)
  const startPad = new Date(year, mon - 1, 1).getDay()
  const daysInMonth = new Date(year, mon, 0).getDate()
  const cells: (number | null)[] = [
    ...Array.from({ length: startPad }, () => null),
    ...Array.from({ length: daysInMonth }, (_, i) => i + 1),
  ]
  while (cells.length % 7 !== 0) cells.push(null)

  const today = todayStr()
  const isCurrentMonth = month === today.slice(0, 7)

  /** 翻月。loading 只在首次为真：换月时保留旧格子直到新数据到，比闪骨架稳 */
  const changeMonth = (delta: number) => setMonth((m) => shiftMonth(m, delta))

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] px-4 py-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-[var(--color-text)]">月历</h2>
        <div className="flex items-center gap-1.5 text-[11px] text-[var(--color-text-tertiary)]">
          <span className="tabular-nums">
            {year} 年 {mon} 月
          </span>
          <button
            type="button"
            aria-label="上个月"
            onClick={() => changeMonth(-1)}
            className="rounded p-0.5 hover:text-[var(--color-accent)]"
          >
            <ChevronLeft size={12} />
          </button>
          <button
            type="button"
            aria-label="下个月"
            onClick={() => changeMonth(1)}
            className="rounded p-0.5 hover:text-[var(--color-accent)]"
          >
            <ChevronRight size={12} />
          </button>
        </div>
      </div>

      <div className="grid grid-cols-7 gap-1">
        {WEEKDAYS.map((day) => (
          <div key={day} className="pb-1 text-center text-[10px] text-[var(--color-text-placeholder)]">
            {day}
          </div>
        ))}
      </div>

      {loading && !data ? (
        <div className="h-[200px] animate-pulse rounded-md bg-[var(--color-bg-tertiary)]" />
      ) : (
        <div className="grid grid-cols-7 gap-1">
          {cells.map((day, index) => {
            if (day === null) return <div key={`pad-${index}`} />
            const key = `${month}-${String(day).padStart(2, '0')}`
            const future = key > today
            const reviewStat = reviewMap.get(key)
            const planStat = planMap.get(key)
            const heat = future ? 'review-heat-none' : combinedHeat(reviewStat, planStat)

            let title = `${day} 日`
            if (!future) {
              const parts = [`复习 ${reviewStat?.notes ?? 0} 篇`]
              if (planStat && planStat.total > 0) parts.push(`计划 ${planStat.done}/${planStat.total}`)
              title = `${day} 日 · ${parts.join(' · ')}`
            }

            return (
              <div
                key={key}
                title={title}
                className={`flex aspect-square items-center justify-center rounded text-[10px] tabular-nums select-none ${heat} ${
                  key === today ? 'ring-1 ring-[var(--color-accent)]' : ''
                }`}
              >
                {day}
              </div>
            )
          })}
        </div>
      )}

      <div className="mt-3 flex items-center justify-between gap-2 border-t border-[var(--color-divider)] pt-2.5 text-[10px] text-[var(--color-text-placeholder)]">
        <div className="flex items-center gap-1">
          <span>少</span>
          <span className="h-2 w-2 rounded-sm review-heat-0" />
          <span className="h-2 w-2 rounded-sm review-heat-1" />
          <span className="h-2 w-2 rounded-sm review-heat-2" />
          <span className="h-2 w-2 rounded-sm review-heat-3" />
          <span className="h-2 w-2 rounded-sm review-heat-4" />
          <span>多</span>
        </div>
        <span className="truncate">
          {!isCurrentMonth
            ? '复习 + 计划'
            : `${data?.review.total_notes ?? 0} 篇复习 · 连续 ${data?.review.streak ?? 0} 天`}
        </span>
      </div>
    </section>
  )
}
