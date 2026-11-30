import { useEffect, useMemo, useRef, useState } from 'react'
import {
  DndContext,
  DragOverlay,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core'
import {
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable'
import { ChevronRight, History, Plus } from 'lucide-react'
import { planApi, type PlanUpdatePayload } from '../api/plan'
import type { Note } from '../types/api'
import { hasVoiceBridge } from '../utils/voiceBridge'
import PlanRow from './plan/PlanRow'
import PlanArchiveDrawer from './plan/PlanArchiveDrawer'
import PlanRulePanel from './plan/PlanRulePanel'

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']
const DEFAULT_DURATION = 30

function toDateStr(d: Date): string {
  const m = `${d.getMonth() + 1}`.padStart(2, '0')
  const day = `${d.getDate()}`.padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

function addDays(base: Date, days: number): Date {
  const d = new Date(base)
  d.setDate(d.getDate() + days)
  return d
}

/** 日期标题：今天 / 明天 / 昨天 / 2026-11-09 周日 */
function dayLabel(dateStr: string, today: string, tomorrow: string, yesterday: string): string {
  if (dateStr === today) return '今天'
  if (dateStr === tomorrow) return '明天'
  if (dateStr === yesterday) return '昨天'
  const d = new Date(`${dateStr}T00:00:00`)
  if (Number.isNaN(d.getTime())) return dateStr
  return `${dateStr} 周${WEEKDAYS[d.getDay()]}`
}

/**
 * 和后端 `list_plans` 的 order_by 保持一致，否则拖动后本地顺序和刷新后不一样。
 * 未完成在前 → 手动顺序（NULL 回退到时间）→ 时间 → 创建先后。
 */
function sortPlans(list: Note[]): Note[] {
  return [...list].sort((a, b) => {
    const aDone = Boolean(a.plan_done)
    const bDone = Boolean(b.plan_done)
    if (aDone !== bDone) return aDone ? 1 : -1
    // 有手动顺序的一律排在没顺序的前面，和后端 `plan_order IS NULL` 一致
    const aOrder = a.plan_order ?? null
    const bOrder = b.plan_order ?? null
    if (aOrder !== null || bOrder !== null) {
      if (aOrder === null) return 1
      if (bOrder === null) return -1
      if (aOrder !== bOrder) return aOrder - bOrder
    }
    if (!a.plan_start && !b.plan_start) return 0
    if (!a.plan_start) return 1
    if (!b.plan_start) return -1
    return a.plan_start.localeCompare(b.plan_start)
  })
}

/** 把更新字段映射成 Note 上的字段名，用于拖动/编辑后的乐观更新 */
function applyPatch(plan: Note, patch: PlanUpdatePayload): Note {
  const next: Note = { ...plan }
  if (patch.title !== undefined) next.title = patch.title
  if (patch.plan_date !== undefined) next.plan_date = patch.plan_date
  if (patch.plan_done !== undefined) next.plan_done = patch.plan_done
  if (patch.priority !== undefined) next.plan_priority = patch.priority
  if (patch.start !== undefined) {
    next.plan_start = patch.start || null
    // 本地先按旧时长补一个结束时刻，服务端返回后会覆盖
    next.plan_end =
      next.plan_start && next.plan_duration ? addMinutes(next.plan_start, next.plan_duration) : null
  }
  if (patch.duration !== undefined) {
    next.plan_duration = patch.duration > 0 ? patch.duration : null
    next.plan_end =
      next.plan_start && next.plan_duration ? addMinutes(next.plan_start, next.plan_duration) : null
  }
  if (patch.break_min !== undefined) next.plan_break = patch.break_min
  // 笔记列表开关：不加这行，点完要等服务端回来才变色，看起来像没响应
  if (patch.plan_in_note !== undefined) next.plan_in_note = patch.plan_in_note
  return next
}

function addMinutes(hhmm: string, minutes: number): string | null {
  const [h, m] = hhmm.split(':').map(Number)
  if (Number.isNaN(h) || Number.isNaN(m)) return null
  const total = Math.min(h * 60 + m + minutes, 23 * 60 + 59)
  return `${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
}

interface DayGroupProps {
  day: string
  items: Note[]
  today: string
  tomorrow: string
  yesterday: string
  openPanelId: string | null
  schedulingId: string | null
  onToggleDone: (plan: Note) => void
  onDelete: (plan: Note) => void
  onUpdate: (id: string, patch: PlanUpdatePayload) => void
  onTogglePanel: (id: string) => void
}

function DayGroup({
  day,
  items,
  today,
  tomorrow,
  yesterday,
  openPanelId,
  schedulingId,
  onToggleDone,
  onDelete,
  onUpdate,
  onTogglePanel,
}: DayGroupProps) {
  // 空分组也必须能接住拖拽，所以 droppable 挂在 ul 上、并给一个最小高度
  const { setNodeRef, isOver } = useDroppable({ id: `day:${day}` })
  const done = items.filter((p) => p.plan_done).length
  const isPast = day !== '未定日期' && day < today
  const isToday = day === today

  return (
    <section className="mb-6">
      <div className="flex items-center gap-2 mb-2">
        <h2
          className={`text-xs font-medium ${
            isToday
              ? 'text-[var(--color-accent)]'
              : isPast
                ? 'text-[var(--color-text-placeholder)]'
                : 'text-[var(--color-text-secondary)]'
          }`}
        >
          {dayLabel(day, today, tomorrow, yesterday)}
        </h2>
        <span className="text-[10px] text-[var(--color-text-placeholder)]">
          {done}/{items.length}
        </span>
        {isToday && (
          <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-accent-bg)] text-[var(--color-accent)]">
            今天
          </span>
        )}
      </div>

      <SortableContext
        id={`day:${day}`}
        items={items.map((p) => p.id)}
        strategy={verticalListSortingStrategy}
      >
        <ul
          ref={setNodeRef}
          className={`space-y-1 min-h-[44px] rounded-md transition-colors ${
            isOver ? 'bg-[var(--color-accent-bg)]' : ''
          }`}
        >
          {items.map((plan) => (
            <PlanRow
              key={plan.id}
              plan={plan}
              open={openPanelId === plan.id}
              busy={schedulingId === plan.id}
              onToggleDone={onToggleDone}
              onDelete={onDelete}
              onUpdate={onUpdate}
              onTogglePanel={onTogglePanel}
            />
          ))}
          {items.length === 0 && (
            <li className="h-[44px] flex items-center justify-center text-[11px] text-[var(--color-text-placeholder)] border border-dashed border-[var(--color-border)] rounded-md">
              拖到这里
            </li>
          )}
        </ul>
      </SortableContext>
    </section>
  )
}

/**
 * 计划面板 —— 只做计划本身：快速添加、按天分组、拖动排程、勾完成、删除。
 *
 * 刻意不放搜索、分类、关联笔记、置顶这些笔记侧的东西：
 * 计划的生命周期是「当天」，笔记是长期资产，混在一起只会互相干扰。
 */
export default function PlanBoard() {
  const [plans, setPlans] = useState<Note[]>([])
  /** 窗口之外的计划（昨天之前 / 明天之后）：不占看板，只在抽屉里出现 */
  const [archive, setArchive] = useState<Note[]>([])
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [archiveLoading, setArchiveLoading] = useState(true)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [openPanelId, setOpenPanelId] = useState<string | null>(null)
  const [schedulingId, setSchedulingId] = useState<string | null>(null)
  const [activeId, setActiveId] = useState<string | null>(null)

  const today = useMemo(() => toDateStr(new Date()), [])
  const tomorrow = useMemo(() => toDateStr(addDays(new Date(), 1)), [])
  const yesterday = useMemo(() => toDateStr(addDays(new Date(), -1)), [])
  // 归档一次取一年，前后各一年：再远就没有实际意义了，也避免一次拖全表
  const archiveFrom = useMemo(() => toDateStr(addDays(new Date(), -365)), [])
  const archiveTo = useMemo(() => toDateStr(addDays(new Date(), 365)), [])

  const [title, setTitle] = useState('')
  const [planDate, setPlanDate] = useState(today)
  // 开始时间可选。留空表示「当天要做，但没定几点」—— 比瞎填一个 09:00 诚实。
  const [planTime, setPlanTime] = useState('')
  const [planDuration, setPlanDuration] = useState('')
  const [adding, setAdding] = useState(false)
  const noticeTimer = useRef<number | null>(null)

  const flash = (msg: string) => {
    setNotice(msg)
    if (noticeTimer.current) window.clearTimeout(noticeTimer.current)
    noticeTimer.current = window.setTimeout(() => setNotice(''), 3200)
  }

  /**
   * 看板只拉今天（2026-11-28 收紧）。
   *
   * 改前拉的是昨天 / 今天 / 明天三天然后全部渲染，用户要的是「只显式展示今天」。
   * 🔴 取数窗口必须跟着收窄：只在前端过滤的话，昨天和明天的计划既不在看板、
   * 也进不了 `archive`（那边原来的条件是 `< yesterday || > tomorrow`），会直接消失。
   * 现在看板 = 今天，其余全部由 `loadArchive` 承接。
   */
  const loadBoard = () => {
    setLoading(true)
    planApi
      .list({ date_from: today, date_to: today })
      .then((list) => {
        setPlans(list)
        setError('')
      })
      .catch(() => setError('计划加载失败，请稍后重试'))
      .finally(() => setLoading(false))
  }

  const loadArchive = () => {
    setArchiveLoading(true)
    planApi
      .list({ date_from: archiveFrom, date_to: archiveTo })
      .then((list) => {
        // 今天的已经在看板上，别在抽屉里重复一份
        setArchive(list.filter((p) => p.plan_date !== today))
      })
      .catch(() => setArchive([]))
      .finally(() => setArchiveLoading(false))
  }

  // 首次加载：直接在 effect 里发请求，setState 只发生在 then/catch 回调里。
  useEffect(() => {
    loadBoard()
    loadArchive()
    return () => {
      if (noticeTimer.current) window.clearTimeout(noticeTimer.current)
    }
    // 日期串在组件生命周期内不变，跑一次就够
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /** 新建/启停日常规则后重拉一次：后端在打开列表时已经补生成了今天的实例 */
  const reload = () => {
    loadBoard()
    loadArchive()
  }

  /**
   * 到点提醒（2026-11-27）。
   *
   * 桌面壳走托盘气泡：后端调度器到点直接推，不经过页面，所以这里只在
   * **没有 native 桥**（浏览器打开）时轮询；否则同一条会弹两次。
   * 同一条用 sessionStorage 去重，一次会话里不反复弹。
   */
  useEffect(() => {
    if (hasVoiceBridge()) return
    let alive = true
    const seen = (): string[] => {
      try {
        return JSON.parse(sessionStorage.getItem('planRemindersSeen') || '[]')
      } catch {
        return []
      }
    }
    const markSeen = (ids: string[]) => {
      const merged = [...new Set([...seen(), ...ids])].slice(-200)
      sessionStorage.setItem('planRemindersSeen', JSON.stringify(merged))
    }
    const tick = async () => {
      try {
        const items = await planApi.reminders()
        if (!alive || items.length === 0) return
        const before = new Set(seen())
        const fresh = items.filter((item) => !before.has(item.id))
        if (fresh.length === 0) return
        markSeen(fresh.map((item) => item.id))
        flash(`提醒：${fresh.map((item) => `${item.title}（${item.detail}）`).join('、')}`)
      } catch {
        // 提醒失败不打扰用户，下一轮再试
      }
    }
    void tick()
    const timer = window.setInterval(tick, 60_000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
    // flash 只写 notice，不参与依赖；日期串在组件生命周期内不变
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /** 「按时间重排」：用户显式点才按 plan_start 重写顺序，平时顺序完全手动 */
  const handleReorderByTime = async () => {
    try {
      const res = await planApi.reorderByTime(today)
      loadBoard()
      flash(res?.count ? `已按时间重排 ${res.count} 条` : '已按时间重排')
    } catch {
      setError('重排失败，请重试')
    }
  }

  /**
   * 桌面壳主动推的提醒（和托盘气泡同一时刻）。
   *
   * 后端只在窗口存在时投递；页面没挂这个函数就是 no-op，不会报错。
   */
  useEffect(() => {
    type ReminderPayload = { type?: string; title?: string; detail?: string }
    const handler = (payload: ReminderPayload) => {
      if (payload?.type !== 'reminder' || !payload.title) return
      flash(`提醒：${payload.title}${payload.detail ? `（${payload.detail}）` : ''}`)
    }
    const holder = window as unknown as Record<string, unknown>
    holder.__ragReminder = handler
    return () => {
      if (holder.__ragReminder === handler) delete holder.__ragReminder
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const sensors = useSensors(
    // 4px 的启动距离：小于它算点击，避免想点勾选却拖起整行
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  )

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault()
    const text = title.trim()
    if (!text || adding) return

    const duration = Number(planDuration)
    setAdding(true)
    try {
      const created = await planApi.create({
        title: text,
        plan_date: planDate,
        start: planTime || undefined,
        // 填了开始时间却没写时长时按默认 30 分钟，否则这条没有结束时刻
        duration: duration > 0 ? duration : planTime ? DEFAULT_DURATION : undefined,
      })
      if (created) {
        // 窗口外的日期不往看板上塞，否则它既不在三天里、也不在抽屉里，直接消失
        if (created.plan_date && (created.plan_date < yesterday || created.plan_date > tomorrow)) {
          setArchive((prev) => [created, ...prev])
          flash('这条不在最近三天里，已放进「其他时间的计划」')
        } else {
          setPlans((prev) => sortPlans([...prev, created]))
        }
      }
      setTitle('')
      setPlanTime('')
      setPlanDuration('')
      setError('')
    } catch {
      setError('创建失败，请重试')
    } finally {
      setAdding(false)
    }
  }

  /** 同一条计划可能在看板或抽屉里，改完两边都要同步 */
  const patchBoth = (id: string, patch: Partial<Note>) => {
    setPlans((prev) => prev.map((p) => (p.id === id ? { ...p, ...patch } : p)))
    setArchive((prev) => prev.map((p) => (p.id === id ? { ...p, ...patch } : p)))
  }

  const handleToggleDone = async (plan: Note) => {
    const next = !plan.plan_done
    // 先动 UI：勾选要立刻有反馈，失败了再回滚
    patchBoth(plan.id, { plan_done: next })
    try {
      await planApi.update(plan.id, { plan_done: next })
    } catch {
      patchBoth(plan.id, { plan_done: !next })
      setError('更新失败，请重试')
    }
  }

  const handleUpdate = async (id: string, patch: PlanUpdatePayload) => {
    const before = plans.find((p) => p.id === id)
    if (!before) return
    setPlans((prev) => prev.map((p) => (p.id === id ? applyPatch(p, patch) : p)))
    try {
      const updated = await planApi.update(id, patch)
      // 服务端算出来的 plan_end 才是权威值，用它覆盖本地推算
      if (updated) setPlans((prev) => prev.map((p) => (p.id === id ? updated : p)))
      setError('')
    } catch {
      setPlans((prev) => prev.map((p) => (p.id === id ? before : p)))
      setError('更新失败，请重试')
    }
  }

  const handleDelete = async (plan: Note) => {
    const plansSnapshot = plans
    const archiveSnapshot = archive
    setPlans((prev) => prev.filter((p) => p.id !== plan.id))
    setArchive((prev) => prev.filter((p) => p.id !== plan.id))
    try {
      await planApi.delete(plan.id)
    } catch {
      setPlans(plansSnapshot)
      setArchive(archiveSnapshot)
      setError('删除失败，请重试')
    }
  }

  const itemsOfDay = (day: string, excludeId?: string) =>
    sortPlans(plans.filter((p) => (p.plan_date ?? '未定日期') === day && p.id !== excludeId))

  // 今天 → 未来（近到远）→ 过去（近到远）。窗口只有三天，过去只剩「昨天」。
  const groups = useMemo(() => {
    // 🔴 只显式展示今天（2026-11-28）：昨天、明天、更远的一律进「其他时间」抽屉，
    // 不再挤占主视图。例外是「未定日期」—— 它不属于任何一天，
    // 藏进抽屉等于让用户以为计划丢了，所以留在主视图。
    const visible = plans.filter((p) => p.plan_date === today || !p.plan_date)

    const map = new Map<string, Note[]>()
    for (const plan of visible) {
      const key = plan.plan_date ?? '未定日期'
      const bucket = map.get(key)
      if (bucket) bucket.push(plan)
      else map.set(key, [plan])
    }
    // 今天永远留一个位置：否则「今天没安排、只有未定日期」时找不到往今天拖的落点
    if (visible.length > 0 && !map.has(today)) map.set(today, [])
    // 现在只剩两种：今天（0）和未定日期（1）
    const rank = (d: string) => (d === today ? 0 : 1)
    return [...map.entries()]
      .sort(([a], [b]) => rank(a) - rank(b))
      .map(([day, list]) => [day, sortPlans(list)] as const)
  }, [plans, today])

  const handleDragStart = (event: DragStartEvent) => {
    setActiveId(String(event.active.id))
    setOpenPanelId(null)
  }

  /**
   * 拖动 = 排程。松手必须落成一个具体开始时刻 ——
   * 列表按 plan_start 排序，只改顺序不写时间，松手后会被排序弹回原位。
   * 时间怎么算由后端根据相邻计划推，前端只告诉它「在哪两条之间」。
   */
  const handleDragEnd = async (event: DragEndEvent) => {
    const { active, over } = event
    setActiveId(null)
    if (!over) return

    const activePlanId = String(active.id)
    const overId = String(over.id)
    const moving = plans.find((p) => p.id === activePlanId)
    if (!moving) return

    let targetDay: string
    let targetIndex: number

    if (overId.startsWith('day:')) {
      targetDay = overId.slice(4)
      targetIndex = itemsOfDay(targetDay, activePlanId).length
    } else {
      const overPlan = plans.find((p) => p.id === overId)
      if (!overPlan || !overPlan.plan_date) return
      targetDay = overPlan.plan_date
      const list = itemsOfDay(targetDay, activePlanId)
      const idx = list.findIndex((p) => p.id === overId)
      if (idx < 0) return
      // 拖到目标行的下半部分就是插在它后面
      const translated = active.rect.current.translated
      const belowHalf = translated
        ? translated.top + translated.height / 2 > over.rect.top + over.rect.height / 2
        : false
      targetIndex = belowHalf ? idx + 1 : idx
    }

    if (targetDay === moving.plan_date && activePlanId === overId) return

    const list = itemsOfDay(targetDay, activePlanId)
    const after = targetIndex > 0 ? list[targetIndex - 1] : undefined
    const before = targetIndex < list.length ? list[targetIndex] : undefined

    const previousDay = moving.plan_date ?? null
    setSchedulingId(activePlanId)
    // 先把它挪到目标分组，避免松手后停顿一下又弹回原来的组
    setPlans((prev) =>
      prev.map((p) => (p.id === activePlanId ? { ...p, plan_date: targetDay } : p)),
    )

    try {
      const updated = await planApi.schedule(activePlanId, {
        plan_date: targetDay,
        after_id: after?.id,
        before_id: before?.id,
      })
      if (updated) {
        setPlans((prev) => prev.map((p) => (p.id === activePlanId ? updated : p)))
        // 🔴 只报位置，不报时间（2026-11-27）：拖动不再改开始时刻，
        // 也不会替用户补时长，没什么可解释的。
        flash(previousDay === targetDay ? '顺序已调整' : `已挪到 ${targetDay}`)
      }
      setError('')
    } catch {
      setPlans((prev) =>
        prev.map((p) => (p.id === activePlanId ? { ...p, plan_date: previousDay } : p)),
      )
      setError('挪动失败，请重试')
    } finally {
      setSchedulingId(null)
    }
  }

  /** 抽屉里「移到今天」：挪回看板，并从抽屉里移除 */
  const handleMoveToday = async (plan: Note) => {
    setSchedulingId(plan.id)
    try {
      const updated = await planApi.schedule(plan.id, { plan_date: today })
      if (updated) {
        setArchive((prev) => prev.filter((p) => p.id !== plan.id))
        setPlans((prev) =>
          prev.some((p) => p.id === updated.id) ? prev.map((p) => (p.id === updated.id ? updated : p)) : sortPlans([...prev, updated]),
        )
        flash(`《${updated.title}》→ 今天`)
      }
    } catch {
      setError('挪动失败，请重试')
    } finally {
      setSchedulingId(null)
    }
  }

  // 统计只看今天：看板现在只渲染今天，把明天/昨天的算进来会对不上号
  const todayPlans = plans.filter((p) => p.plan_date === today)
  const totalDone = todayPlans.filter((p) => p.plan_done).length
  const activePlan = activeId ? plans.find((p) => p.id === activeId) : null

  return (
    <div>
      <form onSubmit={handleAdd} className="flex gap-2 mb-2">
        <input
          type="text"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="今天要做什么"
          className="flex-1 min-w-0 px-4 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]"
        />
        <input
          type="date"
          value={planDate}
          onChange={(e) => setPlanDate(e.target.value || today)}
          className="px-3 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] text-sm text-[var(--color-text)] shrink-0 focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]"
        />
        <input
          type="time"
          value={planTime}
          onChange={(e) => setPlanTime(e.target.value)}
          title="开始时间（可选）"
          className="w-[104px] px-3 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] text-sm text-[var(--color-text)] shrink-0 focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]"
        />
        <input
          type="number"
          min={5}
          step={5}
          value={planDuration}
          onChange={(e) => setPlanDuration(e.target.value)}
          placeholder={`${DEFAULT_DURATION}`}
          title="持续时长（分钟，留空按 30）"
          className="w-[78px] px-3 py-2 rounded-md border border-[var(--color-border)] bg-[var(--color-card)] text-sm text-[var(--color-text)] tabular-nums shrink-0 focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]"
        />
        <button
          type="submit"
          disabled={!title.trim() || adding}
          className="flex items-center gap-1.5 px-4 py-2 rounded-md bg-[var(--color-accent)] text-white text-sm hover:bg-blue-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed shrink-0"
        >
          <Plus size={16} />
          添加
        </button>
      </form>

      <div className="flex items-center justify-between mb-6 min-h-[20px] gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <p className="text-xs text-[var(--color-text-placeholder)] shrink-0">
            {todayPlans.length > 0 && `今天 ${todayPlans.length} 条，已完成 ${totalDone} 条`}
          </p>
          {/* 顺序默认完全手动；想要时间顺序时点一下，不做隐式重排 */}
          {todayPlans.length > 1 && (
            <button
              type="button"
              onClick={() => void handleReorderByTime()}
              title="把今天的计划按开始时间重新排一遍（不动时间）"
              className="text-xs shrink-0 text-[var(--color-text-placeholder)] underline underline-offset-2 hover:text-[var(--color-accent)]"
            >
              按时间重排
            </button>
          )}
        </div>
        <p className="text-xs text-[var(--color-accent)] truncate">{notice}</p>
        {error && <p className="text-xs text-[var(--color-danger,#ef4444)] shrink-0">{error}</p>}
      </div>

      <PlanRulePanel onChanged={reload} />

      {archive.length > 0 && (
        <button
          onClick={() => setArchiveOpen(true)}
          className="flex items-center gap-2 w-full h-9 px-3 mb-4 rounded-md border border-[var(--color-border)] text-xs text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] transition-colors"
        >
          <History size={14} className="text-[var(--color-text-tertiary)]" />
          其他时间的计划
          <span className="ml-auto tabular-nums text-[var(--color-text-tertiary)]">{archive.length}</span>
          <ChevronRight size={14} className="text-[var(--color-text-placeholder)]" />
        </button>
      )}

      {loading ? (
        <p className="text-sm text-[var(--color-text-secondary)]">加载中…</p>
      ) : groups.length === 0 ? (
        <div className="py-16 text-center">
          <p className="text-sm text-[var(--color-text-secondary)]">今天没有安排</p>
        </div>
      ) : (
        <DndContext
          sensors={sensors}
          collisionDetection={closestCenter}
          onDragStart={handleDragStart}
          onDragEnd={handleDragEnd}
          onDragCancel={() => setActiveId(null)}
        >
          {groups.map(([day, items]) => (
            <DayGroup
              key={day}
              day={day}
              items={items}
              today={today}
              tomorrow={tomorrow}
              yesterday={yesterday}
              openPanelId={openPanelId}
              schedulingId={schedulingId}
              onToggleDone={handleToggleDone}
              onDelete={handleDelete}
              onUpdate={handleUpdate}
              onTogglePanel={(id) => setOpenPanelId((cur) => (cur === id ? null : id))}
            />
          ))}

          <DragOverlay dropAnimation={null}>
            {activePlan && (
              <div className="flex items-center gap-3 px-3 py-2 min-h-[44px] w-full rounded-md border border-[var(--color-accent)] bg-[var(--color-card)] shadow-lg">
                <span className="text-[11px] tabular-nums text-[var(--color-text-secondary)] shrink-0">
                  {activePlan.plan_start ?? '未定时间'}
                </span>
                <span className="flex-1 min-w-0 text-sm text-[var(--color-text)] truncate">
                  {activePlan.title}
                </span>
              </div>
            )}
          </DragOverlay>
        </DndContext>
      )}

      <PlanArchiveDrawer
        open={archiveOpen}
        plans={archive}
        loading={archiveLoading}
        busyId={schedulingId}
        onClose={() => setArchiveOpen(false)}
        onToggleDone={handleToggleDone}
        onDelete={handleDelete}
        onMoveToday={handleMoveToday}
      />
    </div>
  )
}
