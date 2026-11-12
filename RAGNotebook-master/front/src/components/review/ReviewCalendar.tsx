import { useEffect, useMemo, useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'

import { reviewApi } from '../../api/review'
import type { PlanDayStat, ReviewDayStat, ReviewOverview } from '../../types/api'

type Mode = 'review' | 'plan'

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

/** 复习档位：0 / 1-3 / 4-6 / 7-9 / 10+ */
function reviewHeat(stat: ReviewDayStat | undefined): string {
  if (!stat || stat.notes === 0) return 'review-heat-0'
  if (stat.notes <= 3) return 'review-heat-1'
  if (stat.notes <= 6) return 'review-heat-2'
  if (stat.notes <= 9) return 'review-heat-3'
  return 'review-heat-4'
}

/** 计划档位：没排 / 一条没动 / 不到一半 / 过半 / 全成 */
function planHeat(stat: PlanDayStat | undefined): string {
  if (!stat || stat.total === 0) return 'review-heat-0'
  if (stat.done === 0) return 'review-heat-outline'
  if (stat.done === stat.total) return 'review-heat-4'
  return stat.done / stat.total < 0.5 ? 'review-heat-1' : 'review-heat-2'
}

function pct(rate: number | null): string {
  return rate === null ? '—' : `${Math.round(rate * 100)}%`
}

interface Props {
  /** 父级复习完一篇后 +1，用来刷新今天那一格 */
  refreshKey?: number
}

export default function ReviewCalendar({ refreshKey = 0 }: Props) {
  const [month, setMonth] = useState(currentMonth)
  const [mode, setMode] = useState<Mode>('review')
  const [data, setData] = useState<ReviewOverview | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    setLoading(true)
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
  const thisMonth = today.slice(0, 7)
  const isCurrentMonth = month === thisMonth

  const metrics =
    mode === 'review'
      ? [
          { label: '本月复习', value: `${data?.review.active_days ?? 0}`, unit: '天', accent: false },
          { label: '连续复习', value: `${data?.review.streak ?? 0}`, unit: '天', accent: true },
          { label: '累计篇次', value: `${data?.review.total_notes ?? 0}`, unit: '', accent: false },
          { label: '日均', value: `${data?.review.avg_per_day ?? 0}`, unit: '篇', accent: false },
        ]
      : [
          { label: '今日完成', value: `${data?.plan.today_done ?? 0}/${data?.plan.today_total ?? 0}`, unit: '', accent: false },
          { label: '本月完成率', value: pct(data?.plan.month_rate ?? null), unit: '', accent: true },
          { label: '全部完成', value: `${data?.plan.full_days ?? 0}`, unit: '天', accent: false },
          { label: '本月计划', value: `${data?.plan.month_total ?? 0}`, unit: '条', accent: false },
        ]

  return (
    <section className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] px-5 py-4">
      <div className="flex items-center justify-between mb-4">
        <div className="flex gap-0.5 bg-[var(--color-bg-secondary)] rounded-md p-0.5">
          {(['review', 'plan'] as Mode[]).map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setMode(item)}
              className={`px-3 py-1 text-xs rounded transition-colors ${
                mode === item
                  ? 'bg-[var(--color-card)] text-[var(--color-text)] font-medium'
                  : 'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]'
              }`}
            >
              {item === 'review' ? '复习' : '计划'}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
          <span>
            {year} 年 {mon} 月
          </span>
          <button
            type="button"
            aria-label="上个月"
            onClick={() => setMonth((m) => shiftMonth(m, -1))}
            className="p-0.5 rounded hover:text-[var(--color-accent)]"
          >
            <ChevronLeft size={13} />
          </button>
          <button
            type="button"
            aria-label="下个月"
            onClick={() => setMonth((m) => shiftMonth(m, 1))}
            className="p-0.5 rounded hover:text-[var(--color-accent)]"
          >
            <ChevronRight size={13} />
          </button>
        </div>
      </div>

      <div className="grid grid-cols-4 mb-4">
        {metrics.map((item, index) => (
          <div
            key={item.label}
            className={index === 0 ? 'pr-3' : 'pl-3 border-l border-[var(--color-divider)] pr-3 last:pr-0'}
          >
            <p className="text-[11px] text-[var(--color-text-tertiary)] mb-0.5">{item.label}</p>
            <p
              className={`text-xl font-medium leading-tight ${
                item.accent ? 'text-[var(--color-accent)]' : 'text-[var(--color-text)]'
              }`}
            >
              {item.value}
              {item.unit && (
                <span className="text-[11px] font-normal text-[var(--color-text-tertiary)] ml-0.5">
                  {item.unit}
                </span>
              )}
            </p>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-7 gap-1.5 mb-1.5">
        {WEEKDAYS.map((day) => (
          <div key={day} className="text-[11px] text-center text-[var(--color-text-placeholder)]">
            {day}
          </div>
        ))}
      </div>

      {loading && !data ? (
        <div className="h-[200px] rounded-md bg-[var(--color-bg-tertiary)] animate-pulse" />
      ) : (
        <div className="grid grid-cols-7 gap-1.5">
          {cells.map((day, index) => {
            if (day === null) return <div key={`pad-${index}`} />
            const key = `${month}-${String(day).padStart(2, '0')}`
            const future = key > today
            const heat = future
              ? 'review-heat-none'
              : mode === 'review'
                ? reviewHeat(reviewMap.get(key))
                : planHeat(planMap.get(key))

            let title = `${day} 日`
            if (!future) {
              if (mode === 'review') {
                const stat = reviewMap.get(key)
                title = stat ? `${day} 日 · 复习 ${stat.notes} 篇` : `${day} 日 · 没复习`
              } else {
                const stat = planMap.get(key)
                title = stat ? `${day} 日 · 完成 ${stat.done}/${stat.total}` : `${day} 日 · 没排计划`
              }
            }

            return (
              <div
                key={key}
                title={title}
                className={`h-8 rounded-md flex items-center justify-center text-xs select-none ${heat} ${
                  key === today ? 'ring-1 ring-[var(--color-accent)]' : ''
                }`}
              >
                {day}
              </div>
            )
          })}
        </div>
      )}

      <div className="flex items-center justify-between mt-3 text-[11px] text-[var(--color-text-placeholder)]">
        {mode === 'review' ? (
          <div className="flex items-center gap-1.5">
            <span>少</span>
            <span className="w-5 h-2.5 rounded-sm review-heat-0" />
            <span className="w-5 h-2.5 rounded-sm review-heat-1" />
            <span className="w-5 h-2.5 rounded-sm review-heat-2" />
            <span className="w-5 h-2.5 rounded-sm review-heat-3" />
            <span>多</span>
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <span className="flex items-center gap-1">
              <span className="w-3 h-3 rounded-sm review-heat-0" />
              没排
            </span>
            <span className="flex items-center gap-1">
              <span className="w-3 h-3 rounded-sm review-heat-outline" />
              未动
            </span>
            <span className="flex items-center gap-1">
              <span className="w-3 h-3 rounded-sm review-heat-1" />
              部分
            </span>
            <span className="flex items-center gap-1">
              <span className="w-3 h-3 rounded-sm review-heat-2" />
              过半
            </span>
            <span className="flex items-center gap-1">
              <span className="w-3 h-3 rounded-sm review-heat-4" />
              全成
            </span>
          </div>
        )}

        <span>
          {isCurrentMonth && mode === 'plan'
            ? '拖到明天的计划计入当天未完成'
            : data?.since
              ? `从 ${data.since} 开始记录`
              : '还没有复习记录'}
        </span>
      </div>
    </section>
  )
}
