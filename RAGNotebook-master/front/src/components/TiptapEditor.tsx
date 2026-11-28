import { useEffect, useRef, useState, forwardRef, useImperativeHandle, type ReactNode } from 'react'
import { useEditor, EditorContent, BubbleMenu, type Editor } from '@tiptap/react'
import StarterKit from '@tiptap/starter-kit'
import Placeholder from '@tiptap/extension-placeholder'
import ImageExtension from '@tiptap/extension-image'
import LinkExtension from '@tiptap/extension-link'
import TableExtension from '@tiptap/extension-table'
import TableRow from '@tiptap/extension-table-row'
import TableCell from '@tiptap/extension-table-cell'
import TableHeader from '@tiptap/extension-table-header'
import TaskList from '@tiptap/extension-task-list'
import TaskItem from '@tiptap/extension-task-item'
import Underline from '@tiptap/extension-underline'
import HighlightExtension from '@tiptap/extension-highlight'
import CodeBlockLowlight from '@tiptap/extension-code-block-lowlight'
import { common, createLowlight } from 'lowlight'
import rehypeHighlight from 'rehype-highlight'
import rehypeRaw from 'rehype-raw'
import { marked } from 'marked'
import TurndownService from 'turndown'
import { gfm } from 'turndown-plugin-gfm'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { assistStream, type AssistAction } from '../api/notes'
import { canCopyImage, copyImageToClipboard } from '../utils/clipboard'
import { uploadApi } from '../api/upload'
import { normalizeNoteMarkdown, looksLikeMarkdownTable, autolinkSegments, convertTaskListHtml } from '../utils/markdown'
import { Image as ImageIcon, Paperclip } from 'lucide-react'
import { toast } from 'sonner'

// ── Turndown: HTML → Markdown ──

const turndown = new TurndownService({
  headingStyle: 'atx',
  codeBlockStyle: 'fenced',
  bulletListMarker: '-',
  emDelimiter: '*',
  strongDelimiter: '**',
})

/**
 * 🔴 必须装 gfm 插件（2026-11-12）。
 *
 * Turndown 默认**不认识 table**：`<table>/<tr>/<td>` 全被当成普通块级容器，
 * 转换结果是每个单元格各成一段纯文本。编辑器里看着表格还在（那是 ProseMirror
 * 的 table 节点），一点保存就只剩文字，再打开永远回不来。
 * 插件补上 table / strikethrough / taskListItems 三组规则。
 */
turndown.use(gfm)

/**
 * 覆盖插件的 `tableCell` 规则。
 *
 * 插件的实现只是把单元格内容拼成 `| xxx |`，但 Tiptap 的每个单元格里都包着 `<p>`，
 * 段落规则会往内容里插换行 —— GFM 表格要求整行在同一行里，不压平就会散成好几行，
 * 回读时表格直接失效（实测过）。这里把单元格内的换行统一压成空格。
 */
turndown.addRule('tableCell', {
  filter: ['th', 'td'],
  replacement: (content, node) => {
    const index = Array.prototype.indexOf.call(node.parentNode?.childNodes ?? [], node)
    const clean = content.replace(/\s*\n+\s*/g, ' ').trim()
    return `${index === 0 ? '| ' : ' '}${clean} |`
  },
})

// Custom rule: Tiptap task list items → GFM checklist syntax
turndown.addRule('taskListItem', {
  filter: (node) =>
    node.nodeName === 'LI' &&
    (node as HTMLElement).getAttribute('data-type') === 'taskItem',
  replacement: (content, node) => {
    const li = node as HTMLElement
    const checked = li.getAttribute('data-checked') === 'true'
    const text = content.replace(/<[^>]*>/g, '').trim()
    return `- [${checked ? 'x' : ' '}] ${text}\n`
  },
})

/**
 * 调过宽的图片存成原生 HTML（2026-11-22）。
 *
 * 标准图片语法 `![alt](src)` 装不下宽度。调过宽（有 width 属性）的 img
 * 输出成 `<img src alt width>`，marked 解析时会原样交给 Tiptap 的 parseHTML，
 * 宽度就跟着正文走；没调过的仍走默认规则输出 `![alt](src)`，正文不添乱。
 * ⚠️ 后加的规则优先级更高（见上面 tableCell 的先例），能盖住默认 image 规则。
 */
turndown.addRule('resizableImage', {
  filter: (node) => node.nodeName === 'IMG' && !!node.getAttribute('width'),
  replacement: (_content, node) => {
    const el = node as HTMLImageElement
    const src = el.getAttribute('src') || ''
    const alt = (el.getAttribute('alt') || '').replace(/"/g, '&quot;')
    return `<img src="${src}" alt="${alt}" width="${el.getAttribute('width')}">`
  },
})

/**
 * 支持宽度的图片扩展（2026-11-22）。
 *
 * @tiptap/extension-image 不带 width 属性，拖拽缩放没有落点。
 * 这里补一个 width attribute：renderHTML 同时输出 `width` 和内联 style，
 * 内联 style 保证 Tiptap 编辑态立刻生效；width 属性保证 turndown 规则
 * 能把它转回 markdown 持久化。
 */
const ResizableImage = ImageExtension.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      width: {
        default: null as string | null,
        parseHTML: (el) => el.getAttribute('width') || el.style.width || null,
        renderHTML: (attrs) => {
          const width = attrs.width as string | null
          return width ? { width, style: `width: ${width}` } : {}
        },
      },
    }
  },
})

/**
 * 高亮存成原生 HTML `<mark>`（2026-11-25）。
 *
 * 没有标准 Markdown 语法能表达高亮：`==text==` 要额外的 remark 插件，
 * 而且会误伤正文里的比较式（`a == b == c`）。`<mark>` 这条路三边都现成：
 * marked 原样透传、Tiptap 的 Highlight 默认就解析 mark、预览侧已有 rehype-raw。
 * 副作用：正文进向量库前必须把标签剥掉，否则污染嵌入（见 input_sanitizer）。
 */
