import { useEffect, useState } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import {
  FileText,
  MessageSquare,
  GraduationCap,
  Library,
  ListTodo,
  Globe2,
  Settings,
  User,
  Info,
  LogOut,
  Columns2,
  ChevronDown,
  ChevronRight,
  Plus,
  Trash2,
} from 'lucide-react'
import { useUserStore } from '../../stores/useUserStore'
import { useSessionStore } from '../../stores/useSessionStore'
import { authApi } from '../../api/auth'
import { sessionsApi } from '../../api/sessions'
import type { ChatSession } from '../../types/api'
import ConfirmDialog from '../common/ConfirmDialog'

// AI 对话排第一：这是打开应用后最常走的入口
const navItems = [
  { path: '/chat', icon: MessageSquare, labelKey: 'nav.chat' },
  { path: '/notes', icon: FileText, labelKey: 'nav.notes' },
  { path: '/review', icon: GraduationCap, labelKey: 'nav.review' },
  { path: '/knowledge', icon: Library, labelKey: 'nav.knowledge' },
  // 计划是独立入口，不挂在笔记页里：数据同表，界面分开
  { path: '/plan', icon: ListTodo, labelKey: 'nav.plan' },
  { path: '/browser', icon: Globe2, labelKey: 'nav.browser' },
]

const bottomItems = [
  { path: '/profile', icon: User, labelKey: 'nav.profile' },
  { path: '/settings', icon: Settings, labelKey: 'nav.settings' },
  { path: '/about', icon: Info, labelKey: 'nav.about' },
]

/**
 * 折叠时展示几条。
 *
 * 展开是**就地续排**，不跳独立页（2026-11-17 改定）：
 * 会话是导航的一部分，跳走会把上下文（当前在哪）丢掉；
 * 原来那个 `/sessions` 页已删除。
 */
const SESSION_PREVIEW = 5

interface SidebarProps {
  collapsed: boolean
  onToggle: () => void
}

