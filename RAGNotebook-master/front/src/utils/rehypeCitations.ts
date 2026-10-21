/**
 * 把回答里的引用编号 `[1]` / `[1][2]` 渲染成**论文式上标**。
 *
 * 🔴 **为什么在 AST 层做，而不是字符串替换**：
 * ① 字符串替换会误伤 markdown 链接 `[文字](url)` 与代码块里的 `[1]`；
 * ② AST 层已被 react-markdown 解析过 ——
 *    真正的链接是 `link` 节点，代码是 `code`/`inlineCode` 节点，
 *    文本节点里剩下的 `[数字]` 才一定是引用编号。
 *
 * ⚠️ **只改渲染，不改文本** ——
 * 引用编号由模型生成（工具返回文本里的 `[n]`），编号与排序由
 * `extract_sources_from_messages` 解析**工具消息**决定，与助手回答的渲染无关。
 * ⇒ 本插件对「引用生成与排序逻辑」零影响。
 */

/** 匹配引用编号：连续的数字方括号，如 `[1]` `[1][2]` `[12][3]` */
const CITATION_RE = /\[(\d{1,2})\]/g

/**
 * hast 节点的结构化子集（只声明这里用到的字段，避免 `any`）。
 * react-markdown 的 rehype 插件拿到的就是这个形状。
 */
interface HastNode {
  type: string
  value?: string
  tagName?: string
  properties?: Record<string, unknown>
  children?: HastNode[]
  /** 保留字段以兼容 hast 结构 */

}

/** 不该转换的标签：代码与行内代码里的方括号不是引用，链接文字里的也不是 */
const EXCLUDED_TAGS = new Set(['code', 'pre', 'a', 'script', 'style'])

export function rehypeCitations() {
  return (tree: HastNode) => {
    /**
     * ⚠️ 用**递归传参**判断祖先，而不是读 `node.parent` ——
     * rehype 的 AST 没有 parent 指针，自己挂会在流式渲染时留下悬挂引用。
     *
     * @param insideExcluded 是否位于 code/pre/a 之内
     */
    const walk = (node: HastNode, insideExcluded: boolean) => {
      if (!Array.isArray(node.children)) return
      const next: HastNode[] = []
      for (const child of node.children) {
        if (child.type === 'text' && typeof child.value === 'string' && !insideExcluded) {
          const value = child.value
          if (value && CITATION_RE.test(value)) {
            CITATION_RE.lastIndex = 0
            let last = 0
            let m: RegExpExecArray | null
            while ((m = CITATION_RE.exec(value)) !== null) {
              if (m.index > last) {
                next.push({ type: 'text', value: value.slice(last, m.index) })
              }
              next.push({
                type: 'element',
                tagName: 'sup',
                properties: {
                  className: ['cite-sup'],
                  // 保留原文，便于复制与「复制答案」等场景
                  'data-cite': m[1],
                },
                children: [{ type: 'text', value: m[1] }],
              })
              last = m.index + m[0].length
            }
            if (last < value.length) {
              next.push({ type: 'text', value: value.slice(last) })
            }
            continue
          }
        }
        const childExcluded =
          insideExcluded ||
          (child.type === 'element' && !!child.tagName && EXCLUDED_TAGS.has(child.tagName))
        walk(child, childExcluded)
        next.push(child)
      }
      node.children = next
    }
    walk(tree, false)
  }
}