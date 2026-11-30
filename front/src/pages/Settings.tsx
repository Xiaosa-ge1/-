import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Sun, Moon, Languages } from 'lucide-react'
import { toast } from 'sonner'
import { useThemeStore } from '../stores/useThemeStore'
import { useLanguageStore } from '../stores/useLanguageStore'
import { reviewApi } from '../api/review'
import {
  getAssistInstruction,
  resetAssistInstruction,
  saveAssistInstruction,
  type AssistInstruction,
} from '../api/notes'
import MemoryPanel from '../components/settings/MemoryPanel'
import ModelPanel from '../components/settings/ModelPanel'
import SkillPanel from '../components/settings/SkillPanel'
import type { ReviewSettings, SummaryPrompt } from '../types/api'
import i18n from '../i18n'

const PROMPT_PLACEHOLDERS = ['{notes}', '{fragments}', '{plans}', '{day}'] as const

function ReviewRulesCard() {
  const [settings, setSettings] = useState<ReviewSettings | null>(null)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    reviewApi.getSettings()
      .then((s) => setSettings(s))
      .catch(() => toast.error('加载复习规则失败'))
  }, [])

  const handleSave = async () => {
    if (!settings) return
    setSaving(true)
    try {
      setSettings(await reviewApi.updateSettings({
        default_question_count: settings.default_question_count,
      }))
      toast.success('已保存')
    } catch {
      toast.error('保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-5">
      <div>
        <p className="text-sm font-medium text-[var(--color-text)]">复习规则</p>
        <p className="text-xs text-[var(--color-text-tertiary)] mt-1">
          是否复习由你在每篇笔记上自己决定（笔记列表和编辑器里都有开关）。
          这里只管<strong className="font-medium">每篇出几道题</strong>。
        </p>
      </div>

      {!settings ? (
        <p className="text-xs text-[var(--color-text-placeholder)]">加载中…</p>
      ) : (
        <>
          <div className="flex items-center gap-3 flex-wrap">
            <label className="text-xs text-[var(--color-text-secondary)]">每篇默认题数</label>
            <input
              type="number"
              min={1}
              max={10}
              value={settings.default_question_count}
              onChange={(e) => setSettings({
                ...settings,
                default_question_count: Math.min(10, Math.max(1, Number(e.target.value) || 1)),
              })}
              className="w-16 px-2 py-1 text-xs rounded-md bg-[var(--color-bg-secondary)] border border-[var(--color-border)] text-[var(--color-text)] outline-none"
            />
          </div>

          <button
            onClick={handleSave}
            disabled={saving}
            className="px-3 py-1.5 text-xs rounded-md bg-[var(--color-accent)] text-white hover:opacity-90 disabled:opacity-50"
          >
            {saving ? '保存中…' : '保存'}
          </button>
        </>
      )}
    </div>
  )
}

/**
 * 「今日小结」的提示词（2026-11-23）。
 *
 * 为什么放在设置页而不是今日足迹里：一年改一次的东西，不该占一个页面。
 * 足迹里只留一个「调整写法」的小链接跳到这里。
 *
 * 占位符只警告、不拦：用户可能真就想写死一段固定话术；
 * 但四个都没了必须明确告诉他「模型看不到任何记录」。
 */
function SummaryPromptCard() {
  const [data, setData] = useState<SummaryPrompt | null>(null)
  const [draft, setDraft] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [resetting, setResetting] = useState(false)

  useEffect(() => {
    reviewApi.getSummaryPrompt()
      .then((payload) => {
        setData(payload)
        setDraft(payload.content)
      })
      .catch(() => toast.error('加载提示词失败'))
      .finally(() => setLoading(false))
  }, [])

  const missing = PROMPT_PLACEHOLDERS.filter((token) => !draft.includes(token))
  const noPlaceholders = missing.length === PROMPT_PLACEHOLDERS.length

  const handleSave = async () => {
    if (!draft.trim()) {
      toast.error('内容不能为空，想用默认请点「恢复默认」')
      return
    }
    setSaving(true)
    try {
      const res = await reviewApi.saveSummaryPrompt(draft)
      if (!res.data?.saved) {
        toast.error(res.message || '保存失败')
        return
      }
      setData((prev) => (prev ? { ...prev, content: draft, is_custom: true } : prev))
      toast.success('已保存；想让今天的小结立刻用新写法，去足迹里点「重新生成」')
    } catch {
      toast.error('保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  const handleReset = async () => {
    setResetting(true)
    try {
      const payload = await reviewApi.resetSummaryPrompt()
      setData((prev) => (prev ? { ...prev, content: payload.content, is_custom: false } : prev))
      setDraft(payload.content)
      toast.success('已恢复默认')
    } catch {
      toast.error('恢复失败，请重试')
    } finally {
      setResetting(false)
    }
  }

  return (
    <div id="summary-prompt" className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-sm font-medium text-[var(--color-text)]">今日小结写法</p>
          <p className="mt-1 text-xs text-[var(--color-text-tertiary)]">
            决定「今日足迹」顶部那句话怎么写。
            {data?.is_custom && <span className="ml-1 text-[var(--color-accent)]">当前用的是你改过的版本</span>}
          </p>
        </div>
        {data?.is_custom && (
          <button
            onClick={() => void handleReset()}
            disabled={resetting}
            className="shrink-0 rounded-md border border-[var(--color-border)] px-2.5 py-1 text-[11px] text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-tertiary)] disabled:opacity-50"
          >
            {resetting ? '恢复中…' : '恢复默认'}
          </button>
        )}
      </div>

      {loading ? (
        <p className="text-xs text-[var(--color-text-placeholder)]">加载中…</p>
      ) : (
        <>
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            rows={9}
            maxLength={4000}
            className="w-full resize-y rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-3 py-2 text-xs leading-6 text-[var(--color-text)] focus:border-[var(--color-accent)] focus:outline-none"
          />
          <div className="space-y-1 text-[11px]">
            <p className="text-[var(--color-text-tertiary)]">
              占位符：<code>{'{notes}'}</code> 笔记、<code>{'{fragments}'}</code> 碎片、
              <code>{'{plans}'}</code> 计划、<code>{'{day}'}</code> 日期 —— 生成时会被替换成当天的内容。
            </p>
            {noPlaceholders ? (
              <p className="text-[var(--color-danger,#ef4444)]">
                四个占位符都没有了：模型看不到任何当天的记录，只会写空话。
              </p>
            ) : missing.length > 0 ? (
              <p className="text-[var(--color-text-placeholder)]">
                缺少 {missing.join('、')}，对应内容不会出现在小结里。
              </p>
            ) : null}
          </div>
          <button
            onClick={() => void handleSave()}
            disabled={saving || !draft.trim()}
            className="rounded-md bg-[var(--color-accent)] px-3 py-1.5 text-xs text-white transition-opacity hover:opacity-90 disabled:opacity-50"
          >
            {saving ? '保存中…' : '保存写法'}
          </button>
        </>
      )}
    </div>
  )
}

/**
 * 润色要求（2026-11-27）。
 *
 * 为什么是「一段要求」而不是「三个动作各配提示词」：
 * 扩写/缩写是固定变换，不需要调；润色是最容易被用户嫌「改得不像我」的动作，
 * 只给它一个人工口子，200 字足够写清边界。
 */
function AssistInstructionCard() {
  const [data, setData] = useState<AssistInstruction | null>(null)
  const [draft, setDraft] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [resetting, setResetting] = useState(false)

  useEffect(() => {
    getAssistInstruction()
      .then((payload) => {
        setData(payload)
        setDraft(payload.instruction)
      })
      .catch(() => toast.error('加载润色要求失败'))
      .finally(() => setLoading(false))
  }, [])

  const handleSave = async () => {
    if (!draft.trim()) {
      toast.error('内容不能为空，想用默认请点「恢复默认」')
      return
    }
    setSaving(true)
    try {
      const res = await saveAssistInstruction(draft.trim())
      if (!res.data?.saved) {
        toast.error(res.message || '保存失败')
        return
      }
      setData((prev) => (prev ? { ...prev, instruction: draft.trim(), is_custom: true } : prev))
      toast.success('已保存')
    } catch {
      toast.error('保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  const handleReset = async () => {
    setResetting(true)
    try {
      const payload = await resetAssistInstruction()
      setData((prev) => (prev ? { ...prev, instruction: payload.instruction, is_custom: false } : prev))
      setDraft(payload.instruction)
      toast.success('已恢复默认')
    } catch {
      toast.error('恢复失败，请重试')
    } finally {
      setResetting(false)
    }
  }

  return (
    <div id="assist-instruction" className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-sm font-medium text-[var(--color-text)]">写作助手 · 润色要求</p>
          <p className="mt-1 text-xs text-[var(--color-text-tertiary)]">
            选中文字点「润色」时按这段要求改写。
            {data?.is_custom && <span className="ml-1 text-[var(--color-accent)]">当前用的是你改过的版本</span>}
          </p>
        </div>
        {data?.is_custom && (
          <button
            onClick={() => void handleReset()}
            disabled={resetting}
            className="shrink-0 rounded-md border border-[var(--color-border)] px-2.5 py-1 text-[11px] text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-tertiary)] disabled:opacity-50"
          >
            {resetting ? '恢复中…' : '恢复默认'}
          </button>
        )}
      </div>

      {loading ? (
        <p className="text-xs text-[var(--color-text-placeholder)]">加载中…</p>
      ) : (
        <>
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            rows={4}
            maxLength={200}
            className="w-full resize-y rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-3 py-2 text-xs leading-6 text-[var(--color-text)] focus:border-[var(--color-accent)] focus:outline-none"
          />
          <div className="flex items-center justify-between">
            <span className="text-[11px] text-[var(--color-text-placeholder)]">{draft.length}/200</span>
            <button
              onClick={() => void handleSave()}
              disabled={saving || !draft.trim()}
              className="rounded-md bg-[var(--color-accent)] px-3 py-1.5 text-xs text-white transition-opacity hover:opacity-90 disabled:opacity-50"
            >
              {saving ? '保存中…' : '保存'}
            </button>
          </div>
        </>
      )}
    </div>
  )
}

export default function Settings() {
  const { t } = useTranslation()
  const { theme, setTheme } = useThemeStore()
  const { lang, setLang } = useLanguageStore()

  // 从今日足迹的「调整写法」跳过来时滚到对应卡片（SPA 不会自动滚 hash）
  useEffect(() => {
    if (window.location.hash !== '#summary-prompt') return
    const el = document.getElementById('summary-prompt')
    const timer = window.setTimeout(() => el?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 150)
    return () => window.clearTimeout(timer)
  }, [])

  const handleLangChange = (newLang: 'zh-CN' | 'en-US') => {
    setLang(newLang)
    i18n.changeLanguage(newLang)
  }

  return (
    <div className="max-w-2xl mx-auto py-8 px-6">
      <h1 className="font-heading text-xl font-semibold text-[var(--color-text)] mb-8">{t('settings.title')}</h1>

      <div className="space-y-6">
        <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              {theme === 'light' ? <Sun size={18} className="text-[var(--color-text-secondary)]" /> : <Moon size={18} className="text-[var(--color-text-secondary)]" />}
              <div>
                <p className="text-sm font-medium text-[var(--color-text)]">{t('settings.theme')}</p>
                <p className="text-xs text-[var(--color-text-tertiary)]">{t(theme === 'light' ? 'settings.light' : 'settings.dark')}</p>
              </div>
            </div>
            <button
              onClick={() => setTheme(theme === 'light' ? 'dark' : 'light')}
              className={`relative w-12 h-6 rounded-full transition-colors ${theme === 'dark' ? 'bg-[var(--color-accent)]' : 'bg-[var(--color-bg-tertiary)]'}`}
            >
              <div className={`absolute top-0.5 w-5 h-5 rounded-full bg-white shadow-sm transition-transform ${theme === 'dark' ? 'translate-x-6' : 'translate-x-0.5'}`} />
            </button>
          </div>
        </div>

        <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <Languages size={18} className="text-[var(--color-text-secondary)]" />
              <div>
                <p className="text-sm font-medium text-[var(--color-text)]">{t('settings.language')}</p>
                <p className="text-xs text-[var(--color-text-tertiary)]">{lang === 'zh-CN' ? '中文' : 'English'}</p>
              </div>
            </div>
            <div className="flex gap-2">
              <button
                onClick={() => handleLangChange('zh-CN')}
                className={`px-3 py-1.5 text-xs rounded-md transition-colors ${lang === 'zh-CN' ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)]' : 'bg-[var(--color-bg-secondary)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)]'}`}
              >
                中文
              </button>
              <button
                onClick={() => handleLangChange('en-US')}
                className={`px-3 py-1.5 text-xs rounded-md transition-colors ${lang === 'en-US' ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)]' : 'bg-[var(--color-bg-secondary)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)]'}`}
              >
                English
              </button>
            </div>
          </div>
        </div>

        <ModelPanel />
        <SkillPanel />
        <ReviewRulesCard />
        <SummaryPromptCard />
        <AssistInstructionCard />
        <MemoryPanel />
      </div>
    </div>
  )
}
