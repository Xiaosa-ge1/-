import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { Check, GripVertical, SlidersHorizontal, Trash2 } from 'lucide-react'
import type { Note } from '../../types/api'
import type { PlanUpdatePayload } from '../../api/plan'

/** 没设时长时排程按多少分钟算，和后端 DEFAULT_PLAN_DURATION 保持一致 */
const DEFAULT_DURATION = 30

interface Props {
  plan: Note
  open: boolean
  busy: boolean
  onToggleDone: (plan: Note) => void
  onDelete: (plan: Note) => void
  onUpdate: (id: string, patch: PlanUpdatePayload) => void
  onTogglePanel: (id: string) => void
}

/**
 * 一行计划。拖动只从左侧把手发起 —— 整行可拖会吃掉标题点击和勾选。
 *
 * 时间只显示「开始–结束」，结束时刻是后端按 start + duration 算出来的，
 * 没有独立的「结束时间」输入项：两个都填，改了其中一个另一个就变成错的。
 */
export default function PlanRow({
  plan,
  open,
  busy,
  onToggleDone,
  onDelete,
  onUpdate,
  onTogglePanel,
}: Props) {
  const navigate = useNavigate()
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: plan.id,
  })

  const [start, setStart] = useState(plan.plan_start ?? '')
  const [duration, setDuration] = useState(String(plan.plan_duration ?? ''))
  const [breakMin, setBreakMin] = useState(String(plan.plan_break ?? 0))

  // 服务端返回的新值要能覆盖草稿（拖动排程后开始时刻会变）
  useEffect(() => {
    setStart(plan.plan_start ?? '')
    setDuration(String(plan.plan_duration ?? ''))
    setBreakMin(String(plan.plan_break ?? 0))
  }, [plan.plan_start, plan.plan_duration, plan.plan_break])

  /** 失焦才提交：输入 12 分钟的中间态是 1，逐字提交会打出两次无意义的请求 */
  const commit = () => {
    const patch: PlanUpdatePayload = {}
    const nextStart = start.trim()

    if (nextStart !== (plan.plan_start ?? '')) patch.start = nextStart

    const nextDuration = Number(duration)
    const currentDuration = plan.plan_duration ?? 0
    if ((Number.isFinite(nextDuration) ? nextDuration : 0) !== currentDuration) {
      // 0 表示清空，不是「零分钟」
      patch.duration = nextDuration > 0 ? nextDuration : 0
    }

    const nextBreak = Number(breakMin) || 0
    if (nextBreak !== (plan.plan_break ?? 0)) patch.break_min = nextBreak

    if (Object.keys(patch).length > 0) onUpdate(plan.id, patch)
  }

  const timeText = plan.plan_start
    ? `${plan.plan_start}${plan.plan_end ? `–${plan.plan_end}` : ''}`
    : '未定时间'

  return (
    <li
      ref={setNodeRef}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      className={`group rounded-md border bg-[var(--color-card)] ${
        isDragging
          ? 'opacity-40 border-[var(--color-accent)] border-dashed'
          : 'border-[var(--color-border)]'
      }`}
    >
      <div className="flex items-center gap-3 px-3 py-2 min-h-[44px]">
        <button
          type="button"
          {...attributes}
          {...listeners}
          aria-label="拖动调整日期和时段"
          title="拖动调整日期和时段"
          className="shrink-0 -ml-1 p-0.5 rounded text-[var(--color-text-placeholder)] opacity-40 group-hover:opacity-100 hover:text-[var(--color-text-secondary)] cursor-grab active:cursor-grabbing touch-none"
        >
          <GripVertical size={13} />
        </button>

        <button
          type="button"
          onClick={() => onToggleDone(plan)}
          aria-label={plan.plan_done ? '标记为未完成' : '标记为完成'}
          className={`flex items-center justify-center w-4 h-4 rounded border shrink-0 transition-colors ${
            plan.plan_done
              ? 'bg-[var(--color-accent)] border-[var(--color-accent)] text-white'
              : 'border-[var(--color-border)] hover:border-[var(--color-accent)]'
          }`}
        >
          {plan.plan_done && <Check size={11} />}
        </button>

        <span
          className={`text-[11px] tabular-nums shrink-0 ${
            plan.plan_start
              ? plan.plan_done
                ? 'text-[var(--color-text-placeholder)] line-through'
                : 'text-[var(--color-text-secondary)]'
              : 'text-[var(--color-text-placeholder)] italic'
          }`}
        >
          {timeText}
        </span>

        {plan.plan_priority === 'urgent' && (
          <span
            title="紧急"
            className="text-[10px] px-1 py-0.5 rounded bg-red-500/10 text-red-600 shrink-0"
          >
            急
          </span>
        )}

        {plan.plan_deferred_from && (
          <span
            title={`原定 ${plan.plan_deferred_from}`}
            className="text-[10px] px-1 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-placeholder)] shrink-0"
          >
            ← 顺延
          </span>
        )}

        <button
          type="button"
          onClick={() => navigate(`/notes/${plan.id}?from=/plan`)}
          className={`flex-1 min-w-0 text-left text-sm truncate hover:underline decoration-dotted underline-offset-2 ${
            plan.plan_done
              ? 'line-through text-[var(--color-text-placeholder)]'
              : 'text-[var(--color-text)]'
          }`}
          title={`${plan.title}（点击编辑正文）`}
        >
          {plan.title}
        </button>

        {busy && (
          <span className="text-[10px] text-[var(--color-text-placeholder)] shrink-0">排程中</span>
        )}

        <div className="flex items-center gap-0.5 shrink-0">
          <button
            type="button"
            onClick={() => onTogglePanel(plan.id)}
            aria-label="调整时段与时长"
            title="调整时段与时长"
            className={`flex items-center justify-center w-6 h-6 rounded transition-opacity ${
              open
                ? 'opacity-100 text-[var(--color-accent)] bg-[var(--color-accent-bg)]'
                : 'opacity-0 group-hover:opacity-100 text-[var(--color-text-placeholder)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text-secondary)]'
            }`}
          >
            <SlidersHorizontal size={13} />
          </button>
          <button
            type="button"
            onClick={() => onDelete(plan)}
            aria-label="删除计划"
            className="flex items-center justify-center w-6 h-6 rounded opacity-0 group-hover:opacity-100 text-[var(--color-text-placeholder)] hover:text-[var(--color-danger,#ef4444)]"
          >
            <Trash2 size={13} />
          </button>
        </div>
      </div>

      {open && (
        <div className="flex flex-wrap items-end gap-x-3 gap-y-2 px-3 pb-3 pt-2 border-t border-[var(--color-border)]">
          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-[var(--color-text-placeholder)]">开始</span>
            <input
              type="time"
              value={start}
              onChange={(e) => setStart(e.target.value)}
              onBlur={commit}
              className="px-2 py-1 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] tabular-nums focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
            />
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-[var(--color-text-placeholder)]">时长（分钟）</span>
            <input
              type="number"
              min={5}
              step={5}
              value={duration}
              placeholder={String(DEFAULT_DURATION)}
              onChange={(e) => setDuration(e.target.value)}
              onBlur={commit}
              className="w-[70px] px-2 py-1 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] tabular-nums focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
            />
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-[var(--color-text-placeholder)]">休息（分钟）</span>
            <input
              type="number"
              min={0}
              step={5}
              value={breakMin}
              onChange={(e) => setBreakMin(e.target.value)}
              onBlur={commit}
              className="w-[70px] px-2 py-1 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] tabular-nums focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
            />
          </label>

          <div className="flex flex-col gap-1">
            <span className="text-[10px] text-[var(--color-text-placeholder)]">优先级</span>
            <div className="inline-flex rounded border border-[var(--color-border)] overflow-hidden">
              <button
                type="button"
                onClick={() => onUpdate(plan.id, { priority: 'normal' })}
                className={`px-2.5 py-1 text-[11px] ${
                  plan.plan_priority !== 'urgent'
                    ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)] font-medium'
                    : 'text-[var(--color-text-secondary)]'
                }`}
              >
                普通
              </button>
              <button
                type="button"
                onClick={() => onUpdate(plan.id, { priority: 'urgent' })}
                className={`px-2.5 py-1 text-[11px] border-l border-[var(--color-border)] ${
                  plan.plan_priority === 'urgent'
                    ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)] font-medium'
                    : 'text-[var(--color-text-secondary)]'
                }`}
              >
                紧急
              </button>
            </div>
          </div>

          <p className="w-full text-[10px] text-[var(--color-text-placeholder)] leading-relaxed">
            结束时刻由「开始 + 时长」推算，改时长它就跟着变。
            <span className="text-[var(--color-text-secondary)]">休息</span>
            是这条做完后留的缓冲，拖动排程时会计入下一条的起点。
          </p>
        </div>
      )}
    </li>
  )
}
