import { useCallback, useEffect, useState } from 'react'
import { BookMarked, Loader2, RotateCcw } from 'lucide-react'
import { toast } from 'sonner'
import { skillsApi, type SkillDetail, type SkillItem } from '../../api/skills'
import ConfirmDialog from '../common/ConfirmDialog'

/**
 * AI 能力（技能）面板。
 *
 * 技能是「做事的口径」：周报取哪几天、会议纪要抽哪几类、哪些内容不该写。
 * 它不含新能力，取数仍然是 find_notes 那些工具，所以这里没有「新建」——
 * 自己造一个技能会和内置的抢触发词，同一句话时好时坏（见 skill_router 说明）。
 *
 * 能做的只有两件：改内置的那份、暂时关掉它。
 * 「恢复默认」永远是删掉覆盖行，不是覆盖成另一份内容 —— 所以不会丢数据到无法回退。
 */

const splitTriggers = (text: string) =>
  text.split(/[,，、|\n]/).map((s) => s.trim()).filter(Boolean)

const errMsg = (e: unknown, fallback: string) =>
  (e as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

interface Editing {
  name: string
  title: string
  description: string
  triggersText: string
  body: string
  builtinBody: string
  customized: boolean
  enabled: boolean
}

function toEditing(d: SkillDetail): Editing {
  return {
    name: d.name,
    title: d.title,
    description: d.description,
    triggersText: d.triggers.join('、'),
    body: d.body,
    builtinBody: d.builtin.body,
    customized: d.customized,
    enabled: d.enabled,
  }
}

function Switch({ on, onChange, disabled }: { on: boolean; onChange: () => void; disabled?: boolean }) {
  return (
    <button
      onClick={onChange}
      disabled={disabled}
      aria-pressed={on}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors disabled:opacity-50 ${
        on ? 'bg-[var(--color-accent)]' : 'bg-[var(--color-bg-tertiary)]'
      }`}
    >
      <span
        className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-transform ${
          on ? 'translate-x-[18px]' : 'translate-x-0.5'
        }`}
      />
    </button>
  )
}

