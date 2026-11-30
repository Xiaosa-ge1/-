import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import {
  Upload,
  FileText,
  Trash2,
  Loader2,
  CheckCircle2,
  AlertCircle,
  Folder,
  FolderOpen,
  FolderPlus,
  ChevronRight,
  ChevronDown,
  Menu,
  Pencil,
  Plus,
  X,
  ArrowLeft,
  Globe2,
} from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { knowledgeApi } from '../api/knowledge'
import { useSSE } from '../hooks/useSSE'
import type {
  KnowledgeDocument,
  KnowledgeFolder,
  KnowledgeSSEMessage,
  KnowledgeTreeData,
} from '../types/api'
import EmptyState from '../components/common/EmptyState'
import ConfirmDialog from '../components/common/ConfirmDialog'
import DocumentViewer from '../components/knowledge/DocumentViewer'
import { safeBackTo } from '../utils/nav'

interface UploadFile {
  file: File
  progress: number
  status: 'pending' | 'uploading' | 'success' | 'fail'
  error?: string
}

/** 左栏的两个虚拟节点：全部 / 未分类（都不是真实文件夹） */
const ALL = '__all__'
const UNFILED = '__unfiled__'

/** 拖文档进文件夹用的自定义类型。必须与 OS 文件拖拽（Files）区分开 */
const DOC_MIME = 'application/x-kb-doc'

/** 从 axios 错误里抠后端给的 detail，抠不到再用兜底文案 */
function errText(error: unknown, fallback: string): string {
  const data = (error as { response?: { data?: { detail?: string; message?: string } } })?.response?.data
  return data?.detail || data?.message || fallback
}

/** 网页条目：文件名是「标题-8位hash.md」，展示时去掉尾巴 */
function docTitle(doc: KnowledgeDocument): string {
  return doc.source_kind === 'web' ? doc.filename.replace(/-[0-9a-f]{8}\.md$/i, '') : doc.filename
}

