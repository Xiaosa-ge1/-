import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { Loader2, AlertCircle, FileText, ArrowLeft, Trash2, Globe2, Pencil, Check, X } from 'lucide-react'
import { knowledgeApi } from '../../api/knowledge'
import type { KnowledgeDocumentDetail } from '../../types/api'
import AuthImage from '../common/AuthImage'

interface DocumentViewerProps {
  /**
   * 要看的文档。
   * 🔴 父组件必须传 `key={filename}`：切文档靠重挂载重置状态，
   *    这样 effect 里不需要同步 setState（会触发级联渲染）。
   */
  filename: string
  /**
   * 要定位的片段（2026-10-21）。
   *
   * 从 AI 回答的来源卡片跳过来时携带 —— 目的是定位到**被引用的那一段**，
   * 而不是只跳到文章开头让用户自己找。
   * 片段在 chunk 里是原文的连续子串，所以直接文本定位即可（无需后端返回位置）。
   */
  highlight?: string | null
  /** 从会话跳过来时的回程票；点它回那场对话 */
  onBack?: () => void
  onDelete?: () => void
  /** 保存编辑后通知父级：段数变了，左栏的统计要重拉 */
  onSaved?: () => void
  /** 网页来源；有值时标题显示「网页」并给出原链接 */
  sourceUrl?: string | null
}

/** 取片段的前若干字符做定位键 —— 后端片段可能被截断，尾部不一定与原文一致 */
function locateKey(snippet: string | null | undefined): string {
  if (!snippet) return ''
  const cleaned = snippet.replace(/\.{3}$/, '').trim()
  return cleaned.slice(0, 60)
}

/**
 * 文档正文阅读器（右侧栏）。
 *
 * 2026-11-23 从 `DocumentDetailDrawer` 抽出来改成内嵌：知识库改成两列后，
 * 正文是右栏常驻内容，不再是盖在列表上的抽屉。抽屉那套「打开/关闭 + 遮罩」
 * 与两列布局互相打架（遮罩会吞掉左栏点击）。
 */
