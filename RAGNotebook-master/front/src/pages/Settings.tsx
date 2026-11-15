import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Sun, Moon, Languages } from 'lucide-react'
import { toast } from 'sonner'
import { useThemeStore } from '../stores/useThemeStore'
import { useLanguageStore } from '../stores/useLanguageStore'
import { reviewApi } from '../api/review'
import { notesApi } from '../api/notes'
import MemoryPanel from '../components/settings/MemoryPanel'
import ModelPanel from '../components/settings/ModelPanel'
import SkillPanel from '../components/settings/SkillPanel'
import type { ReviewRecomputeResult, ReviewSettings } from '../types/api'
import i18n from '../i18n'

const CATEGORY_OPTIONS = [
  { value: 'study', label: '学习' },
  { value: 'project', label: '技术' },
  { value: 'work', label: '工作' },
  { value: 'life', label: '生活' },
  { value: 'other', label: '其他' },
]

type SettingsPatch = Partial<Omit<ReviewSettings, 'is_custom'>>

/** 把用户输入的「逗号/顿号分隔」拆成数组，顺便去掉空白和空项 */
function splitList(text: string): string[] {
  return text.split(/[,，、\n]/).map((s) => s.trim()).filter(Boolean)
}

function ReviewRulesCard() {
  const [settings, setSettings] = useState<ReviewSettings | null>(null)
  const [tagText, setTagText] = useState('')
  const [keywordText, setKeywordText] = useState('')
  const [saving, setSaving] = useState(false)
  const [preview, setPreview] = useState<ReviewRecomputeResult | null>(null)
  const [busy, setBusy] = useState(false)
  /** 用户已有的标签：手打容易写出「背/背诵」这种同义不同名，直接给候选 */
  const [knownTags, setKnownTags] = useState<{ name: string; count: number }[]>([])

  useEffect(() => {
    reviewApi.getSettings()
      .then((s) => {
        setSettings(s)
        setTagText(s.enabled_tags.join('、'))
        setKeywordText(s.enabled_keywords.join('、'))
      })
      .catch(() => toast.error('加载复习规则失败'))
    notesApi.getTags().then((d) => setKnownTags(d.items)).catch(() => {})
  }, [])

  const patch = (p: SettingsPatch) => {
    setSettings((prev) => (prev ? { ...prev, ...p } : prev))
    setPreview(null)
  }

  const toggleCategory = (value: string) => {
    if (!settings) return
    const next = settings.enabled_categories.includes(value)
      ? settings.enabled_categories.filter((c) => c !== value)
      : [...settings.enabled_categories, value]
    patch({ enabled_categories: next })
  }

  const payload = (): SettingsPatch => ({
    enabled_categories: settings?.enabled_categories ?? [],
    enabled_tags: splitList(tagText),
    enabled_keywords: splitList(keywordText),
    default_question_count: settings?.default_question_count ?? 3,
  })

  const handleSave = async () => {
    setSaving(true)
    try {
      setSettings(await reviewApi.updateSettings(payload()))
      toast.success('默认规则已保存，只影响此后新建的笔记')
    } catch {
      toast.error('保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  const handlePreview = async () => {
    setBusy(true)
    try {
      setPreview(await reviewApi.recompute(true))
    } catch {
      toast.error('预览失败，请重试')
    } finally {
      setBusy(false)
    }
  }

  const handleApply = async () => {
    setBusy(true)
    try {
      const result = await reviewApi.recompute(false)
      setPreview(result)
      toast.success(`已补齐 ${result.enabled} 篇，到期日分散到未来 7 天`)
    } catch {
      toast.error('补齐失败，请重试')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-5">
      <div>
        <p className="text-sm font-medium text-[var(--color-text)]">复习默认规则</p>
        <p className="text-xs text-[var(--color-text-tertiary)] mt-1">
          只影响<strong className="font-medium">新建笔记</strong>，不改已有的。
        </p>
      </div>

      {!settings ? (
        <p className="text-xs text-[var(--color-text-placeholder)]">加载中…</p>
      ) : (
        <>
          <div className="space-y-2">
            <p className="text-xs text-[var(--color-text-secondary)]">默认加入的分类</p>
            <div className="flex flex-wrap gap-2">
              {CATEGORY_OPTIONS.map((cat) => {
                const on = settings.enabled_categories.includes(cat.value)
                return (
                  <label
                    key={cat.value}
                    className={`flex items-center gap-1.5 px-2.5 py-1 text-xs rounded-full border cursor-pointer transition-colors ${
                      on
                        ? 'border-[var(--color-accent)] text-[var(--color-accent)] bg-[var(--color-accent-bg)]'
                        : 'border-[var(--color-border)] text-[var(--color-text-tertiary)]'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={on}
                      onChange={() => toggleCategory(cat.value)}
                      className="sr-only"
                    />
                    {cat.label}
                  </label>
                )
              })}
            </div>
          </div>

          <div className="space-y-2">
            <p className="text-xs text-[var(--color-text-secondary)]">标签 / 关键词</p>
            <input
              value={tagText}
              onChange={(e) => { setTagText(e.target.value); setPreview(null) }}
              placeholder="标签，精确匹配。例：要背、面试"
              className="w-full px-2.5 py-1.5 text-xs rounded-md bg-[var(--color-bg-secondary)] border border-[var(--color-border)] text-[var(--color-text)] outline-none focus:border-[var(--color-accent)]"
            />
            {knownTags.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {knownTags.slice(0, 16).map((t) => {
                  const picked = splitList(tagText).includes(t.name)
                  return (
                    <button
                      key={t.name}
                      type="button"
                      onClick={() => {
                        if (picked) {
                          setTagText(splitList(tagText).filter((x) => x !== t.name).join('、'))
                        } else {
                          const next = splitList(tagText)
                          next.push(t.name)
                          setTagText(next.join('、'))
                        }
                        setPreview(null)
                      }}
                      className={`px-2 py-0.5 text-[11px] rounded-full transition-colors ${
                        picked
                          ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)]'
                          : 'bg-[var(--color-bg-secondary)] text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-tertiary)]'
                      }`}
                    >
                      {t.name}
                    </button>
                  )
                })}
              </div>
            )}
            <input
              value={keywordText}
              onChange={(e) => { setKeywordText(e.target.value); setPreview(null) }}
              placeholder="标题或标签含这些词，逗号分隔。例：RAG、架构"
              className="w-full px-2.5 py-1.5 text-xs rounded-md bg-[var(--color-bg-secondary)] border border-[var(--color-border)] text-[var(--color-text)] outline-none focus:border-[var(--color-accent)]"
            />
          </div>

          <div className="flex items-center gap-3 flex-wrap">
            <label className="text-xs text-[var(--color-text-secondary)]">每篇默认题数</label>
            <input
              type="number"
              min={1}
              max={10}
              value={settings.default_question_count}
              onChange={(e) => patch({ default_question_count: Math.min(10, Math.max(1, Number(e.target.value) || 1)) })}
              className="w-16 px-2 py-1 text-xs rounded-md bg-[var(--color-bg-secondary)] border border-[var(--color-border)] text-[var(--color-text)] outline-none"
            />
          </div>

          <button
            onClick={handleSave}
            disabled={saving}
            className="px-3 py-1.5 text-xs rounded-md bg-[var(--color-accent)] text-white hover:opacity-90 disabled:opacity-50"
          >
            {saving ? '保存中…' : '保存规则'}
          </button>
        </>
      )}

      <div className="border-t border-[var(--color-divider)] pt-4 space-y-2">
        <p className="text-xs font-medium text-[var(--color-text-secondary)]">按当前规则补齐已有笔记</p>
        <p className="text-xs text-[var(--color-text-placeholder)]">
          只开不关；过期的分散到未来 7 天。
        </p>
        <div className="flex gap-2 pt-1">
          <button
            onClick={handlePreview}
            disabled={busy}
            className="px-3 py-1.5 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)] disabled:opacity-50"
          >
            预览影响
          </button>
          <button
            onClick={handleApply}
            disabled={busy || !preview || preview.would_enable === 0}
            className="px-3 py-1.5 text-xs rounded-md bg-[var(--color-accent)] text-white hover:opacity-90 disabled:opacity-40"
          >
            确认补齐
          </button>
        </div>
        {preview && (
          <div className="text-[11px] text-[var(--color-text-secondary)] bg-[var(--color-bg-secondary)] rounded-md px-3 py-2 space-y-1">
            <p>
              命中 {preview.matched} 篇，{preview.dry_run ? '将打开' : '已打开'} {preview.would_enable} 篇，
              {preview.overdue_spread} 条已逾期记录会重新排期。
            </p>
            {preview.sample.length > 0 && (
              <p className="text-[var(--color-text-placeholder)]">例如：{preview.sample.join('、')}</p>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

export default function Settings() {
  const { t } = useTranslation()
  const { theme, setTheme } = useThemeStore()
  const { lang, setLang } = useLanguageStore()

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
        <MemoryPanel />
      </div>
    </div>
  )
}
