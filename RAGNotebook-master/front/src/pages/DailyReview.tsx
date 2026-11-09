import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { GraduationCap, CheckCircle2, XCircle, ChevronRight, FilePlus, RefreshCw, Sparkles } from 'lucide-react'
import { reviewApi } from '../api/review'
import { fragmentApi } from '../api/fragments'
import { summaryApi } from '../api/summary'
import type { DailySummary, Note, ReviewItem, ReviewMarkResult, ReviewQuestionSet } from '../types/api'
import EmptyState from '../components/common/EmptyState'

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
  const [savingResult, setSavingResult] = useState(false)
  const [completed, setCompleted] = useState(false)
  const [results, setResults] = useState<NoteResult[]>([])
  const [currentStats, setCurrentStats] = useState({ correct: 0, wrong: 0 })

  // ── 今日碎片 ──
  // 与复习并列但彼此独立：复习是「到期该巩固的知识」，碎片是「今天冒出来的念头」。
  // 碎片还没转正，所以不进复习队列、也不在笔记列表里。
  const [fragments, setFragments] = useState<Note[]>([])
  const [promotingId, setPromotingId] = useState<string | null>(null)

  // ── 今日总结 ──
  // 与复习、碎片都不同：它不产生新的记录，只是把今天已有的东西串成一段话。
  // 手动触发生成 —— 自动生成会在每次进页面时白跑一次模型。
  const [summary, setSummary] = useState('')
  const [summaryCounts, setSummaryCounts] = useState<DailySummary['counts'] | null>(null)
  const [summaryMessage, setSummaryMessage] = useState('')
  const [summaryLoading, setSummaryLoading] = useState(false)

  useEffect(() => {
    reviewApi.today().then((data) => {
      setItems(data.reviews || [])
    }).catch(() => {
      toast.error('加载复习内容失败')
    }).finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    // 碎片区加载失败不该影响复习主流程：一块空着，好过整页报错
    fragmentApi.list().then(setFragments).catch(() => {})
  }, [])

  const handlePromote = (fragment: Note) => {
    setPromotingId(fragment.id)
    fragmentApi
      .promote(fragment.id)
      .then(() => {
        // 转正后它就不再是碎片了，从这一区移走；笔记列表里会出现
        setFragments((prev) => prev.filter((item) => item.id !== fragment.id))
        toast.success('已存为笔记，去笔记列表可以继续补内容')
      })
      .catch(() => toast.error('转为笔记失败，请重试'))
      .finally(() => setPromotingId(null))
  }

  const generateSummary = () => {
    setSummaryLoading(true)
    setSummaryMessage('')
    summaryApi
      .daily()
      .then((data) => {
        setSummary(data?.summary || '')
        setSummaryCounts(data?.counts || null)
        if (data?.message) setSummaryMessage(data.message)
      })
      .catch(() => toast.error('生成总结失败，请重试'))
      .finally(() => setSummaryLoading(false))
  }

  const current = items[currentIndex]
  const quizSet = current ? quiz[current.note_id] : null
  const questions = quizSet?.questions ?? []
  const currentQuestion = questions[questionIndex] ?? null
  const showQuiz = quizSet != null || questionLoading

  const loadQuestions = async (noteId: string) => {
    setQuestionLoading(true)
    try {
      const set = await reviewApi.getQuestion(noteId)
      setQuiz((prev) => ({ ...prev, [noteId]: set }))
      setQuestionIndex(0)
      setSelectedAnswer(null)
      setShowResult(false)
      setCurrentStats({ correct: 0, wrong: 0 })
    } catch {
      toast.error('获取题目失败')
    } finally {
      setQuestionLoading(false)
    }
  }

  const handleStartQuiz = (noteId: string) => {
    if (!quiz[noteId]) void loadQuestions(noteId)
  }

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
        const res = await reviewApi.markDone(current.note_id)
        if (res?.data?.success === false) {
          toast.error(res.data.message || '标记失败：找不到该笔记的回顾记录')
        } else {
          mark = res.data
        }
      } catch {
        toast.error('标记回顾失败，请检查网络后重试')
      }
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
    setCurrentIndex((i) => i + 1)
    setQuestionIndex(0)
    setSelectedAnswer(null)
    setShowResult(false)
    setCurrentStats({ correct: 0, wrong: 0 })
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
  const skippedCount = results.filter((r) => r.skipped).length
  const failedCount = results.filter((r) => !r.skipped && r.mark?.success !== true).length

  return (
    <div className="max-w-2xl mx-auto py-8 px-6">
      <div className="flex items-center justify-between mb-6">
        <h1 className="font-heading text-xl font-semibold text-[var(--color-text)]">{t('review.title')}</h1>
        {!loading && items.length > 0 && (
          <span className="text-xs text-[var(--color-text-tertiary)]">
            {t('review.progress')}: {results.length}/{items.length}
            {showQuiz && questions.length > 0 && ` · 第 ${questionIndex + 1}/${questions.length} 题`}
          </span>
        )}
      </div>

      {loading ? (
        <div className="space-y-4">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-32 bg-[var(--color-bg-tertiary)] rounded-lg animate-pulse" />
          ))}
        </div>
      ) : completed ? (
        <div className="space-y-4">
          <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6">
            <div className="flex items-center gap-3 mb-5">
              <GraduationCap size={22} className="text-[var(--color-success)]" />
              <div>
                <p className="text-base font-medium text-[var(--color-text)]">本轮回顾完成</p>
                <p className="text-xs text-[var(--color-text-tertiary)] mt-0.5">
                  {items.length} 篇笔记 · 共 {totalQuestions} 道题
                </p>
              </div>
            </div>

            <div className="grid grid-cols-4 gap-2 mb-4">
              {[
                { label: '完成篇数', value: finishedCount, hint: `共 ${items.length} 篇` },
                { label: '答对', value: totalCorrect, hint: '题' },
                { label: '答错', value: totalWrong, hint: '题' },
                { label: '跳过', value: skippedCount, hint: '篇' },
              ].map((cell) => (
                <div key={cell.label} className="rounded-md bg-[var(--color-bg-secondary)] px-3 py-2.5 text-center">
                  <p className="text-lg font-semibold text-[var(--color-text)]">{cell.value}</p>
                  <p className="text-[10px] text-[var(--color-text-tertiary)] mt-0.5">{cell.label} · {cell.hint}</p>
                </div>
              ))}
            </div>

            {failedCount > 0 && (
              <p className="text-[11px] text-[var(--color-danger)] mb-3">
                有 {failedCount} 篇标记进度失败，下次还会出现在队列里。
              </p>
            )}
            <p className="text-[11px] text-[var(--color-text-placeholder)]">
              这些数字只在本次会话保留，刷新页面后会清空。
            </p>
          </div>

          <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-5 space-y-3">
            <p className="text-xs font-medium text-[var(--color-text-secondary)]">逐篇明细与复习进度</p>
            {results.map((r) => (
              <div key={r.noteId} className="flex items-start justify-between gap-3 py-2 border-t border-[var(--color-divider)] first:border-0">
                <div className="min-w-0 flex-1">
                  <p className="text-sm text-[var(--color-text)] truncate">{r.title}</p>
                  <p className="text-[11px] text-[var(--color-text-tertiary)] mt-0.5">
                    {r.skipped
                      ? '已跳过（题目没生成出来）'
                      : `答对 ${r.correct}/${r.total} 题 · 答错 ${r.wrong} 题`}
                  </p>
                </div>
                <div className="text-right shrink-0">
                  {r.mark?.success ? (
                    <>
                      <p className="text-[11px] text-[var(--color-text-secondary)]">
                        第 {r.mark.review_count} 次回顾 · 间隔 {r.mark.interval_days} 天
                      </p>
                      <p className="text-[10px] text-[var(--color-text-placeholder)] mt-0.5">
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
      ) : items.length === 0 ? (
        <EmptyState icon={<GraduationCap size={48} />} message={t('review.empty')} />
      ) : (
        <div className="space-y-4">
          {!showQuiz ? (
            <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6">
              <h3 className="text-base font-medium text-[var(--color-text)] mb-3">{current?.title}</h3>
              <p className="text-xs text-[var(--color-text-tertiary)] mb-4">
                {t('review.today')} | 已回顾 {current?.review_count || 0} 次
              </p>
              <button
                onClick={() => handleStartQuiz(current.note_id)}
                className="flex items-center gap-2 px-4 py-2 text-sm rounded-md bg-[var(--color-accent)] text-white hover:bg-blue-700 transition-colors"
              >
                开始回顾
                <ChevronRight size={14} />
              </button>
            </div>
          ) : questionLoading ? (
            <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
              <div className="h-4 w-3/4 bg-[var(--color-bg-tertiary)] rounded animate-pulse" />
              <div className="space-y-2">
                {[1, 2, 3, 4].map((i) => (
                  <div key={i} className="h-10 bg-[var(--color-bg-tertiary)] rounded animate-pulse" />
                ))}
              </div>
            </div>
          ) : questions.length === 0 ? (
            <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-3">
              <p className="text-sm text-[var(--color-text)]">《{current?.title}》这次没生成出题目</p>
              <p className="text-xs text-[var(--color-text-tertiary)]">
                {quizSet?.error || '模型返回的内容无法解析，重试一次通常就好。'}
              </p>
              <div className="flex gap-2">
                <button
                  onClick={() => current && void handleRegenerate()}
                  className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-md bg-[var(--color-accent)] text-white hover:opacity-90"
                >
                  <RefreshCw size={12} />
                  重新生成
                </button>
                <button
                  onClick={() => void finishNote(true)}
                  className="px-3 py-1.5 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]"
                >
                  跳过这篇
                </button>
              </div>
            </div>
          ) : (
            <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
              <div className="flex items-baseline justify-between gap-3">
                <h3 className="text-sm font-medium text-[var(--color-text)]">{currentQuestion?.question}</h3>
                <span className="text-[10px] text-[var(--color-text-placeholder)] shrink-0">
                  {questionIndex + 1}/{questions.length}
                </span>
              </div>
              <div className="space-y-2">
                {(currentQuestion?.choices ?? []).map((opt, i) => {
                  const isSelected = selectedAnswer === opt
                  const isCorrectAnswer = opt === currentQuestion?.answer
                  let className = 'w-full text-left px-4 py-3 rounded-md border text-sm transition-colors '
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
                      <span className="text-xs text-[var(--color-text-tertiary)] mr-2">{String.fromCharCode(65 + i)}.</span>
                      {opt}
                      {showResult && isCorrectAnswer && <CheckCircle2 size={14} className="inline ml-2" />}
                      {showResult && isSelected && !isCorrectAnswer && <XCircle size={14} className="inline ml-2" />}
                    </button>
                  )
                })}
              </div>

              {showResult && (
                <>
                  <div className={`px-4 py-3 rounded-md text-sm ${selectedAnswer === currentQuestion?.answer ? 'bg-[var(--color-success-bg)] text-[var(--color-success)]' : 'bg-[var(--color-danger-bg)] text-[var(--color-danger)]'}`}>
                    {selectedAnswer === currentQuestion?.answer ? t('review.correct') : t('review.wrong')}
                  </div>
                  {currentQuestion?.evidence && (
                    <div className="px-3 py-2 rounded-md bg-[var(--color-bg-secondary)] border border-[var(--color-border)]">
                      <p className="text-[10px] text-[var(--color-text-placeholder)] mb-1">原文依据</p>
                      <p className="text-xs leading-relaxed text-[var(--color-text-secondary)] whitespace-pre-wrap">
                        {currentQuestion.evidence}
                      </p>
                    </div>
                  )}
                </>
              )}

              {showResult && (
                <div className="flex justify-between items-center gap-2">
                  <div className="flex gap-2">
                    {questionIndex === 0 && (
                      <button
                        onClick={() => void handleRegenerate()}
                        className="flex items-center gap-1 px-3 py-1.5 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]"
                      >
                        <RefreshCw size={12} />
                        换一组题
                      </button>
                    )}
                    <button
                      onClick={() => void finishNote(true)}
                      disabled={savingResult}
                      className="px-2 py-1.5 text-[11px] text-[var(--color-text-placeholder)] hover:text-[var(--color-text-secondary)] disabled:opacity-50"
                    >
                      跳过这篇
                    </button>
                  </div>
                  <button
                    onClick={nextQuestion}
                    disabled={savingResult}
                    className="flex items-center gap-2 px-4 py-2 text-sm rounded-md bg-[var(--color-accent)] text-white hover:bg-blue-700 disabled:opacity-50 transition-colors"
                  >
                    {savingResult ? '保存中…' : questionIndex < questions.length - 1 ? '下一题' : '完成这篇'}
                    <ChevronRight size={14} />
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* ── 今日碎片 ──
          与上方「今日复习」并列但独立：碎片是今天记下的念头，还不是笔记。
          点「转为笔记」才改类型、写向量、补建回顾记录 —— 那之后它才进笔记列表、才被检索到。 */}
      <div className="mt-10 pt-6 border-t border-[var(--color-divider)]">
        <div className="flex items-center justify-between mb-1">
          <h2 className="font-heading text-sm font-semibold text-[var(--color-text)]">今日碎片</h2>
          {fragments.length > 0 && (
            <span className="text-xs text-[var(--color-text-tertiary)]">{fragments.length} 条</span>
          )}
        </div>
        <p className="text-[11px] text-[var(--color-text-placeholder)] mb-3">
          在对话里说「记一下：……」，随口说的一句会落在这里。它还不是笔记。
        </p>

        {fragments.length === 0 ? (
          <p className="text-xs text-[var(--color-text-tertiary)] py-2">今天还没有碎片。</p>
        ) : (
          <ul className="space-y-2">
            {fragments.map((fragment) => (
              <li
                key={fragment.id}
                className="flex items-start gap-3 px-3 py-2.5 rounded-md border border-[var(--color-border)] bg-[var(--color-card)]"
              >
                <div className="flex-1 min-w-0">
                  <p className="text-sm text-[var(--color-text)] whitespace-pre-wrap break-words">
                    {fragment.content}
                  </p>
                  <p className="text-[10px] text-[var(--color-text-placeholder)] mt-1">
                    {(fragment.created_at || '').slice(11, 16)}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => handlePromote(fragment)}
                  disabled={promotingId === fragment.id}
                  className="shrink-0 flex items-center gap-1 px-2 py-1 text-[11px] rounded border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:text-[var(--color-accent)] hover:border-[var(--color-accent)] disabled:opacity-50 transition-colors"
                >
                  <FilePlus size={11} />
                  {promotingId === fragment.id ? '转换中…' : '转为笔记'}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* ── 今日总结 ──
          不产生新记录，只把「今天写了什么、做完了什么」串成一段话。
          与上方复习的区别：复习问「记没记住」，这里问「今天干了什么」。 */}
      <div className="mt-8 pt-6 border-t border-[var(--color-divider)]">
        <div className="flex items-center justify-between mb-2 gap-3">
          <h2 className="font-heading text-sm font-semibold text-[var(--color-text)]">今日总结</h2>
          <div className="flex items-center gap-3">
            {summaryCounts && (
              <span className="text-[10px] text-[var(--color-text-placeholder)]">
                {summaryCounts.notes} 篇笔记 · {summaryCounts.plans_done}/{summaryCounts.plans} 条计划
                {summaryCounts.fragments > 0 && ` · ${summaryCounts.fragments} 条碎片`}
              </span>
            )}
            {(summary || summaryMessage) && !summaryLoading && (
              <button
                type="button"
                onClick={generateSummary}
                className="flex items-center gap-1 text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)] transition-colors"
              >
                <RefreshCw size={11} />
                重新生成
              </button>
            )}
          </div>
        </div>

        {summaryLoading ? (
          <div className="space-y-2 py-2">
            <div className="h-3 w-11/12 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
            <div className="h-3 w-4/5 rounded bg-[var(--color-bg-tertiary)] animate-pulse" />
          </div>
        ) : summary ? (
          <p className="text-sm leading-relaxed text-[var(--color-text-secondary)] whitespace-pre-wrap">
            {summary}
          </p>
        ) : (
          <div className="py-1">
            <p className="text-[11px] text-[var(--color-text-placeholder)] mb-2">
              {summaryMessage || '一天结束后，让 AI 用一段话把今天串起来。'}
            </p>
            <button
              type="button"
              onClick={generateSummary}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:text-[var(--color-accent)] hover:border-[var(--color-accent)] transition-colors"
            >
              <Sparkles size={12} />
              生成今日总结
            </button>
          </div>
        )}
      </div>

    </div>
  )
}
