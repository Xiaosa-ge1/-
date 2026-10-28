import { useEffect, useRef, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import { useTranslation } from 'react-i18next'
import { X, Loader2, AlertCircle, FileText, ArrowLeft } from 'lucide-react'
import { knowledgeApi } from '../../api/knowledge'
import type { KnowledgeDocumentDetail } from '../../types/api'
import AuthImage from '../common/AuthImage'

interface DocumentDetailDrawerProps {
  filename: string | null
  onClose: () => void
  /**
   * 🔴 要定位的片段（2026-10-21）。
   *
   * 从 AI 回答的来源卡片跳过来时携带 —— 目的是**定位到被引用的那一段**，
   * 而不是只跳到文章开头让用户自己找。
   * 片段在 chunk 里是原文的连续子串，所以直接文本定位即可（无需后端返回位置）。
   */
  highlight?: string | null
  /**
   * 回程票（2026-10-28）：从 AI 会话的来源卡片跳过来时给出，
   * 点它回到那场对话。
   *
   * 🔴 必须放在抽屉**内部** —— 抽屉是模态的，全屏遮罩会吞掉页面其它按钮的点击
   * （实测 `bg-black/40` 遮罩拦截 pointer events，页头那个「返回」在抽屉打开时点不到）。
   */
  onBack?: () => void
}

type Tab = 'content' | 'chunks'

/** 取片段的前若干字符做定位键 —— 后端片段可能被截断，尾部不一定与原文一致 */
function locateKey(snippet: string | null | undefined): string {
  if (!snippet) return ''
  const cleaned = snippet.replace(/\.{3}$/, '').trim()
  return cleaned.slice(0, 60)
}

export default function DocumentDetailDrawer({ filename, onClose, highlight, onBack }: DocumentDetailDrawerProps) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<Tab>('content')
  const [detail, setDetail] = useState<KnowledgeDocumentDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(false)
  const contentRef = useRef<HTMLPreElement>(null)

  useEffect(() => {
    if (!filename) {
      setDetail(null)
      return
    }
    setLoading(true)
    setError(false)
    setTab('content')
    knowledgeApi.detail(filename)
      .then((res) => setDetail(res.data))
      .catch(() => setError(true))
      .finally(() => setLoading(false))
  }, [filename])

  // 🔴 片段定位：内容渲染完成后，滚动到该片段并高亮
  useEffect(() => {
    if (!detail?.content || tab !== 'content') return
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
  }, [detail, highlight, tab])

  // 高亮片段（内容不长时直接包 <mark>，长了就只滚动不渲染标记）
  const renderContent = () => {
    const text = detail?.content || ''
    const key = locateKey(highlight)
    if (!key) return <pre ref={contentRef} className="text-sm text-[var(--color-text)] whitespace-pre-wrap font-sans leading-relaxed">{text}</pre>
    const idx = text.indexOf(key)
    if (idx < 0) {
      return <pre ref={contentRef} className="text-sm text-[var(--color-text)] whitespace-pre-wrap font-sans leading-relaxed">{text}</pre>
    }
    return (
      <pre ref={contentRef} className="text-sm text-[var(--color-text)] whitespace-pre-wrap font-sans leading-relaxed">
        {text.slice(0, idx)}
        <mark className="bg-[var(--color-accent)]/15 text-[var(--color-text)] rounded-sm px-0.5">{key}</mark>
        {text.slice(idx + key.length)}
      </pre>
    )
  }

  return (
    <Dialog.Root open={!!filename} onOpenChange={(open) => { if (!open) onClose() }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 bg-black/40" />
        <Dialog.Content className="fixed top-0 right-0 h-full w-[640px] max-w-[90vw] bg-[var(--color-card)] shadow-xl flex flex-col">
          <div className="flex items-center justify-between px-6 py-4 border-b border-[var(--color-border)] shrink-0">
            <Dialog.Title className="text-base font-medium text-[var(--color-text)] truncate flex items-center gap-2">
              <FileText size={16} className="text-[var(--color-text-tertiary)] shrink-0" />
              {detail?.filename || filename || ''}
            </Dialog.Title>
            <div className="flex items-center gap-1 shrink-0">
              {onBack && (
                <button
                  onClick={onBack}
                  title="返回会话"
                  className="flex items-center gap-1 px-2 py-1 mr-1 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:text-[var(--color-accent)] hover:bg-[var(--color-bg-secondary)] transition-colors"
                >
                  <ArrowLeft size={13} />
                  返回会话
                </button>
              )}
              <Dialog.Close className="p-1.5 rounded text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] transition-colors">
                <X size={18} />
              </Dialog.Close>
            </div>
          </div>

          <div className="flex border-b border-[var(--color-border)] px-6 shrink-0">
            <button
              onClick={() => setTab('content')}
              className="px-4 py-3 text-sm border-b-2 transition-colors"
              style={{
                borderColor: tab === 'content' ? 'var(--color-accent)' : 'transparent',
                color: tab === 'content' ? 'var(--color-accent)' : 'var(--color-text-secondary)',
              }}
            >
              {t('knowledge.detail')}
            </button>
            <button
              onClick={() => setTab('chunks')}
              className="px-4 py-3 text-sm border-b-2 transition-colors"
              style={{
                borderColor: tab === 'chunks' ? 'var(--color-accent)' : 'transparent',
                color: tab === 'chunks' ? 'var(--color-accent)' : 'var(--color-text-secondary)',
              }}
            >
              {t('knowledge.chunks')} ({detail?.chunks?.length || 0})
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-6">
            {loading ? (
              <div className="flex items-center justify-center py-20">
                <Loader2 size={24} className="animate-spin text-[var(--color-text-tertiary)]" />
              </div>
            ) : error ? (
              <div className="flex flex-col items-center justify-center py-20 text-[var(--color-text-tertiary)] gap-2">
                <AlertCircle size={20} />
                <span className="text-sm">{t('common.error')}</span>
              </div>
            ) : !detail ? null : tab === 'content' ? (
              <div className="space-y-6">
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
            ) : (
              <div className="space-y-4">
                {detail.chunks.map((chunk) => (
                  <div
                    key={chunk.chunk_id}
                    className="p-4 rounded-lg bg-[var(--color-bg-secondary)] border border-[var(--color-border)]"
                  >
                    <div className="flex items-center gap-2 mb-2 text-xs text-[var(--color-text-tertiary)]">
                      <span className="font-medium text-[var(--color-text-secondary)]">#{chunk.index + 1}</span>
                      {chunk.page > 0 && <span>| {t('knowledge.page')} {chunk.page}</span>}
                    </div>
                    <pre className="text-sm text-[var(--color-text)] whitespace-pre-wrap font-sans leading-relaxed">
                      {chunk.content}
                    </pre>
                    {chunk.images.length > 0 && (
                      <div className="mt-3 space-y-2">
                        {chunk.images.map((img, i) => (
                          <AuthImage
                            key={i}
                            src={img}
                            alt={`Chunk ${chunk.index + 1} image ${i + 1}`}
                            className="w-full rounded-lg border border-[var(--color-border)]"
                          />
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
