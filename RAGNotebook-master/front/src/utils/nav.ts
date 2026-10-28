/**
 * 「从哪来 → 回哪去」的路径校验。
 *
 * 来源卡片跳转时会带上 `?from=<原页面路径>`（2026-10-28），
 * 回跳前必须校验：`from` 来自地址栏，属于**用户可控输入**，
 * 直接丢进 navigate 就是开放重定向（`from=//evil.com` 会跳去站外）。
 *
 * 规则：只接受站内绝对路径。`//host` 与 `/\host` 都会被浏览器当成协议相对 URL，
 * 所以这两类一律拒绝。
 */
export function safeBackTo(raw: string | null | undefined, fallback: string): string {
  if (!raw) return fallback
  if (raw.length > 512) return fallback
  if (!raw.startsWith('/')) return fallback
  // //evil.com、/\evil.com、/\/evil.com —— 浏览器按协议相对处理
  if (/^\/[/\\]/.test(raw)) return fallback
  // 控制字符（\n \r \t 等可被用于绕过前缀判断）
  for (let i = 0; i < raw.length; i++) {
    if (raw.charCodeAt(i) < 0x20) return fallback
  }
  // 认证页不该作为「返回目标」，否则会出现「返回登录页」这种死路
  if (/^\/(login|register)\b/.test(raw)) return fallback
  return raw
}
