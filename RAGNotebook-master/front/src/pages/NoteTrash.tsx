import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowLeft, FileText, RotateCcw, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { notesApi } from '../api/notes'
import type { Note } from '../types/api'
import EmptyState from '../components/common/EmptyState'
import ConfirmDialog from '../components/common/ConfirmDialog'
import { plainExcerpt } from '../utils/markdown'

const PAGE_SIZE = 20
/** 与后端 TRASH_RETENTION_DAYS 保持一致：只影响「还剩几天」的展示文案 */
const RETENTION_DAYS = 30

/** 还剩几天被自动清理（按自然日向上取整，已过期显示 0） */
function daysLeft(deletedAt: string | null | undefined): number {
  if (!deletedAt) return 0
  const elapsed = (Date.now() - new Date(deletedAt).getTime()) / 86_400_000
  return Math.max(0, Math.ceil(RETENTION_DAYS - elapsed))
}

function formatDeletedAt(deletedAt: string | null | undefined): string {
  if (!deletedAt) return '未知时间'
  return new Date(deletedAt).toLocaleString('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

/**
 * 回收站（2026-11-12）。
 *
 * 删除已经改成软删，这里负责「恢复 / 彻底删除 / 清空」三个出口。
 * 页面只展示，不做任何自动操作 —— 清空和彻底删除都必须二次确认。
 */
export default function NoteTrash() {
  const navigate = useNavigate()
  const [notes, setNotes] = useState<Note[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [purgeTarget, setPurgeTarget] = useState<Note | null>(null)
  const [purgeAllOpen, setPurgeAllOpen] = useState(false)

  const load = useCallback(async (pageNum: number, append = false) => {
    setLoading(true)
    try {
      const res = await notesApi.trashList({ page: pageNum, page_size: PAGE_SIZE })
      const items = (res.data?.notes || []) as Note[]
      setNotes((prev) => (append ? [...prev, ...items] : items))
      setTotal(res.data?.total_count || 0)
      setPage(pageNum)
    } catch {
      toast.error('回收站加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    // 放到微任务里再调：load 一进来就 setLoading(true)，在 effect 里同步执行
    // 会触发「级联渲染」（react-hooks/set-state-in-effect）
    void Promise.resolve().then(() => load(1))
  }, [load])

  const handleRestore = async (note: Note) => {
    setBusyId(note.id)
    try {
      await notesApi.restore(note.id)
      setNotes((prev) => prev.filter((n) => n.id !== note.id))
      setTotal((prev) => Math.max(0, prev - 1))
      toast.success(`《${note.title || '无标题'}》已恢复`)
    } catch {
      toast.error('恢复失败')
    } finally {
      setBusyId(null)
    }
  }

  const handlePurge = async () => {
    if (!purgeTarget) return
    const target = purgeTarget
    setPurgeTarget(null)
    setBusyId(target.id)
    try {
      await notesApi.purge(target.id)
      setNotes((prev) => prev.filter((n) => n.id !== target.id))
      setTotal((prev) => Math.max(0, prev - 1))
      toast.success('已彻底删除')
    } catch {
      toast.error('彻底删除失败')
    } finally {
      setBusyId(null)
    }
  }

  const handlePurgeAll = async () => {
    setPurgeAllOpen(false)
    try {
      await notesApi.purgeAll()
      setNotes([])
      setTotal(0)
      toast.success('回收站已清空')
    } catch {
      toast.error('清空失败')
    }
  }

  return (
    <div className="max-w-4xl mx-auto py-8 px-6">
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-2">
          <button
            onClick={() => navigate('/notes')}
            className="flex items-center justify-center w-8 h-8 rounded-lg text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] transition-colors"
            title="返回笔记列表"
          >
            <ArrowLeft size={18} />
          </button>
          <h1 className="font-heading text-xl font-semibold text-[var(--color-text)]">回收站</h1>
          {total > 0 && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-[var(--color-bg-secondary)] text-[var(--color-text-secondary)]">
              {total}
            </span>
          )}
        </div>
        {total > 0 && (
          <button
            onClick={() => setPurgeAllOpen(true)}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-md border border-[var(--color-danger)] text-[var(--color-danger)] hover:bg-[var(--color-danger-bg)] transition-colors"
          >
            <Trash2 size={13} />
            清空回收站
          </button>
        )}
      </div>

      <p className="text-xs text-[var(--color-text-tertiary)] mb-6 ml-10">
        删除的笔记会在这里保留 {RETENTION_DAYS} 天，过期自动清理。恢复后原来的复习进度还在。
      </p>

      {notes.length === 0 && !loading ? (
        <EmptyState
          icon={<Trash2 size={48} />}
          message="回收站是空的"
          action={
            <button
              onClick={() => navigate('/notes')}
              className="px-4 py-2 text-sm rounded-md bg-[var(--color-accent)] text-white"
            >
              返回笔记列表
            </button>
          }
        />
      ) : (
        <div className="grid gap-3">
          {notes.map((note) => (
            <div
              key={note.id}
              className="px-5 py-4 rounded-lg bg-[var(--color-card)] border border-[var(--color-border)]"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex-1 min-w-0">
                  <h3 className="text-sm font-medium text-[var(--color-text)] truncate">
                    {note.title || '无标题'}
                    {note.note_type === 'fragment' && (
                      <span className="ml-2 text-[10px] font-normal px-1.5 py-0.5 rounded bg-[var(--color-bg-secondary)] text-[var(--color-text-tertiary)]">
                        碎片
                      </span>
                    )}
                  </h3>
                  <p className="text-xs text-[var(--color-text-secondary)] line-clamp-2 mt-1">
                    {plainExcerpt(note.content || '', 160) || '（无正文）'}
                  </p>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    onClick={() => void handleRestore(note)}
                    disabled={busyId === note.id}
                    className="flex items-center gap-1 px-2.5 py-1 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] disabled:opacity-40 transition-colors"
                  >
                    <RotateCcw size={12} />
                    恢复
                  </button>
                  <button
                    onClick={() => setPurgeTarget(note)}
                    disabled={busyId === note.id}
                    className="flex items-center gap-1 px-2.5 py-1 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-tertiary)] hover:border-[var(--color-danger)] hover:text-[var(--color-danger)] disabled:opacity-40 transition-colors"
                  >
                    <Trash2 size={12} />
                    彻底删除
                  </button>
                </div>
              </div>
              <div className="flex items-center gap-2 mt-2 text-[11px] text-[var(--color-text-tertiary)]">
                <span>删除于 {formatDeletedAt(note.deleted_at)}</span>
                <span>·</span>
                <span>{daysLeft(note.deleted_at)} 天后自动清理</span>
              </div>
            </div>
          ))}
        </div>
      )}

      {notes.length < total && (
        <div className="flex justify-center mt-4">
          <button
            onClick={() => void load(page + 1, true)}
            disabled={loading}
            className="px-4 py-2 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] disabled:opacity-40"
          >
            {loading ? '加载中…' : '加载更多'}
          </button>
        </div>
      )}

      {loading && notes.length === 0 && (
        <div className="flex justify-center py-8">
          <div className="w-5 h-5 border-2 border-[var(--color-border)] border-t-[var(--color-accent)] rounded-full animate-spin" />
        </div>
      )}

      <ConfirmDialog
        open={Boolean(purgeTarget)}
        onOpenChange={(open) => { if (!open) setPurgeTarget(null) }}
        title="彻底删除"
        message={`《${purgeTarget?.title || '无标题'}》将被永久删除，正文、向量和复习记录都不会保留，无法恢复。`}
        variant="danger"
        confirmText="彻底删除"
        onConfirm={() => void handlePurge()}
      />

      <ConfirmDialog
        open={purgeAllOpen}
        onOpenChange={setPurgeAllOpen}
        title="清空回收站"
        message={`回收站里的 ${total} 篇笔记将被永久删除，无法恢复。`}
        variant="danger"
        confirmText="清空"
        onConfirm={() => void handlePurgeAll()}
      />

      <div className="flex items-center gap-1.5 mt-8 text-[11px] text-[var(--color-text-tertiary)]">
        <FileText size={11} />
        这里的笔记不会出现在列表、搜索和每日回顾里。
      </div>
    </div>
  )
}
