import { useState } from 'react'
import { ArrowRight, ChevronDown } from 'lucide-react'
import type { Note } from '../../types/api'

interface Props {
  overdue: Note[]
  /** 昨天的日期串，用来决定文案说「昨天」还是「之前」 */
  yesterday: string
  onMoveToday: (plan: Note) => void
}

/**
 * 逾期提示 —— 默认只占一行，点开才展开。
 *
 * 刻意不放底色和警告图标：它只是「之前的事没做完」，不是错误，
 * 不该比今天要做的事更抢眼。整条只留数字一个重音。
 */
export default function OverdueBar({ overdue, yesterday, onMoveToday }: Props) {
  const [open, setOpen] = useState(false)

  if (overdue.length === 0) return null

  const hasUrgent = overdue.some((p) => p.plan_priority === 'urgent')
  const onlyYesterday = overdue.every((p) => p.plan_date === yesterday)

  return (
    <div className="border-t border-[var(--color-border)] mb-1">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title="拖到上面的列表里，或展开逐条移到今天"
        className="flex items-center gap-2 w-full h-[34px] px-3 text-left hover:bg-[rgba(0,0,0,0.014)]"
      >
        <span
          className={`shrink-0 w-1.5 h-1.5 rounded-full ${
            hasUrgent ? 'bg-[var(--color-danger,#9F2F2D)]' : 'bg-[var(--color-warning)] opacity-50'
          }`}
        />
        <span className="flex-1 min-w-0 text-[11px] text-[var(--color-text-secondary)] truncate">
          {onlyYesterday ? '昨天' : '之前'}还有{' '}
          <b
            className={`font-semibold tabular-nums ${
              hasUrgent ? 'text-[var(--color-danger,#9F2F2D)]' : 'text-[var(--color-warning)]'
            }`}
          >
            {overdue.length}
          </b>{' '}
          件没做完
        </span>
        <ChevronDown
          size={12}
          className={`shrink-0 text-[var(--color-text-placeholder)] transition-transform duration-200 ${
            open ? 'rotate-180' : ''
          }`}
        />
      </button>

      <div
        className={`overflow-hidden transition-[max-height] duration-200 ${
          open ? 'max-h-60' : 'max-h-0'
        }`}
      >
        {overdue.map((plan) => (
          <div
            key={plan.id}
            className="group flex items-center gap-2 h-8 pl-[26px] pr-3 text-[11px] border-t border-[var(--color-border-light,#F0F0EE)] first:border-t-0"
          >
            <span className="shrink-0 w-10 flex items-center">
              {plan.plan_priority === 'urgent' ? (
                <span className="text-[10px] px-1 py-0.5 rounded bg-red-500/10 text-red-600">
                  急
                </span>
              ) : (
                <span className="text-[10px] text-[var(--color-text-placeholder)] tabular-nums">
                  {plan.plan_start ?? ''}
                </span>
              )}
            </span>
            <span className="flex-1 min-w-0 truncate text-[var(--color-text-secondary)]">
              {plan.title}
            </span>
            <button
              type="button"
              onClick={() => onMoveToday(plan)}
              title="移到今天的末尾"
              className="shrink-0 inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-[var(--color-accent)] opacity-[0.55] hover:opacity-100 hover:bg-[var(--color-accent-bg)] focus-visible:opacity-100"
            >
              移到今天
              <ArrowRight size={9} />
            </button>
          </div>
        ))}
      </div>
    </div>
  )
}
