
> ⚠️ **已失效**（2026-09-28）—— 旧语料的脚本输出快照（66 条），已被金标重建（99 条）取代。
> **勿把「66 条」当现状。**

=== 扩样本考点清单 ===

现有样本：30 条
已覆盖标准来源：6 篇

A 组 · 笔记覆盖（16 条，各出 1 条中等难度）
   1. [study   ] PostgreSQL EXPLAIN 实战笔记
   2. [study   ] CDN 缓存策略梳理
   3. [study   ] 数据库索引 vs 书籍索引：两种“检索结构”的思考
   4. [study   ] 费曼学习法实操记录：复盘 vs 复述
   5. [study   ] 主题阅读实践：如何高效利用书籍索引
   6. [work    ] 需求评审会 - 用户积分体系V2
   7. [work    ] 2023 Q3 OKR 复盘 & Q4 目标对齐
   8. [work    ] 从故障复盘到认知复盘：我的双轨学习法实践
   9. [life    ] 家庭收纳心得：从“囤积症”到“一进一出”
  10. [life    ] 骑行事故后的系统性复盘（附装备改进清单）
  11. [life    ] 记账App选型对比（随手记 vs MoneyWiz）
  12. [life    ] 断舍离周记 #3：从衣柜到数据库
  13. [life    ] 读书笔记：《认知天性》与记账系统的交叉启发
  14. [study   ] 《思考，快与慢》精读笔记：系统一与系统二的日常博弈
  15. [work    ] Q3 线上故障复盘：订单超时问题的根因与改进
  16. [study   ] PostgreSQL 索引策略实战：何时建、建什么、怎么避坑

B 组 · 知识库文档（6 条，双源检索）
   1. [knowledge] PostgreSQL 官方文档导读：EXPLAIN 输出字段含义
   2. [knowledge] HTTP 缓存机制详解：Cache-Control 与 ETag
   3. [knowledge] 《思考，快与慢》核心概念梳理
   4. [knowledge] 费曼学习法实践指南
   5. [knowledge] 线上故障复盘的标准流程（Postmortem 模板）
   6. [knowledge] 消息队列选型对比：Kafka / RabbitMQ / RocketMQ

C 组 · 工具型（10 条，补四个从未被测的工具）
  [create_note     ] 帮我把今天跟老王对齐的积分体系排期记下来
        期望调用链: create_note_tool
  [create_note     ] 这条值得存一下：CDN 缓存命中率低的时候先查 Cache-Control
        期望调用链: create_note_tool
  [create_note     ] 记个笔记，标题就叫「消息队列选型待办」
        期望调用链: create_note_tool
  [retrieval_detail] 把《CDN 缓存策略梳理》那篇完整内容给我看看
        期望调用链: search_knowledge_tool → get_document_detail_tool
  [retrieval_detail] 《从故障复盘到认知复盘》我只看到摘要，全文给我
        期望调用链: search_knowledge_tool → get_document_detail_tool
  [retrieval_detail] PostgreSQL 索引那篇别只给我片段，全文发我
        期望调用链: search_knowledge_tool → get_document_detail_tool
  [related         ] 《CDN 缓存策略梳理》相关的笔记还有哪些
        期望调用链: search_knowledge_tool → get_related_notes_tool
  [related         ] 跟记账系统那篇思路接近的笔记，帮我找几篇
        期望调用链: search_knowledge_tool → get_related_notes_tool
  [mark_reviewed   ] 《CDN 缓存策略梳理》这篇我复习完了
        期望调用链: search_knowledge_tool → mark_reviewed_tool
  [mark_reviewed   ] 断舍离那篇今天回顾过了，帮我标记一下
        期望调用链: search_knowledge_tool → mark_reviewed_tool

D 组 · 多来源（4 条）
  Q: 我那套复盘模板和双轨复盘那篇，都找出来
        - 技术复盘模板 & 实例
        - 从故障复盘到认知复盘：我的双轨学习法实践
        判定规则: 期望组 = 语料中唯二讲复盘「方法论」的。其余含「复盘」的 4 篇（Q3 线上故障复盘 / Q3订单超时故障复盘草稿 / 骑行事故复盘 / Q3 OKR 复盘）都是单次事件实例，不回答「方法」，不算。
  Q: 以索引为主题的笔记有哪些，都列出来
        - 数据库索引 vs 书籍索引：两种“检索结构”的思考
        - PostgreSQL 索引策略实战：何时建、建什么、怎么避坑
        - 主题阅读实践：如何高效利用书籍索引
        - 碎片：索引问题速记
        判定规则: 期望组 = 标题含「索引」的全部 4 篇（标题即主题）。正文提及但主题不是索引的不算——如《PostgreSQL 查询计划深度解析》正文「索引」出现 13 次，但它讲的是 EXPLAIN，索引只是其中一环。
  Q: 《思考，快与慢》我记过哪几篇
        - 《思考，快与慢》读书碎片
        - 《思考，快与慢》精读笔记：系统一与系统二的日常博弈
        判定规则: 期望组 = 标题含书名的 2 篇。正文提及该书但非专记的不算（如《深度整合》《费曼学习法实操记录》）。
  Q: 记账相关的笔记都找出来
        - 记账App选型对比（随手记 vs MoneyWiz）
        - 读书笔记：《认知天性》与记账系统的交叉启发
        - 5月记账复盘 & 骑行装备清点
        判定规则: 期望组 = 标题含「记账」的全部 3 篇。

合计：30 + 36 = 66 条
模型调用：22 次（A+B 组，C/D 组为固定样本）
