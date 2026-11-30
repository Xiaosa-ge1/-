/**
 * 今日进度（2026-11-29）。
 *
 * 原先是两处分散的信息：`ReviewCalendar` 里的「今日完成 X/Y」，
 * 和 `Footprint` 里的完成计数。改版后合并成一条，摆在左列最上面 ——
 * 每天进这一页，第一眼要回答的是「今天还剩多少」。
 *
 * 两条进度条而不是两个胶囊：复习和计划是两个不同来源的任务，
 * 各自的总量差别很大（1 篇 vs 3 条），条形比数字更能体现比例。
 */
interface Meter {
  label: string
  done: number
  total: number
  /** 完成时的补充说明，例如「已完成」「还差 2 条」 */
  hint: string
  /** 完成态用主色，未完成用次级色 */
  tone: 'accent' | 'success'
}

function MeterRow({ meter }: { meter: Meter }) {
  const pct = meter.total > 0 ? Math.min(100, (meter.done / meter.total) * 100) : 0
  const fill = meter.tone === 'accent' ? 'var(--color-accent)' : 'var(--color-success)'
  const track = meter.tone === 'accent' ? 'var(--color-accent-bg)' : 'var(--color-success-bg)'

  return (
    <div>
      <div className="h-[5px] overflow-hidden rounded-full" style={{ background: track }}>
        <div
          className="h-full rounded-full transition-[width] duration-500"
          style={{ width: `${pct}%`, background: fill }}
        />
      </div>
      <div className="mt-1.5 flex items-baseline gap-1.5 text-[11px]">
        <span className="text-[var(--color-text-tertiary)]">
          {meter.label}{' '}
          <b className="font-medium text-[var(--color-text-secondary)] tabular-nums">
            {meter.done}/{meter.total}
          </b>
        </span>
        <span
          className="ml-auto"
          style={{ color: meter.done >= meter.total && meter.total > 0 ? fill : 'var(--color-text-placeholder)' }}
        >
          {meter.hint}
        </span>
      </div>
    </div>
  )
}

export default function TodayProgress({
  reviewDone,
  reviewTotal,
  planDone,
  planTotal,
}: {
  reviewDone: number
  reviewTotal: number
  planDone: number
  planTotal: number
}) {
  const remainReview = Math.max(0, reviewTotal - reviewDone)
  const remainPlan = Math.max(0, planTotal - planDone)
  const remain = remainReview + remainPlan
  const allDone = reviewTotal + planTotal > 0 && remain === 0

  const meters: Meter[] = [
    {
      label: '复习',
      done: reviewDone,
      total: reviewTotal,
      hint:
        reviewTotal === 0
          ? '今天没有到期的'
          : reviewDone >= reviewTotal
            ? '已完成'
            : `还差 ${remainReview} 篇`,
      tone: 'accent',
    },
    {
      label: '计划',
      done: planDone,
      total: planTotal,
      hint:
        planTotal === 0
          ? '今天没有排计划'
          : planDone >= planTotal
            ? '已完成'
            : `还差 ${remainPlan} 条`,
      tone: 'success',
    },
  ]

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] px-5 py-4">
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h2 className="text-sm font-semibold text-[var(--color-text)]">今日</h2>
        <span className="text-[11px] text-[var(--color-text-tertiary)]">
          {allDone ? '今天的都做完了' : remain === 0 ? '今天还没有安排' : `还剩 ${remain} 项`}
        </span>
      </div>
      <div className="space-y-3">
        {meters.map((meter) => (
          <MeterRow key={meter.label} meter={meter} />
        ))}
      </div>
    </section>
  )
}