turndown.addRule('highlightMark', {
  filter: ['mark'],
  replacement: (content) => `<mark>${content}</mark>`,
})

/**
 * 高亮扩展 + 快捷键（Mod-Shift-H）。
 *
 * 只做单色：多色高亮会让「高亮」退化成一堆颜色，用户记不住哪个颜色代表什么，
 * 最后每个颜色都在用、每个都没意义。
 */
const HighlightMark = HighlightExtension.extend({
  addKeyboardShortcuts() {
    return {
      'Mod-Shift-h': () => this.editor.commands.toggleHighlight(),
    }
  },
})

const lowlight = createLowlight(common)

/**
 * Markdown → 编辑器可吃的 HTML（2026-11-29）。
 *
 * 集中成一个函数，是因为 `marked.parse` 原先散在五个地方
 * （初始化 / 外部更新 / 粘贴 / 两处写作助手插入），
 * 每处各自拼装就会出现「某一条路径忘了处理」——任务列表变黑点正是这么来的：
 * marked 输出 `<li><input type=checkbox>`，而 Tiptap 只认 `li[data-type="taskItem"]`。
 */
function mdToHtml(markdown: string): string {
  return convertTaskListHtml(marked.parse(normalizeNoteMarkdown(markdown)) as string)
}

// ── Types ──

export interface TiptapEditorHandle {
  scrollToHeading: (text: string, level: number) => void
}

interface TiptapEditorProps {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  /**
   * 「解析成正文」插入成功后回调（2026-11-14）。
   *
   * 解析结果只进编辑器缓冲区时，用户不点保存就永远搜不到 —— 而按钮上写的是
   * 「提取文字，可被搜索到」。保存动作交给上层（它知道当前是新笔记还是已有笔记），
   * 这里只负责把「插入完了」这个事实报出去。
   */
  onParsedTextInserted?: (filename: string) => void
}

/**
 * 附件插入方式。
 * - `link`：只挂一个下载链接，原文件进 media 目录
 * - `text`：把 PDF/Word/PPT 的文字提取出来插进正文（可被检索到）
 */
export type FileInsertMode = 'link' | 'text'

/** axios 的错误体里 `detail` 才是后端给的真正原因，`message` 只有 "Request failed" */
function uploadErrorText(e: unknown, fallback: string): string {
  const err = e as { response?: { data?: { detail?: string; message?: string } } }
  return err?.response?.data?.detail || err?.response?.data?.message || fallback
}

/**
 * 解析文本里的 URL / 邮箱 → 带 link mark 的行内节点（2026-11-14）。
 *
 * 附件解析接口返回的是**纯文本**，此前 `insertFile` 把整段塞进一个 text 节点，
 * URL 在编辑器里只是几个字符，点不动（编辑器还关着 openOnClick）。
 * 切片逻辑放在 utils/markdown.ts，这里只负责翻译成 ProseMirror 节点。
 */
function textToInlineContent(text: string): Array<Record<string, unknown>> {
  return autolinkSegments(text).map((segment) =>
    segment.href
      ? {
          type: 'text',
          text: segment.text,
          marks: [{ type: 'link', attrs: { href: segment.href } }],
        }
      : { type: 'text', text: segment.text },
  )
}

// ── Toolbar sub-components ──

function ToolbarBtn({ onClick, active, label, title }: {
  onClick: () => void
  active?: boolean
  label: ReactNode
  title?: string
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      type="button"
      className={`top-bar-item${active ? ' is-active' : ''}`}
    >
      {label}
    </button>
  )
}

