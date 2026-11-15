import { useRef, useState } from 'react'
import { X } from 'lucide-react'

interface TagInputProps {
  tags: string[]
  onChange: (tags: string[]) => void
  placeholder?: string
  /** 已有标签：输入时给建议，避免「RAG / 检索增强」这种同义分叉 */
  suggestions?: string[]
}

export default function TagInput({ tags, onChange, placeholder, suggestions = [] }: TagInputProps) {
  const [value, setValue] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  function addTag(raw: string) {
    const tag = raw.trim()
    if (!tag) return
    if (!tags.includes(tag)) {
      onChange([...tags, tag])
    }
    setValue('')
  }

  function removeTag(index: number) {
    onChange(tags.filter((_, i) => i !== index))
  }

  function handleKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault()
      addTag(value)
    } else if (e.key === 'Backspace' && !value && tags.length > 0) {
      removeTag(tags.length - 1)
    } else if (e.key === 'Escape') {
      setValue('')
    }
  }

  function handlePaste(e: React.ClipboardEvent) {
    const text = e.clipboardData.getData('text')
    if (!/[，,]/.test(text)) return
    e.preventDefault()
    const parts = text.split(/[，,]/).map((s) => s.trim()).filter(Boolean)
    const merged = [...tags]
    for (const p of parts) {
      if (p && !merged.includes(p)) merged.push(p)
    }
    onChange(merged)
  }

  const keyword = value.trim().toLowerCase()
  const matches = keyword
    ? suggestions
        .filter((s) => !tags.includes(s) && s.toLowerCase().includes(keyword))
        .slice(0, 6)
    : []

  return (
    <div className="relative">
      <div
        className="flex flex-wrap items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-secondary)] cursor-text focus-within:border-[var(--color-accent)] focus-within:ring-1 focus-within:ring-[var(--color-accent)] transition-all min-h-[28px]"
        onClick={() => inputRef.current?.focus()}
      >
        {tags.map((tag, i) => (
          <span
            key={tag}
            className="inline-flex items-center gap-1 px-2 py-0.5 text-xs rounded-full bg-[var(--color-accent-bg)] text-[var(--color-accent)]"
          >
            {tag}
            <button
              type="button"
              onClick={(e) => { e.stopPropagation(); removeTag(i) }}
              className="flex items-center justify-center hover:text-[var(--color-danger)] transition-colors"
            >
              <X size={12} />
            </button>
          </span>
        ))}
        <input
          ref={inputRef}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          placeholder={tags.length === 0 ? (placeholder || '添加标签...') : ''}
          className="flex-1 min-w-[80px] border-none outline-none bg-transparent text-xs text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)]"
        />
      </div>

      {matches.length > 0 && (
        <div className="absolute left-0 right-0 top-full mt-1 z-30 bg-[var(--color-card)] border border-[var(--color-border)] rounded-lg shadow-sm overflow-hidden">
          {matches.map((s) => (
            <button
              key={s}
              type="button"
              // 用 mousedown 而不是 click：blur 会先于 click 触发，下拉会提前消失
              onMouseDown={(e) => { e.preventDefault(); addTag(s) }}
              className="block w-full text-left px-3 py-1.5 text-xs text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]"
            >
              {s}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
