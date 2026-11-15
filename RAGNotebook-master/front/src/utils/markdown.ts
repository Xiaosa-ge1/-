/**
 * Markdown 表格归一化（2026-11-14）。
 *
 * 背景：从对话里复制一段带表格的回答，粘贴进编辑器时走的是**纯文本**通道，
 * 每一个 `| 渠道 | 销售额 |` 行都成了独立段落；Turndown 在段落之间补空行，
 * 存下来就成了：
 *
 *     | 渠道 | 销售额 |
 *     （空行）
 *     |---|---|
 *     （空行）
 *     | 线上直销 | 1,280 |
 *
 * GFM 要求分隔行**紧贴**表头，中间夹空行就不再是表格 —— 重新打开时整张表
 * 退化成几行竖线文本（实测见 2026-11-14 的截图）。
 *
 * 这里只做一件事：把被空行拆散的表格行重新连起来。
 * 🔴 只处理「这一组行里确实存在分隔行」的情形 —— 否则随便一段带 `|` 的正文
 * 也会被合并，段落结构反而被破坏。代码块内的竖线一律不动。
 */

/** 分隔行：|---|:---:|---| / --- | --- 两种写法都认 */
const DELIMITER_ROW = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/

/** 表格行：至少两个竖线（有无首尾竖线都算），且不是空行 */
function isTableRow(line: string): boolean {
  const trimmed = line.trim()
  if (!trimmed) return false
  return (trimmed.match(/\|/g)?.length ?? 0) >= 2
}

function isDelimiterRow(line: string): boolean {
  return DELIMITER_ROW.test(line)
}

export function normalizeMarkdownTables(markdown: string): string {
  if (!markdown || !markdown.includes('|')) return markdown

  const lines = markdown.split('\n')
  const output: string[] = []
  let inFence = false

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]

    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence
      output.push(line)
      continue
    }
    if (inFence || !isTableRow(line)) {
      output.push(line)
      continue
    }

    // 往后收集同一组：表格行之间允许夹空行，遇到非表格非空行就停
    const rows: string[] = [line]
    let lastRowIndex = i
    let cursor = i + 1
    while (cursor < lines.length) {
      const next = lines[cursor]
      if (isTableRow(next)) {
        rows.push(next)
        lastRowIndex = cursor
        cursor += 1
        continue
      }
      if (next.trim() === '') {
        cursor += 1
        continue
      }
      break
    }

    // 没有分隔行就不是表格：原样保留（含中间的空行），避免误合并普通段落
    if (!rows.some(isDelimiterRow)) {
      for (let k = i; k <= lastRowIndex; k += 1) output.push(lines[k])
      i = lastRowIndex
      continue
    }

    output.push(...rows)
    i = lastRowIndex
  }

  return output.join('\n')
}

/**
 * 这段纯文本里是否包含一张 GFM 表格。
 *
 * 用于粘贴时判断「要不要按 Markdown 解析」——只有真的带表格才接管，
 * 普通纯文本仍走浏览器默认粘贴，避免把 `*` `#` 这类字符误当语法。
 */
export function looksLikeMarkdownTable(text: string): boolean {
  if (!text || !text.includes('|')) return false
  const lines = normalizeMarkdownTables(text).split('\n')
  return lines.some(
    (line, index) =>
      isTableRow(line) && index + 1 < lines.length && isDelimiterRow(lines[index + 1]),
  )
}

/** 一段文本里的链接片段：href 为空表示普通文字 */
export interface LinkSegment {
  text: string
  href?: string
}

// 🔴 URL 字符集必须排掉中文与全角标点：`[^\s]+` 会把
// 「https://x.com/a。后面还有字」整句吞成一条链接（实测）。
const AUTOLINK_PATTERN = /https?:\/\/[^\s<>"'）】\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+|[\w.+-]+@[\w-]+\.[\w.-]+/g
/** URL 结尾常见的标点不属于链接本身（中文句号最容易误伤） */
const TRAILING_PUNCTUATION = /[.,;:!?。，；：！？)）】]+$/

/**
 * 把纯文本切成「普通文字 / 链接」片段（2026-11-14）。
 *
 * 附件解析接口只返回纯文本，直接塞进一个 text 节点的话，URL 在编辑器里
 * 就是几个点不动的字符。插入前先切好，才能给它们挂 link mark。
 *
 * 规则：只认 http(s) 与邮箱；结尾标点（尤其是中文句号）回退成普通文字。
 */
export function autolinkSegments(text: string): LinkSegment[] {
  if (!text) return []
  const segments: LinkSegment[] = []
  let last = 0

  for (const match of text.matchAll(AUTOLINK_PATTERN)) {
    const raw = match[0]
    const clean = raw.replace(TRAILING_PUNCTUATION, '')
    if (!clean) continue
    const start = match.index ?? 0
    if (start > last) segments.push({ text: text.slice(last, start) })
    const isEmail = !/^https?:\/\//i.test(clean)
    segments.push({ text: clean, href: isEmail ? `mailto:${clean}` : clean })
    last = start + clean.length
  }

  if (last < text.length) segments.push({ text: text.slice(last) })
  return segments.length ? segments : [{ text }]
}

/**
 * 把 Markdown 压成一行纯文本，用于列表摘要。
 *
 * 🔴 为什么需要（2026-11-15）：摘要此前是 `content.slice(0, 200)`，直接把原始
 * Markdown 怼给用户看。于是图片的视觉描述整段露出来：
 *
 *   ![B站首页展示"侦探NK细胞"…等标题与播放量数据。](/media/note/img/xxx.png)
 *
 * 那段描述是**模型认图用的**，不是给人读的。它同时还带一串 UUID 路径，
 * 一眼就是「机器生成的东西」。这里连 alt 一起丢掉，只保留真正的正文。
 */
export function plainExcerpt(markdown: string, max = 200): string {
  if (!markdown) return ''

  let text = markdown
    // 代码块整体丢弃：摘要里出现半截代码没有意义
    .replace(/```[\s\S]*?```/g, ' ')
    // 图片连 alt 一起丢 —— alt 是视觉描述，不是正文
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    // 链接只留文字
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/(\*\*|__)(.*?)\1/g, '$2')
    .replace(/~~(.*?)~~/g, '$1')

  const lines = text.split('\n')
    .filter((line) => !isDelimiterRow(line))
    .map((line) => line.replace(/^\s{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+|(-{3,}|\*{3,})\s*$)/, ''))

  text = lines.join(' ')
    // 表格竖线压成空格，否则会读成「| 渠道 | 销售额 |」
    .replace(/\|/g, ' ')
    // 折叠所有空白（含全角空格）
    .replace(/[\s\u3000]+/g, ' ')
    .trim()

  return text.length > max ? `${text.slice(0, max).trimEnd()}…` : text
}