export default function DocumentViewer({
  filename,
  highlight,
  onBack,
  onDelete,
  onSaved,
  sourceUrl,
}: DocumentViewerProps) {
  const { t } = useTranslation()
  const [detail, setDetail] = useState<KnowledgeDocumentDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(false)
  const contentRef = useRef<HTMLDivElement>(null)

  // ── 编辑态（2026-11-29）──
  // 整篇重注：保存时把整段正文送回后端重新切分。故意不用富文本编辑器，
  // 因为正文是切片拼接出来的纯文本，走 Markdown 解析会改动原有换行与空行。
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    let alive = true
    // ⚠️ 初始态（loading=true / detail=null）靠**父组件传 key** 重置。
    // 不在这里同步 setState：effect 里同步改状态会触发级联渲染（eslint 已拦）。
    knowledgeApi.detail(filename)
      .then((res) => { if (alive) setDetail(res.data) })
      .catch(() => { if (alive) setError(true) })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [filename])

  // 🔴 片段定位：内容渲染完成后，滚动到该片段并高亮
  useEffect(() => {
    if (!detail?.content) return
    const key = locateKey(highlight)
    if (!key) return
    const el = contentRef.current
    if (!el) return

    // 全文可能很长，DOM 里标不出来 ⇒ 退而求其次：按比例估算滚动位置
    const idx = detail.content.indexOf(key)
    if (idx < 0) return
    const ratio = idx / Math.max(1, detail.content.length)
    const ratioSpan = key.length / Math.max(1, detail.content.length)
    const target = el.scrollHeight * ratio - el.clientHeight * ratioSpan
    el.scrollTo({ top: Math.max(0, target), behavior: 'smooth' })
  }, [detail, highlight])

  // 高亮片段（内容不长时直接包 <mark>，长了就只滚动不渲染标记）
  const renderContent = () => {
    const text = detail?.content || ''
    const key = locateKey(highlight)
    if (!key) {
      return <pre className="text-sm text-[var(--color-text)] whitespace-pre-wrap font-sans leading-relaxed">{text}</pre>
    }
    const idx = text.indexOf(key)
    if (idx < 0) {
      return <pre className="text-sm text-[var(--color-text)] whitespace-pre-wrap font-sans leading-relaxed">{text}</pre>
    }
    return (
      <pre className="text-sm text-[var(--color-text)] whitespace-pre-wrap font-sans leading-relaxed">
        {text.slice(0, idx)}
        <mark className="bg-[var(--color-accent)]/15 text-[var(--color-text)] rounded-sm px-0.5">{key}</mark>
        {text.slice(idx + key.length)}
      </pre>
    )
  }

  const startEdit = () => {
    setDraft(detail?.content ?? '')
    setEditing(true)
  }

  const cancelEdit = () => {
    setEditing(false)
    setDraft('')
  }

  /**
   * 保存：后端整篇重新切分并重建向量。
   *
   * 保存成功后必须重拉 detail —— 段数、正文都以服务端拼出来的为准，
   * 本地直接乐观更新会跟「重新切分后的块」对不上。
   */
  const saveEdit = async () => {
    if (!detail || saving) return
    if (!draft.trim()) {
      toast.error('正文不能为空')
      return
    }
    setSaving(true)
    try {
      const res = await knowledgeApi.updateDocument(filename, draft)
      const next = await knowledgeApi.detail(filename)
      setDetail(next.data)
      setEditing(false)
      setDraft('')
      toast.success(res.message || '已保存')
      onSaved?.()
    } catch {
      // 失败时留在编辑态：用户刚改的字不能丢
      toast.error('保存失败，正文没变，请重试')
    } finally {
      setSaving(false)
    }
  }

  /**
   * 页数只用来告诉用户「这篇有多长」。
   *
   * 🔴 切片（chunk）不再给用户看（2026-11-25）：切分点是检索算法定的，
   * 用户既不能操作，也会困惑「这段为什么被切成两半」。
   * 片段信息保留在 `chunk_count` / 页码里，接口和评测照旧用 `chunks`。
   */
  const pageCount = (detail?.chunks ?? []).reduce(
    (max, chunk) => Math.max(max, chunk.page || 0),
    0,
  )

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center justify-between gap-3 border-b border-[var(--color-border)] px-6 py-4">
        <div className="flex min-w-0 items-center gap-2">
          {onBack && (
            <button
              onClick={onBack}
              title="返回会话"
              className="mr-1 flex shrink-0 items-center gap-1 rounded-md border border-[var(--color-border)] px-2 py-1 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-accent)]"
            >
              <ArrowLeft size={13} />
              返回会话
            </button>
          )}
          {sourceUrl ? (
            <Globe2 size={16} className="shrink-0 text-[var(--color-accent)]" />
          ) : (
            <FileText size={16} className="shrink-0 text-[var(--color-text-tertiary)]" />
          )}
          <p
            className="truncate text-base font-medium text-[var(--color-text)]"
            title={detail?.filename || filename}
          >
            {(detail?.filename || filename).replace(
              sourceUrl ? /-[0-9a-f]{8}\.md$/i : /$^/,
              '',
            )}
          </p>
          {sourceUrl && (
            <a
              href={sourceUrl}
              target="_blank"
              rel="noreferrer"
              title={sourceUrl}
              className="shrink-0 rounded border border-[var(--color-border)] px-1.5 py-0.5 text-[10px] text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]"
            >
              网页
            </a>
          )}
          {detail && (
            <span className="shrink-0 text-xs text-[var(--color-text-tertiary)]">
              {detail.chunk_count} 段{pageCount > 0 ? ` · ${pageCount} 页` : ''}
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {editing ? (
            <>
              <button
                onClick={cancelEdit}
                disabled={saving}
                className="flex items-center gap-1 rounded-md border border-[var(--color-border)] px-2.5 py-1 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-secondary)] disabled:opacity-50"
              >
                <X size={12} />
                取消
              </button>
              <button
                onClick={() => void saveEdit()}
                disabled={saving}
                className="flex items-center gap-1 rounded-md bg-[var(--color-accent)] px-2.5 py-1 text-xs text-white transition-opacity hover:opacity-90 disabled:opacity-50"
              >
                {saving ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                {saving ? '保存中' : '保存'}
              </button>
            </>
          ) : (
            <>
              {detail && (
                <button
                  onClick={startEdit}
                  title="编辑正文"
                  className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-accent)]"
                >
                  <Pencil size={15} />
                </button>
              )}
              {onDelete && (
                <button
                  onClick={onDelete}
                  title="删除文档"
                  className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-danger-bg)] hover:text-[var(--color-danger)]"
                >
                  <Trash2 size={15} />
                </button>
              )}
            </>
          )}
        </div>
      </div>

      <div ref={contentRef} className="flex-1 overflow-y-auto p-6">
        {editing ? (
          <div className="mx-auto flex h-full max-w-3xl flex-col">
            <p className="mb-2 shrink-0 text-[11px] leading-relaxed text-[var(--color-text-tertiary)]">
              保存后整篇重新切分并重建索引。原文里的图片不再关联，只保留文字。
            </p>
            <textarea
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              spellCheck={false}
              className="min-h-0 flex-1 resize-none rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] p-3 text-sm leading-relaxed text-[var(--color-text)] focus:border-[var(--color-accent)] focus:outline-none"
            />
            <p className="mt-1.5 shrink-0 text-[10px] text-[var(--color-text-placeholder)]">
              {draft.length} 字 · 文件名不变，文件夹归属保留
            </p>
          </div>
        ) : loading ? (
          <div className="flex items-center justify-center py-20">
            <Loader2 size={24} className="animate-spin text-[var(--color-text-tertiary)]" />
          </div>
        ) : error ? (
          <div className="flex flex-col items-center justify-center gap-2 py-20 text-[var(--color-text-tertiary)]">
            <AlertCircle size={20} />
            <span className="text-sm">{t('common.error')}</span>
          </div>
        ) : !detail ? null : (
          <div className="mx-auto max-w-3xl space-y-6">
            {detail.content && renderContent()}
            {detail.images.length > 0 && (
              <div className="space-y-4">
                {detail.images.map((img, i) => (
                  <AuthImage
                    key={i}
                    src={img}
                    alt={`Document image ${i + 1}`}
                    className="w-full rounded-lg border border-[var(--color-border)]"
                  />
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
