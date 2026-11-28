/**
 * 输入框里的内容该当网址还是搜索词。
 *
 * 规则刻意保守：只有「整串没有空格、带点、像域名」才当网址，
 * 其余一律交给搜索 —— 把「如何学习 python」拼成 https:// 打开只会得到错误页。
 *
 * 放在 utils 而不是页面里：后面注入的地址栏也要用同一套判定，
 * 两处各写一份迟早会出现「首页能打开、地址栏打不开」。
 */
export function resolveTarget(raw: string): string {
  const text = raw.trim()
  if (!text) return ''
  if (/^https?:\/\//i.test(text)) return text
  if (/^localhost(:\d+)?(\/.*)?$/i.test(text)) return `http://${text}`
  if (!/\s/.test(text) && /^[\w-]+(\.[\w-]+)+(\/.*)?$/.test(text)) {
    return `https://${text}`
  }
  return `https://cn.bing.com/search?q=${encodeURIComponent(text)}`
}

/** 显示用域名：去掉 www.，解析失败就原样返回 */
export function hostOf(url: string): string {
  try {
    return new URL(url).host.replace(/^www\./, '')
  } catch {
    return url
  }
}
