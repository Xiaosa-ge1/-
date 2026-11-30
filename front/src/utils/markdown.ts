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
 * Markdown 怼给用户看。两批实证：
 *
 *   ① `![B站首页展示"侦探NK细胞"…等标题与播放量数据。](/media/note/img/xxx.png)`
 *      —— 视觉描述连 UUID 路径一起露出来；
 *   ② `**提到过但没做的还有 17 项**。… ## 一、功能缺口（…） *** **项** **现…`
 *      —— 模型把 `**` `##` `***` 写散，用户看到的就是一串符号。
 *
 * 所以这里不做「成对匹配」：`(\*\*)(.*?)\1` 遇到不配对的星号只会有多少漏多少，
 * 改成**无条件清掉所有样式符号**，只留文字。摘要不是用来渲染的，符号一律没价值。
 */
export function plainExcerpt(markdown: string, max = 200): string {
  if (!markdown) return ''

  let text = markdown
    // 代码块整体丢弃：摘要里出现半截代码没有意义
    .replace(/```[\s\S]*?```/g, ' ')
    // HTML 表格整块丢弃（2026-11-28）：
    //   Tiptap 序列化出来的表格带一长串脚手架 ——
    //   `<table style="min-width: 100px;"><colgroup><col style="min-width: 25px;">…`
    //   只清标签会留下一堆 `min-width: 25px` 的属性文本，比标签本身更难看。
    //   摘要里出现半张表也没意义，直接整块去掉。
    .replace(/<table\b[\s\S]*?<\/table>/gi, ' ')
    // 图片连 alt 一起丢 —— alt 是视觉描述，不是正文
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    // 链接只留文字
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/`([^`]*)`/g, '$1')
    // 粘贴带进来的 HTML 标签（只认常见行内/块级标签，避免误伤「a < b」）
    // `mark` 是笔记高亮（存成 <mark>），摘要里只要文字
    // 表格标签也要认：上面整块丢弃只对「成对的 <table>…</table>」有效，
    // 内容被截断、只有开头没有结尾时走这里兜底
    .replace(
      /<\/?(br|p|div|span|strong|em|b|i|u|s|code|pre|hr|blockquote|mark|table|thead|tbody|tfoot|tr|td|th|colgroup|col|caption)\b[^>]*>/gi,
      ' ',
    )

  const lines = text.split('\n')
    // 表格分隔行（|---|---|）和水平线（--- / *** / ___）都不是内容
    .filter((line) => !isDelimiterRow(line) && !/^\s*([-*_]\s*){3,}$/.test(line))
    // 行首标记：标题、引用、列表
    .map((line) => line.replace(/^\s{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)/, ''))

  text = lines.join(' ')
    // 表格竖线压成空格，否则会读成「| 渠道 | 销售额 |」
    .replace(/\|/g, ' ')
    // 星号：加粗、斜体、水平线残留，无条件清掉
    .replace(/\*+/g, '')
    .replace(/~{2,}/g, '')
    // `#` 只在「不成词」时删：C# / F# / issue#12 这些要留着
    .replace(/(?<![A-Za-z0-9])#{1,6}(?![A-Za-z0-9])/g, ' ')
    // 连续下划线是强调符或分隔线；单个下划线可能是 snake_case，留下
    .replace(/_{2,}/g, ' ')
    // 折叠所有空白（含全角空格）
    .replace(/[\s\u3000]+/g, ' ')
    .trim()

  return text.length > max ? `${text.slice(0, max).trimEnd()}…` : text
}

/**
 * 剥掉「整篇被一个代码块包住」的外壳（2026-11-15）。
 *
 * 现象：AI 把整理后的正文整段塞进 ``` 里，存成笔记后打开是一块黑底，
 * 标题、列表、图片语法全成了字面量（`## 一、…` 原样显示）。
 * 颜色只是后果，内容其实已经错了 —— 正文不该是代码。
 *
 * 三条限制，避免误伤真的「整篇都是代码」的笔记：
 * 1. 只认 markdown / md / 空语言标记的围栏；```python 一律不动
 * 2. 必须整篇只有一个围栏（前后都没有别的文字）
 * 3. 围栏内部要确实像正文（`##` 标题、列表、有序列表、表格分隔行）
 *    —— 纯代码片段即便没写语言标记也不会被剥
 */
