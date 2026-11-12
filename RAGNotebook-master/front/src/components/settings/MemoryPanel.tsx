import { useCallback, useEffect, useState } from 'react'
import { ArrowUpCircle, Brain, Loader2, Pencil, RefreshCw, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { memoryApi } from '../../api/memory'
import ConfirmDialog from '../common/ConfirmDialog'
import type { MemoryItem } from '../../types/api'

/**
 * Agent 记忆面板。
 *
 * 🔴 这个面板的存在理由是「可见可删」：记忆一旦不可见，用户就无法判断
 * Agent 是不是记住了错的东西，而错记忆比没有记忆更糟。
 *
 * 只展示不解释不做的事：这里没有「新增」入口 —— 记忆应该由 Agent 在推理中产生，
 * 手填一条只会变成另一份笔记。
 */

const TRUST_LABEL: Record<string, string> = {
  T0: '系统事实',
  T1: '你说过',
  T2: '推理结论',
  T3: '外部来源',
}

const VOLATILITY_LABEL: Record<string, string> = {
  high: '易变',
  medium: '会过时',
  low: '稳定',
}

function formatDate(value?: string | null): string {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return ''
  return `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')}`
}

export default function MemoryPanel() {
  const [items, setItems] = useState<MemoryItem[] | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [auditing, setAuditing] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<MemoryItem | null>(null)
  const [editing, setEditing] = useState<{
    id: string
    purpose: string
    content: string
    volatility: string
  } | null>(null)

  const load = useCallback(async () => {
    try {
      const data = await memoryApi.list()
      setItems(data.items)
    } catch {
      setItems([])
    }
  }, [])

  useEffect(() => {
    // 放到微任务里：load 一进来就会 setState，同步执行会触发级联渲染
    // （react-hooks/set-state-in-effect），与 NoteTrash 的写法保持一致
    void Promise.resolve().then(() => load())
  }, [load])

  const handlePromote = async (item: MemoryItem) => {
    setBusyId(item.id)
    try {
      const res = await memoryApi.promote(item.id)
      if (res.ok) {
        toast.success('已设为常驻，之后每次对话都会带上')
      } else {
        toast.error(res.message || '未能晋升')
      }
      await load()
    } catch {
      toast.error('操作失败')
    } finally {
      setBusyId(null)
    }
  }

  const handleDelete = async () => {
    if (!deleteTarget) return
    try {
      await memoryApi.remove(deleteTarget.id)
      toast.success('已忘记')
      await load()
    } catch {
      toast.error('删除失败')
    } finally {
      setDeleteTarget(null)
    }
  }

  const handleSaveEdit = async () => {
    if (!editing) return
    if (!editing.purpose.trim() || !editing.content.trim()) {
      toast.error('用途和结论都不能为空')
      return
    }
    setBusyId(editing.id)
    try {
      const res = await memoryApi.update(editing.id, {
        purpose: editing.purpose.trim(),
        content: editing.content.trim(),
        volatility: editing.volatility,
      })
      if (res.ok) {
        toast.success('已更新')
        setEditing(null)
        await load()
      } else {
        toast.error(res.message || '未修改')
      }
    } catch {
      toast.error('保存失败')
    } finally {
      setBusyId(null)
    }
  }

  const handleAudit = async (deep = false) => {
    setAuditing(true)
    try {
      const report = await memoryApi.audit(deep)
      const parts = [`检查 ${report.scanned} 条`]
      if (report.degraded) parts.push(`失效 ${report.degraded} 条`)
      if (report.promoted) parts.push(`新晋常驻 ${report.promoted} 条`)

      if (deep) {
        const d = report.deep
        if (!d || d.skipped === 'disabled') {
          toast.error('语义核验未开启：在 .env 里设 MEMORY_DEEP_AUDIT=1')
          await load()
          return
        }
        parts.push(`深查 ${d.checked} 条，判定矛盾 ${d.contradicted} 条`)
      }
      toast.success(parts.join('，') + '（报告不保存）')
      await load()
    } catch {
      toast.error('审计失败')
    } finally {
      setAuditing(false)
    }
  }

  const resident = (items ?? []).filter((m) => m.scope === 'l1')
  const learned = (items ?? []).filter((m) => m.scope === 'l2')
  const staleCount = (items ?? []).filter((m) => m.status !== 'active').length

  const renderItem = (item: MemoryItem) => {
    const isExternal = item.trust_level === 'T3'
    const isStale = item.status !== 'active'
    const canPromote = item.scope === 'l2' && !isExternal && item.volatility === 'low' && !isStale

    if (editing?.id === item.id) {
      return (
        <div key={item.id} className="space-y-2 rounded-md border border-[var(--color-accent)] p-3">
          <input
            value={editing.purpose}
            onChange={(e) => setEditing({ ...editing, purpose: e.target.value })}
            placeholder="用途：这条用来避免什么"
            className="w-full rounded border border-[var(--color-border)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs text-[var(--color-text)] outline-none focus:border-[var(--color-accent)]"
          />
          <textarea
            value={editing.content}
            onChange={(e) => setEditing({ ...editing, content: e.target.value })}
            rows={3}
            placeholder="结论本身"
            className="w-full resize-y rounded border border-[var(--color-border)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs text-[var(--color-text)] outline-none focus:border-[var(--color-accent)]"
          />
          <div className="flex items-center justify-between">
            <select
              value={editing.volatility}
              onChange={(e) => setEditing({ ...editing, volatility: e.target.value })}
              className="rounded border border-[var(--color-border)] bg-[var(--color-bg-primary)] px-2 py-1 text-xs text-[var(--color-text-secondary)] outline-none"
            >
              <option value="high">易变</option>
              <option value="medium">会过时</option>
              <option value="low" disabled={isExternal}>
                稳定{isExternal ? '（外部内容不可选）' : ''}
              </option>
            </select>
            <div className="flex gap-2">
              <button
                onClick={() => setEditing(null)}
                className="rounded px-2 py-1 text-xs text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-tertiary)]"
              >
                取消
              </button>
              <button
                onClick={() => void handleSaveEdit()}
                disabled={busyId === item.id}
                className="rounded bg-[var(--color-accent)] px-2.5 py-1 text-xs text-white disabled:opacity-50"
              >
                {busyId === item.id ? '保存中…' : '保存'}
              </button>
            </div>
          </div>
        </div>
      )
    }

    return (
      <div
        key={item.id}
        className={`rounded-md border p-3 ${
          isStale
            ? 'border-[var(--color-border)] bg-[var(--color-bg-secondary)] opacity-70'
            : 'border-[var(--color-border)]'
        }`}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium text-[var(--color-text)] break-words">{item.purpose}</p>
            <p className="mt-1 text-xs text-[var(--color-text-secondary)] leading-relaxed break-words">
              {item.content}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {canPromote && (
              <button
                onClick={() => void handlePromote(item)}
                disabled={busyId === item.id}
                title="设为常驻：之后每次对话都会带上这条"
                className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-tertiary)] hover:text-[var(--color-accent)] disabled:opacity-50"
              >
                {busyId === item.id ? <Loader2 size={14} className="animate-spin" /> : <ArrowUpCircle size={14} />}
              </button>
            )}
            <button
              onClick={() => setEditing({
                id: item.id,
                purpose: item.purpose,
                content: item.content,
                volatility: item.volatility,
              })}
              title="修订这条（改完会当作已确认）"
              className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-tertiary)] hover:text-[var(--color-accent)]"
            >
              <Pencil size={14} />
            </button>
            <button
              onClick={() => setDeleteTarget(item)}
              title="忘记这条"
              className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-tertiary)] hover:text-red-500"
            >
              <Trash2 size={14} />
            </button>
          </div>
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {item.scope === 'l1' && (
            <span className="rounded-full border border-[var(--color-accent)] bg-[var(--color-accent-bg)] px-2 py-0.5 text-[10px] text-[var(--color-accent)]">
              常驻
            </span>
          )}
          <span className="rounded-full border border-[var(--color-border)] px-2 py-0.5 text-[10px] text-[var(--color-text-tertiary)]">
            {TRUST_LABEL[item.trust_level] ?? item.trust_level}
          </span>
          <span className="rounded-full border border-[var(--color-border)] px-2 py-0.5 text-[10px] text-[var(--color-text-tertiary)]">
            {VOLATILITY_LABEL[item.volatility] ?? item.volatility}
          </span>
          <span className="text-[10px] text-[var(--color-text-tertiary)]">用到 {item.read_count} 次</span>
          {item.last_used_at && (
            <span className="text-[10px] text-[var(--color-text-tertiary)]">最近 {formatDate(item.last_used_at)}</span>
          )}
          {isStale && (
            <span className="rounded-full bg-red-500/10 px-2 py-0.5 text-[10px] text-red-500">
              待复核
            </span>
          )}
          {isExternal && (
            <span className="text-[10px] text-[var(--color-text-tertiary)]">外部内容不会进入常驻层</span>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Brain size={16} className="text-[var(--color-text-secondary)]" />
            <p className="text-sm font-medium text-[var(--color-text)]">Agent 记忆</p>
          </div>
          <p className="text-xs text-[var(--color-text-tertiary)] mt-1 leading-relaxed">
            它记的是<strong className="font-medium">排查出来的结论和踩过的坑</strong>，
            不是你的笔记，也不是能查到的东西（配置、数量、表结构都现查）。
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <button
            onClick={() => void handleAudit(false)}
            disabled={auditing}
            title="核验一遍：过期的、出处没了的、配置变了的会被标记"
            className="flex items-center gap-1.5 rounded-md border border-[var(--color-border)] px-2.5 py-1.5 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-tertiary)] disabled:opacity-50"
          >
            {auditing ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
            核验
          </button>
          <button
            onClick={() => void handleAudit(true)}
            disabled={auditing}
            title="让模型拿证据回头核对结论（默认关闭，每条约一次调用）"
            className="rounded-md border border-[var(--color-border)] px-2.5 py-1.5 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-tertiary)] disabled:opacity-50"
          >
            深查
          </button>
        </div>
      </div>

      {items === null ? (
        <p className="text-xs text-[var(--color-text-placeholder)]">加载中…</p>
      ) : items.length === 0 ? (
        <p className="text-xs text-[var(--color-text-placeholder)] leading-relaxed">
          还没有记忆。等它帮你排查过问题、做过判断之后，这里会出现几条结论。
        </p>
      ) : (
        <>
          <p className="text-xs text-[var(--color-text-tertiary)]">
            共 {items.length} 条：常驻 {resident.length} 条（每次对话都带上）· 经验库 {learned.length} 条（按需召回）
            {staleCount > 0 && ` · 待复核 ${staleCount} 条`}
          </p>

          {resident.length > 0 && (
            <div className="space-y-2">
              <p className="text-xs text-[var(--color-text-secondary)]">常驻层</p>
              {resident.map(renderItem)}
            </div>
          )}

          {learned.length > 0 && (
            <div className="space-y-2">
              <p className="text-xs text-[var(--color-text-secondary)]">经验库</p>
              {learned.map(renderItem)}
            </div>
          )}
        </>
      )}

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => { if (!open) setDeleteTarget(null) }}
        title="忘记这条记忆"
        message={`「${deleteTarget?.purpose ?? ''}」会被删除，之后不会再被带进对话。这一条删除不可恢复。`}
        variant="danger"
        confirmText="忘记"
        onConfirm={() => void handleDelete()}
      />
    </div>
  )
}
