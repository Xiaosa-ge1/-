/**
 * pywebview JS API 桥：把 JWT 推给桌面端的原生语音层，并接住原生侧回推的语音回合。
 *
 * 原生侧常驻麦克风、ASR、Agent 请求与播报都不经过页面，但需要 token 才能调
 * 带鉴权的后端接口。页面被节流/最小化时这条推送已经完成，会话不受影响。
 * 普通浏览器里 `window.pywebview` 不存在，全部是 no-op。
 */

import { useUserStore } from '../stores/useUserStore'

export interface VoiceState {
  state: 'idle' | 'listening' | 'thinking' | 'error'
  has_token: boolean
  busy: boolean
  listening: boolean
}

/** 原生侧回推的语音事件：回合内容 + 状态 + 开口信号。 */
export type VoiceEvent =
  | { kind: 'user' | 'answer'; session_id: string; text: string }
  | { kind: 'state'; state: VoiceState['state'] }
  /** 用户刚张嘴（还没说完）。用于「正在听你说」的即时反馈。 */
  | { kind: 'speech_start' }

interface VoiceBridgeApi {
  set_voice_token?: (token: string) => Promise<unknown> | void
  get_voice_state?: () => Promise<unknown> | unknown
  end_voice_session?: () => Promise<unknown> | void
  cancel_voice_turn?: () => Promise<unknown> | void
}

declare global {
  interface Window {
    pywebview?: { api?: VoiceBridgeApi }
    __ragVoiceEvent?: (payload: VoiceEvent) => void
  }
}

type VoiceHandler = (event: VoiceEvent) => void
const handlers = new Set<VoiceHandler>()

function dispatch(payload: VoiceEvent) {
  if (!payload || typeof payload !== 'object' || !payload.kind) return
  // 即使当前不在 AI 对话页（没人订阅），也要把会话记成「最近一次」——
  // 下次进对话页时 `AIChat` 会自动跳到这个 session，语音内容不会丢。
  if (payload.kind === 'user' && payload.session_id) {
    try {
      sessionStorage.setItem('lastSessionId', payload.session_id)
    } catch {
      // 隐私模式下 sessionStorage 可能不可写，忽略
    }
  }
  handlers.forEach((handler) => {
    try {
      handler(payload)
    } catch {
      // 单个订阅者出错不能影响其它订阅者
    }
  })
}

function pushToken() {
  const token = useUserStore.getState().token || localStorage.getItem('jwt_token') || ''
  try {
    void window.pywebview?.api?.set_voice_token?.(token)
  } catch {
    // 原生层尚未就绪；pywebviewready 或下一次 store 变化会再推一次
  }
}

export function initVoiceBridge() {
  if (typeof window === 'undefined') return
  // 🔴 原生 → 页面的唯一入口。launcher 用 evaluate_js 调它。
  window.__ragVoiceEvent = dispatch
  window.addEventListener('pywebviewready', pushToken)
  pushToken()
  // 登录、退出、token 刷新都会自动同步，避免原生侧拿着过期 token 一直 401
  useUserStore.subscribe(pushToken)
}

export function hasVoiceBridge() {
  return typeof window !== 'undefined' && !!window.pywebview?.api
}

export async function getVoiceState(): Promise<VoiceState | null> {
  if (!hasVoiceBridge()) return null
  try {
    const state = (await window.pywebview?.api?.get_voice_state?.()) as VoiceState | undefined
    return state || null
  } catch {
    return null
  }
}

/** 中止当前这一轮语音：思考中停请求，在听时等价于结束会话。 */
export async function cancelVoiceTurn() {
  try {
    await window.pywebview?.api?.cancel_voice_turn?.()
  } catch {
    // 原生层不在（浏览器 / 已退出）时静默
  }
}

export async function endVoiceSession() {
  try {
    await window.pywebview?.api?.end_voice_session?.()
  } catch {
    // 同上
  }
}

/** 订阅语音回合事件，返回取消订阅函数。 */
export function subscribeVoice(handler: VoiceHandler) {
  handlers.add(handler)
  return () => {
    handlers.delete(handler)
  }
}
