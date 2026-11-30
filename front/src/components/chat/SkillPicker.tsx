import { useEffect, useMemo, useRef, useState } from 'react'
import { Search, BookMarked, ChevronRight, Loader2 } from 'lucide-react'
import { skillsApi, type SkillItem } from '../../api/skills'

interface Props {
  onPick: (skill: SkillItem) => void
  onManage: () => void
  onClose: () => void
}

/**
 * 对话框里的技能选择器。
 *
 * 只列**内置技能的当前版本**（用户改过就显示改过的），不支持新建 ——
 * 用户自建技能会和内置抢触发词，同一句话时好时坏，见 skill_router 的说明。
 *
 * 键盘：↑↓ 移动、Enter 选中、Esc 关闭。搜索框自动聚焦，不用先点一下。
 */
export default function SkillPicker({ onPick, onManage, onClose }: Props) {
  const [items, setItems] = useState<SkillItem[]>([])
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')
  const [cursor, setCursor] = useState(0)
  const boxRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let alive = true
    skillsApi.list()
      .then((list) => { if (alive) setItems(list) })
      .catch(() => { if (alive) setItems([]) })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [])

  const filtered = useMemo(() => {
    const k = q.trim().toLowerCase()
    if (!k) return items
    return items.filter((s) =>
      s.title.toLowerCase().includes(k)
      || s.description.toLowerCase().includes(k)
      || s.name.toLowerCase().includes(k)
      || s.triggers.some((t) => t.includes(k)),
    )
  }, [items, q])

  useEffect(() => { setCursor(0) }, [q])

  // 点面板外面就关掉。用 mousedown 而不是 click：拖选文字松手时不该触发关闭。
  // 触发按钮本身要排除 —— 否则「点 + 想关掉」会先被这里关掉、再被 onClick 打开。
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement
      if (target.closest('[data-skill-toggle]')) return
      if (boxRef.current && !boxRef.current.contains(target)) onClose()
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [onClose])

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') { e.preventDefault(); onClose(); return }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setCursor((c) => Math.min(c + 1, Math.max(filtered.length - 1, 0)))
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      setCursor((c) => Math.max(c - 1, 0))
      return
    }
    if (e.key === 'Enter') {
      e.preventDefault()
      const picked = filtered[cursor]
      if (picked) onPick(picked)
    }
  }

  return (
    <div
      ref={boxRef}
      className="absolute bottom-full left-0 z-30 mb-2 w-[320px] overflow-hidden rounded-xl border border-[var(--color-border)] bg-[var(--color-card)] shadow-lg"
    >
      <div className="flex items-center gap-2 border-b border-[var(--color-border)] px-3 py-2.5">
        <Search size={14} className="shrink-0 text-[var(--color-text-placeholder)]" />
        <input
          autoFocus
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="搜索技能"
          className="w-full bg-transparent text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none"
        />
      </div>

      <div className="max-h-[280px] overflow-y-auto p-1.5">
        {loading && (
          <div className="flex items-center justify-center gap-2 py-6 text-xs text-[var(--color-text-tertiary)]">
            <Loader2 size={13} className="animate-spin" />
            正在读取技能
          </div>
        )}

        {!loading && filtered.length === 0 && (
          <p className="py-6 text-center text-xs text-[var(--color-text-tertiary)]">
            {items.length === 0 ? '暂时没有可用技能' : '没有匹配的技能'}
          </p>
        )}

        {!loading && filtered.map((s, i) => (
          <button
            key={s.name}
            onClick={() => onPick(s)}
            onMouseEnter={() => setCursor(i)}
            className={`flex w-full items-start gap-2.5 rounded-lg px-2 py-2 text-left transition-colors ${
              i === cursor ? 'bg-[var(--color-bg-secondary)]' : 'hover:bg-[var(--color-bg-secondary)]'
            }`}
          >
            <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[var(--color-accent-bg)]">
              <BookMarked size={11} className="text-[var(--color-accent)]" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="flex items-center gap-1.5">
                <span className="truncate text-[13px] font-medium text-[var(--color-text)]">{s.title}</span>
                {s.customized && (
                  <span className="shrink-0 rounded bg-[var(--color-bg-tertiary)] px-1 py-0.5 text-[10px] text-[var(--color-text-tertiary)]">
                    已改
                  </span>
                )}
                {!s.enabled && (
                  <span className="shrink-0 rounded bg-[var(--color-bg-tertiary)] px-1 py-0.5 text-[10px] text-[var(--color-text-tertiary)]">
                    已关闭
                  </span>
                )}
              </span>
              <span className="mt-0.5 block truncate text-[11px] text-[var(--color-text-tertiary)]">
                {s.description}
              </span>
            </span>
          </button>
        ))}
      </div>

      <button
        onClick={onManage}
        className="flex w-full items-center justify-between border-t border-[var(--color-border)] px-3 py-2.5 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-secondary)]"
      >
        管理技能
        <ChevronRight size={12} className="text-[var(--color-text-tertiary)]" />
      </button>
    </div>
  )
}