function EditorToolbar({ editor, onPickImage, onPickFile, busy }: {
  editor: Editor | null
  onPickImage: () => void
  onPickFile: (mode: FileInsertMode) => void
  busy: boolean
}) {
  // 附件按钮的二级菜单：插入链接 / 解析成正文
  const [fileMenu, setFileMenu] = useState(false)
  const [showTableGrid, setShowTableGrid] = useState(false)
  const [tableGridHover, setTableGridHover] = useState({ rows: 0, cols: 0 })

  // 🔴 所有 hook 必须在提前 return 之前 —— 否则编辑器实例从 null 变成对象时，
  // hook 数量会从 0 跳到 3，React 直接抛 "Rendered more hooks than during the previous render"
  if (!editor) return null

  const headingLevels = [1, 2, 3, 4, 5, 6] as const
  const currentLevel = headingLevels.find(l =>
    editor.isActive('heading', { level: l })
  )
  const inTable = editor.isActive('table')

  return (
    <div className="tiptap-toolbar">
      <div className="toolbar-inner">
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleBold().run()}
          active={editor.isActive('bold')}
          label={<strong>B</strong>}
          title="加粗"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleItalic().run()}
          active={editor.isActive('italic')}
          label={<em>I</em>}
          title="斜体"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleStrike().run()}
          active={editor.isActive('strike')}
          label={<span style={{textDecoration:'line-through'}}>S</span>}
          title="删除线"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleCode().run()}
          active={editor.isActive('code')}
          label="<>"
          title="行内代码"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleHighlight().run()}
          active={editor.isActive('highlight')}
          label="HL"
          title="高亮（Ctrl/⌘+Shift+H）"
        />
        <span className="toolbar-divider" />

        <select
          className="toolbar-select"
          title="标题级别"
          value={currentLevel ?? '0'}
          onChange={(e) => {
            const v = e.target.value
            if (v === '0') {
              editor.chain().focus().setParagraph().run()
            } else {
              editor.chain().focus().toggleHeading({ level: Number(v) as 1|2|3|4|5|6 }).run()
            }
          }}
        >
          <option value="0">正文</option>
          {headingLevels.map(l => (
            <option key={l} value={l}>H{l}</option>
          ))}
        </select>
        <span className="toolbar-divider" />

        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleBulletList().run()}
          active={editor.isActive('bulletList')}
          label="UL"
          title="无序列表"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleOrderedList().run()}
          active={editor.isActive('orderedList')}
          label="OL"
          title="有序列表"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleTaskList().run()}
          active={editor.isActive('taskList')}
          label="☑"
          title="任务列表"
        />
        <span className="toolbar-divider" />

        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleBlockquote().run()}
          active={editor.isActive('blockquote')}
          label={'"'}
          title="引用"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().toggleCodeBlock().run()}
          active={editor.isActive('codeBlock')}
          label="</>"
          title="代码块"
        />
        {editor.isActive('codeBlock') && (
          <select
            className="toolbar-select"
            value={editor.getAttributes('codeBlock').language || 'plaintext'}
            onChange={(e) => {
              editor.chain().focus().updateAttributes('codeBlock', { language: e.target.value }).run()
            }}
            title="编程语言"
          >
            <option value="plaintext">Plain Text</option>
            <option value="javascript">JavaScript</option>
            <option value="typescript">TypeScript</option>
            <option value="python">Python</option>
            <option value="html">HTML</option>
            <option value="css">CSS</option>
            <option value="json">JSON</option>
            <option value="xml">XML</option>
            <option value="bash">Bash</option>
            <option value="sql">SQL</option>
            <option value="go">Go</option>
            <option value="rust">Rust</option>
            <option value="java">Java</option>
            <option value="c">C</option>
            <option value="cpp">C++</option>
            <option value="php">PHP</option>
            <option value="ruby">Ruby</option>
            <option value="yaml">YAML</option>
            <option value="markdown">Markdown</option>
            <option value="dockerfile">Dockerfile</option>
            <option value="graphql">GraphQL</option>
          </select>
        )}

        <div style={{ position: 'relative' }}>
          <ToolbarBtn
            onClick={() => { if (inTable) return; setShowTableGrid((v) => !v) }}
            active={inTable}
            label="⊞"
            title={inTable ? '表格操作' : '插入表格'}
          />
          {showTableGrid && !inTable && (
            <div
              style={{ position: 'absolute', top: '100%', left: 0, zIndex: 50, background: 'var(--color-card)', border: '1px solid var(--color-border)', borderRadius: 8, padding: 8, boxShadow: '0 4px 12px rgba(0,0,0,0.1)' }}
              onMouseLeave={() => setShowTableGrid(false)}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                <span style={{ fontSize: 12, color: 'var(--color-text-secondary)' }}>
                  {tableGridHover.rows > 0 ? `${tableGridHover.rows} × ${tableGridHover.cols}` : '选择表格大小'}
                </span>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(8, 20px)', gap: 2 }}>
                {Array.from({ length: 8 }, (_, r) =>
                  Array.from({ length: 8 }, (_, c) => (
                    <div
                      key={`${r}-${c}`}
                      onMouseEnter={() => setTableGridHover({ rows: r + 1, cols: c + 1 })}
                      onClick={() => {
                        editor.chain().focus().insertTable({ rows: r + 1, cols: c + 1, withHeaderRow: true }).run()
                        setShowTableGrid(false)
                      }}
                      style={{
                        width: 20, height: 20,
                        border: '1px solid var(--color-border)',
                        borderRadius: 2,
                        background: r < tableGridHover.rows && c < tableGridHover.cols
                          ? 'var(--color-accent)' : 'var(--color-bg-secondary)',
                        cursor: 'pointer',
                        transition: 'background 0.1s',
                      }}
                    />
                  ))
                )}
              </div>
            </div>
          )}
        </div>

        {inTable && (
          <>
            <span className="toolbar-divider" />
            <ToolbarBtn
              onClick={() => editor.chain().focus().addColumnAfter().run()}
              label="+列"
              title="在右侧添加列"
            />
            <ToolbarBtn
              onClick={() => editor.chain().focus().addRowAfter().run()}
              label="+行"
              title="在下方添加行"
            />
            <ToolbarBtn
              onClick={() => editor.chain().focus().deleteColumn().run()}
              label="-列"
              title="删除当前列"
            />
            <ToolbarBtn
              onClick={() => editor.chain().focus().deleteRow().run()}
              label="-行"
              title="删除当前行"
            />
            <ToolbarBtn
              onClick={() => editor.chain().focus().deleteTable().run()}
              label="删表"
              title="删除整个表格"
            />
          </>
        )}
        <ToolbarBtn
          onClick={() => editor.chain().focus().setHorizontalRule().run()}
          label="—"
          title="分割线"
        />
        <span className="toolbar-divider" />

        {/* 图片与附件：粘贴/拖拽也能触发，这两个按钮是给不知道快捷键的人用的
            🔴 图标必须用 SVG，不能用 emoji（2026-11-28）：🖼 / 📎 在不同字体下
            会渲染成豆腐块或彩色贴图，和旁边 B/I/S 的文字图标完全不是一个风格。 */}
        <ToolbarBtn
          onClick={onPickImage}
          label={busy ? '…' : <ImageIcon size={15} strokeWidth={1.8} />}
          title="插入图片（也可直接粘贴或拖进来）"
        />
        <span className="relative">
          <ToolbarBtn
            onClick={() => setFileMenu(v => !v)}
            label={busy ? '…' : <Paperclip size={15} strokeWidth={1.8} />}
            title="插入文件（PDF / Word / PPT / Markdown / 文本）"
            active={fileMenu}
          />
          {fileMenu && (
            <div className="absolute left-0 top-full z-30 mt-1 w-44 overflow-hidden rounded-md border border-[var(--color-border)] bg-[var(--color-bg-primary)] shadow-lg">
              <button
                type="button"
                onClick={() => { setFileMenu(false); onPickFile('link') }}
                className="block w-full px-3 py-2 text-left text-xs text-[var(--color-text-primary)] hover:bg-[var(--color-bg-tertiary)]"
              >
                作为附件链接
                <span className="mt-0.5 block text-[11px] text-[var(--color-text-tertiary)]">原样下载，不占正文</span>
              </button>
              <button
                type="button"
                onClick={() => { setFileMenu(false); onPickFile('text') }}
                className="block w-full px-3 py-2 text-left text-xs text-[var(--color-text-primary)] hover:bg-[var(--color-bg-tertiary)]"
              >
                解析成正文
                <span className="mt-0.5 block text-[11px] text-[var(--color-text-tertiary)]">提取文字，可被搜索到</span>
              </button>
            </div>
          )}
        </span>
        <span className="toolbar-divider" />

        <ToolbarBtn
          onClick={() => editor.chain().focus().undo().run()}
          label="↩"
          title="撤销"
        />
        <ToolbarBtn
          onClick={() => editor.chain().focus().redo().run()}
          label="↪"
          title="重做"
        />
      </div>
    </div>
  )
}

