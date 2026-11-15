/**
 * 把图片真正写进系统剪贴板。
 *
 * 🔴 为什么需要（2026-11-15）：在编辑器里选中图片按 Ctrl+C，浏览器只会把
 * `<img src="http://localhost:58677/media/note/img/xxx.png">` 这段 HTML 放进
 * 剪贴板。粘到微信 / Word / 飞书里，对方拿不到图片二进制 —— 要么空白，
 * 要么一条指向本机地址的死链。要「复制图片」就得自己抓 blob、转成图片格式
 * 再写进去。
 *
 * 两个约束：
 * 1. **Chrome 只接受 image/png**，写 jpeg/webp 会抛 NotAllowedError，
 *    所以先统一转 PNG（顺带解决「原图是 webp 粘出去不认」）。
 * 2. `navigator.clipboard.write` 只在 https 或 localhost 下可用，
 *    其它环境返回 unsupported，由调用方降级成「打开原图」。
 */

export type CopyImageResult = 'copied' | 'unsupported' | 'failed'

/** 统一转 PNG：剪贴板只认这个格式 */
async function toPng(blob: Blob): Promise<Blob> {
  if (blob.type === 'image/png') return blob

  const bitmap = await createImageBitmap(blob)
  const canvas = document.createElement('canvas')
  canvas.width = bitmap.width
  canvas.height = bitmap.height
  const ctx = canvas.getContext('2d')
  if (!ctx) return blob
  ctx.drawImage(bitmap, 0, 0)
  return await new Promise<Blob>((resolve) => {
    canvas.toBlob((png) => resolve(png || blob), 'image/png')
  })
}

function escapeAttr(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')
}

/** 浏览器能不能写图片到剪贴板 */
export function canCopyImage(): boolean {
  return typeof ClipboardItem !== 'undefined' && !!navigator.clipboard?.write
}

export async function copyImageToClipboard(src: string, alt = ''): Promise<CopyImageResult> {
  if (!canCopyImage()) return 'unsupported'

  try {
    const response = await fetch(src)
    if (!response.ok) return 'failed'
    const raw = await response.blob()
    const png = await toPng(raw)

    // 同时写 text/html：有些应用（富文本编辑器）更认 HTML，
    // 但图片那一项必须在前 —— 先有二进制，粘到图片类应用才不会拿到空内容
    const html = `<img src="${escapeAttr(src)}" alt="${escapeAttr(alt)}">`
    await navigator.clipboard.write([
      new ClipboardItem({
        'image/png': png,
        'text/html': new Blob([html], { type: 'text/html' }),
      }),
    ])
    return 'copied'
  } catch {
    // 常见原因：图片 404、跨域被拦、剪贴板权限被拒
    return 'failed'
  }
}