export default function SkillPanel() {
  const [items, setItems] = useState<SkillItem[] | null>(null)
  const [editing, setEditing] = useState<Editing | null>(null)
  const [showBuiltin, setShowBuiltin] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [resetTarget, setResetTarget] = useState<Editing | null>(null)

  const load = useCallback(async () => {
    try {
      setItems(await skillsApi.list())
    } catch {
      setItems([])
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const openEditor = async (name: string) => {
    if (editing?.name === name) { setEditing(null); return }
    setBusy(name)
    try {
      setEditing(toEditing(await skillsApi.detail(name)))
      setShowBuiltin(false)
    } catch {
      toast.error('打不开这个技能，请重试')
    } finally {
      setBusy(null)
    }
  }

  const handleToggle = async (item: SkillItem) => {
    const next = !item.enabled
    // 先改界面：开关是高频小动作，等一个来回会显得卡
    setItems((prev) => prev?.map((i) => (i.name === item.name ? { ...i, enabled: next } : i)) ?? prev)
    try {
      await skillsApi.toggle(item.name, next)
    } catch (e) {
      setItems((prev) => prev?.map((i) => (i.name === item.name ? { ...i, enabled: item.enabled } : i)) ?? prev)
      toast.error(errMsg(e, '切换失败，请重试'))
    }
  }

  const handleSave = async () => {
    if (!editing) return
    setSaving(true)
    try {
      await skillsApi.save(editing.name, {
        description: editing.description,
        triggers: splitTriggers(editing.triggersText),
        body: editing.body,
        enabled: editing.enabled,
      })
      toast.success('已保存，之后按你这一版执行')
      await load()
      setEditing(toEditing(await skillsApi.detail(editing.name)))
    } catch (e) {
      toast.error(errMsg(e, '保存失败，请重试'))
    } finally {
      setSaving(false)
    }
  }

  const handleReset = async (target: Editing) => {
    setSaving(true)
    try {
      await skillsApi.reset(target.name)
      toast.success('已恢复默认')
      await load()
      setEditing(toEditing(await skillsApi.detail(target.name)))
    } catch (e) {
      toast.error(errMsg(e, '恢复失败，请重试'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
      <div className="flex items-start gap-3">
        <BookMarked size={18} className="mt-0.5 shrink-0 text-[var(--color-text-secondary)]" />
        <div className="min-w-0">
          <p className="text-sm font-medium text-[var(--color-text)]">AI 能力</p>
          <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)]">
            AI 做这几类事时会照固定口径办，不用你每次交代格式。可以按自己的习惯改，改坏了能恢复。
          </p>
        </div>
      </div>

      {items === null && (
        <div className="flex items-center justify-center gap-2 py-6 text-xs text-[var(--color-text-tertiary)]">
          <Loader2 size={13} className="animate-spin" />
          正在读取
        </div>
      )}

      {items?.length === 0 && (
        <p className="py-4 text-center text-xs text-[var(--color-text-tertiary)]">暂时没有可用技能</p>
      )}

      <div className="space-y-2">
        {items?.map((item) => (
          <div
            key={item.name}
            className={`rounded-md border p-3 transition-colors ${
              editing?.name === item.name
                ? 'border-[var(--color-accent)]'
                : 'border-[var(--color-border)]'
            }`}
          >
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <p className={`text-sm font-medium ${item.enabled ? 'text-[var(--color-text)]' : 'text-[var(--color-text-tertiary)]'}`}>
                    {item.title}
                  </p>
                  {item.customized && (
                    <span className="rounded bg-[var(--color-bg-tertiary)] px-1.5 py-0.5 text-[10px] text-[var(--color-text-tertiary)]">
                      已改
                    </span>
                  )}
                  {!item.enabled && (
                    <span className="rounded bg-[var(--color-bg-tertiary)] px-1.5 py-0.5 text-[10px] text-[var(--color-text-tertiary)]">
                      已关闭
                    </span>
                  )}
                </div>
                <p className="mt-1 text-xs leading-relaxed text-[var(--color-text-secondary)]">
                  {item.description}
                </p>
                <div className="mt-2 flex flex-wrap gap-1">
                  {item.triggers.length > 0 ? (
                    item.triggers.map((t) => (
                      <span
                        key={t}
                        className="rounded bg-[var(--color-bg-tertiary)] px-1.5 py-0.5 text-[10px] text-[var(--color-text-tertiary)]"
                      >
                        {t}
                      </span>
                    ))
                  ) : (
                    <span className="text-[10px] text-[var(--color-text-tertiary)]">
                      没有触发词，只能从对话框里手动选
                    </span>
                  )}
                </div>
              </div>

              <div className="flex shrink-0 items-center gap-2">
                <button
                  onClick={() => void openEditor(item.name)}
                  disabled={busy === item.name}
                  className="rounded border border-[var(--color-border)] px-2 py-1 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-secondary)] disabled:opacity-50"
                >
                  {editing?.name === item.name ? '收起' : '修改'}
                </button>
                <Switch on={item.enabled} onChange={() => void handleToggle(item)} />
              </div>
            </div>

            {editing?.name === item.name && (
              <div className="mt-3 space-y-3 border-t border-[var(--color-border)] pt-3">
                <div>
                  <label className="text-[11px] text-[var(--color-text-tertiary)]">一句话说明</label>
                  <input
                    value={editing.description}
                    onChange={(e) => setEditing({ ...editing, description: e.target.value })}
                    maxLength={60}
                    className="mt-1 w-full rounded border border-[var(--color-border)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs text-[var(--color-text)] outline-none focus:border-[var(--color-accent)]"
                  />
                </div>

                <div>
                  <label className="text-[11px] text-[var(--color-text-tertiary)]">触发词</label>
                  <input
                    value={editing.triggersText}
                    onChange={(e) => setEditing({ ...editing, triggersText: e.target.value })}
                    placeholder="用逗号或顿号分隔"
                    className="mt-1 w-full rounded border border-[var(--color-border)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs text-[var(--color-text)] outline-none focus:border-[var(--color-accent)]"
                  />
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {splitTriggers(editing.triggersText).map((t) => (
                      <span
                        key={t}
                        className="rounded bg-[var(--color-bg-tertiary)] px-1.5 py-0.5 text-[10px] text-[var(--color-text-tertiary)]"
                      >
                        {t}
                      </span>
                    ))}
                  </div>
                  <p className="mt-1 text-[10px] text-[var(--color-text-tertiary)]">
                    说到这些词就会自动照这套口径办。删光就只能从对话框里手动选它。
                  </p>
                </div>

                <div>
                  <div className="flex items-center justify-between">
                    <label className="text-[11px] text-[var(--color-text-tertiary)]">做法说明</label>
                    <button
                      onClick={() => setShowBuiltin((v) => !v)}
                      className="text-[10px] text-[var(--color-accent)] hover:underline"
                    >
                      {showBuiltin ? '收起原文' : '对照原文'}
                    </button>
                  </div>
                  <div className={`mt-1 grid grid-cols-1 gap-2 ${showBuiltin ? 'sm:grid-cols-2' : ''}`}>
                    <textarea
                      value={editing.body}
                      onChange={(e) => setEditing({ ...editing, body: e.target.value })}
                      rows={14}
                      className="w-full resize-y rounded border border-[var(--color-border)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs leading-relaxed text-[var(--color-text)] outline-none focus:border-[var(--color-accent)]"
                    />
                    {showBuiltin && (
                      <div className="max-h-[320px] overflow-y-auto rounded border border-dashed border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-2 py-1.5">
                        <p className="mb-1 text-[10px] text-[var(--color-text-tertiary)]">内置原文（只读）</p>
                        <pre className="whitespace-pre-wrap break-words text-[11px] leading-relaxed text-[var(--color-text-secondary)]">
                          {editing.builtinBody}
                        </pre>
                      </div>
                    )}
                  </div>
                  <p className="mt-1 text-[10px] text-[var(--color-text-tertiary)]">
                    这段是给 AI 看的做法说明，照着原来的小标题改就行，不用管格式。
                  </p>
                </div>

                <div className="flex items-center justify-between pt-1">
                  <div>
                    {editing.customized && (
                      <button
                        onClick={() => setResetTarget(editing)}
                        disabled={saving}
                        className="flex items-center gap-1 rounded px-2 py-1 text-xs text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-tertiary)] disabled:opacity-50"
                      >
                        <RotateCcw size={11} />
                        恢复默认
                      </button>
                    )}
                  </div>
                  <div className="flex gap-2">
                    <button
                      onClick={() => setEditing(null)}
                      className="rounded px-2 py-1 text-xs text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-tertiary)]"
                    >
                      取消
                    </button>
                    <button
                      onClick={() => void handleSave()}
                      disabled={saving || !editing.body.trim()}
                      className="rounded bg-[var(--color-accent)] px-2.5 py-1 text-xs text-white transition-colors hover:bg-blue-700 disabled:opacity-50"
                    >
                      {saving ? '保存中…' : '保存'}
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        ))}
      </div>

      <ConfirmDialog
        open={resetTarget !== null}
        onOpenChange={(open) => { if (!open) setResetTarget(null) }}
        title="恢复默认？"
        message={`你为「${resetTarget?.title ?? ''}」做的修改会被清掉，回到内置那一版。之后还能再改回来。`}
        confirmText="恢复默认"
        variant="danger"
        onConfirm={() => { if (resetTarget) void handleReset(resetTarget) }}
      />
    </div>
  )
}
