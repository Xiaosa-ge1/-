import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { GraduationCap, CheckCircle2, XCircle, ChevronRight, RefreshCw } from 'lucide-react'
import { reviewApi } from '../api/review'
import type { ReviewItem, ReviewMarkResult, ReviewQuestionSet } from '../types/api'
import EmptyState from '../components/common/EmptyState'
import ReviewCalendar from '../components/review/ReviewCalendar'
import Footprint from '../components/review/Footprint'
import FragmentPanel from '../components/review/FragmentPanel'
import TodayProgress from '../components/review/TodayProgress'

/** 一篇笔记的本轮成果。按用户要求只在本次会话里累计，不落库、刷新即丢。 */
interface NoteResult {
  noteId: string
  title: string
  total: number
  correct: number
  wrong: number
  mark: ReviewMarkResult | null
  skipped: boolean
}

/** 本地时区的今天，YYYY-MM-DD。跟月历的 date 字段同一格式才能对上 */
function todayKey(): string {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

/**
 * 每日回顾（2026-11-29 两列改版）。
 *
 * 布局按用户选定的「建议：两列」：
 * - 左列是「今天要做什么」：今日双进度 → 复习卡 → 碎片
 * - 右列是「这个月怎么样」：月历 → 今日足迹
 *
 * 复习卡**不再有「开始回顾」那一屏**：进页面直接出题。
 * 原来那道门槛是防浪费（点一下才调模型生成题目），但用户要的是
 * 「一进来就能答」，所以改成自动触发，失败时给重试。
 */
export default function DailyReview() {
  const { t } = useTranslation()
  const [items, setItems] = useState<ReviewItem[]>([])
  const [loading, setLoading] = useState(true)
  const [currentIndex, setCurrentIndex] = useState(0)
  // 一篇文章一组题；原来这里存的是单道题，改成数组才能支持目标题数
  const [quiz, setQuiz] = useState<Record<string, ReviewQuestionSet>>({})
  const [questionIndex, setQuestionIndex] = useState(0)
  const [selectedAnswer, setSelectedAnswer] = useState<string | null>(null)
  const [showResult, setShowResult] = useState(false)
  const [questionLoading, setQuestionLoading] = useState(false)
  const [quizError, setQuizError] = useState('')
  const [savingResult, setSavingResult] = useState(false)
  const [completed, setCompleted] = useState(false)
  const [results, setResults] = useState<NoteResult[]>([])
  const [currentStats, setCurrentStats] = useState({ correct: 0, wrong: 0 })

  // ── 今日进度 ──
  // 计划的今日完成数来自 overview；复习的「加载前已完成数」要冻结住 ——
  // 它只用来算分母，跟着刷新走的话，每完成一篇分母就涨一次。
  // 用 state 而不是 ref：这个值要参与渲染，ref 改了不会触发重渲染。
  const [planStat, setPlanStat] = useState({ done: 0, total: 0 })
  const [baseReviewDone, setBaseReviewDone] = useState<number | null>(null)

  // 足迹、AI 一句话、「写想法」都由 <Footprint /> 自己管。
  // 这里只留一个刷新计数：标记完复习要让月历和进度重拉。
  const [calendarKey, setCalendarKey] = useState(0)

  useEffect(() => {
    let alive = true
    reviewApi
      .overview()
      .then((data) => {
        if (!alive) return
        setPlanStat({ done: data.plan.today_done ?? 0, total: data.plan.today_total ?? 0 })
        const key = todayKey()
        const today = (data.review.days || []).find((day) => day.date === key)
        // 只认第一次拿到的值：之后每次标记完成都会刷新 overview，
        // 跟着变的话分母会一篇一篇往上涨
        setBaseReviewDone((prev) => (prev === null ? (today?.notes ?? 0) : prev))
      })
      // 进度是锦上添花，拉不到就按 0 算，不能挡住复习主流程
      .catch(() => { /* 保持默认值 */ })
    return () => { alive = false }
  }, [calendarKey])

  const current = items[currentIndex]
  const quizSet = current ? quiz[current.note_id] : null
  const questions = quizSet?.questions ?? []
  const currentQuestion = questions[questionIndex] ?? null

  const loadQuestions = async (noteId: string) => {
    setQuestionLoading(true)
    setQuizError('')
    try {
      const set = await reviewApi.getQuestion(noteId)
      setQuiz((prev) => ({ ...prev, [noteId]: set }))
      setQuestionIndex(0)
      setSelectedAnswer(null)
      setShowResult(false)
      setCurrentStats({ correct: 0, wrong: 0 })
    } catch (err) {
      // 出题失败不弹 toast：页面上本来就有失败卡，重复弹窗只会一直打断
      // （改版后自动出题，一次进页面可能连着几篇都失败，toast 会叠成一串）
      console.error('[回顾出题] 失败', err)
      const message = err instanceof Error ? err.message : ''
      const timedOut =
        /timeout/i.test(message) || (err as { code?: string } | null)?.code === 'ECONNABORTED'
      setQuizError(
        timedOut
          ? '等出题等太久了，模型这次比较慢。点「重新生成」再试一次。'
          : message
            // 带上原始信息：下次再坏，用户直接把这句话念出来就能定位
            ? `题目没生成出来（${message.slice(0, 60)}），重试一次通常就好。`
            : '题目没生成出来，重试一次通常就好。',
      )
    } finally {
      setQuestionLoading(false)
    }
  }

  /**
   * 列表加载完就预取第一篇的题：复习卡直接出题，没有「点开始」那一屏。
   * 必须写在 loadQuestions 之后 —— 写在前面会被 react-hooks/immutability
   * 判成「在声明前使用」。预取放在 .then 里而不是 effect 同步体里，
   * 也是为了避开 set-state-in-effect。
   */
  useEffect(() => {
    reviewApi
      .today()
      .then((data) => {
        const list: ReviewItem[] = data.reviews || []
        setItems(list)
        if (list[0]) void loadQuestions(list[0].note_id)
      })
      .catch(() => {
        toast.error('加载复习内容失败')
      })
      .finally(() => setLoading(false))
  }, [])

  const handleAnswer = (answer: string) => {
    if (showResult || !currentQuestion) return
    setSelectedAnswer(answer)
    setShowResult(true)
    const correct = answer === currentQuestion.answer
    setCurrentStats((s) => ({
      correct: s.correct + (correct ? 1 : 0),
      wrong: s.wrong + (correct ? 0 : 1),
    }))
  }

  /**
   * 完成一篇。🔴 必须 await 到 markDone 回执再前进：
   * 原来是 fire-and-forget 的 .then() 里累加 doneCount，
   * 而 setCompleted(true) 当场就切页 —— 成果页的数字经常还没回来。
   * 答错也算完成、进度照常推进，只是把答错数记进成果。
   */
  const finishNote = async (skipped: boolean) => {
    if (!current || savingResult) return
    setSavingResult(true)
    let mark: ReviewMarkResult | null = null
    if (!skipped) {
      try {
        // 把本轮的题数与对错一起送过去：日历靠 review_logs 聚合「那天做了几题」，
        // 只传 note_id 的话流水里永远是 0/0，月历和成果卡就对不上了。
        const res = await reviewApi.markDone(current.note_id, {
          total: questions.length,
          correct: currentStats.correct,
        })
        if (res?.data?.success === false) {
          toast.error(res.data.message || '标记失败：找不到该笔记的回顾记录')
        } else {
          mark = res.data
        }
      } catch {
        toast.error('标记回顾失败，请检查网络后重试')
      }
      // 今天那一格多了一篇，让月历重新拉一次
      setCalendarKey((key) => key + 1)
    }
    const record: NoteResult = {
      noteId: current.note_id,
      title: current.title,
      total: skipped ? 0 : questions.length,
      correct: skipped ? 0 : currentStats.correct,
      wrong: skipped ? 0 : currentStats.wrong,
      mark,
      skipped,
    }
    setResults((prev) => [...prev, record])
    setSavingResult(false)

    if (currentIndex >= items.length - 1) {
      setCompleted(true)
      return
    }
    const nextItem = items[currentIndex + 1]
    setCurrentIndex((i) => i + 1)
    setQuestionIndex(0)
    setSelectedAnswer(null)
    setShowResult(false)
    setQuizError('')
    setCurrentStats({ correct: 0, wrong: 0 })
    // 下一篇的题也提前拉好，翻过去就能答
    if (nextItem && !quiz[nextItem.note_id]) void loadQuestions(nextItem.note_id)
  }

  const nextQuestion = () => {
    if (questionIndex < questions.length - 1) {
      setQuestionIndex((i) => i + 1)
      setSelectedAnswer(null)
      setShowResult(false)
    } else {
      void finishNote(false)
    }
  }

  const handleRegenerate = async () => {
    if (!current) return
    setQuiz((prev) => {
      const next = { ...prev }
      delete next[current.note_id]
      return next
    })
    await loadQuestions(current.note_id)
  }

  const totalQuestions = results.reduce((s, r) => s + r.total, 0)
  const totalCorrect = results.reduce((s, r) => s + r.correct, 0)
  const totalWrong = results.reduce((s, r) => s + r.wrong, 0)
  const finishedCount = results.filter((r) => !r.skipped && r.mark?.success === true).length
  // 2026 年 11 月 16 日 · 周一
  const todayLabel = (() => {
    const now = new Date()
    const week = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][now.getDay()]
    return `${now.getFullYear()} 年 ${now.getMonth() + 1} 月 ${now.getDate()} 日 · ${week}`
  })()

  const skippedCount = results.filter((r) => r.skipped).length
  const failedCount = results.filter((r) => !r.skipped && r.mark?.success !== true).length

  // 今日进度：分母用「首次拿到的已完成数 + 本次加载到的待复习数」，分子只加本次真做完的
  const baseDone = baseReviewDone ?? 0
  const reviewDone = baseDone + finishedCount
  const reviewTotal = items.length + baseDone

  /** 复习区：骨架 / 失败 / 题目 / 成果 / 空 —— 没有「点开始」这一屏了 */
  const renderReview = () => {
    if (loading) {
      return (
        <div className="space-y-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] p-6">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-8 animate-pulse rounded bg-[var(--color-bg-tertiary)]" />
          ))}
        </div>
      )
    }

    if (completed) {
      return (
        <div className="space-y-3">
          <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] p-5">
            <div className="mb-4 flex items-center gap-3">
              <GraduationCap size={20} className="text-[var(--color-success)]" />
              <div>
                <p className="text-sm font-medium text-[var(--color-text)]">本轮回顾完成</p>
                <p className="mt-0.5 text-[11px] text-[var(--color-text-tertiary)]">
                  {items.length} 篇笔记 · 共 {totalQuestions} 道题
                </p>
              </div>
            </div>

            <div className="mb-3 grid grid-cols-4 gap-2">
              {[
                { label: '完成篇数', value: finishedCount, hint: `共 ${items.length} 篇` },
                { label: '答对', value: totalCorrect, hint: '题' },
                { label: '答错', value: totalWrong, hint: '题' },
                { label: '跳过', value: skippedCount, hint: '篇' },
              ].map((cell) => (
                <div key={cell.label} className="rounded-md bg-[var(--color-bg-secondary)] px-2 py-2 text-center">
                  <p className="text-base font-semibold text-[var(--color-text)]">{cell.value}</p>
                  <p className="mt-0.5 text-[10px] tracking-wide text-[var(--color-text-tertiary)]">{cell.label} · {cell.hint}</p>
                </div>
              ))}
            </div>

            {failedCount > 0 && (
              <p className="text-[11px] text-[var(--color-danger)]">
                有 {failedCount} 篇标记进度失败，下次还会出现在队列里。
              </p>
            )}
          </div>

          <div className="space-y-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] p-5">
            <p className="mb-1 text-[10px] tracking-wide text-[var(--color-text-placeholder)]">逐篇明细</p>
            {results.map((r) => (
              <div
                key={r.noteId}
                className="flex items-start justify-between gap-3 border-t border-[var(--color-divider)] py-2 first:border-0"
              >
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13px] text-[var(--color-text)]">{r.title}</p>
                  <p className="mt-0.5 text-[11px] text-[var(--color-text-tertiary)]">
                    {r.skipped
                      ? '已跳过（题目没生成出来）'
                      : `答对 ${r.correct}/${r.total} 题 · 答错 ${r.wrong} 题`}
                  </p>
                </div>
                <div className="shrink-0 text-right">
                  {r.mark?.success ? (
                    <>
                      <p className="text-[11px] text-[var(--color-text-secondary)]">
                        第 {r.mark.review_count} 次 · 间隔 {r.mark.interval_days} 天
                      </p>
                      <p className="mt-0.5 text-[10px] text-[var(--color-text-placeholder)]">
                        下次 {(r.mark.next_review_at || '').slice(0, 10)}
                      </p>
                    </>
                  ) : (
                    <p className="text-[11px] text-[var(--color-text-placeholder)]">进度未更新</p>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )
    }

    if (items.length === 0) {
      return <EmptyState icon={<GraduationCap size={40} />} message={t('review.empty')} />
    }

    if (questionLoading) {
      return (
        <div className="space-y-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] p-6">
          <div className="h-3 w-1/3 animate-pulse rounded bg-[var(--color-bg-tertiary)]" />
          <div className="h-4 w-4/5 animate-pulse rounded bg-[var(--color-bg-tertiary)]" />
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-10 animate-pulse rounded bg-[var(--color-bg-tertiary)]" />
          ))}
        </div>
      )
    }

    if (quizError || questions.length === 0) {
      return (
        <div className="space-y-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] p-6">
          <p className="text-sm text-[var(--color-text)]">《{current?.title}》这次没生成出题目</p>
          <p className="text-xs text-[var(--color-text-tertiary)]">
            {quizError || quizSet?.error || '模型返回的内容无法解析，重试一次通常就好。'}
          </p>
          <div className="flex gap-2">
            <button
              onClick={() => current && void handleRegenerate()}
              className="flex items-center gap-1.5 rounded-md bg-[var(--color-accent)] px-3 py-1.5 text-xs text-white hover:opacity-90"
            >
              <RefreshCw size={12} />
              重新生成
            </button>
            <button
              onClick={() => void finishNote(true)}
              className="rounded-md border border-[var(--color-border)] px-3 py-1.5 text-xs text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]"
            >
              跳过这篇
            </button>
          </div>
        </div>
      )
    }

    return (
      <div className="space-y-4 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] px-5 py-4">
        <div className="flex items-baseline justify-between gap-3">
          <p className="min-w-0 truncate text-[11px] text-[var(--color-text-tertiary)]">
            《{current?.title}》
          </p>
          <span className="shrink-0 text-[11px] text-[var(--color-text-placeholder)] tabular-nums">
            {questionIndex + 1}/{questions.length}
          </span>
        </div>

        <h3 className="text-sm font-medium leading-relaxed text-[var(--color-text)]">
          {currentQuestion?.question}
        </h3>

        <div className="space-y-2">
          {(currentQuestion?.choices ?? []).map((opt, i) => {
            const isSelected = selectedAnswer === opt
            const isCorrectAnswer = opt === currentQuestion?.answer
            let className = 'w-full text-left px-3.5 py-2.5 rounded-md border text-[13px] leading-relaxed transition-colors '
            if (!showResult) {
              className += 'border-[var(--color-border)] hover:border-[var(--color-accent)] cursor-pointer'
            } else if (isCorrectAnswer) {
              className += 'border-[var(--color-success)] bg-[var(--color-success-bg)] text-[var(--color-success)]'
            } else if (isSelected && !isCorrectAnswer) {
              className += 'border-[var(--color-danger)] bg-[var(--color-danger-bg)] text-[var(--color-danger)]'
            } else {
              className += 'border-[var(--color-border)] opacity-50'
            }
            return (
              <button key={i} className={className} onClick={() => !showResult && handleAnswer(opt)} disabled={showResult}>
                <span className="mr-2 text-[11px] text-[var(--color-text-tertiary)]">{String.fromCharCode(65 + i)}</span>
                {opt}
                {showResult && isCorrectAnswer && <CheckCircle2 size={13} className="ml-2 inline" />}
                {showResult && isSelected && !isCorrectAnswer && <XCircle size={13} className="ml-2 inline" />}
              </button>
            )
          })}
        </div>

        {showResult && (
          <>
            <div
              className={`rounded-md px-3.5 py-2.5 text-[13px] ${
                selectedAnswer === currentQuestion?.answer
                  ? 'bg-[var(--color-success-bg)] text-[var(--color-success)]'
                  : 'bg-[var(--color-danger-bg)] text-[var(--color-danger)]'
              }`}
            >
              {selectedAnswer === currentQuestion?.answer ? t('review.correct') : t('review.wrong')}
            </div>
            {currentQuestion?.evidence && (
              <div className="rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-3 py-2">
                <p className="mb-1 text-[10px] tracking-wide text-[var(--color-text-placeholder)]">原文依据</p>
                <p className="whitespace-pre-wrap text-[12px] leading-relaxed text-[var(--color-text-secondary)]">
                  {currentQuestion.evidence}
                </p>
              </div>
            )}
          </>
        )}

        <div className="flex items-center justify-between gap-2 border-t border-[var(--color-divider)] pt-3">
          <div className="flex gap-2">
            {questionIndex === 0 && (
              <button
                onClick={() => void handleRegenerate()}
                className="flex items-center gap-1 rounded-md border border-[var(--color-border)] px-2.5 py-1.5 text-[11px] text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)]"
              >
                <RefreshCw size={11} />
                换一组题
              </button>
            )}
            <button
              onClick={() => void finishNote(true)}
              disabled={savingResult}
              className="px-1.5 py-1.5 text-[11px] text-[var(--color-text-placeholder)] hover:text-[var(--color-text-secondary)] disabled:opacity-50"
            >
              跳过这篇
            </button>
          </div>
          <button
            onClick={nextQuestion}
            disabled={savingResult}
            className="flex items-center gap-1.5 rounded-md bg-[var(--color-accent)] px-3.5 py-2 text-xs text-white transition-colors hover:bg-blue-700 disabled:opacity-50"
          >
            {savingResult ? '保存中…' : questionIndex < questions.length - 1 ? '下一题' : '完成这篇'}
            <ChevronRight size={13} />
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-[1152px] px-6 py-8">
      <header className="mb-5">
        <h1 className="font-heading text-xl font-semibold text-[var(--color-text)]">{t('review.title')}</h1>
        {/* 这一页的主题就是「今天」，标出日期比只写一个「每日回顾」有用 */}
        <p className="mt-1 text-xs text-[var(--color-text-tertiary)]">{todayLabel}</p>
      </header>

      {/* 左列「今天要做什么」，右列「这个月怎么样」。
          窄屏（<1024）堆成一列，顺序仍是先今天、再这个月。 */}
      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1.72fr)_minmax(0,1fr)]">
        <div className="flex min-w-0 flex-col gap-4">
          <TodayProgress
            reviewDone={reviewDone}
            reviewTotal={reviewTotal}
            planDone={planStat.done}
            planTotal={planStat.total}
          />
          {renderReview()}
          <FragmentPanel onChanged={() => setCalendarKey((key) => key + 1)} />
        </div>

        <div className="flex flex-col gap-4">
          <ReviewCalendar refreshKey={calendarKey} />
          <Footprint variant="inline" refreshKey={calendarKey} />
        </div>
      </div>
    </div>
  )
}
