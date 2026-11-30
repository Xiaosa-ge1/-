import PlanBoard from '../components/PlanBoard'

/**
 * 计划页 —— 侧边栏独立入口（/plan）。
 *
 * 数据上和笔记同表（`notes` 里 `note_type='plan'`），但界面完全独立：
 * 笔记页只显示笔记，这里只显示计划，两边不共用同一个页面的切换。
 * 刻意不放搜索、分类、置顶、关联推荐 —— 计划的生命周期是「当天」。
 */
export default function Plan() {
  return (
    <div className="max-w-3xl mx-auto py-8 px-6">
      <div className="flex items-center justify-between mb-6">
        <h1 className="font-heading text-xl font-semibold text-[var(--color-text)]">计划</h1>
      </div>
      <PlanBoard />
    </div>
  )
}