export default function Sidebar({ collapsed, onToggle }: SidebarProps) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const location = useLocation()
  const logout = useUserStore((s) => s.logout)
  const userId = useUserStore((s) => s.userInfo?.uuid || s.userInfo?.user_id || s.userInfo?.id || '')
  const { sessions, setSessions, removeSession } = useSessionStore()
  const [sessionsOpen, setSessionsOpen] = useState(true)
  const [sessionsExpanded, setSessionsExpanded] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<ChatSession | null>(null)

  /**
   * 收起侧栏时，把「查看更多」重置回初始态（2026-11-28）。
   *
   * 🔴 `collapsed` 只是 CSS 折叠、组件并不卸载，state 会原样留着 ——
   * 用户收起再打开，看到的还是上次展开的全量列表，与「重新打开 = 回到最开始」不符。
   *
   * 为什么放在收起这一刻、而不是 `useEffect` 里：在 effect 里同步 setState 会触发
   * 级联渲染，被 `react-hooks/set-state-in-effect` 拦下。收起动作只有这一个入口
   * （MainLayout 的 `onToggle`），在这里做语义也更准。
   * 只重置这一个：`sessionsOpen` 是用户主动折叠分组的选择，不该被连带清掉。
   */
  const handleToggle = () => {
    if (!collapsed) setSessionsExpanded(false)
    onToggle()
  }

  const currentSessionId = location.pathname.startsWith('/chat/')
    ? location.pathname.split('/')[2]
    : undefined

  // 侧栏是全局常驻的，会话列表在这里加载；会话页自己也会拉，两边共用同一个 store。
  // 🔴 `currentSessionId` 也要进依赖（2026-11-22）：新会话是在第一轮回答结束时
  // 才由后端建出来的，此前只依赖 userId 的话，新建的对话永远不出现在列表里，
  // 要刷新页面才看得到。URL 切到 /chat/:id 时重拉一次，新建/语音采纳的会话都能立刻进列表。
  useEffect(() => {
    if (!userId) return
    let alive = true
    sessionsApi.list(userId).then((res) => {
      if (!alive) return
      const list = (res.data as { sessions?: ChatSession[] } | undefined)?.sessions ?? []
      setSessions(list as ChatSession[])
    }).catch(() => { /* 侧栏加载失败不打扰用户 */ })
    return () => { alive = false }
  }, [userId, currentSessionId, setSessions])

  const openSession = (id: string) => {
    sessionStorage.removeItem('lastSessionId')
    navigate(`/chat/${id}`)
  }

  const startNewSession = () => {
    sessionStorage.removeItem('lastSessionId')
    // 🔴 带上导航标记：从 /chat/abc 到 /chat 是同一个 AIChat 实例，不会重建，
    // 只改 URL 的话旧消息会原样留在屏幕上（2026-11-17 修）。
    // AIChat 收到 freshChat 才清空消息。
    navigate('/chat', { state: { freshChat: Date.now() } })
  }

  const handleDelete = async () => {
    if (!deleteTarget) return
    try {
      await sessionsApi.delete(deleteTarget.id)
      removeSession(deleteTarget.id)
      if (currentSessionId === deleteTarget.id) navigate('/chat')
    } catch {
      toast.error('删除会话失败')
    }
    setDeleteTarget(null)
  }

  /** 相对时间基准：每分钟刷新一次，让「44分钟」自己往前走 */
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000)
    return () => window.clearInterval(timer)
  }, [])

  /** 相对时间；七天前落到月日，和常见侧栏一致 */
  const relativeTime = (dateStr?: string) => {
    if (!dateStr) return ''
    const ts = new Date(dateStr).getTime()
    if (!Number.isFinite(ts)) return ''
    const minutes = Math.max(0, Math.floor((now - ts) / 60000))
    if (minutes < 1) return t('chat.timeJustNow')
    if (minutes < 60) return t('chat.timeMinutes', { n: minutes })
    const hours = Math.floor(minutes / 60)
    if (hours < 24) return t('chat.timeHours', { n: hours })
    const days = Math.floor(hours / 24)
    if (days === 1) return t('chat.yesterday')
    if (days < 7) return t('chat.daysAgo', { n: days })
    return new Date(ts).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
  }

  const navLinkClass = (isActive: boolean, compact: boolean) =>
    `relative flex items-center gap-3 px-3 py-2 rounded-md text-[13px] transition-colors ${
      compact ? 'justify-center' : ''
    } ${
      isActive
        ? 'bg-[var(--color-bg-secondary)] text-[var(--color-text)] font-medium'
        : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)]'
    }`

  const handleLogout = async () => {
    try { await authApi.logout() } catch { /* ignore */ }
    logout()
    navigate('/login')
  }

  return (
    <aside
      className={`flex flex-col border-r border-[var(--color-border)] bg-[var(--color-card)] shrink-0 transition-all duration-300 ${
        collapsed ? 'w-16' : 'w-[280px]'
      }`}
    >
      <div className="flex items-center justify-between px-5 h-14">
        {!collapsed && (
          <h1 className="font-heading text-base font-semibold text-[var(--color-text)] truncate">
            {t('app.name')}
          </h1>
        )}
        <button
          onClick={handleToggle}
          className="p-1.5 rounded-md text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)] transition-colors"
          title={collapsed ? t('nav.expand') : t('nav.collapse')}
        >
          <Columns2 size={17} className={`transition-transform duration-300 ${collapsed ? 'rotate-180' : ''}`} />
        </button>
      </div>

      <nav className="flex-1 px-3 space-y-0.5 overflow-y-auto min-h-0">
        {navItems.map(({ path, icon: Icon, labelKey }) => (
          <NavLink key={path} to={path} end={path === '/notes'} className={({ isActive }) => navLinkClass(isActive, collapsed)}>
            {({ isActive }) => (
              <>
                {isActive && <span className="absolute left-0 top-1/2 -translate-y-1/2 h-4 w-0.5 rounded-r bg-[var(--color-accent)]" />}
                <Icon size={16} />
                {!collapsed && t(labelKey)}
              </>
            )}
          </NavLink>
        ))}

        {/* 会话管理收进侧栏：折叠态没地方放，只在展开时显示 */}
        {!collapsed && (
          <div className="pt-3 mt-3 border-t border-[var(--color-border-light)]">
            <div className="flex items-center justify-between px-2">
              <button
                onClick={() => setSessionsOpen((v) => !v)}
                className="flex items-center gap-1 py-1 text-[11px] font-medium tracking-wide text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)] transition-colors"
                title={sessionsOpen ? t('nav.collapse') : t('nav.expand')}
              >
                {sessionsOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                {t('nav.sessionList')} ({sessions.length})
              </button>
              <button
                onClick={startNewSession}
                title={t('chat.newSession')}
                className="p-1 rounded text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)] transition-colors"
              >
                <Plus size={13} />
              </button>
            </div>

            {sessionsOpen && (
              <div className="mt-1 space-y-0.5">
                {(sessionsExpanded ? sessions : sessions.slice(0, SESSION_PREVIEW)).map((session) => {
                  const active = session.id === currentSessionId
                  return (
                    <div
                      key={session.id}
                      role="button"
                      tabIndex={0}
                      onClick={() => openSession(session.id)}
                      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') openSession(session.id) }}
                      title={session.title || t('chat.newSession')}
                      className={`group flex items-center gap-1.5 h-[30px] rounded-md px-2 cursor-pointer transition-colors ${
                        active
                          ? 'bg-[var(--color-bg-secondary)] text-[var(--color-text)] font-medium'
                          : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-text)]'
                      }`}
                    >
                      <span className="flex-1 truncate text-xs">{session.title || t('chat.newSession')}</span>
                      <span className="shrink-0 text-[10px] text-[var(--color-text-tertiary)]">
                        {relativeTime(session.created_at)}
                      </span>
                      <button
                        onClick={(e) => { e.stopPropagation(); setDeleteTarget(session) }}
                        title={t('note.delete')}
                        className="hidden h-4 w-4 shrink-0 items-center justify-center rounded text-[var(--color-text-tertiary)] hover:text-[var(--color-danger)] group-hover:flex"
                      >
                        <Trash2 size={11} />
                      </button>
                    </div>
                  )
                })}

                {sessions.length === 0 && (
                  <p className="px-2 py-2 text-[11px] text-[var(--color-text-tertiary)]">
                    {t('common.noMore')}
                  </p>
                )}

                {sessions.length > SESSION_PREVIEW && (
                  <button
                    onClick={() => setSessionsExpanded((v) => !v)}
                    className="w-full px-2 py-1.5 text-left text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-accent)] transition-colors"
                  >
                    {sessionsExpanded
                      ? t('chat.viewLess')
                      : t('chat.viewMore', { count: sessions.length - SESSION_PREVIEW })}
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </nav>

      <div className="px-3 py-3 border-t border-[var(--color-border)] space-y-0.5">
        {bottomItems.map(({ path, icon: Icon, labelKey }) => (
          <NavLink key={path} to={path} className={({ isActive }) => navLinkClass(isActive, collapsed)}>
            {({ isActive }) => (
              <>
                {isActive && <span className="absolute left-0 top-1/2 -translate-y-1/2 h-4 w-0.5 rounded-r bg-[var(--color-accent)]" />}
                <Icon size={16} />
                {!collapsed && t(labelKey)}
              </>
            )}
          </NavLink>
        ))}
        <button
          onClick={handleLogout}
          className={`flex items-center gap-3 px-3 py-2 rounded-md text-[13px] w-full text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] hover:text-[var(--color-danger)] transition-colors ${
            collapsed ? 'justify-center' : ''
          }`}
          title={collapsed ? t('nav.logout') : undefined}
        >
          <LogOut size={16} />
          {!collapsed && t('nav.logout')}
        </button>
      </div>

      <ConfirmDialog
        open={!!deleteTarget}
        onOpenChange={() => setDeleteTarget(null)}
        title={t('common.confirm')}
        message={t('note.deleteConfirm')}
        variant="danger"
        confirmText={t('note.delete')}
        onConfirm={handleDelete}
      />
    </aside>
  )
}
