import client from './client'
import { endpoints } from './endpoints'
import type { ApiResponse } from '../types/api'

/** 列表项：够画一张卡片，不含正文（正文可能有几千字，列表不该带） */
export interface SkillItem {
  /** 英文键，模型和工具用；不要拿去显示 */
  name: string
  /** 中文短名，界面显示这个 */
  title: string
  description: string
  triggers: string[]
  enabled: boolean
  /** 用户改过（存在覆盖层） */
  customized: boolean
  /** 内置模板在用户改造之后更新过 —— 只提示，不自动覆盖 */
  template_outdated: boolean
}

/** 详情：编辑器要的两份正文，内置那份只读、用来对照 */
export interface SkillDetail extends SkillItem {
  body: string
  builtin: {
    description: string
    triggers: string[]
    body: string
  }
}

export interface SkillDraft {
  description: string
  triggers: string[]
  body: string
  enabled: boolean
}

export const skillsApi = {
  list: async (): Promise<SkillItem[]> => {
    const res = await client.get<ApiResponse<{ items: SkillItem[] }>>(endpoints.skillList)
    return res.data.data.items
  },

  detail: async (name: string): Promise<SkillDetail> => {
    const res = await client.get<ApiResponse<SkillDetail>>(endpoints.skillDetail(name))
    return res.data.data
  },

  save: async (name: string, payload: SkillDraft): Promise<void> => {
    await client.put(endpoints.skillSave(name), payload)
  },

  toggle: async (name: string, enabled: boolean): Promise<void> => {
    await client.post(endpoints.skillToggle(name), { enabled })
  },

  /** 恢复默认 = 删掉覆盖层，回到随代码走的那份 */
  reset: async (name: string): Promise<void> => {
    await client.delete(endpoints.skillReset(name))
  },
}
