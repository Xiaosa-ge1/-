import { useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'

import { reviewApi } from '../../api/review'
import type { DailySummary } from '../../types/api'

/**
 * 每日回顾页底部的两块文本，刻意分开：
 *
 * - 左：AI 的「今日小结」—— 今天新增了哪些笔记、复习了几篇、计划完成几条。事实。
 * - 右：「我的想法」—— 计划为什么没做完、思路要不要改。判断，只有用户能写。
 *
 * 合成一个输入框会同时毁掉两边：AI 写的不能改，你写的 AI 也读不懂。
 */
export default function DayJournal() {
  const [summary, setSummary] = useState<DailySummary | null>(null)
  const [summaryLoading, setSummaryLoading] = useState(true)
  const [summaryError, setSummaryError] = useState('')

  const [note, setNote] = useState('')
  const [saved, setSaved] = useState('')
  const [saving, setSaving] = useState(false)
  const [savedFlash, setSavedFlash] = useState(false)

  useEffect(() => {
    let alive = true

    reviewApi
      .getDayNote()
      .then((data) => {
        if (!alive) return
        setNote(data.content)
        setSaved(data.content)
      })
      .catch(() => {})

    // 有缓存直接返回；当天第一次打开才会真的调模型
    reviewApi
      .getDaySummary()
      .then((data) => {
        if (alive) setSummary(data)
      })
      .catch(() => {
        if (alive) setSummaryError('小结没生成出来，稍后重试一次。')
      })
      .finally(() => {
        if (alive) setSummaryLoading(false)
      })

    return () => {
      alive = false
    }
  }, [])

  const regenerate = async () => {
    setSummaryLoading(true)
    setSummaryError('')
    try {
      setSummary(await reviewApi.getDaySummary(undefined, true))
    } catch {
      setSummaryError('小结没生成出来，稍后重试一次。')
    } finally {
      setSummaryLoading(false)
    }
  }

  const commit = async () => {
    if (note.trim() === saved.trim()) return
    setSaving(true)
    try {
      const data = await reviewApi.saveDayNote(note)
      setSaved(data.content)
      setSavedFlash(true)
      window.setTimeout(() => setSavedFlash(false), 1500)
    } catch {
      // 保存失败不清空输入：用户刚打的字丢了比提示更糟
    } finally {
      setSaving(false)
    }
  }

  const counts = summary?.counts

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
      <section className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] px-4 py-3.5">
        <div className="flex items-center justify-between mb-2.5">
          <h2 className="font-heading text-sm font-semibold text-[var(--color-text)]">今日小结</h2>
          {(summary?.summary || summaryError) && !summaryLoading && (
            <button
              type="button"
              onClick={() => void regenerate()}
              className="flex items-center gap-1 text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)] transition-colors"
            >
              <RefreshCw size={11} />
              重新生成
            </button>
          )}
        </div>

        {summaryLoading ? (
          <div className="space-y-2 py-1">
            <div className="h-3 w-11/12 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
            <div className="h-3 w-4/5 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
            <div className="h-3 w-2/3 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
          </div>
        ) : summary?.summary ? (
          <p className="text-xs leading-relaxed text-[var(--color-text-secondary)] whitespace-pre-wrap">
            {summary.summary}
          </p>
        ) : (
          <p className="text-xs text-[var(--color-text-tertiary)] leading-relaxed">
            {summaryError || summary?.message || '今天还没有可总结的内容。'}
          </p>
        )}

        <p className="text-[10px] text-[var(--color-text-placeholder)] mt-3">
          {counts
            ? `由 AI 根据今天的记录生成 · ${counts.notes} 篇笔记 · ${counts.plans_done}/${counts.plans} 条计划`
            : '由 AI 根据今天的笔记变化与复习记录生成'}
        </p>
      </section>

      <section className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] px-4 py-3.5">
        <div className="flex items-center justify-between mb-2.5">
          <h2 className="font-heading text-sm font-semibold text-[var(--color-text)]">我的想法</h2>
          <span className="text-[11px] text-[var(--color-text-placeholder)]">
            {saving ? '保存中…' : savedFlash ? '已保存' : '自动保存'}
          </span>
        </div>

        <textarea
          value={note}
          onChange={(event) => setNote(event.target.value)}
          onBlur={() => void commit()}
          maxLength={2000}
          placeholder="今天计划完成得怎么样，思路有没有变化…"
          className="w-full min-h-[96px] resize-y rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-3 py-2 text-xs leading-relaxed text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:border-[var(--color-accent)]"
        />

        <p className="text-[10px] text-[var(--color-text-placeholder)] mt-2">
          对今天计划与思路的自己的判断，只有你能写。
        </p>
      </section>
    </div>
  )
}