// ── Main component ──

const TiptapEditor = forwardRef<TiptapEditorHandle, TiptapEditorProps>(({ value, onChange, placeholder, onParsedTextInserted }, ref) => {
  const wrapperRef = useRef<HTMLDivElement>(null)
  const onChangeRef = useRef(onChange)
  const updatingRef = useRef(false)
  const [preview, setPreview] = useState(false)
  /** 图片右键菜单：位置 + 当前图片（2026-11-15） */
  const [imageMenu, setImageMenu] = useState<{ x: number; y: number; src: string; alt: string } | null>(null)

  /**
   * 复制图片到剪贴板。三档结果各自有明确去处，不给「点了没反应」。
   * 抽成函数是因为右键菜单和 Ctrl+C 走同一条逻辑。
   */
  const copyImageAt = async (src: string, alt: string) => {
    const result = await copyImageToClipboard(src, alt)
    if (result === 'copied') {
      toast.success('图片已复制')
    } else if (result === 'unsupported') {
      // http 非 localhost、或老旧浏览器：没有剪贴板 API，退化成打开原图让用户自己存
      toast.error('这个浏览器不支持复制图片，已打开原图')
      window.open(src, '_blank')
    } else {
      toast.error('复制失败，可在图片上右键选「打开原图」')
    }
  }

  const handleContextMenu = (e: React.MouseEvent) => {
    const target = e.target as HTMLElement
    if (target.tagName !== 'IMG') return
    const src = target.getAttribute('src')
    if (!src) return
    e.preventDefault()
    // 留出菜单自身宽高，避免贴着窗口边缘被裁掉
    setImageMenu({
      x: Math.min(e.clientX, window.innerWidth - 170),
      y: Math.min(e.clientY, window.innerHeight - 96),
      src,
      alt: target.getAttribute('alt') || '',
    })
  }

  // 点别处 / 滚动 / Esc 关掉菜单
  useEffect(() => {
    if (!imageMenu) return
    const close = () => setImageMenu(null)
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    document.addEventListener('mousedown', close)
    window.addEventListener('scroll', close, true)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', close)
      window.removeEventListener('scroll', close, true)
      document.removeEventListener('keydown', onKey)
    }
  }, [imageMenu])

  // 用 effect 同步而不是在渲染期直接赋值：渲染期写 ref 在并发渲染下可能读到上一版回调。
  // 这个 effect 声明在「外部 value 同步」之前，保证 setContent 触发的 onUpdate
  // 拿到的一定是本次渲染的 onChange。
  useEffect(() => {
    onChangeRef.current = onChange
  }, [onChange])

  // ── 附件上传（图片 / 文件）────────────────────────────────
  const [busy, setBusy] = useState(false)
  const editorRef = useRef<Editor | null>(null)
  const imageInputRef = useRef<HTMLInputElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const pendingModeRef = useRef<FileInsertMode>('link')

  /**
   * 插入图片：**先上传拿 URL，再插节点**。
   *
   * 🔴 绝不能把 File 转成 base64 直接插进编辑器：
   * `getHTML()` 会输出 `src="data:image/png;base64,..."`，
   * Turndown 转成 Markdown 后整篇正文会被几万字符的 base64 撑爆，
   * 而 `notes.content` 只有 64KB（TEXT 列），保存必然失败。
   */
  const insertImageFile = async (file: File) => {
    const ed = editorRef.current
    if (!ed || !file.type.startsWith('image/')) return
    setBusy(true)
    const tip = toast.loading('上传图片并生成描述…')
    try {
      const res = await uploadApi.image(file)
      ed.chain().focus().setImage({ src: res.url, alt: res.alt }).run()
      toast.success('图片已插入', { id: tip })
    } catch (e) {
      toast.error(uploadErrorText(e, '图片上传失败'), { id: tip })
    } finally {
      setBusy(false)
    }
  }

  /**
   * 插入文件：两种模式共用一次上传。
   * `link` 只挂下载链接（原文件留在 media）；`text` 额外调解析接口把文字插进正文。
   */
  const insertFile = async (file: File, mode: FileInsertMode) => {
    const ed = editorRef.current
    if (!ed) return
    setBusy(true)
    const tip = toast.loading(mode === 'text' ? '解析文件…' : '上传文件…')
    try {
      const up = await uploadApi.file(file)
      if (mode === 'link') {
        // 用 link mark 而不是裸文本：裸文本会被 Turndown 转义成 \[...\]\(...\)，链接直接废掉
        // 🔴 锚文本不要再带 📎（2026-11-28）：emoji 在部分字体下渲染成豆腐块，
        //    而且这是**正文内容**，会原样存进 Markdown 再被导出/检索到。
        //    改用文字前缀，语义一样且不依赖字体。
        ed.chain().focus().insertContent([
          {
            type: 'text',
            text: `附件：${up.filename}`,
            marks: [{ type: 'link', attrs: { href: up.url } }],
          },
          { type: 'text', text: ' ' },
        ]).run()
        toast.success('附件已插入', { id: tip })
        return
      }

      const res = await uploadApi.extract(up.name)
      if (!res.text) {
        toast.warning(res.message || '这个文件里没有可提取的文字', { id: tip })
        return
      }
      const blocks = res.text
        .split(/\n{2,}/)
        .map(p => p.trim())
        .filter(Boolean)
        // 纯文本里的 URL / 邮箱在这里就转成链接，别等到用户去点才发现点不动
        .map(p => ({ type: 'paragraph', content: textToInlineContent(p) }))
      ed.chain().focus().insertContent(blocks).run()
      // 通知上层落库：只插不存 = 搜不到（E16 的根因）
      onParsedTextInserted?.(up.filename)
      toast.success(res.message, { id: tip })
    } catch (e) {
      toast.error(uploadErrorText(e, '文件处理失败'), { id: tip })
    } finally {
      setBusy(false)
    }
  }

  const editor = useEditor({
    extensions: [
      StarterKit.configure({
        heading: { levels: [1, 2, 3, 4, 5, 6] },
        codeBlock: false,
      }),
      CodeBlockLowlight.configure({ lowlight }),
      Placeholder.configure({ placeholder }),
      // allowBase64=false：base64 图片会让正文体积失控（TEXT 列 64KB），
      // 所有图片都必须先经过 /note/upload/image 落盘，拿 URL 再插
      ResizableImage.configure({
        inline: false,
        allowBase64: false,
        HTMLAttributes: { class: 'note-image' },
      }),
      LinkExtension.configure({
        // 编辑态单击不跳转（否则改字时光标会被链接抢走），
        // 打开方式见下面 keydown 旁的 Ctrl/⌘+点击处理器
        openOnClick: false,
        HTMLAttributes: { title: 'Ctrl/⌘ + 点击打开', rel: 'noopener noreferrer' },
      }),
      TableExtension.configure({ resizable: true }),
      TableRow,
      TableCell,
      TableHeader,
      TaskList,
      TaskItem.configure({ nested: true }),
      Underline,
      HighlightMark.configure({ HTMLAttributes: { class: 'note-mark' } }),
    ],
    content: mdToHtml(value || ''),
    // 粘贴/拖入图片：ProseMirror 默认只认文本与 HTML，剪贴板里的图片文件会被直接丢弃，
    // 这是「截图粘不进来」的根本原因。这里拦下文件、走上传、再插节点。
    editorProps: {
      handlePaste: (_view, event) => {
        const files = Array.from(event.clipboardData?.files ?? [])
        const image = files.find(f => f.type.startsWith('image/'))
        if (image) {
          event.preventDefault()
          void insertImageFile(image)
          return true
        }

        // ── 纯文本里的 Markdown 表格（2026-11-14）────────────────────
        // 从对话里复制表格拿到的往往只有 text/plain，默认粘贴会把每一行变成独立段落，
        // 段间空行一插，GFM 就不再认它是表格（详见 utils/markdown.ts 的说明）。
        // 只有「确实带表格」才接管；带 <table> 的富文本交给浏览器默认处理。
        const html = event.clipboardData?.getData('text/html') ?? ''
        if (html.includes('<table')) return false
        const text = event.clipboardData?.getData('text/plain') ?? ''
        if (!looksLikeMarkdownTable(text)) return false
        const ed = editorRef.current
        // 单元格里粘一整张表没有意义，也不合法，交回默认逻辑
        if (!ed || ed.isActive('table')) return false
        event.preventDefault()
        ed.chain().focus().insertContent(mdToHtml(text)).run()
        return true
      },
      handleDrop: (_view, event) => {
        const dropped = Array.from((event as DragEvent).dataTransfer?.files ?? [])
        const images = dropped.filter(f => f.type.startsWith('image/'))
        if (!images.length) return false
        event.preventDefault()
        images.forEach(f => void insertImageFile(f))
        return true
      },
    },
    onUpdate: ({ editor }) => {
      if (updatingRef.current) return
      const html = editor.getHTML()
      const md = turndown.turndown(html)
      onChangeRef.current(md)
    },
  })

  // 上传回调要拿到编辑器实例，但 useEditor 的 options 在实例创建前就求值了 ——
  // 用 ref 中转，回调触发时实例一定已经就绪
  useEffect(() => {
    editorRef.current = editor
  }, [editor])

  // Sync external value changes into the editor
  useEffect(() => {
    if (!editor) return
    const currentMd = turndown.turndown(editor.getHTML())
    const normalized = normalizeNoteMarkdown(value)
    if (currentMd === normalized) return
    updatingRef.current = true
    editor.commands.setContent(mdToHtml(normalized || ''))
    updatingRef.current = false
  }, [value, editor])

  // Keyboard shortcuts (kept in direct DOM handler to match Milkdown behaviour)
  useEffect(() => {
    if (!editor) return
    const view = editor.view
    const handler = (e: KeyboardEvent) => {
      const isCtrl = e.ctrlKey || e.metaKey

      // Ctrl+/ → toggle preview
      if (isCtrl && e.key === '/') {
        e.preventDefault()
        setPreview(p => !p)
        return
      }

      // Ctrl+1~6 → heading, toggle off if same level
      if (isCtrl && e.key >= '1' && e.key <= '6') {
        e.preventDefault()
        const level = parseInt(e.key) as 1|2|3|4|5|6
        if (editor.isActive('heading', { level })) {
          editor.chain().focus().setParagraph().run()
        } else {
          editor.chain().focus().toggleHeading({ level }).run()
        }
        return
      }

      // Ctrl+T → insert 3×3 table
      if (isCtrl && (e.key === 't' || e.key === 'T')) {
        e.preventDefault()
        editor.chain().focus().insertTable({ rows: 3, cols: 3 }).run()
        return
      }

      // Ctrl+L → select parent node
      if (isCtrl && (e.key === 'l' || e.key === 'L')) {
        e.preventDefault()
        editor.chain().focus().selectParentNode().run()
        return
      }

      // Ctrl+D → select word at cursor
      if (isCtrl && (e.key === 'd' || e.key === 'D')) {
        e.preventDefault()
        const { from, empty } = view.state.selection
        if (empty) {
          const doc = view.state.doc
          const textBefore = doc.textBetween(Math.max(0, from - 100), from)
          const textAfter = doc.textBetween(from, Math.min(doc.content.size, from + 100))
          const wordStart = (textBefore.match(/\w*$/) || [''])[0]
          const wordEnd = (textAfter.match(/^\w*/) || [''])[0]
          const start = from - wordStart.length
          const end = from + wordEnd.length
          if (start < end) {
            editor.commands.setTextSelection({ from: start, to: end })
          }
        }
        return
      }

      // Alt+Shift+5 → toggle strikethrough
      if (e.altKey && e.shiftKey && e.key === '5') {
        e.preventDefault()
        editor.chain().focus().toggleStrike().run()
        return
      }
    }

    view.dom.addEventListener('keydown', handler)
    return () => view.dom.removeEventListener('keydown', handler)
  }, [editor])

  /**
   * Ctrl/⌘ + 点击打开链接（2026-11-14）。
   *
   * Link 扩展配了 `openOnClick: false`，单击只定位光标 —— 这对编辑是对的，
   * 但用户拿到一个附件链接/解析出来的 URL 时，直觉就是点它。
   * 这里补一条「修饰键 + 点击」的通道，既不影响正常编辑，也不用切到预览。
   */
  useEffect(() => {
    if (!editor) return
    const dom = editor.view.dom
    const handleLinkClick = (e: MouseEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return
      const anchor = (e.target as HTMLElement | null)?.closest('a')
      const href = anchor?.getAttribute('href')
      if (!href) return
      e.preventDefault()
      window.open(href, '_blank', 'noopener,noreferrer')
    }
    dom.addEventListener('click', handleLinkClick)
    return () => dom.removeEventListener('click', handleLinkClick)
  }, [editor])

  useImperativeHandle(ref, () => ({
    scrollToHeading: (text: string, level: number) => {
      if (!editor) return
      // 字符类里 `[` 和 `-`（放在末尾）不需要转义，`]` 需要；少两个无用转义，规则不变
      const normalize = (s: string) => s.replace(/\\([.![\]()*_`~-])/g, '$1')
      const { doc } = editor.state
      const target = normalize(text.trim().toLowerCase())
      doc.descendants((node, pos) => {
        if (node.type.name === 'heading' && node.attrs.level === level) {
          const nodeText = normalize(node.textContent.trim().toLowerCase())
          if (nodeText === target || nodeText.startsWith(target) || target.startsWith(nodeText)) {
            const headingEl = editor.view.nodeDOM(pos)
            if (headingEl instanceof HTMLElement) {
              headingEl.scrollIntoView({ behavior: 'smooth', block: 'start' })
            }
            editor.commands.setTextSelection({ from: pos + 1, to: pos + 1 })
            editor.commands.focus()
            return false
          }
        }
        return true
      })
    },
  }), [editor])

  /**
   * 选中图片按 Ctrl/Cmd+C（2026-11-15）。
   *
   * 🔴 不走 editorProps.handleCopy：Tiptap 2 的 EditorProps 类型里没有这一项
   * （ProseMirror 有，但没透出来），直接挂原生 copy 更稳。
   *
   * 默认行为只会把 `<img src="http://localhost:...">` 这段 HTML 放进剪贴板，
   * 粘到微信/Word 里拿不到图。
   */
  useEffect(() => {
    if (!editor) return
    const dom = editor.view.dom
    const onCopy = (event: ClipboardEvent) => {
      const selected = (editor.view.state.selection as unknown as {
        node?: { type: { name: string }; attrs: Record<string, string> }
      }).node
      if (!selected || selected.type.name !== 'image') return
      const src = selected.attrs.src
      if (!src) return
      event.preventDefault()
      void copyImageAt(src, selected.attrs.alt || '')
    }
    dom.addEventListener('copy', onCopy)
    return () => dom.removeEventListener('copy', onCopy)
  }, [editor])

  // ── 图片拖拽缩放（2026-11-22）────────────────────────────────
  // 点击图片（NodeSelection）→ 图片右下角出现拖拽手柄 → 拖动改宽。
  // 拖拽期间直接改 DOM 的 style（不进 ProseMirror，不触发保存），
  // 松手才一次性写回节点属性，走 onUpdate → turndown → onChange 正常落库。
  const [selectedImage, setSelectedImage] = useState<number | null>(null)
  const selectedElRef = useRef<HTMLImageElement | null>(null)
  const dragRef = useRef<{ pos: number } | null>(null)
  const [handlePos, setHandlePos] = useState<{ left: number; top: number } | null>(null)

  useEffect(() => {
    if (!editor) return
    const sync = () => {
      const sel = editor.view.state.selection as unknown as {
        node?: { type?: { name?: string } }
      }
      if (sel.node?.type?.name === 'image') {
        const pos = editor.view.state.selection.from
        const el = (editor.view.nodeDOM(pos) as HTMLImageElement) || null
        selectedElRef.current = el
        setSelectedImage(pos)
        if (el) {
          const r = el.getBoundingClientRect()
          setHandlePos({ left: r.right - 8, top: r.bottom - 8 })
        }
      } else if (!dragRef.current) {
        // 拖拽进行中不清空：松手前光标事件可能把 selection 挪走
        selectedElRef.current = null
        setSelectedImage(null)
        setHandlePos(null)
      }
    }
    editor.on('selectionUpdate', sync)
    editor.on('transaction', sync)

    // 手柄用 fixed 定位贴在图片右下角；滚动 / 缩放窗口都要跟着走。
    // setState 放在事件回调里（不是 effect 体内同步调用），不触发级联渲染告警。
    const syncPos = () => {
      const el = selectedElRef.current
      if (!el || !el.isConnected) return
      const r = el.getBoundingClientRect()
      setHandlePos({ left: r.right - 8, top: r.bottom - 8 })
    }
    window.addEventListener('scroll', syncPos, true)
    window.addEventListener('resize', syncPos)

    return () => {
      editor.off('selectionUpdate', sync)
      editor.off('transaction', sync)
      window.removeEventListener('scroll', syncPos, true)
      window.removeEventListener('resize', syncPos)
    }
  }, [editor])

  const startResize = (e: React.MouseEvent) => {
    const el = selectedElRef.current
    if (!el || !editor || selectedImage === null) return
    e.preventDefault()
    e.stopPropagation()

    const pos = selectedImage
    const startX = e.clientX
    const startW = el.getBoundingClientRect().width
    // 不许拖出所在容器（正文栏宽）；也不许小于 80px，不然缩没了
    const maxWidth = el.parentElement?.getBoundingClientRect().width || 1000
    let lastW = startW

    const onMove = (ev: MouseEvent) => {
      lastW = Math.min(maxWidth, Math.max(80, startW + (ev.clientX - startX)))
      el.style.width = `${lastW}px`
      const r = el.getBoundingClientRect()
      setHandlePos({ left: r.right - 8, top: r.bottom - 8 })
    }
    const onUp = () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      dragRef.current = null
      // 🔴 不要在这里把 el.style.width 清空：万一本轮宽度四舍五入后与原值相同，
      // ProseMirror 会认为节点属性没变而跳过重绘，清掉就会缩回原宽，
      // 但 markdown 里存的又是新宽度 —— 看到的和存下的对不上。
      try {
        const node = editor.view.state.doc.nodeAt(pos)
        if (!node) return
        const attrs = { ...node.attrs, width: `${Math.round(lastW)}px` }
        editor.view.dispatch(editor.view.state.tr.setNodeMarkup(pos, undefined, attrs))
      } catch {
        /* 节点已不在文档里（拖拽期间正文被清空），放弃这次调整 */
      }
    }
    dragRef.current = { pos }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  // ── 写作助手状态 ──
  // ⚠️ 必须放在 `if (!editor) return null` **之前**：放在提前 return 之后，
  //    react-hooks/rules-of-hooks 会判为「条件调用」（Hook 数量会随分支变化）。
  const assistAbortRef = useRef<AbortController | null>(null)
  const [assistBusy, setAssistBusy] = useState<AssistAction | null>(null)
  const [studyMenu, setStudyMenu] = useState(false)

  // 组件卸载时中断在途请求，避免往已销毁的 editor 里写
  useEffect(() => () => { assistAbortRef.current?.abort() }, [])

  if (!editor) return null

  // ── 写作助手：选中文字 → 扩写 / 缩写 ──
  //
  // 流式期间先把选区清空、逐块插入**纯文本**（能看到字在长），结束后再用
  // marked 把整段转成 HTML 替换回去 —— 因为模型输出是 Markdown，直接
  // insertContentAt 纯文本会把 `**` 之类的符号原样留在文档里。
  const runAssist = async (action: AssistAction) => {
    if (!editor || assistBusy) return
    const { from, to } = editor.state.selection
    if (from === to) return

    const original = editor.state.doc.textBetween(from, to, '\n')
    if (!original.trim()) return

    const controller = new AbortController()
    assistAbortRef.current = controller
    setAssistBusy(action)

    editor.chain().focus().deleteRange({ from, to }).run()
    let streamed = ''
    let pos = from

    try {
      await assistStream(
        original,
        action,
        (delta) => {
          streamed += delta
          editor.commands.insertContentAt(pos, delta)
          pos += delta.length
        },
        controller.signal,
      )

      // 用富文本替换掉刚才插入的纯文本；失败就保留纯文本，总比丢失强
      if (streamed) {
        try {
          editor
            .chain()
            .deleteRange({ from, to: from + streamed.length })
            .insertContentAt(from, mdToHtml(streamed))
            .run()
        } catch {
          /* 保留纯文本形态 */
        }
      }
    } catch (err) {
      // 用户主动中断：已长出来的内容保留；一帧都没收到则还原原文
      if ((err as Error)?.name === 'AbortError') {
        if (!streamed) editor.commands.insertContentAt(from, original)
      } else {
        if (!streamed) editor.commands.insertContentAt(from, original)
        console.error('写作助手失败', err)
      }
    } finally {
      assistAbortRef.current = null
      setAssistBusy(null)
    }
  }

  /**
   * 出题：对选中文字生成总结 / 问答 / 填空，**追加到文末**。
   *
   * 🔴 不能复用 runAssist：那个是「替换选区」，问答会把原文吃掉。
   */
  const runStudy = async (action: AssistAction) => {
    if (!editor || assistBusy) return
    const { from, to } = editor.state.selection
    const source = from !== to ? editor.state.doc.textBetween(from, to, '\n') : ''
    if (!source.trim()) {
      toast.error('先选中要出题的文字')
      return
    }
    setStudyMenu(false)
    setAssistBusy(action)
    let streamed = ''
    try {
      await assistStream(source, action, (delta) => { streamed += delta })
      if (streamed) {
        editor.chain().focus('end').insertContent('\n\n' + mdToHtml(streamed)).run()
      }
    } catch (err) {
      console.error('出题失败', err)
    } finally {
      setAssistBusy(null)
    }
  }

  const stopAssist = () => assistAbortRef.current?.abort()

  // ── Preview mode ──
  if (preview) {
    return (
      <div className="tiptap-wrapper h-full overflow-auto">
        <div className="max-w-3xl mx-auto px-10 py-10 prose prose-sm dark:prose-invert">
          {/* remarkGfm：编辑器里能插表格，预览必须能解析 GFM 表格语法，否则退化成纯文本 */}
          {/* rehypeRaw：调过宽的图片以原生 <img width> 存在正文里，预览也要渲染出来 */}
          <ReactMarkdown
            remarkPlugins={[remarkGfm]}
            rehypePlugins={[rehypeRaw, rehypeHighlight]}
          >
            {normalizeNoteMarkdown(value)}
          </ReactMarkdown>
        </div>
      </div>
    )
  }

  return (
    <div
      ref={wrapperRef}
      className="tiptap-wrapper h-full relative flex flex-col"
      onContextMenu={handleContextMenu}
    >
      <EditorToolbar
        editor={editor}
        busy={busy}
        onPickImage={() => imageInputRef.current?.click()}
        onPickFile={(mode) => {
          pendingModeRef.current = mode
          fileInputRef.current?.click()
        }}
      />

      {/* 隐藏的选择器：按钮只是入口，真正的上传在 insertImageFile / insertFile 里 */}
      <input
        ref={imageInputRef}
        type="file"
        accept="image/png,image/jpeg,image/gif,image/webp,image/bmp"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0]
          e.target.value = ''      // 允许连续选同一个文件
          if (file) void insertImageFile(file)
        }}
      />
      <input
        ref={fileInputRef}
        type="file"
        accept=".pdf,.docx,.pptx,.md,.txt"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0]
          const mode = pendingModeRef.current
          e.target.value = ''
          if (file) void insertFile(file, mode)
        }}
      />

      {editor && (
        <BubbleMenu
          editor={editor}
          tippyOptions={{ duration: 120, maxWidth: 'none' }}
          shouldShow={({ state }) => {
            // 流式进行中不弹菜单：此时选区已被清空，且要避免误触第二个动作
            if (assistBusy) return false
            const { from, to } = state.selection
            return from !== to && Boolean(state.doc.textBetween(from, to, ' ').trim())
          }}
        >
          <div className="flex items-center gap-0.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] shadow-lg px-1 py-1">
            <button
              type="button"
              onClick={() => void runAssist('expand')}
              className="px-2 py-1 text-xs rounded text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] transition-colors"
            >
              扩写
            </button>
            <button
              type="button"
              onClick={() => void runAssist('summarize')}
              className="px-2 py-1 text-xs rounded text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] transition-colors"
            >
              缩写
            </button>
            <button
              type="button"
              onClick={() => void runAssist('polish')}
              className="px-2 py-1 text-xs rounded text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] transition-colors"
            >
              润色
            </button>
            <span className="w-px h-3.5 bg-[var(--color-divider)] mx-1" />
            <div className="relative">
              <button
                type="button"
                onClick={() => setStudyMenu((open) => !open)}
                className="px-2 py-1 text-xs rounded text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] transition-colors"
              >
                出题
              </button>
              {studyMenu && (
                <div className="absolute right-0 top-full z-20 mt-1 w-28 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] py-1 shadow-lg">
                  {[
                    ['study_summary', '知识总结'],
                    ['study_qa', '问答题'],
                    ['study_cloze', '填空题'],
                  ].map(([value, label]) => (
                    <button
                      key={value}
                      type="button"
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => void runStudy(value as AssistAction)}
                      className="block w-full px-3 py-1.5 text-left text-xs text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]"
                    >
                      {label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </BubbleMenu>
      )}

      <div className="flex-1 overflow-auto">
        <div className="max-w-3xl mx-auto">
          <EditorContent editor={editor} />
        </div>
      </div>

      {/* 选中图片后的拖拽缩放手柄：fixed 定位贴在图片右下角 */}
      {selectedImage !== null && handlePos && (
        <div
          onMouseDown={startResize}
          className="fixed z-50 h-3 w-3 cursor-ew-resize rounded-sm border-2 border-[var(--color-accent)] bg-white"
          style={{ left: handlePos.left, top: handlePos.top }}
          title="拖动调整图片宽度"
        />
      )}

      {/* 流式进行中：选区已被清空，BubbleMenu 会跟着消失，所以单独给一个常驻小条 */}
      {/* 图片右键菜单：浏览器默认菜单里没有「复制图片」这一项，
          复制出来的也只是 HTML，粘到微信/Word 就没有图了 */}
      {imageMenu && (
        <div
          className="fixed z-50 py-1 min-w-[150px] rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] shadow-lg"
          style={{ left: imageMenu.x, top: imageMenu.y }}
          // 阻止冒泡：否则 document 的 mousedown 会先把菜单关掉，点击落不到按钮上
          onMouseDown={(e) => e.stopPropagation()}
        >
          {canCopyImage() && (
            <button
              type="button"
              onClick={() => { void copyImageAt(imageMenu.src, imageMenu.alt); setImageMenu(null) }}
              className="block w-full text-left px-3 py-1.5 text-xs text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]"
            >
              复制图片
            </button>
          )}
          <button
            type="button"
            onClick={() => { window.open(imageMenu.src, '_blank'); setImageMenu(null) }}
            className="block w-full text-left px-3 py-1.5 text-xs text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]"
          >
            打开原图
          </button>
        </div>
      )}

      {assistBusy && (
        <div className="absolute bottom-4 right-4 z-10 flex items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-card)] shadow-lg px-3 py-2">
          <span className="text-xs text-[var(--color-text-secondary)]">
            {{
              expand: '正在扩写…',
              summarize: '正在缩写…',
              polish: '正在润色…',
              study_summary: '正在总结…',
              study_qa: '正在出问答题…',
              study_cloze: '正在出填空题…',
            }[assistBusy]}
          </span>
          <button
            type="button"
            onClick={stopAssist}
            className="px-2 py-0.5 text-xs rounded text-[var(--color-danger,#ef4444)] hover:bg-[var(--color-bg-secondary)] transition-colors"
          >
            停止
          </button>
        </div>
      )}
    </div>
  )
})

export default TiptapEditor
