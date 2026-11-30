import { useEffect, useRef } from 'react'
import { BookMarked, FileText, Paperclip } from 'lucide-react'

interface Props {
  onPickSkill: () => void
  onPickReference: () => void
  onPickFile: () => void
  onClose: () => void
  /** 上传中：避免用户连点两次上传出两份附件 */
  uploading?: boolean
}

/**
 * 输入框左下角 `+` 弹出的菜单。
 *
 * 只有三项，而且**刻意分成两类**：技能是「这件事按什么口径做」，
 * 另外两项是「这一轮看什么材料」。前者改的是写法，后者改的是依据，
 * 混在一个列表里用户分不清，所以用分割线隔开。
 */
export default function ChatPlusMenu({
  onPickSkill,
  onPickReference,
  onPickFile,
  onClose,
  uploading = false,
}: Props) {
  const boxRef = useRef<HTMLDivElement>(null)

  // 点外面关掉。排除触发按钮本身 —— 否则「点 + 想关闭」会先被这里关、
  // 再被 onClick 打开，看起来像关不掉。
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement
      if (target.closest('[data-chat-plus-toggle]')) return
      if (boxRef.current && !boxRef.current.contains(target)) onClose()
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [onClose])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  const itemClass =
    'flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13px] text-[var(--color-text)] transition-colors hover:bg-[var(--color-bg-secondary)] disabled:opacity-50'

  return (
    <div
      ref={boxRef}
      className="absolute bottom-full left-0 z-30 mb-2 w-[210px] rounded-xl border border-[var(--color-border)] bg-[var(--color-card)] p-1.5 shadow-lg"
    >
      <button onClick={onPickFile} disabled={uploading} className={itemClass}>
        <Paperclip size={14} className="shrink-0 text-[var(--color-text-secondary)]" />
        {uploading ? '正在读取文件…' : '上传文件'}
      </button>
      <button onClick={onPickReference} className={itemClass}>
        <FileText size={14} className="shrink-0 text-[var(--color-text-secondary)]" />
        引用笔记或文档
      </button>

      <div className="my-1 border-t border-[var(--color-border)]" />

      <button onClick={onPickSkill} className={itemClass}>
        <BookMarked size={14} className="shrink-0 text-[var(--color-text-secondary)]" />
        选一个技能
      </button>
    </div>
  )
}
