/**
 * `turndown-plugin-gfm` 没有官方类型包（DefinitelyTyped 404），这里按它的
 * ESM 产物（`lib/turndown-plugin-gfm.es.js`）补一份最小声明。
 *
 * 🔴 只有具名导出，**没有 default** —— 用 `import pkg from ...` 会被打包器
 * 判成 MISSING_EXPORT（2026-11-12 实际踩过）。
 */
declare module 'turndown-plugin-gfm' {
  import type TurndownService from 'turndown'

  type Plugin = (service: TurndownService) => void

  export const gfm: Plugin
  export const tables: Plugin
  export const strikethrough: Plugin
  export const taskListItems: Plugin
}
