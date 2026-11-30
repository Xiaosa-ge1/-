import { useEffect, useState, useCallback, useRef } from 'react'
import { useParams, useNavigate, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { ArrowLeft, Save, Trash2, Download, Link2, ListTree, FileText, Users, GraduationCap, BookOpen, ListTodo, BookMarked, Plus, GripVertical } from 'lucide-react'
import TiptapEditor, { type TiptapEditorHandle } from '../components/TiptapEditor'
import TagInput from '../components/common/TagInput'
import RelatedFragments from '../components/note/RelatedFragments'
import OutlinePanel from '../components/note/OutlinePanel'
import { notesApi } from '../api/notes'
import { noteTemplatesApi } from '../api/noteTemplates'
import type { Note, NoteTemplate } from '../types/api'
import ConfirmDialog from '../components/common/ConfirmDialog'
import { safeBackTo } from '../utils/nav'
import { normalizeMarkdownTables, plainExcerpt } from '../utils/markdown'

const ICON_MAP: Record<string, React.ComponentType<{ size?: number; className?: string }>> = {
  FileText, Users, GraduationCap, BookOpen, ListTodo, BookMarked,
}

const CATEGORY_LABEL_MAP: Record<string, string> = {
  work: '工作', study: '学习', life: '生活', project: '技术', other: '其他',
}

const CATEGORIES = [
  { label: '工作', value: 'work' },
  { label: '学习', value: 'study' },
  { label: '生活', value: 'life' },
  { label: '技术', value: 'project' },
  { label: '其他', value: 'other' },
]
const DRAFT_KEY = 'note_draft'
/**
 * 自动保存的防抖窗口（毫秒）。
 *
 * 2.5 秒是「一句话打完的停顿」：再短会在打字途中反复落库，每次 update 都要
 * 触发一次后台向量化；再长则用户切走时容易丢最后一段。
 */
const AUTOSAVE_DELAY = 2500

interface Draft {
  title: string
  content: string
  tags?: string[]
  category?: string
}

/**
 * 新建页的本地草稿。
 *
 * 🔴 只在「用户明确选择继续编辑」时才回填（2026-11-12 修）：
 * 此前进入 /notes/new 会无条件把这份草稿灌进编辑框，于是刚点「新建笔记」就看到
 * 上一篇的内容，用户以为新建失败或者内容串了。现在改成在模板页给一张提示卡，
 * 由用户决定「继续编辑」还是「丢弃」。
 */
function readDraft(): Draft | null {
  try {
    const raw = localStorage.getItem(DRAFT_KEY)
    if (!raw) return null
    const draft = JSON.parse(raw) as Draft
    if (!(draft.title || '').trim() && !(draft.content || '').trim()) return null
    return draft
  } catch {
    return null
  }
}

export default function NoteEditor() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { t } = useTranslation()
  /**
   * 从 AI 会话的来源卡片点进来时会带 `?from=/chat/<sessionId>`，
   * 「返回」据此回到那场对话，而不是把用户丢到笔记列表（2026-10-28）。
   * `from` 来自地址栏，属用户可控输入，必须走白名单校验。
   */
  const [searchParams] = useSearchParams()
  const backTo = safeBackTo(searchParams.get('from'), '/notes')
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [category, setCategory] = useState('')
  const [tags, setTags] = useState<string[]>([])
  /** 已有标签：输入时给联想，避免同一个概念多写一种写法 */
  const [tagSuggestions, setTagSuggestions] = useState<string[]>([])
  /** 上次没保存的草稿，只在新建页提示，不自动回填 */
  const [pendingDraft, setPendingDraft] = useState<Draft | null>(null)
  /**
   * 是否参与每日复习。
   *
   * 骑行记录、周记、会议流水写下来是为了留档，不是为了背 —— 之前它们也进复习队列，
   * 22 条待复习里混着一堆不该出题的，真正该背的知识被摊薄。默认参与，逐篇可关。
   */
  const [reviewEnabled, setReviewEnabled] = useState(false)
  /** 本篇目标题数；空串 = 跟随设置页的全局默认 */
  const [questionCount, setQuestionCount] = useState('')
  /** 用户是否动过开关：新建时没动就别传，交由默认规则判定 */
  const [reviewTouched, setReviewTouched] = useState(false)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveStatus, setSaveStatus] = useState<'unsaved' | 'saved'>('unsaved')
  /**
   * 已有笔记的自动保存状态（2026-11-15）。
   *
   * 此前只有手动保存：写完不点按钮就全丢，用户还得记着按 Ctrl+S。
   * 现在停手 2.5 秒就落库，手动保存退化成「立即保存」。
   */
  const [autoSaveState, setAutoSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  /** 上一次成功保存的内容快照：与它相同就不再发请求（每次 update 都会触发后台向量化） */
  const savedSnapshotRef = useRef('')
  /** 「已保存」提示的淡出定时器 */
  const savedFlashRef = useRef<number | null>(null)
  /** 首次加载完成后先记基线，否则会把刚读出来的内容原样存回去 */
  const baselineSetRef = useRef(false)
  const [showDelete, setShowDelete] = useState(false)
  const [showRelated, setShowRelated] = useState(false)
  const [showOutline, setShowOutline] = useState(false)
  const [showTemplatePicker, setShowTemplatePicker] = useState(false)
  const [showTemplateManager, setShowTemplateManager] = useState(false)
  const [templateName, setTemplateName] = useState('')
  const [editingTemplate, setEditingTemplate] = useState<NoteTemplate | null>(null)
  const [showNewTemplateForm, setShowNewTemplateForm] = useState(false)
  const [showSaveAsTemplate, setShowSaveAsTemplate] = useState(false)
  const [templates, setTemplates] = useState<NoteTemplate[]>([])
  const [templateItems, setTemplateItems] = useState<NoteTemplate[]>([])
  const [editForm, setEditForm] = useState({ name: '', title: '', content: '', category: '', tags: '' })
  const [newTemplateForm, setNewTemplateForm] = useState({ name: '', title: '', content: '', category: '', tags: '' })
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null)
  const templateApplied = useRef(false)
  const editorRef = useRef<TiptapEditorHandle>(null)
  const dragItem = useRef<number | null>(null)
  /**
   * 同步提交锁。
   *
   * 🔴 `saving` 是 state，只够把按钮置灰 —— 同一帧里连着触发的 Ctrl+S（含长按产生的
   * 系统重复事件）跑在 React 重渲染之前，会同时通过 `saving === false` 这道检查，
   * 一次按出好几条 create。ref 是同步写，才能真挡住。
   */
  const submittingRef = useRef(false)
  /**
   * 已创建成功、但路由还没切到 `/notes/:id` 时的 id。
   * 这段窗口里再点保存必须走更新，否则又是一个 create。
   */
  const createdIdRef = useRef<string | null>(null)
  /**
   * 是否已经进入编辑态（关掉模板页）。
   *
   * 🔴 模板页停留期间**绝不能碰 localStorage**（2026-11-14 修）：
   * 此前 autoSave 在挂载 2 秒后带着空标题/空正文执行，走 `removeItem(DRAFT_KEY)`，
   * 把刚读进 `pendingDraft`、正准备让用户选「继续编辑」的草稿直接删掉 ——
   * 表现就是「第一次进来有卡片，退出去再进来就没了」。
   */
  const draftArmedRef = useRef(false)
  /** 已经成功保存：卸载时不要再把草稿写回去，否则保存成功又冒出一张草稿卡 */
  const savedRef = useRef(false)
  /** 最新内容的镜像，供卸载时的同步落盘使用（防抖 2 秒内切走也不会丢） */
  const draftSnapshotRef = useRef<Draft>({ title: '', content: '', tags: [], category: '' })
  const isNew = !id || id === 'new'

  useEffect(() => {
    draftSnapshotRef.current = { title, content, tags, category }
  }, [title, content, tags, category])

  // 标签联想候选：拉一次就够，失败也不影响编辑
  useEffect(() => {
    notesApi.getTags()
      .then((data) => setTagSuggestions(data.items.map((t) => t.name)))
      .catch(() => {})
  }, [])

  // 切到另一篇笔记时清掉，避免拿上一篇的新建 id 去更新
  useEffect(() => {
    createdIdRef.current = null
    // 换了一篇：自动保存的基线要重新记，否则会拿新笔记的内容去和旧笔记的快照比
    baselineSetRef.current = false
    savedSnapshotRef.current = ''
  }, [id])

  const loadTemplateOrder = (): string[] => {
    try {
      const raw = localStorage.getItem('template_order')
      return raw ? JSON.parse(raw) : []
    } catch {
      return []
    }
  }
  const saveTemplateOrder = (ids: string[]) => {
    localStorage.setItem('template_order', JSON.stringify(ids))
  }

  useEffect(() => {
    if (isNew) {
      setShowTemplatePicker(true)
      // 有上次没保存完的内容就摆在模板页上让用户选，不偷偷灌进编辑框
      setPendingDraft(readDraft())
      return
    }
    setLoading(true)
    // 上报「用户打开了这篇」：回顾提醒靠它判断「长期没打开」。
    // 不等结果、失败静默 —— 打开笔记不该因为埋点失败而卡住。
    void notesApi.markOpened(id).catch(() => {})
    notesApi.get(id).then((res) => {
      const note = res.data as Note
      setTitle(note.title)
      // 存量笔记里可能有被空行拆散的表格：读入时就归位，保存后自然修好
      setContent(normalizeMarkdownTables(note.content))
      setCategory(note.category || '')
      setTags(note.tags || [])
      // 默认「不参与」（2026-11-07 翻转）：只有明确为 true 才开，
      // 老数据缺字段时也按关处理，和后端 _doc_to_response 的口径一致
      setReviewEnabled(note.review_enabled === true)
      setQuestionCount(note.review_question_count ? String(note.review_question_count) : '')
      setReviewTouched(false)
      // 换了一篇：先把自动保存的状态清掉，别让它继续显示上一篇的「已保存」
      setAutoSaveState('idle')
    }).catch(() => {}).finally(() => setLoading(false))
  }, [id, isNew])

  const autoSave = useCallback(() => {
    if (!isNew) return
    // 模板页还没选就走人：此时 title/content 是空壳，写或清都会破坏已有草稿
    if (!draftArmedRef.current || savedRef.current) return
    // 空内容不留草稿：否则下次新建会弹出一张「无标题」的空草稿提示
    if (!title.trim() && !content.trim()) {
      localStorage.removeItem(DRAFT_KEY)
      return
    }
    const draft: Draft = { title, content, tags, category }
    localStorage.setItem(DRAFT_KEY, JSON.stringify(draft))
    setSaveStatus('saved')
  }, [title, content, tags, category, isNew])

  useEffect(() => {
    const timer = setTimeout(autoSave, 2000)
    return () => clearTimeout(timer)
  }, [autoSave])

  /** 当前编辑内容的指纹：相同就不再发保存请求（每次 update 都会触发一次后台向量化） */
  const contentSnapshot = useCallback(
    () => JSON.stringify({ title, content, category, tags, reviewEnabled, questionCount }),
    [title, content, category, tags, reviewEnabled, questionCount],
  )

  /**
   * 已有笔记的静默自动保存。
   *
   * 与 `handleSave` 的区别：不弹 toast、不挡输入、失败只落状态。
   * 用户正在打字时弹「保存成功」是很打扰的 —— 那种提示应该只出现在手动保存时。
   */
  const autoSaveRemote = useCallback(async () => {
    if (isNew) return
    const targetId = createdIdRef.current ?? id
    if (!targetId) return
    // 手动保存正在跑 → 让它跑完，别两条请求打架
    if (submittingRef.current) return
    if (!navigator.onLine) {
      setAutoSaveState('error')
      return
    }

    const snapshot = contentSnapshot()
    if (snapshot === savedSnapshotRef.current) return

    submittingRef.current = true
    setAutoSaveState('saving')
    try {
      await notesApi.update(targetId, {
        title, content, category, tags,
        review_enabled: reviewEnabled,
        review_question_count: questionCount ? Number(questionCount) : null,
      })
      savedSnapshotRef.current = snapshot
      setAutoSaveState('saved')
      // 2 秒后淡出：「已保存」不该长期挂在标题旁，那会变成另一个噪音
      if (savedFlashRef.current !== null) window.clearTimeout(savedFlashRef.current)
      savedFlashRef.current = window.setTimeout(() => {
        savedFlashRef.current = null
        setAutoSaveState('idle')
      }, 2000)
    } catch {
      // 静默失败：状态行显示「未保存」，用户可手动重试。绝不弹 toast 打断打字。
      setAutoSaveState('error')
    } finally {
      submittingRef.current = false
    }
  }, [isNew, id, title, content, category, tags, reviewEnabled, questionCount, contentSnapshot])

  useEffect(() => {
    if (isNew || loading) return

    const snapshot = contentSnapshot()
    // 刚把笔记读进编辑器：这是基线，不是「用户改动」，不能存回去
    if (!baselineSetRef.current) {
      savedSnapshotRef.current = snapshot
      baselineSetRef.current = true
      return
    }
    if (snapshot === savedSnapshotRef.current) return

    const timer = window.setTimeout(() => { void autoSaveRemote() }, AUTOSAVE_DELAY)
    return () => window.clearTimeout(timer)
  }, [contentSnapshot, autoSaveRemote, isNew, loading])

  /**
   * 卸载时同步落盘。
   *
   * 防抖是 2 秒，而「写完就点返回」通常不到 2 秒 —— 只靠 autoSave 会整段丢掉。
   * 这里读 ref 的最新快照，不依赖 state 是否已刷新。
   */
  useEffect(() => {
    return () => {
      if (!isNew || !draftArmedRef.current || savedRef.current) return
      const draft = draftSnapshotRef.current
      if (!draft.title.trim() && !draft.content.trim()) return
      localStorage.setItem(DRAFT_KEY, JSON.stringify(draft))
    }
  }, [isNew])

  /** 继续编辑上次的草稿：跳过模板，直接把内容带进编辑框 */
  const resumeDraft = () => {
    if (!pendingDraft) return
    setTitle(pendingDraft.title || '')
    setContent(normalizeMarkdownTables(pendingDraft.content || ''))
    setCategory(pendingDraft.category || '')
    setTags(pendingDraft.tags || [])
    setPendingDraft(null)
    setShowTemplatePicker(false)
    draftArmedRef.current = true
  }

  const discardDraft = () => {
    localStorage.removeItem(DRAFT_KEY)
    setPendingDraft(null)
    // 用户明确丢弃：卸载时不许再把快照写回去
    draftArmedRef.current = false
  }

  /**
   * @param opts.silent 自动保存路径用：存了但不弹提示。
   *   插入附件后那个 800ms 定时器也走这里，它会和用户手点「立即保存」
   *   撞在一起 —— 同一秒弹两个「已保存」，用户会以为存了两份。
   */
  const handleSave = async (opts?: { silent?: boolean }) => {
    // 🔴 第一道闸：同步锁。Ctrl+S 长按会在同一帧连发多次，state 拦不住
    if (submittingRef.current) return

    // 已经建过（哪怕路由还没切过去）就只更新，不再 create
    const targetId = createdIdRef.current ?? (isNew ? null : id)

    /**
     * 内容没变就不再发请求（2026-11-15）。
     *
     * 本地后端一次 update 只要几十毫秒，`disabled={saving}` 还没渲染完
     * 按钮就恢复了，双击的第二下会真的再存一次、再弹一次。判等之后
     * 第二下直接走这里：不发请求，只保留一次「已保存」反馈。
     */
    if (targetId && contentSnapshot() === savedSnapshotRef.current) {
      if (!opts?.silent) toast.success('已保存', { id: 'note-saved' })
      return
    }
    if (!targetId && !title.trim() && !content.trim()) {
      toast.error('标题和正文都是空的，写点什么再保存')
      return
    }

    /**
     * 离线闸门（2026-11-14）。
     *
     * 这个应用的后端跑在本机，断网时请求照样能通 —— 于是「保存成功」弹得毫无破绽，
     * 用户却以为内容已经同步出去了。离线一律不报成功：新笔记落本地草稿，
     * 已有笔记明确告知改动未保存。只有真的拿到服务端响应才允许说「已保存」。
     */
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      if (isNew) {
        autoSave()
        toast.error('当前没有网络，已存为本地草稿；联网后再点保存')
      } else {
        toast.error('当前没有网络，改动还没保存，联网后请重试')
      }
      return
    }

    submittingRef.current = true
    setSaving(true)
    try {
      if (!targetId) {
        const res = await notesApi.create({
          title, content, category: category || undefined, tags,
          // 没动过开关就不传，让后端按「分类默认规则」判定；
          // 传了就等于用户明确表态，规则不再覆盖这篇
          ...(reviewTouched ? { review_enabled: reviewEnabled } : {}),
          ...(questionCount ? { review_question_count: Number(questionCount) } : {}),
        })
        const newId = (res.data as Note).id
        // 先记下 id 再跳转：跳转生效前的任何一次保存都走更新
        createdIdRef.current = newId
        // 卸载时不许再把草稿写回去：这篇已经落库了
        savedRef.current = true
        setPendingDraft(null)
        localStorage.removeItem(DRAFT_KEY)
        navigate(`/notes/${newId}`, { replace: true })
      } else {
        await notesApi.update(targetId, {
          title, content, category, tags,
          review_enabled: reviewEnabled,
          // 留空 = 跟随全局默认，后端靠 model_fields_set 识别这是「清空」而不是「不修改」
          review_question_count: questionCount ? Number(questionCount) : null,
        })
        savedRef.current = true
        // 手动存过了：把基线推平，否则自动保存会在 2.5 秒后再存一次同样的内容
        savedSnapshotRef.current = contentSnapshot()
        setAutoSaveState('saved')
        // 不显示「正在建立索引」（2026-11-15）：索引是内部概念，而且这句话
        // 已经不成立 —— 语义检索为空时会走字面兜底（agent_tools._literal_note_fallback），
        // 「等半分钟才能被搜到」只会让用户不敢用。
        // 固定 id：即便同一次保存在别处再弹一次，也只会替换掉原来那条，
        // 不会在屏幕右上角并排堆两个「已保存」
        if (!opts?.silent) toast.success('已保存', { id: 'note-saved' })
      }
    } catch (err) {
      const detail = err as { code?: string; response?: unknown } | undefined
      // 超时 ≠ 失败：请求可能已经在后端落库了，只是向量化太久。提示用户去列表确认，
      // 不要让他以为没存上又按一次（那正是重复笔记的来源）
      const timedOut = detail?.code === 'ECONNABORTED'
      // 拿不到 response = 请求根本没到服务端（断网、后端没起）；能拿到 4xx/5xx 才是「保存失败」
      const networkError = !detail?.response
      if (timedOut) {
        toast.error('保存超时，可能已经存上了，请返回列表确认，不要重复提交')
      } else if (networkError) {
        if (isNew) {
          // 草稿是这种情况下唯一能保住内容的地方，必须落盘后再报错
          autoSave()
          toast.error('网络不可用，内容已存为本地草稿；联网后请再保存')
        } else {
          toast.error('网络不可用，保存失败，改动还在编辑框里，请联网后重试')
        }
      } else {
        toast.error('保存失败')
      }
    } finally {
      submittingRef.current = false
      setSaving(false)
    }
  }

  const handleDelete = async () => {
    if (!id) return
    try {
      await notesApi.delete(id)
      // 2026-11-12 起删除是软删，别再提示「已删除」让用户以为找不回来了
      toast.success('已移入回收站，30 天内可以恢复')
      navigate('/notes')
    } catch {
      toast.error('删除失败')
    }
  }

  const handleDownload = async () => {
    if (!id) return
    try {
      const blob = await notesApi.download(id)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `${title || 'note'}.md`
      a.click()
      URL.revokeObjectURL(url)
    } catch {
      toast.error('下载失败')
    }
  }

  const applyTemplate = (tpl: NoteTemplate) => {
    setTitle(tpl.title)
    setContent(normalizeMarkdownTables(tpl.content))
    setCategory(tpl.category || '')
    setTags(tpl.tags || [])
    setShowTemplatePicker(false)
    templateApplied.current = true
    draftArmedRef.current = true
  }

  const handleSaveAsTemplate = async () => {
    if (!templateName.trim()) return
    try {
      await noteTemplatesApi.create({
        name: templateName.trim(),
        category,
        title,
        content,
        tags,
      })
      toast.success('模板已保存')
      setShowSaveAsTemplate(false)
      setTemplateName('')
      refreshTemplates()
    } catch {
      toast.error('保存模板失败')
    }
  }

  const refreshTemplates = () => {
    noteTemplatesApi.list().then((res) => {
      const list = (res.data as NoteTemplate[]) || []
      setTemplates(list)
      const order = loadTemplateOrder()
      if (order) {
        const map = new Map(list.map((t) => [t.id, t]))
        const ordered = order.map((id) => map.get(id)).filter(Boolean) as NoteTemplate[]
        const rest = list.filter((t) => !order.includes(t.id))
        setTemplateItems([...ordered, ...rest])
      } else {
        setTemplateItems(list)
      }
    }).catch(() => {})
  }

  const startEditTemplate = (tpl: NoteTemplate) => {
    setEditingTemplate(tpl)
    setEditForm({
      name: tpl.name,
      title: tpl.title,
      content: tpl.content,
      category: tpl.category || '',
      tags: (tpl.tags || []).join(', '),
    })
  }

  const handleUpdateTemplate = async () => {
    if (!editingTemplate) return
    try {
      await noteTemplatesApi.update(editingTemplate.id, {
        name: editForm.name,
        title: editForm.title,
        content: editForm.content,
        category: editForm.category,
        tags: editForm.tags.split(',').map((t) => t.trim()).filter(Boolean),
      })
      toast.success('模板已更新')
      setEditingTemplate(null)
      refreshTemplates()
    } catch {
      toast.error('更新失败')
    }
  }

  const handleDeleteTemplate = async (tpl: NoteTemplate) => {
    if (tpl.is_default) return
    try {
      await noteTemplatesApi.delete(tpl.id)
      toast.success('已删除')
      refreshTemplates()
    } catch {
      toast.error('删除失败')
    }
  }

  const handleTemplateDragStart = (index: number) => {
    dragItem.current = index
  }

  const handleTemplateDragOver = (index: number) => {
    setDragOverIndex(index)
  }

  const handleTemplateDrop = async () => {
    const from = dragItem.current
    dragItem.current = null
    setDragOverIndex(null)
    if (from === null) return
    const reordered = [...templateItems]
    const [moved] = reordered.splice(from, 1)
    if (!moved) return
    reordered.splice(dragOverIndex ?? reordered.length, 0, moved)
    setTemplateItems(reordered)
    const ids = reordered.map((t) => t.id)
    saveTemplateOrder(ids)
    try {
      await noteTemplatesApi.reorder(ids)
    } catch {
      toast.error('排序保存失败')
    }
  }

  const handleCreateTemplate = async () => {
    if (!newTemplateForm.name.trim()) return
    try {
      await noteTemplatesApi.create({
        name: newTemplateForm.name.trim(),
        title: newTemplateForm.title,
        content: newTemplateForm.content,
        category: newTemplateForm.category,
        tags: newTemplateForm.tags.split(',').map((t) => t.trim()).filter(Boolean),
      })
      toast.success('模板已创建')
      setShowNewTemplateForm(false)
      setNewTemplateForm({ name: '', title: '', content: '', category: '', tags: '' })
      refreshTemplates()
    } catch {
      toast.error('创建失败')
    }
  }

  const handleSaveRef = useRef(handleSave)
  handleSaveRef.current = handleSave

  /**
   * 「解析成正文」插入后自动保存（2026-11-14）。
   *
   * 🔴 必须延迟：insertContent 触发的 onUpdate 只是 setState，React 还没提交，
   * 立刻调 handleSave 拿到的是**插入前**的 content，存了等于没存。
   * 800ms 足够让 state 落地，也给「连续插两份文件」留出合并窗口。
   */
  const insertSaveTimerRef = useRef<number | null>(null)
  const scheduleSaveAfterInsert = useCallback((filename?: string) => {
    // 新笔记还没有标题时，用文件名兜底：否则落库后是一篇《》，
    // 用户和 Agent 都很难认出它是哪份文件
    if (filename) {
      const fallback = filename.replace(/\.[^.]+$/, '').trim()
      if (fallback) setTitle(prev => (prev.trim() ? prev : fallback))
    }
    if (insertSaveTimerRef.current !== null) {
      window.clearTimeout(insertSaveTimerRef.current)
    }
    insertSaveTimerRef.current = window.setTimeout(() => {
      insertSaveTimerRef.current = null
      // 静默：这是系统替用户存的，不是他点了保存，不该弹提示
      handleSaveRef.current({ silent: true })
    }, 800)
  }, [setTitle])

  useEffect(() => () => {
    if (insertSaveTimerRef.current !== null) {
      window.clearTimeout(insertSaveTimerRef.current)
    }
  }, [])

  useEffect(() => {
    if (showTemplatePicker) {
      refreshTemplates()
    }
  }, [showTemplatePicker])

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 's') {
        e.preventDefault()
        // 长按 Ctrl+S 会按系统重复率持续触发 keydown（e.repeat=true），
        // 以前每一下都发一次 create —— 同一秒能建出好几篇同内容笔记
        if (e.repeat || submittingRef.current) return
        handleSaveRef.current()
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [])

  if (loading) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="w-5 h-5 border-2 border-[var(--color-border)] border-t-[var(--color-accent)] rounded-full animate-spin" />
      </div>
    )
  }

  if (showTemplatePicker) {
    return (
      <div className="h-full flex flex-col bg-[var(--color-bg)]">
        <header className="flex items-center flex-shrink-0 h-11 px-6 border-b border-[var(--color-border-light)]">
          <button
            onClick={() => navigate(backTo)}
            className="flex items-center justify-center w-8 h-8 text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] rounded-lg transition-colors"
            title={backTo.startsWith('/chat') ? '返回会话' : '返回'}
          >
            <ArrowLeft size={18} />
          </button>
          <span className="ml-3 text-sm font-medium text-[var(--color-text)]">选择笔记模板</span>
          <button
            onClick={() => setShowTemplateManager(true)}
            className="ml-auto px-3 py-1 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] transition-colors"
          >
            管理模板
          </button>
        </header>
        <div className="flex-1 overflow-auto p-8">
          {pendingDraft && (
            <div className="max-w-2xl mx-auto mb-4 p-4 rounded-xl border border-[var(--color-accent)] bg-[var(--color-accent-bg)] flex items-start gap-3">
              <FileText size={16} className="mt-0.5 shrink-0 text-[var(--color-accent)]" />
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium text-[var(--color-text)]">上次有一篇没保存的草稿</p>
                <p className="text-xs mt-1 truncate text-[var(--color-text-secondary)]">
                  {pendingDraft.title?.trim() || '无标题'}
                  {pendingDraft.content?.trim() ? ` · ${pendingDraft.content.trim().slice(0, 60)}` : ''}
                </p>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <button
                  onClick={resumeDraft}
                  className="px-3 py-1 text-xs rounded-md bg-[var(--color-accent)] text-white hover:opacity-90"
                >
                  继续编辑
                </button>
                <button
                  onClick={discardDraft}
                  className="px-3 py-1 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]"
                >
                  丢弃
                </button>
              </div>
            </div>
          )}
          <div className="max-w-2xl mx-auto grid grid-cols-2 gap-4">
            {templates?.map((tpl) => {
              const Icon = ICON_MAP[tpl.icon] || FileText
              return (
                <button
                  key={tpl.id}
                  onClick={() => applyTemplate(tpl)}
                  className="flex flex-col items-start p-5 rounded-xl border border-[var(--color-border)] bg-[var(--color-card)] hover:border-[var(--color-accent)] hover:shadow-sm transition-all text-left group"
                >
                  <div className="flex items-center gap-3 mb-2">
                    <div className="w-9 h-9 rounded-lg bg-[var(--color-bg-secondary)] flex items-center justify-center text-[var(--color-text-secondary)] group-hover:text-[var(--color-accent)] group-hover:bg-[var(--color-accent-bg)] transition-colors">
                      <Icon size={18} />
                    </div>
                    <span className="text-sm font-medium text-[var(--color-text)]">{tpl.name}</span>
                  </div>
                  {tpl.category && (
                    <span className="text-xs text-[var(--color-text-tertiary)]">{CATEGORY_LABEL_MAP[tpl.category] || tpl.category}</span>
                  )}
                  {tpl.content && (
                    <p className="text-xs text-[var(--color-text-tertiary)] mt-2 line-clamp-2 leading-relaxed">{plainExcerpt(tpl.content, 80) || '（空模板）'}...</p>
                  )}
                </button>
              )
            })}
          </div>
        </div>

        {showTemplateManager && (
          <>
            <div className="fixed inset-0 bg-black/40 z-50" onClick={() => { setShowTemplateManager(false); setEditingTemplate(null); setShowNewTemplateForm(false) }} />
            <div className="fixed top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 z-50 bg-[var(--color-card)] rounded-lg shadow-xl w-[600px] max-w-[90vw] max-h-[80vh] flex flex-col">
              <div className="flex items-center justify-between px-6 py-4 border-b border-[var(--color-border)]">
                <h3 className="text-base font-medium text-[var(--color-text)]">管理模板</h3>
                <div className="flex items-center gap-2">
                  {!editingTemplate && !showNewTemplateForm && (
                    <button
                      onClick={() => { setShowNewTemplateForm(true); setEditingTemplate(null) }}
                      className="px-3 py-1 text-xs rounded-md bg-[var(--color-accent)] text-white hover:opacity-90"
                    >
                      + 新建模板
                    </button>
                  )}
                  <button onClick={() => { setShowTemplateManager(false); setEditingTemplate(null); setShowNewTemplateForm(false) }} className="text-[var(--color-text-tertiary)] hover:text-[var(--color-text)]">✕</button>
                </div>
              </div>
              <div className="flex-1 overflow-auto p-6">
                {showNewTemplateForm ? (
                  <div className="space-y-4">
                    <div className="flex items-center gap-2">
                      <button onClick={() => setShowNewTemplateForm(false)} className="p-1 rounded text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M19 12H5"/><path d="M12 19l-7-7 7-7"/></svg>
                      </button>
                      <h4 className="text-sm font-medium text-[var(--color-text)]">新建模板</h4>
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">名称 *</label>
                      <input type="text" value={newTemplateForm.name} onChange={(e) => setNewTemplateForm((f) => ({ ...f, name: e.target.value }))} placeholder="模板名称" className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]" />
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">默认标题</label>
                      <input type="text" value={newTemplateForm.title} onChange={(e) => setNewTemplateForm((f) => ({ ...f, title: e.target.value }))} placeholder="笔记默认标题" className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]" />
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">分类</label>
                      <select value={newTemplateForm.category} onChange={(e) => setNewTemplateForm((f) => ({ ...f, category: e.target.value }))} className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]">
                        <option value="">无</option>
                        <option value="work">工作</option>
                        <option value="study">学习</option>
                        <option value="life">生活</option>
                        <option value="project">技术</option>
                        <option value="other">其他</option>
                      </select>
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">标签（逗号分隔）</label>
                      <input type="text" value={newTemplateForm.tags} onChange={(e) => setNewTemplateForm((f) => ({ ...f, tags: e.target.value }))} placeholder="标签1, 标签2" className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]" />
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">默认内容（Markdown）</label>
                      <textarea value={newTemplateForm.content} onChange={(e) => setNewTemplateForm((f) => ({ ...f, content: e.target.value }))} rows={10} placeholder={"## 标题\n\n内容..."} className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] font-mono placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)] resize-y" />
                    </div>
                    <div className="flex justify-end gap-2 pt-2">
                      <button onClick={() => setShowNewTemplateForm(false)} className="px-4 py-1.5 text-sm rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]">返回</button>
                      <button onClick={handleCreateTemplate} disabled={!newTemplateForm.name.trim()} className="px-4 py-1.5 text-sm rounded-md bg-[var(--color-accent)] text-white disabled:opacity-40">创建模板</button>
                    </div>
                  </div>
                ) : editingTemplate ? (
                  <div className="space-y-4">
                    <div className="flex items-center gap-2">
                      <button onClick={() => setEditingTemplate(null)} className="p-1 rounded text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M19 12H5"/><path d="M12 19l-7-7 7-7"/></svg>
                      </button>
                      <h4 className="text-sm font-medium text-[var(--color-text)]">编辑模板</h4>
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">名称</label>
                      <input type="text" value={editForm.name} onChange={(e) => setEditForm((f) => ({ ...f, name: e.target.value }))} className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]" />
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">默认标题</label>
                      <input type="text" value={editForm.title} onChange={(e) => setEditForm((f) => ({ ...f, title: e.target.value }))} className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]" />
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">分类</label>
                      <select value={editForm.category} onChange={(e) => setEditForm((f) => ({ ...f, category: e.target.value }))} className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]">
                        <option value="">无</option>
                        <option value="work">工作</option>
                        <option value="study">学习</option>
                        <option value="life">生活</option>
                        <option value="project">技术</option>
                        <option value="other">其他</option>
                      </select>
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">标签（逗号分隔）</label>
                      <input type="text" value={editForm.tags} onChange={(e) => setEditForm((f) => ({ ...f, tags: e.target.value }))} className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]" />
                    </div>
                    <div>
                      <label className="text-xs text-[var(--color-text-secondary)] mb-1 block">默认内容（Markdown）</label>
                      <textarea value={editForm.content} onChange={(e) => setEditForm((f) => ({ ...f, content: e.target.value }))} rows={10} className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] font-mono focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)] resize-y" />
                    </div>
                    <div className="flex justify-end gap-2 pt-2">
                      <button onClick={() => setEditingTemplate(null)} className="px-4 py-1.5 text-sm rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]">返回</button>
                      <button onClick={handleUpdateTemplate} className="px-4 py-1.5 text-sm rounded-md bg-[var(--color-accent)] text-white">保存修改</button>
                    </div>
                  </div>
                ) : (
                  <div className="space-y-2">
                    {templateItems.length === 0 && (
                      <p className="text-sm text-[var(--color-text-tertiary)] text-center py-8">暂无模板</p>
                    )}
                    {templateItems.map((tpl, index) => (
                      <div
                        key={tpl.id}
                        draggable
                        onDragStart={() => handleTemplateDragStart(index)}
                        onDragOver={(e) => { e.preventDefault(); handleTemplateDragOver(index) }}
                        onDrop={(e) => { e.preventDefault(); handleTemplateDrop() }}
                        onDragEnd={() => setDragOverIndex(null)}
                        className={`flex items-center justify-between p-3 rounded-lg border border-[var(--color-border)] transition-colors ${
                          dragOverIndex === index
                            ? 'border-t-2 border-t-[var(--color-accent)] bg-[var(--color-bg-secondary)]'
                            : 'hover:border-[var(--color-accent)]'
                        }`}
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <GripVertical size={14} className="text-[var(--color-text-tertiary)] shrink-0 cursor-grab active:cursor-grabbing" />
                          <div className="flex-1 min-w-0">
                            <div className="flex items-center gap-2">
                              <span className="text-sm font-medium text-[var(--color-text)]">{tpl.name}</span>
                              {tpl.is_default && (
                                <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-bg-secondary)] text-[var(--color-text-tertiary)]">内置</span>
                              )}
                            </div>
                            {tpl.content && (
                              <p className="text-xs text-[var(--color-text-tertiary)] mt-1 truncate">{plainExcerpt(tpl.content, 60) || '（空模板）'}</p>
                            )}
                          </div>
                        </div>
                        <div className="flex items-center gap-1 shrink-0 ml-3">
                          <button onClick={() => startEditTemplate(tpl)} className="px-2 py-1 text-xs rounded text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]">编辑</button>
                          {!tpl.is_default && (
                            <button onClick={() => handleDeleteTemplate(tpl)} className="px-2 py-1 text-xs rounded text-[var(--color-danger)] hover:bg-[var(--color-danger-bg)]">删除</button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </>
        )}
      </div>
    )
  }

  return (
    <div className="h-full flex flex-col bg-[var(--color-bg)]">
      {/* ====== Top bar ====== */}
      <header className="flex items-center justify-between flex-shrink-0 h-11 px-6 border-b border-[var(--color-border-light)]">
        <button
          onClick={() => navigate(backTo)}
          className="flex items-center justify-center w-8 h-8 text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] rounded-lg transition-colors"
          title={backTo.startsWith('/chat') ? '返回会话' : '返回'}
        >
          <ArrowLeft size={18} />
        </button>

        {isNew && saveStatus === 'saved' && (
          <span className="text-xs text-[var(--color-text-tertiary)] ml-3 select-none">草稿已保存</span>
        )}
        {/* 已有笔记：自动保存的状态行。只在小字里提示，不弹 toast */}
        {!isNew && autoSaveState !== 'idle' && (
          <span
            className={`text-xs ml-3 select-none ${
              autoSaveState === 'error'
                ? 'text-[var(--color-danger)]'
                : 'text-[var(--color-text-tertiary)]'
            }`}
          >
            {autoSaveState === 'saving' ? '保存中…' : autoSaveState === 'saved' ? '已保存' : '未保存'}
          </span>
        )}

        <div className="flex items-center gap-1">
          <button
            onClick={() => setShowOutline((v) => !v)}
            className={`flex items-center justify-center w-8 h-8 rounded-lg transition-colors ${
              showOutline
                ? 'text-[var(--color-accent)] bg-[var(--color-accent-bg)]'
                : 'text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]'
            }`}
            title="目录"
          >
            <ListTree size={16} />
          </button>
          <span className="w-px h-5 bg-[var(--color-border-light)] mx-0.5" />
          {!isNew && (
            <button
              onClick={() => setShowRelated((v) => !v)}
              className={`flex items-center justify-center w-8 h-8 rounded-lg transition-colors ${
                showRelated
                  ? 'text-[var(--color-accent)] bg-[var(--color-accent-bg)]'
                  : 'text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)]'
              }`}
              title="关联片段"
            >
              <Link2 size={16} />
            </button>
          )}
          {!isNew && (
            <button
              onClick={handleDownload}
              className="flex items-center justify-center w-8 h-8 text-[var(--color-text-tertiary)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-secondary)] rounded-lg transition-colors"
              title={t('note.download')}
            >
              <Download size={16} />
            </button>
          )}
          {!isNew && (
            <button
              onClick={() => setShowDelete(true)}
              className="flex items-center justify-center w-8 h-8 text-[var(--color-text-tertiary)] hover:text-[var(--color-danger)] hover:bg-[var(--color-danger-bg)] rounded-lg transition-colors"
              title={t('note.delete')}
            >
              <Trash2 size={16} />
            </button>
          )}
          {!isNew && (
            <button
              onClick={() => setShowSaveAsTemplate(true)}
              className="flex items-center justify-center w-8 h-8 text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)] hover:bg-[var(--color-accent-bg)] rounded-lg transition-colors"
              title="存为模板"
            >
              <Plus size={16} />
            </button>
          )}
          <button
            onClick={() => handleSave()}
            disabled={saving}
            className={
              isNew
                ? 'flex items-center gap-1.5 px-4 h-8 text-sm font-medium rounded-lg bg-[var(--color-accent)] text-white hover:opacity-90 disabled:opacity-40 transition-all ml-1'
                // 已有笔记会自己存，这个按钮只是「不想等那 2.5 秒」时的入口
                : 'flex items-center gap-1.5 px-3 h-8 text-sm rounded-lg border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:text-[var(--color-text)] hover:border-[var(--color-text-tertiary)] disabled:opacity-40 transition-all ml-1'
            }
          >
            <Save size={15} />
            {saving ? '保存中' : isNew ? t('note.save') : '立即保存'}
          </button>
        </div>
      </header>

      <div className="flex-1 flex min-h-0">
        <OutlinePanel
          content={content}
          open={showOutline}
          onClose={() => setShowOutline(false)}
          onHeadingClick={(text, level) => editorRef.current?.scrollToHeading(text, level)}
        />
        <div className="flex flex-col flex-1 min-w-0">
          {/* ====== Title ====== */}
          <div className="flex-shrink-0 px-10 pt-10 pb-4">
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="未命名笔记"
              className="w-full text-[30px] font-bold font-heading leading-tight tracking-tight text-[var(--color-text)] bg-transparent border-none outline-none placeholder:text-[var(--color-text-placeholder)]"
            />
          </div>

          {/* ====== Category pills + Tags ====== */}
          <div className="flex-shrink-0 px-10 pb-6">
            <div className="flex items-center gap-3 flex-wrap">
              <div className="flex items-center gap-1">
                {CATEGORIES.map((cat) => (
                  <button
                    key={cat.value}
                    onClick={() => setCategory(category === cat.value ? '' : cat.value)}
                    className={`px-3 py-1 text-xs rounded-full font-medium transition-all ${
                      category === cat.value
                        ? 'bg-[var(--color-accent)] text-white shadow-sm'
                        : 'bg-[var(--color-bg-secondary)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)] hover:text-[var(--color-text)]'
                    }`}
                  >
                    {cat.label}
                  </button>
                ))}
              </div>
              <div className="flex-1 min-w-[180px]">
                <TagInput tags={tags} onChange={setTags} placeholder="添加标签..." suggestions={tagSuggestions} />
              </div>
            </div>

            {/* 复习开关：改完要点「保存」才生效 —— 后端关掉时会连带删掉回顾记录 */}
            <div className="flex items-center gap-2 flex-wrap mt-3">
              <button
                type="button"
                onClick={() => { setReviewEnabled((v) => !v); setReviewTouched(true) }}
                title="关掉后这篇不再出现在「每日回顾」，已有的复习记录会一并移除"
                className={`flex items-center gap-1.5 px-2.5 py-1 text-[11px] rounded-full border transition-colors ${
                  reviewEnabled
                    ? 'border-[var(--color-accent)] text-[var(--color-accent)] bg-[var(--color-accent-bg)]'
                    : 'border-[var(--color-border)] text-[var(--color-text-placeholder)] hover:text-[var(--color-text-secondary)]'
                }`}
              >
                <BookOpen size={11} />
                {reviewEnabled ? '参与每日复习' : '不参与复习'}
              </button>
              {reviewEnabled && (
                <label className="flex items-center gap-1.5 text-[11px] text-[var(--color-text-secondary)]">
                  本篇题数
                  <input
                    type="number"
                    min={1}
                    max={10}
                    value={questionCount}
                    onChange={(e) => setQuestionCount(e.target.value)}
                    placeholder="默认"
                    title="留空则跟随设置页的全局默认题数"
                    className="w-14 px-1.5 py-0.5 text-[11px] rounded border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] outline-none"
                  />
                </label>
              )}
              <span className="text-[10px] text-[var(--color-text-placeholder)]">
                默认不参与复习；想复习哪篇就在这里（或笔记列表）打开。
              </span>
            </div>
          </div>

          {/* ====== Crepe WYSIWYG Editor ====== */}
          <div className="flex-1 min-h-0">
            <TiptapEditor
              ref={editorRef}
              key={id || 'new'}
              value={content}
              onChange={setContent}
              placeholder="开始写作..."
              onParsedTextInserted={scheduleSaveAfterInsert}
            />
          </div>
        </div>

        {id && (
          <RelatedFragments
            noteId={id}
            open={showRelated}
            onClose={() => setShowRelated(false)}
          />
        )}
      </div>

      <ConfirmDialog
        open={showDelete}
        onOpenChange={setShowDelete}
        title={t('note.delete')}
        message={t('note.deleteConfirm')}
        variant="danger"
        confirmText={t('note.delete')}
        onConfirm={handleDelete}
      />

      {showSaveAsTemplate && (
        <>
          <div className="fixed inset-0 bg-black/40 z-50" onClick={() => setShowSaveAsTemplate(false)} />
          <div className="fixed top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 z-50 bg-[var(--color-card)] rounded-lg shadow-xl p-6 w-[400px] max-w-[90vw]">
            <h3 className="text-base font-medium text-[var(--color-text)] mb-4">保存为模板</h3>
            <input
              type="text"
              value={templateName}
              onChange={(e) => setTemplateName(e.target.value)}
              placeholder="输入模板名称"
              className="w-full px-3 py-2 text-sm rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]"
              autoFocus
              onKeyDown={(e) => { if (e.key === 'Enter') handleSaveAsTemplate() }}
            />
            <div className="flex justify-end gap-2 mt-4">
              <button
                onClick={() => setShowSaveAsTemplate(false)}
                className="px-4 py-1.5 text-sm rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]"
              >
                取消
              </button>
              <button
                onClick={handleSaveAsTemplate}
                disabled={!templateName.trim()}
                className="px-4 py-1.5 text-sm rounded-md bg-[var(--color-accent)] text-white disabled:opacity-40"
              >
                保存
              </button>
            </div>
          </div>
        </>
      )}

    </div>
  )
}
