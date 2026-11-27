import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { ArrowRight, Globe2, Loader2 } from 'lucide-react'
import { browserApi } from '../api/browser'
import { knowledgeApi } from '../api/knowledge'
import type { KnowledgeDocument } from '../types/api'

/** 网页条目：文件名是「标题-8位hash.md」 */
function docTitle(doc: KnowledgeDocument): string {
  return doc.filename.replace(/-[0-9a-f]{8}\.md$/i, '')
}

function docHost(url?: string | null): string {
  if (!url) return ''
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

export default function Browser() {
  const [url, setUrl] = useState('https://cn.bing.com')
  const [opening, setOpening] = useState(false)
  const [docs, setDocs] = useState<KnowledgeDocument[]>([])

  useEffect(() => {
    knowledgeApi.tree()
      .then((data) => setDocs(data.documents.filter((doc) => doc.source_kind === 'web')))
      .catch(() => { /* 列表拉不到不影响打开浏览器 */ })
  }, [])

  const open = async (target: string) => {
    const value = target.trim()
    if (!value || opening) return
    setOpening(true)
    try {
      const result = await browserApi.open(value)
      if (result?.mode === 'unsupported') {
        window.open(value, '_blank', 'noopener')
        toast('已用系统浏览器打开')
      }
    } catch {
      toast.error('打开失败，请重试')
    } finally {
      setOpening(false)
    }
  }

  return (
    <div className="max-w-3xl mx-auto py-8 px-6 space-y-6">
      <h1 className="text-xl font-semibold text-[var(--color-text)]">浏览器</h1>

      <div className="flex items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] p-3">
        <Globe2 size={16} className="shrink-0 text-[var(--color-text-tertiary)]" />
        <input
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void open(url)
          }}
          placeholder="输入网址"
          className="min-w-0 flex-1 bg-transparent text-sm text-[var(--color-text)] outline-none placeholder:text-[var(--color-text-placeholder)]"
        />
        <button
          onClick={() => void open(url)}
          disabled={opening || !url.trim()}
          className="flex shrink-0 items-center gap-1.5 rounded-md bg-[var(--color-accent)] px-3 py-1.5 text-xs text-white transition-opacity hover:opacity-90 disabled:opacity-50"
        >
          {opening ? <Loader2 size={13} className="animate-spin" /> : <ArrowRight size={13} />}
          打开
        </button>
      </div>

      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-card)]">
        <p className="px-4 pb-1 pt-4 text-xs font-medium text-[var(--color-text-secondary)]">已保存的网页</p>
        {docs.length === 0 ? (
          <p className="px-4 py-6 text-center text-xs text-[var(--color-text-placeholder)]">还没有保存的网页</p>
        ) : (
          <div className="px-2 pb-2">
            {docs.map((doc) => (
              <button
                key={doc.filename}
                onClick={() => void open(doc.source_url || '')}
                className="flex w-full items-start gap-2 rounded-md px-2 py-2 text-left transition-colors hover:bg-[var(--color-bg-secondary)]"
              >
                <Globe2 size={13} className="mt-0.5 shrink-0 text-[var(--color-text-tertiary)]" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13px] text-[var(--color-text)]">{docTitle(doc)}</span>
                  <span className="block truncate text-[11px] text-[var(--color-text-placeholder)]">
                    {docHost(doc.source_url)}
                  </span>
                </span>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