function docHost(url?: string | null): string {
  if (!url) return ''
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

function formatDate(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}

/**
 * 解析深链参数（从 AI 回答的来源卡片跳过来）。
 *
 * 在首次渲染时算好、直接作为 state 初值 —— 不放进 effect 里再 setState，
 * 那样会触发级联渲染，而且首帧会闪一下空态。
 */
function readDeepLink(): { filename: string | null; snippet: string | null; from: string | null } {
  const params = new URLSearchParams(window.location.search)
  return {
    filename: params.get('filename'),
    snippet: params.get('snippet'),
    from: safeBackTo(params.get('from'), '') || null,
  }
}

export default function KnowledgeBase() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { start: startSSE } = useSSE()

  const initialLink = useMemo(() => readDeepLink(), [])

  const [tree, setTree] = useState<KnowledgeTreeData | null>(null)
  const [loading, setLoading] = useState(true)
  /** 当前左栏筛选：ALL / UNFILED / 文件夹 ID */
  const [activeFolder, setActiveFolder] = useState<string>(ALL)
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [selectedDoc, setSelectedDoc] = useState<string | null>(initialLink.filename)
  const [highlight, setHighlight] = useState<string | null>(initialLink.snippet)
  const [returnTo] = useState<string | null>(initialLink.from)

  /** undefined = 没在新建；null = 建在根下；string = 建在该文件夹里 */
  const [creatingParent, setCreatingParent] = useState<string | null | undefined>(undefined)
  const [newFolderName, setNewFolderName] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editName, setEditName] = useState('')
  const cancelRenameRef = useRef(false)
  /** 防重复提交：Enter 与失焦可能连着触发，重复建出两个同名文件夹 */
  const submittingFolderRef = useRef(false)

  const [folderToDelete, setFolderToDelete] = useState<KnowledgeFolder | null>(null)
  const [docToDelete, setDocToDelete] = useState<KnowledgeDocument | null>(null)
  const [showClean, setShowClean] = useState(false)
  const [mobileTreeOpen, setMobileTreeOpen] = useState(false)

  const [uploadFiles, setUploadFiles] = useState<UploadFile[]>([])
  const [uploadTotal, setUploadTotal] = useState(0)
  const [uploadDone, setUploadDone] = useState(0)
  const [fileDragOver, setFileDragOver] = useState(false)
  const uploadedNamesRef = useRef<string[]>([])

  const [dragDoc, setDragDoc] = useState<string | null>(null)
  const [dropKey, setDropKey] = useState<string | null>(null)

  /** 深链要打开的文件。等树加载完再决定落在哪个文件夹 */
  const deepLinkRef = useRef<string | null>(initialLink.filename)
  const expandedOnceRef = useRef(false)
  const fileInputRef = useRef<HTMLInputElement>(null)

  /** 把一棵新树合并进现有状态。纯状态更新，不碰网络 */
  const applyTree = useCallback((data: KnowledgeTreeData) => {
    setTree(data)

    // 首次加载展开所有文件夹：默认全折叠的话，用户建了子夹却看不见里面
    if (!expandedOnceRef.current) {
      expandedOnceRef.current = true
      setExpanded(new Set(data.folders.map((folder) => folder.id)))
    }

    const deepLink = deepLinkRef.current
    if (deepLink) {
      // 只消费一次：否则之后每次刷新列表都会把用户拽回深链所在的那个夹
      deepLinkRef.current = null
      const doc = data.documents.find((item) => item.filename === deepLink)
      if (doc) setActiveFolder(doc.folder_id ?? UNFILED)
    }

    // 当前选中的夹被删掉（可能是别的窗口干的）时回「全部文件」，别停在空气里
    setActiveFolder((current) =>
      current === ALL || current === UNFILED || data.folders.some((folder) => folder.id === current)
        ? current
        : ALL,
    )

    // 文档被删 / 被移走之后，右栏不能继续挂着它
    setSelectedDoc((current) =>
      current && !data.documents.some((doc) => doc.filename === current) ? null : current,
    )
  }, [])

  const loadTree = useCallback(async (silent = false) => {
    try {
      const data = await knowledgeApi.tree()
      applyTree(data)
      return data
    } catch {
      toast.error('加载知识库失败')
      return null
    } finally {
      if (!silent) setLoading(false)
    }
  }, [applyTree])

  // 清掉定位参数，避免刷新时重复触发；`from` 保留 —— 刷新后「返回」按钮还在
  useEffect(() => {
    if (!initialLink.filename && !initialLink.from) return
    const params = new URLSearchParams(window.location.search)
    params.delete('filename')
    params.delete('snippet')
    const rest = params.toString()
    window.history.replaceState({}, '', window.location.pathname + (rest ? `?${rest}` : ''))
  }, [initialLink])

  useEffect(() => {
    let alive = true
    knowledgeApi.tree()
      .then((data) => { if (alive) applyTree(data) })
      .catch(() => { if (alive) toast.error('加载知识库失败') })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [applyTree])

  const folders = useMemo(() => tree?.folders ?? [], [tree])
  const documents = useMemo(() => tree?.documents ?? [], [tree])

  /**
   * 选中父夹时列出**整棵子树**的文档。
   *
   * 树上显示的是递归计数（含子夹），列表若只列直属文档，数字就对不上——
   * 用户会以为文档丢了。要看单个子夹，点它自己就行。
   */
  const activeSubtree = useMemo(() => {
    if (activeFolder === ALL || activeFolder === UNFILED) return null
    const ids = new Set<string>([activeFolder])
    let changed = true
    while (changed) {
      changed = false
      for (const folder of folders) {
        if (folder.parent_id && ids.has(folder.parent_id) && !ids.has(folder.id)) {
          ids.add(folder.id)
          changed = true
        }
      }
    }
    return ids
  }, [activeFolder, folders])

  const visibleDocs = useMemo(() => {
    if (activeFolder === ALL) return documents
    if (activeFolder === UNFILED) return documents.filter((doc) => !doc.folder_id)
    return documents.filter((doc) => doc.folder_id && activeSubtree?.has(doc.folder_id))
  }, [documents, activeFolder, activeSubtree])

  const activeFolderName =
    activeFolder === ALL
      ? t('knowledge.allFiles')
      : activeFolder === UNFILED
        ? t('knowledge.unfiled')
        : folders.find((folder) => folder.id === activeFolder)?.name ?? t('knowledge.allFiles')

  /** 展开后的扁平行，避免递归组件在输入时被整棵树重建 */
  const treeRows = useMemo(() => {
    const rows: Array<{ folder: KnowledgeFolder; depth: number; hasChildren: boolean }> = []
    const walk = (parentId: string | null, depth: number) => {
      folders
        .filter((folder) => folder.parent_id === parentId)
        .forEach((folder) => {
          const hasChildren = folders.some((item) => item.parent_id === folder.id)
          rows.push({ folder, depth, hasChildren })
          if (expanded.has(folder.id)) walk(folder.id, depth + 1)
        })
    }
    walk(null, 0)
    return rows
  }, [folders, expanded])

  const selectFolder = (key: string) => {
    setActiveFolder(key)
    setMobileTreeOpen(false)
  }

  const toggleExpand = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  // ── 新建 / 改名 / 删除文件夹 ──

  const submitCreateFolder = async () => {
    if (creatingParent === undefined || submittingFolderRef.current) return
    const name = newFolderName.trim()
    if (!name) {
      setCreatingParent(undefined)
      setNewFolderName('')
      return
    }
    submittingFolderRef.current = true
    try {
      const folder = await knowledgeApi.createFolder(name, creatingParent ?? null)
      if (creatingParent) setExpanded((prev) => new Set(prev).add(creatingParent))
      setCreatingParent(undefined)
      setNewFolderName('')
      await loadTree(true)
      selectFolder(folder.id)
    } catch (error) {
      toast.error(errText(error, '新建文件夹失败'))
    } finally {
      submittingFolderRef.current = false
    }
  }

  const startRename = (folder: KnowledgeFolder) => {
    cancelRenameRef.current = false
    setEditingId(folder.id)
    setEditName(folder.name)
  }

  const submitRename = async (folder: KnowledgeFolder) => {
    const name = editName.trim()
    if (!name || name === folder.name) {
      setEditingId(null)
      return
    }
    try {
      await knowledgeApi.updateFolder(folder.id, { name })
      setEditingId(null)
      await loadTree(true)
    } catch (error) {
      toast.error(errText(error, '改名失败'))
    }
  }

  const handleDeleteFolder = async () => {
    if (!folderToDelete) return
    const target = folderToDelete
    try {
      const result = await knowledgeApi.deleteFolder(target.id)
      setFolderToDelete(null)
      // 删的可能正是当前夹的祖先，统一回「全部文件」最稳
      setActiveFolder(ALL)
      // 正在给这个夹建子夹的输入框也要收掉，否则状态卡在一个不存在的父节点上
      setCreatingParent((current) => (current === target.id ? undefined : current))
      await loadTree(true)
      toast.success(
        result.moved_documents > 0
          ? `已删除文件夹，${result.moved_documents} 篇文档退回未分类`
          : '已删除文件夹',
      )
    } catch (error) {
      toast.error(errText(error, '删除文件夹失败'))
    }
  }

  // ── 上传 ──

  const uploadFolderId = activeFolder === ALL || activeFolder === UNFILED ? null : activeFolder

  const handleFilesSelected = (files: FileList) => {
    const newFiles: UploadFile[] = Array.from(files).map((file) => ({
      file,
      progress: 0,
      status: 'pending',
    }))
    setUploadFiles(newFiles)
    setUploadTotal(newFiles.length)
    setUploadDone(0)
    uploadedNamesRef.current = []
    const targetFolder = uploadFolderId

    const formData = new FormData()
    newFiles.forEach((item) => formData.append('files', item.file))

    startSSE('/knowledge/add/multiple/stream', formData, {
      onKnowledgeProgress: (data: KnowledgeSSEMessage) => {
        if (data.event_type === 'processing') {
          setUploadFiles((prev) =>
            prev.map((item) =>
              item.file.name === data.filename
                ? { ...item, progress: data.progress || 0, status: 'uploading' }
                : item,
            ),
          )
        } else if (data.event_type === 'completed') {
          if (data.filename) uploadedNamesRef.current.push(data.filename)
          setUploadFiles((prev) =>
            prev.map((item) =>
              item.file.name === data.filename
                ? { ...item, progress: 100, status: 'success' }
                : item,
            ),
          )
          setUploadDone((count) => count + 1)
        } else if (data.event_type === 'finish') {
          const names = uploadedNamesRef.current
          uploadedNamesRef.current = []
          void (async () => {
            // 传到当前文件夹里：上传接口本身不认文件夹，传完再落归属
            if (targetFolder && names.length) {
              await Promise.all(
                names.map((name) =>
                  knowledgeApi.moveDocument(name, targetFolder).catch(() => null),
                ),
              )
            }
            await loadTree(true)
            if (names.length) {
              setActiveFolder(targetFolder ?? UNFILED)
              setSelectedDoc(names[0])
              setHighlight(null)
            }
          })()
        }
      },
      onError: (reason?: string) => {
        setUploadFiles((prev) =>
          prev.map((item) =>
            item.status === 'uploading' ? { ...item, status: 'fail' as const } : item,
          ),
        )
        if (reason) toast.error(reason)
      },
    })
  }

  const handleAsideDragOver = (event: React.DragEvent) => {
    if (!event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    setFileDragOver(true)
  }

  const handleAsideDragLeave = (event: React.DragEvent) => {
    if (event.currentTarget.contains(event.relatedTarget as Node)) return
    setFileDragOver(false)
  }

  const handleAsideDrop = (event: React.DragEvent) => {
    if (event.dataTransfer.files.length === 0) return
    event.preventDefault()
    setFileDragOver(false)
    handleFilesSelected(event.dataTransfer.files)
  }

  // ── 移动 / 删除文档 ──

  const handleMoveDoc = async (filename: string, folderId: string | null) => {
    // 拖回原处不算移动：省一次整棵树的重拉
    const current = tree?.documents.find((doc) => doc.filename === filename)
    if ((current?.folder_id ?? null) === folderId) return
    try {
      await knowledgeApi.moveDocument(filename, folderId)
      await loadTree(true)
      toast.success(folderId ? '已移动' : '已移到未分类')
    } catch (error) {
      toast.error(errText(error, '移动失败'))
    }
  }

  const handleDeleteDoc = async () => {
    if (!docToDelete) return
    try {
      await knowledgeApi.deleteByFilename(docToDelete.filename)
      if (selectedDoc === docToDelete.filename) setSelectedDoc(null)
      setDocToDelete(null)
      await loadTree(true)
    } catch {
      toast.error('删除文档失败')
    }
  }

  const handleCleanAll = async () => {
    try {
      await knowledgeApi.cleanAll()
      setSelectedDoc(null)
      setActiveFolder(ALL)
      setShowClean(false)
      await loadTree(true)
    } catch {
      toast.error('清空知识库失败')
    }
  }

  const formatSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes}B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`
    return `${(bytes / (1024 * 1024)).toFixed(1)}MB`
  }

  const renderNewFolderInput = (depth: number) => (
    <div className="flex items-center gap-1 py-1" style={{ paddingLeft: 8 + depth * 12 }}>
      <FolderPlus size={13} className="shrink-0 text-[var(--color-text-tertiary)]" />
      <input
        autoFocus
        value={newFolderName}
        onChange={(event) => setNewFolderName(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter') void submitCreateFolder()
          if (event.key === 'Escape') {
            setCreatingParent(undefined)
            setNewFolderName('')
          }
        }}
        onBlur={() => { void submitCreateFolder() }}
        placeholder={t('knowledge.folderName')}
        maxLength={60}
        className="min-w-0 flex-1 rounded border border-[var(--color-accent)] bg-[var(--color-bg)] px-1.5 py-0.5 text-xs text-[var(--color-text)] outline-none"
      />
    </div>
  )

  return (
    <div className="relative flex h-full min-h-0">
      {mobileTreeOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/40 md:hidden"
          onClick={() => setMobileTreeOpen(false)}
        />
      )}

      <aside
        onDragOver={handleAsideDragOver}
        onDragLeave={handleAsideDragLeave}
        onDrop={handleAsideDrop}
        className={`${
          mobileTreeOpen ? 'fixed inset-y-0 left-0 z-40 flex w-[300px]' : 'hidden'
        } md:relative md:z-auto md:flex md:w-[320px] shrink-0 flex-col border-r border-[var(--color-border)] bg-[var(--color-card)] ${
          fileDragOver ? 'ring-2 ring-inset ring-[var(--color-accent)]' : ''
        }`}
      >
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-[var(--color-border)] px-4 py-3">
          <div className="flex min-w-0 items-center gap-2">
            {returnTo && (
              <button
                onClick={() => navigate(returnTo)}
                title="返回会话"
                className="-ml-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)]"
              >
                <ArrowLeft size={16} />
              </button>
            )}
            <h1 className="truncate font-heading text-base font-semibold text-[var(--color-text)]">
              {t('knowledge.title')}
            </h1>
            <span className="shrink-0 text-xs text-[var(--color-text-tertiary)]">
              {documents.length}
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-0.5">
            <button
              onClick={() => {
                setCreatingParent(null)
                setNewFolderName('')
              }}
              title={t('knowledge.newFolder')}
              className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)]"
            >
              <FolderPlus size={15} />
            </button>
            <button
              onClick={() => fileInputRef.current?.click()}
              title={t('knowledge.upload')}
              className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-accent)]"
            >
              <Upload size={15} />
            </button>
            {documents.length > 0 && (
              <button
                onClick={() => setShowClean(true)}
                title={t('knowledge.cleanAll')}
                className="rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-danger-bg)] hover:text-[var(--color-danger)]"
              >
                <Trash2 size={15} />
              </button>
            )}
            <button
              onClick={() => setMobileTreeOpen(false)}
              className="rounded p-1.5 text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-secondary)] md:hidden"
            >
              <X size={15} />
            </button>
          </div>
        </div>

        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept=".pdf,.txt,.md,.docx,.pptx"
          className="hidden"
          onChange={(event) => {
            if (event.target.files) handleFilesSelected(event.target.files)
            event.target.value = ''
          }}
        />

        {/* 文件夹树 */}
        <div className="max-h-[45%] shrink-0 overflow-y-auto px-2 py-2">
          <TreeEntry
            icon={<FileText size={14} />}
            label={t('knowledge.allFiles')}
            count={documents.length}
            active={activeFolder === ALL}
            onClick={() => selectFolder(ALL)}
          />
          <TreeEntry
            icon={<Folder size={14} />}
            label={t('knowledge.unfiled')}
            count={tree?.unfiled_count ?? 0}
            active={activeFolder === UNFILED}
            onClick={() => selectFolder(UNFILED)}
            dropActive={dropKey === UNFILED}
            onDragOver={(event) => {
              if (!event.dataTransfer.types.includes(DOC_MIME)) return
              event.preventDefault()
              event.stopPropagation()
              setDropKey(UNFILED)
            }}
            onDragLeave={() => setDropKey((key) => (key === UNFILED ? null : key))}
            onDrop={(event) => {
              const filename = event.dataTransfer.getData(DOC_MIME)
              if (!filename) return
              event.preventDefault()
              event.stopPropagation()
              setDropKey(null)
              setDragDoc(null)
              void handleMoveDoc(filename, null)
            }}
          />

          {creatingParent === null && renderNewFolderInput(0)}

          {treeRows.map(({ folder, depth, hasChildren }) => (
            <Fragment key={folder.id}>
              <TreeEntry
                icon={expanded.has(folder.id) ? <FolderOpen size={14} /> : <Folder size={14} />}
                label={folder.name}
                count={folder.document_count}
                depth={depth}
                active={activeFolder === folder.id}
                dropActive={dropKey === folder.id}
                onClick={() => selectFolder(folder.id)}
                expandable={hasChildren}
                expanded={expanded.has(folder.id)}
                onToggle={() => toggleExpand(folder.id)}
                onDragOver={(event) => {
                  if (!event.dataTransfer.types.includes(DOC_MIME)) return
                  event.preventDefault()
                  event.stopPropagation()
                  setDropKey(folder.id)
                }}
                onDragLeave={() => setDropKey((key) => (key === folder.id ? null : key))}
                onDrop={(event) => {
                  const filename = event.dataTransfer.getData(DOC_MIME)
                  if (!filename) return
                  event.preventDefault()
                  event.stopPropagation()
                  setDropKey(null)
                  setDragDoc(null)
                  void handleMoveDoc(filename, folder.id)
                }}
                actions={
                  editingId === folder.id ? null : (
                    <>
                      <button
                        onClick={(event) => {
                          event.stopPropagation()
                          setExpanded((prev) => new Set(prev).add(folder.id))
                          setCreatingParent(folder.id)
                          setNewFolderName('')
                        }}
                        title={t('knowledge.newSubfolder')}
                        className="rounded p-0.5 text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)]"
                      >
                        <Plus size={12} />
                      </button>
                      <button
                        onClick={(event) => {
                          event.stopPropagation()
                          startRename(folder)
                        }}
                        title={t('knowledge.rename')}
                        className="rounded p-0.5 text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)]"
                      >
                        <Pencil size={12} />
                      </button>
                      <button
                        onClick={(event) => {
                          event.stopPropagation()
                          setFolderToDelete(folder)
                        }}
                        title={t('knowledge.deleteFolder')}
                        className="rounded p-0.5 text-[var(--color-text-tertiary)] hover:text-[var(--color-danger)]"
                      >
                        <Trash2 size={12} />
                      </button>
                    </>
                  )
                }
                editing={
                  editingId === folder.id ? (
                    <input
                      autoFocus
                      value={editName}
                      onChange={(event) => setEditName(event.target.value)}
                      onClick={(event) => event.stopPropagation()}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') void submitRename(folder)
                        if (event.key === 'Escape') {
                          cancelRenameRef.current = true
                          setEditingId(null)
                        }
                      }}
                      onBlur={() => {
                        if (cancelRenameRef.current) {
                          cancelRenameRef.current = false
                          return
                        }
                        void submitRename(folder)
                      }}
                      maxLength={60}
                      className="min-w-0 flex-1 rounded border border-[var(--color-accent)] bg-[var(--color-bg)] px-1 py-0.5 text-xs text-[var(--color-text)] outline-none"
                    />
                  ) : null
                }
              />
              {creatingParent === folder.id && renderNewFolderInput(depth + 1)}
            </Fragment>
          ))}

          {!loading && treeRows.length === 0 && creatingParent === undefined && (
            <p className="px-2 py-3 text-[11px] text-[var(--color-text-placeholder)]">
              还没有文件夹。点右上角的新建按钮开始整理。
            </p>
          )}
        </div>

        {/* 当前文件夹的文档列表 */}
        <div className="flex min-h-0 flex-1 flex-col border-t border-[var(--color-border)]">
          <div className="flex shrink-0 items-center justify-between gap-2 px-4 py-2">
            <div className="flex min-w-0 items-center gap-1.5">
              <p className="truncate text-xs font-medium text-[var(--color-text-secondary)]">
                {activeFolderName}
              </p>
              <span className="shrink-0 text-[11px] text-[var(--color-text-placeholder)]">
                {visibleDocs.length}
              </span>
            </div>
            <button
              onClick={() => fileInputRef.current?.click()}
              className="shrink-0 rounded border border-[var(--color-border)] px-1.5 py-0.5 text-[11px] text-[var(--color-text-tertiary)] transition-colors hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]"
            >
              {t('knowledge.upload')}
            </button>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
            {loading ? (
              <div className="space-y-2">
                {[1, 2, 3].map((index) => (
                  <div key={index} className="h-12 animate-pulse rounded-md bg-[var(--color-bg-tertiary)]" />
                ))}
              </div>
            ) : visibleDocs.length === 0 ? (
              <p className="px-2 py-6 text-center text-[11px] text-[var(--color-text-placeholder)]">
                {t('knowledge.noDocs')}
              </p>
            ) : (
              visibleDocs.map((doc) => {
                const active = selectedDoc === doc.filename
                return (
                  <div
                    key={doc.filename}
                    draggable
                    onDragStart={(event) => {
                      event.dataTransfer.setData(DOC_MIME, doc.filename)
                      event.dataTransfer.effectAllowed = 'move'
                      setDragDoc(doc.filename)
                    }}
                    onDragEnd={() => {
                      setDragDoc(null)
                      setDropKey(null)
                    }}
                    onClick={() => {
                      setSelectedDoc(doc.filename)
                      setHighlight(null)
                      setMobileTreeOpen(false)
                    }}
                    className={`group flex cursor-pointer items-start gap-2 rounded-md px-2 py-2 transition-colors ${
                      active
                        ? 'bg-[var(--color-accent-bg)]'
                        : 'hover:bg-[var(--color-bg-secondary)]'
                    } ${dragDoc === doc.filename ? 'opacity-50' : ''}`}
                  >
                    {doc.source_kind === 'web' ? (
                      <Globe2
                        size={13}
                        className={`mt-0.5 shrink-0 ${active ? 'text-[var(--color-accent)]' : 'text-[var(--color-text-tertiary)]'}`}
                      />
                    ) : (
                      <FileText
                        size={13}
                        className={`mt-0.5 shrink-0 ${active ? 'text-[var(--color-accent)]' : 'text-[var(--color-text-tertiary)]'}`}
                      />
                    )}
                    <div className="min-w-0 flex-1">
                      <p
                        className={`truncate text-[13px] ${active ? 'text-[var(--color-accent)]' : 'text-[var(--color-text)]'}`}
                        title={docTitle(doc)}
                      >
                        {docTitle(doc)}
                      </p>
                      <p className="truncate text-[11px] text-[var(--color-text-placeholder)]">
                        {doc.source_kind === 'web' ? docHost(doc.source_url) : `${doc.chunk_count} 段`}
                        {doc.created_at ? ` · ${formatDate(doc.created_at)}` : ''}
                      </p>
                    </div>
                    <button
                      onClick={(event) => {
                        event.stopPropagation()
                        setDocToDelete(doc)
                      }}
                      title={t('note.delete')}
                      className="shrink-0 rounded p-0.5 text-[var(--color-text-tertiary)] opacity-0 transition-opacity hover:text-[var(--color-danger)] group-hover:opacity-100"
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                )
              })
            )}
          </div>
        </div>

        {/* 上传进度：只在有任务时占位，不挤占列表 */}
        {uploadFiles.length > 0 && (
          <div className="max-h-32 shrink-0 overflow-y-auto border-t border-[var(--color-border)] px-3 py-2">
            <div className="mb-1 flex items-center justify-between">
              <span className="text-[10px] text-[var(--color-text-placeholder)]">上传进度</span>
              <button
                onClick={() => setUploadFiles([])}
                className="rounded p-0.5 text-[var(--color-text-tertiary)] hover:text-[var(--color-text)]"
                title="收起"
              >
                <X size={11} />
              </button>
            </div>
            <div className="space-y-1">
              {uploadFiles.map((item, index) => (
                <div key={index} className="flex items-center gap-2 text-[11px]">
                  {item.status === 'success' ? (
                    <CheckCircle2 size={12} className="shrink-0 text-[var(--color-success)]" />
                  ) : item.status === 'fail' ? (
                    <AlertCircle size={12} className="shrink-0 text-[var(--color-danger)]" />
                  ) : (
                    <Loader2 size={12} className="shrink-0 animate-spin text-[var(--color-accent)]" />
                  )}
                  <span className="min-w-0 flex-1 truncate text-[var(--color-text-secondary)]">
                    {item.file.name}
                  </span>
                  <span className="shrink-0 text-[var(--color-text-placeholder)]">
                    {item.status === 'success' ? '完成' : formatSize(item.file.size)}
                  </span>
                </div>
              ))}
              {uploadDone === uploadTotal && uploadDone > 0 && (
                <p className="text-center text-[11px] text-[var(--color-success)]">
                  {t('knowledge.success')}
                </p>
              )}
            </div>
          </div>
        )}

        {fileDragOver && (
          <div className="pointer-events-none absolute inset-x-2 bottom-2 rounded-md bg-[var(--color-accent-bg)] px-3 py-2 text-center text-[11px] text-[var(--color-accent)]">
            {t('knowledge.dropToUpload')}「{activeFolderName}」
          </div>
        )}
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        {selectedDoc ? (
          <DocumentViewer
            key={selectedDoc}
            filename={selectedDoc}
            sourceUrl={documents.find((item) => item.filename === selectedDoc)?.source_url}
            highlight={highlight}
            onBack={returnTo ? () => navigate(returnTo) : undefined}
            onDelete={() => {
              const doc = documents.find((item) => item.filename === selectedDoc)
              if (doc) setDocToDelete(doc)
            }}
            // 编辑保存后段数变了，左栏的「N 段」与文档数要重拉
            onSaved={() => void loadTree(true)}
          />
        ) : (
          <div className="flex flex-1 items-center justify-center">
            <EmptyState
              icon={<FileText size={44} />}
              message={t('knowledge.selectDoc')}
              action={
                <button
                  onClick={() => fileInputRef.current?.click()}
                  className="flex items-center gap-2 rounded-md bg-[var(--color-accent)] px-4 py-2 text-sm text-white transition-colors hover:bg-blue-700"
                >
                  <Upload size={14} />
                  {t('knowledge.upload')}
                </button>
              }
            />
          </div>
        )}
      </section>

      <button
        onClick={() => setMobileTreeOpen(true)}
        className="fixed bottom-6 right-6 z-20 flex h-11 w-11 items-center justify-center rounded-full bg-[var(--color-accent)] text-white shadow-lg md:hidden"
        title={t('knowledge.title')}
      >
        <Menu size={18} />
      </button>

      <ConfirmDialog
        open={showClean}
        onOpenChange={setShowClean}
        title={t('knowledge.cleanAll')}
        message={t('knowledge.cleanConfirm')}
        variant="danger"
        confirmText={t('knowledge.cleanAll')}
        onConfirm={handleCleanAll}
      />
      <ConfirmDialog
        open={!!docToDelete}
        onOpenChange={() => setDocToDelete(null)}
        title={t('common.confirm')}
        message={t('knowledge.deleteConfirm')}
        variant="danger"
        confirmText={t('note.delete')}
        onConfirm={handleDeleteDoc}
      />
      <ConfirmDialog
        open={!!folderToDelete}
        onOpenChange={() => setFolderToDelete(null)}
        title={t('knowledge.deleteFolder')}
        message={`「${folderToDelete?.name ?? ''}」${t('knowledge.deleteFolderConfirm')}`}
        variant="danger"
        confirmText={t('note.delete')}
        onConfirm={handleDeleteFolder}
      />
    </div>
  )
}

interface TreeEntryProps {
  icon: React.ReactNode
  label: string
  count: number
  depth?: number
  active?: boolean
  dropActive?: boolean
  expandable?: boolean
  expanded?: boolean
  onToggle?: () => void
  onClick: () => void
  onDragOver?: (event: React.DragEvent) => void
  onDragLeave?: () => void
  onDrop?: (event: React.DragEvent) => void
  actions?: React.ReactNode
  editing?: React.ReactNode
}

/**
 * 树里的一行。
 *
 * 点击整行 = 选中；chevron 单独点 = 展开/收起。
 * 展开和选中必须分开：点父夹只想选它，不该顺手把子树收掉。
 */
function TreeEntry({
  icon,
  label,
  count,
  depth = 0,
  active,
  dropActive,
  expandable,
  expanded,
  onToggle,
  onClick,
  onDragOver,
  onDragLeave,
  onDrop,
  actions,
  editing,
}: TreeEntryProps) {
  if (editing) {
    return (
      <div
        className="flex items-center gap-1 rounded-md py-1 pr-1"
        style={{ paddingLeft: 8 + depth * 12 }}
      >
        {icon}
        {editing}
      </div>
    )
  }

  return (
    <div
      onClick={onClick}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
      style={{ paddingLeft: 6 + depth * 12 }}
      className={`group flex cursor-pointer items-center gap-1 rounded-md py-1.5 pr-1.5 transition-colors ${
        active
          ? 'bg-[var(--color-accent-bg)] text-[var(--color-accent)]'
          : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]'
      } ${dropActive ? 'ring-2 ring-[var(--color-accent)]' : ''}`}
    >
      {expandable ? (
        <button
          onClick={(event) => {
            event.stopPropagation()
            onToggle?.()
          }}
          className="shrink-0 rounded p-0.5 text-[var(--color-text-tertiary)] hover:text-[var(--color-text)]"
        >
          {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        </button>
      ) : (
        <span className="w-4 shrink-0" />
      )}
      <span className="shrink-0">{icon}</span>
      <span className="min-w-0 flex-1 truncate text-[13px]">{label}</span>
      <span className="shrink-0 text-[11px] text-[var(--color-text-placeholder)] group-hover:hidden">
        {count || ''}
      </span>
      {actions && (
        <span className={`${active ? 'flex' : 'hidden group-hover:flex'} shrink-0 items-center gap-0.5`}>
          {actions}
        </span>
      )}
    </div>
  )
}
