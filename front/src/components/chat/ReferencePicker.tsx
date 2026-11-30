import { useEffect, useMemo, useRef, useState } from 'react'
import { BookOpen, FileText, Loader2, Search } from 'lucide-react'
import { notesApi } from '../../api/notes'
import { knowledgeApi } from '../../api/knowledge'
import type { Note, KnowledgeDocument } from '../../types/api'

/** 本轮附给模型的一份资料。只带「引用哪一份」，正文由后端按 user_id 取。 */
export interface ChatReference {
  kind: 'note' | 'document' | 'file'
  id?: string
  name?: string
  /** 界面展示用。真实标题以后端读到的为准 */
  title: string
  /** 次要说明：分类 / 切片数，帮用户确认「就是这份」 */
  hint?: string
}

interface Props {
  onPick: (ref: ChatReference) => void
  onClose: () => void
  /** 已经加进来的，避免重复添加同一条 */
  picked: ChatReference[]
}

type Tab = 'note' | 'document'

/**
 * 「引用笔记或文档」的选择器。
 *
 * 解决的是**用户指不到**：他明明知道是哪篇，但检索换了三次关键词都没命中。
 * 所以这里给两条路——按标题浏览，或者搜一句语义描述去撞。
 *
 * 笔记走 `/note/search` 是**向量检索**（不是标题 LIKE），能接受
 * 「我记得有篇讲 MySQL JSON 列的坑」这种说法；知识库文档数量少，
 * 本地按文件名过滤就够，不必多一次请求。
 */
export default function ReferencePicker({ onPick, onClose, picked }: Props) {
  const [tab, setTab] = useState<Tab>('note')
  const [q, setQ] = useState('')
  const [notes, setNotes] = useState<Note[]>([])
  const [docs, setDocs] = useState<KnowledgeDocument[]>([])
  const [loading, setLoading] = useState(true)
  const [searching, setSearching] = useState(false)
  const boxRef = useRef<HTMLDivElement>(null)

  // 知识库文档：一次拿全，之后本地过滤
  useEffect(() => {
    let alive = true
    knowledgeApi.list()
      .then((res) => { if (alive) setDocs(res.data?.documents ?? []) })
      .catch(() => { if (alive) setDocs([]) })
    return () => { alive = false }
  }, [])

  // 笔记：默认最近 12 篇；有关键词时走语义检索
  useEffect(() => {
    let alive = true
    const key = q.trim()

    if (!key) {
      setSearching(false)
      notesApi.list({ page_size: 12 })
        .then((res) => { if (alive) setNotes(res.data?.notes ?? []) })
        .catch(() => { if (alive) setNotes([]) })
        .finally(() => { if (alive) setLoading(false) })
      return () => { alive = false }
    }

    // 打字时不要每个字符都打一次向量检索
    setSearching(true)
    const timer = window.setTimeout(() => {
      notesApi.search(key)
        .then((res) => { if (alive) setNotes(res.data?.notes ?? []) })
        .catch(() => { if (alive) setNotes([]) })
        .finally(() => { if (alive) { setSearching(false); setLoading(false) } })
    }, 300)

    return () => { alive = false; window.clearTimeout(timer) }
  }, [q])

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

  const filteredDocs = useMemo(() => {
    const key = q.trim().toLowerCase()
    if (!key) return docs
    return docs.filter((d) => d.filename.toLowerCase().includes(key))
  }, [docs, q])

  const pickedKeys = new Set(picked.map((r) => `${r.kind}:${r.id ?? r.name}`))
  const rowClass =
    'flex w-full items-start gap-2.5 rounded-lg px-2 py-2 text-left transition-colors hover:bg-[var(--color-bg-secondary)] disabled:opacity-45'

  const tabs: { key: Tab; label: string; icon: typeof FileText }[] = [
    { key: 'note', label: '我的笔记', icon: FileText },
    { key: 'document', label: '知识库', icon: BookOpen },
  ]

  return (
    <div
      ref={boxRef}
      className="absolute bottom-full left-0 z-30 mb-2 w-[340px] overflow-hidden rounded-xl border border-[var(--color-border)] bg-[var(--color-card)] shadow-lg"
    >
      <div className="flex items-center gap-1 border-b border-[var(--color-border)] px-2 pt-2">
        {tabs.map((t) => {
          const Icon = t.icon
          return (
            <button
              key={t.key}
              onClick={() => setTab(t.key)}
              className={`flex items-center gap-1.5 rounded-t-md px-2.5 py-1.5 text-xs transition-colors ${
                tab === t.key
                  ? 'border-b-2 border-[var(--color-accent)] font-medium text-[var(--color-text)]'
                  : 'border-b-2 border-transparent text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]'
              }`}
            >
              <Icon size={12} />
              {t.label}
            </button>
          )
        })}
      </div>

      <div className="flex items-center gap-2 border-b border-[var(--color-border)] px-3 py-2.5">
        <Search size={14} className="shrink-0 text-[var(--color-text-placeholder)]" />
        <input
          autoFocus
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={tab === 'note' ? '搜一句，或按标题找' : '按文件名过滤'}
          className="w-full bg-transparent text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none"
        />
        {(loading || searching) && <Loader2 size={13} className="shrink-0 animate-spin text-[var(--color-text-tertiary)]" />}
      </div>

      <div className="max-h-[300px] overflow-y-auto p-1.5">
        {tab === 'note' && notes.map((n) => {
          const key = `note:${n.id}`
          return (
            <button
              key={n.id}
              onClick={() => onPick({ kind: 'note', id: n.id, title: n.title || '（无标题）', hint: n.category })}
              disabled={pickedKeys.has(key)}
              className={rowClass}
            >
              <FileText size={13} className="mt-0.5 shrink-0 text-[var(--color-text-tertiary)]" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[13px] text-[var(--color-text)]">{n.title || '（无标题）'}</span>
                <span className="mt-0.5 block truncate text-[11px] text-[var(--color-text-tertiary)]">
                  {pickedKeys.has(key) ? '已引用' : (n.category || '未分类')}
                </span>
              </span>
            </button>
          )
        })}

        {tab === 'document' && filteredDocs.map((d) => {
          const key = `document:${d.filename}`
          return (
            <button
              key={d.filename}
              onClick={() => onPick({ kind: 'document', name: d.filename, title: d.filename, hint: `${d.chunk_count} 段` })}
              disabled={pickedKeys.has(key)}
              className={rowClass}
            >
              <BookOpen size={13} className="mt-0.5 shrink-0 text-[var(--color-text-tertiary)]" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[13px] text-[var(--color-text)]">{d.filename}</span>
                <span className="mt-0.5 block truncate text-[11px] text-[var(--color-text-tertiary)]">
                  {pickedKeys.has(key) ? '已引用' : `${d.chunk_count} 段`}
                </span>
              </span>
            </button>
          )
        })}

        {tab === 'note' && !loading && notes.length === 0 && (
          <p className="py-6 text-center text-xs text-[var(--color-text-tertiary)]">
            {q.trim() ? '没搜到相关笔记' : '还没有笔记'}
          </p>
        )}
        {tab === 'document' && filteredDocs.length === 0 && (
          <p className="py-6 text-center text-xs text-[var(--color-text-tertiary)]">
            {docs.length === 0 ? '知识库里还没有文档' : '没有匹配的文件'}
          </p>
        )}
      </div>

      <p className="border-t border-[var(--color-border)] px-3 py-2 text-[11px] text-[var(--color-text-tertiary)]">
        只对这一条消息有效
      </p>
    </div>
  )
}
