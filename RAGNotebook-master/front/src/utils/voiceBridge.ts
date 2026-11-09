/**
 * pywebview JS API 桥：把 JWT 推给桌面端的原生语音层。
 *
 * 原生侧常驻麦克风、ASR、Agent 请求与播报都不经过页面，但需要 token 才能调
 * 带鉴权的后端接口。页面被节流/最小化时这条推送已经完成，会话不受影响。
 * 普通浏览器里 window.pywebview 不存在，全部是 no-op。
 */
import { useUserStore } from '../stores/useUserStore'

interface VoiceBridgeApi {
  set_voice_token?: (token: string) => Promise<unknown> | void
  get_voice_state?: () => Promise<unknown> | unknown
  end_voice_session?: () => Promise<unknown> | void
}

declare global {
  interface Window {
    pywebview?: { api?: VoiceBridgeApi }
  }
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
  window.addEventListener('pywebviewready', pushToken)
  pushToken()
  // 登录、退出、token 刷新都会自动同步，避免原生侧拿着过期 token 一直 401
  useUserStore.subscribe(pushToken)
}

export function getVoiceState() {
  return window.pywebview?.api?.get_voice_state?.()
}

export function endVoiceSession() {
  return window.pywebview?.api?.end_voice_session?.()
}
