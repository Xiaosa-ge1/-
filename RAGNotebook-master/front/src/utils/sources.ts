import type { SourceItem } from '../types/api'

/**
 * 一组来源卡片：同一篇文档的多个块合并成一张。
 *
 * `items` 是该文档下的各个块（通常 1~2 个）。
 */
export interface SourceGroup {
  /** 文档标题（知识库是文件名，笔记是笔记标题） */
  title: string
  source_type: 'note' | 'knowledge_base'
  /** 该文档下的各个块，按原顺序 */
  items: SourceItem[]
  /**
   * 章节标记列表（仅知识库块有 —— 知识库按章节切块，
   * 块的开头就是 `## 8. 实践建议` 这样的章节标题）。
   */
  sections: string[]
}

/** 从 snippet 开头提取章节标题（`## 8. 实践建议` → `8. 实践建议`） */
export function extractSection(snippet?: string): string | null {
  if (!snippet) return null
  const m = snippet.match(/^\s*#{1,6}\s+(.+?)\s*$/m)
  return m ? m[1] : null
}

/**
 * 把来源列表按「文档」聚合成卡片。
 *
 * 🔴 **为什么要聚合**（2026-10-21 实测）：
 * 知识库一篇文档切成多个章节块后，**每一块的 title 都是同一个文件名**。
 * 照原样渲染的话，用户会看到 5 张一模一样的卡片（实测最坏一条如此），
 * 而实际只有 1 篇文档 —— 既占空间，又让人以为检索到了 5 份资料。
 *
 * 聚合后：一张卡片 + 章节列表，点开才知道是哪几段。
 *
 * ⚠️ **按 title 聚合的取舍**：知识库块的 title 是 `original_filename`（含 `.md`），
 * 笔记块的 title 是笔记标题 —— 同一篇文档的块 title 必然相同，
 * 不同文档 title 必然不同（文件名/标题不会撞）。
 * ⚠️ 笔记侧本来就是「一篇笔记只留最相关的一块」（检索层已去重），
 * 所以笔记几乎不会触发聚合 —— 聚合主要作用于知识库。
 */
export function groupSources(sources: SourceItem[]): SourceGroup[] {
  const groups: SourceGroup[] = []
  const index = new Map<string, number>()

  for (const src of sources ?? []) {
    const key = `${src.source_type}::${src.title}`
    const existing = index.get(key)
    if (existing === undefined) {
      index.set(key, groups.length)
      groups.push({
        title: src.title,
        source_type: src.source_type,
        items: [src],
        sections: [],
      })
      continue
    }
    groups[existing].items.push(src)
  }

  // 章节标记：每块取其 snippet 的章节标题，去重后保序
  for (const g of groups) {
    const seen = new Set<string>()
    for (const it of g.items) {
      const sec = extractSection(it.snippet)
      if (sec && !seen.has(sec)) {
        seen.add(sec)
        g.sections.push(sec)
      }
    }
  }

  return groups
}
