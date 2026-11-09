import { useEffect, useState } from 'react'
import { ChevronDown, Plus, Trash2 } from 'lucide-react'
import { planRuleApi } from '../../api/planRules'
import type { PlanRule, PlanRulePayload } from '../../types/api'

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']

function repeatLabel(rule: PlanRule): string {
  if (rule.repeat_type === 'daily') return '每天'
  if (rule.repeat_type === 'weekly') return `每周${WEEKDAYS[rule.weekday ?? 0]}`
  return `每月 ${rule.day_of_month ?? 1} 号`
}

interface Props {
  /** 新建规则后要重新拉一次计划列表：今天命中的实例已经在后端生成了 */
  onChanged: () => void
}

/** 日常任务（重复计划）的规则管理。折叠在计划页顶部，不占日常视线。 */
export default function PlanRulePanel({ onChanged }: Props) {
  const [rules, setRules] = useState<PlanRule[]>([])
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const [title, setTitle] = useState('')
  const [repeatType, setRepeatType] = useState<PlanRulePayload['repeat_type']>('daily')
  const [weekday, setWeekday] = useState(0)
  const [dayOfMonth, setDayOfMonth] = useState(1)
  const [start, setStart] = useState('')
  const [duration, setDuration] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    planRuleApi
      .list()
      .then((list) => {
        if (!cancelled) setRules(list)
      })
      .catch(() => {
        if (!cancelled) setError('日常任务加载失败')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [])

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    const text = title.trim()
    if (!text || saving) return

    const durationNum = Number(duration)
    const payload: PlanRulePayload = {
      title: text,
      repeat_type: repeatType,
      ...(repeatType === 'weekly' ? { weekday } : {}),
      ...(repeatType === 'monthly' ? { day_of_month: dayOfMonth } : {}),
      start: start || undefined,
      duration: durationNum > 0 ? durationNum : undefined,
    }

    setSaving(true)
    try {
      const created = await planRuleApi.create(payload)
      if (created) setRules((prev) => [...prev, created])
      setTitle('')
      setStart('')
      setDuration('')
      setError('')
      // 后端在创建时已经补生成了一次，今天命中就能立刻看见
      onChanged()
    } catch {
      setError('创建失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  const handleToggle = async (rule: PlanRule) => {
    setBusyId(rule.id)
    try {
      const updated = await planRuleApi.update(rule.id, { active: !rule.active })
      if (updated) setRules((prev) => prev.map((r) => (r.id === rule.id ? updated : r)))
      onChanged()
    } catch {
      setError('切换失败，请重试')
    } finally {
      setBusyId(null)
    }
  }

  const handleDelete = async (rule: PlanRule) => {
    setBusyId(rule.id)
    try {
      await planRuleApi.remove(rule.id)
      setRules((prev) => prev.filter((r) => r.id !== rule.id))
    } catch {
      setError('删除失败，请重试')
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="mb-5 border border-[var(--color-border)] rounded-md bg-[var(--color-card)]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-2 w-full h-9 px-3 text-left"
      >
        <span className="text-[11px] font-medium text-[var(--color-text-secondary)]">日常任务</span>
        <span className="text-[10px] text-[var(--color-text-placeholder)]">
          {loading ? '…' : `${rules.length} 条`}
        </span>
        {rules.filter((r) => r.active).length > 0 && (
          <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-accent-bg)] text-[var(--color-accent)]">
            自动推送中
          </span>
        )}
        <ChevronDown
          size={12}
          className={`ml-auto shrink-0 text-[var(--color-text-placeholder)] transition-transform duration-200 ${
            open ? 'rotate-180' : ''
          }`}
        />
      </button>

      {open && (
        <div className="px-3 pb-3 pt-1 border-t border-[var(--color-border)]">
          {rules.length === 0 ? (
            <p className="text-[11px] text-[var(--color-text-placeholder)] py-2">
              还没有日常任务。比如「每周一 09:00 开周会」「每天 22:30 睡前反思」。
            </p>
          ) : (
            <ul className="space-y-1 mb-3">
              {rules.map((rule) => (
                <li
                  key={rule.id}
                  className="group flex items-center gap-2 h-8 px-2 rounded border border-[var(--color-border)]"
                >
                  <span className="shrink-0 text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-bg-secondary)] text-[var(--color-text-secondary)]">
                    {repeatLabel(rule)}
                  </span>
                  {rule.start && (
                    <span className="shrink-0 text-[10px] text-[var(--color-text-placeholder)] tabular-nums">
                      {rule.start}
                    </span>
                  )}
                  <span
                    className={`flex-1 min-w-0 truncate text-[12px] ${
                      rule.active
                        ? 'text-[var(--color-text)]'
                        : 'text-[var(--color-text-placeholder)] line-through'
                    }`}
                  >
                    {rule.title}
                  </span>
                  <button
                    type="button"
                    onClick={() => void handleToggle(rule)}
                    disabled={busyId === rule.id}
                    title={rule.active ? '停用（已生成的计划保留）' : '启用'}
                    className={`shrink-0 text-[10px] px-1.5 py-0.5 rounded ${
                      rule.active
                        ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)]'
                        : 'border border-[var(--color-border)] text-[var(--color-text-placeholder)]'
                    }`}
                  >
                    {rule.active ? '启用中' : '已停用'}
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleDelete(rule)}
                    disabled={busyId === rule.id}
                    aria-label="删除日常任务"
                    title="删除规则（已生成的计划保留）"
                    className="shrink-0 flex items-center justify-center w-6 h-6 rounded text-[var(--color-text-placeholder)] opacity-0 group-hover:opacity-100 hover:text-[var(--color-danger,#ef4444)]"
                  >
                    <Trash2 size={12} />
                  </button>
                </li>
              ))}
            </ul>
          )}

          <form onSubmit={handleCreate} className="flex flex-wrap items-center gap-2 pt-2 border-t border-[var(--color-border-light,#F0F0EE)]">
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="要重复做的事，例如「睡前反思」"
              className="flex-1 min-w-[180px] px-2 py-1.5 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
            />
            <select
              value={repeatType}
              onChange={(e) => setRepeatType(e.target.value as PlanRulePayload['repeat_type'])}
              className="px-2 py-1.5 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
            >
              <option value="daily">每天</option>
              <option value="weekly">每周</option>
              <option value="monthly">每月</option>
            </select>

            {repeatType === 'weekly' && (
              <select
                value={weekday}
                onChange={(e) => setWeekday(Number(e.target.value))}
                className="px-2 py-1.5 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)]"
              >
                {WEEKDAYS.map((label, i) => (
                  <option key={i} value={i}>周{label}</option>
                ))}
              </select>
            )}
            {repeatType === 'monthly' && (
              <label className="flex items-center gap-1 text-xs text-[var(--color-text-secondary)]">
                <input
                  type="number"
                  min={1}
                  max={31}
                  value={dayOfMonth}
                  onChange={(e) => setDayOfMonth(Number(e.target.value))}
                  className="w-[52px] px-2 py-1.5 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] tabular-nums"
                />
                号
              </label>
            )}

            <input
              type="time"
              value={start}
              onChange={(e) => setStart(e.target.value)}
              title="开始时间（可选）"
              className="w-[100px] px-2 py-1.5 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] tabular-nums"
            />
            <input
              type="number"
              min={5}
              step={5}
              value={duration}
              onChange={(e) => setDuration(e.target.value)}
              placeholder="时长"
              title="时长（分钟，可选）"
              className="w-[70px] px-2 py-1.5 rounded border border-[var(--color-border)] bg-[var(--color-card)] text-xs text-[var(--color-text)] tabular-nums"
            />
            <button
              type="submit"
              disabled={!title.trim() || saving}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-[var(--color-accent)] text-white text-xs hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <Plus size={12} />
              添加
            </button>
          </form>

          <p className="mt-2 text-[10px] text-[var(--color-text-placeholder)] leading-relaxed">
            打开计划页时自动生成最近 7 天，关着应用不会补。停用或删除规则不影响已生成的计划；
            每月 31 号在没有 31 天的月份会落到当月最后一天。
          </p>
          {error && <p className="mt-1 text-[10px] text-[var(--color-danger,#ef4444)]">{error}</p>}
        </div>
      )}
    </div>
  )
}