const FENCE_LANGS = new Set(['', 'markdown', 'md', 'commonmark', 'gfm'])

/** 正文特征：二级以上标题、列表、有序列表、表格分隔行 */
const PROSE_SIGNAL = /(^|\n)[ \t]*(#{2,6}[ \t]|[-*+][ \t]+\S|\d+[.)][ \t]+\S|\|?[ \t]*:?-{3,}:?[ \t]*\|)/

export function stripOuterFence(markdown: string): string {
  const text = (markdown || '').trim()
  if (!text.startsWith('```')) return markdown

  const match = /^```[ \t]*([A-Za-z0-9_+-]*)[ \t]*\r?\n([\s\S]*?)\r?\n?```$/.exec(text)
  if (!match) return markdown
  if (!FENCE_LANGS.has(match[1].toLowerCase())) return markdown

  const body = match[2]
  // 里面还有围栏 = 不是「整篇套一个壳」，剥了会把两段并成一段
  if (/^[ \t]*```/m.test(body)) return markdown
  if (!PROSE_SIGNAL.test(body)) return markdown
  return body.replace(/^\r?\n+/, '').trimEnd()
}

/**
 * 笔记正文的完整归一化：先剥外壳，再修被空行拆散的表格。
 * 顺序不能反 —— 外壳没剥时，里面的表格行会连着 ``` 一起参与判断。
 */
export function normalizeNoteMarkdown(markdown: string): string {
  return normalizeMarkdownTables(stripOuterFence(markdown))
}

/**
 * 把 marked 的 GFM 任务列表改写成 Tiptap 认识的形态（2026-11-29）。
 *
 * 问题现象：编辑器里勾好的待办，保存后重新打开变成一排黑点。
 *
 * 根因是两端对不上，而不是数据丢了：
 * - 保存：Turndown 的 `taskListItem` 规则把 Tiptap 节点正确写成 `- [ ] 待办`；
 * - 回显：marked 把它渲染成 `<ul><li><input type="checkbox" disabled> 待办</li></ul>`，
 *   但 Tiptap 的 TaskItem 只认 `li[data-type="taskItem"]`、
 *   TaskList 只认 `ul[data-type="taskList"]` —— 认不出来就退回普通无序列表，
 *   勾选框被丢弃，只剩黑点。
 *
 * 这里在 HTML 层面把结构补回去：剥掉 `input`，勾选状态搬到 `data-checked`。
 *
 * ⚠️ 必须**整组**转换：`ul[data-type="taskList"]` 里的每个 li 都得是 taskItem，
 * 混进一个普通项会被 ProseMirror 的 schema 拒绝。同一列表里既有 `- [ ]` 又有
 * `-` 的情况，普通项按未勾选处理（保留它在列表里，总比整组解析失败好）。
 */
export function convertTaskListHtml(html: string): string {
  // 快路径：没有勾选框就不是任务列表，原样返回（避免每次渲染都建 DOM）
  if (!html.includes('type="checkbox"')) return html

  const doc = new DOMParser().parseFromString(html, 'text/html')
  let converted = 0

  doc.querySelectorAll('li > input[type="checkbox"]').forEach((input) => {
    const li = input.parentElement
    if (!li || li.getAttribute('data-type') === 'taskItem') return

    const checked = input.hasAttribute('checked')
    input.remove()
    li.setAttribute('data-type', 'taskItem')
    li.setAttribute('data-checked', checked ? 'true' : 'false')
    // marked 在 input 后留了一个空格（`<input …> 待办`），
    // 剥掉 input 后它会变成正文开头的空格
    const first = li.firstChild
    if (first && first.nodeType === Node.TEXT_NODE) {
      first.textContent = (first.textContent || '').replace(/^\s+/, '')
    }
    converted += 1
  })

  if (converted === 0) return html

  doc.querySelectorAll('ul').forEach((ul) => {
    if (!ul.querySelector('li[data-type="taskItem"]')) return
    ul.setAttribute('data-type', 'taskList')
    // 同一列表下的普通项补成未勾选的任务项，否则 schema 不收
    Array.from(ul.children).forEach((child) => {
      if (child.tagName !== 'LI' || child.hasAttribute('data-type')) return
      child.setAttribute('data-type', 'taskItem')
      child.setAttribute('data-checked', 'false')
    })
  })

  return doc.body.innerHTML
}
