"""
评测语料骨架

按 docs/guides/eval-corpus-generation.md 的方法论设计：**先定骨架，再生成笔记**。
骨架包含四样东西，缺一样评测就失真：

1. 主题域与概念：每个概念至少出现在 2 篇笔记里（制造检索歧义）
2. 跨域交叉：同一词在不同域含义不同（检验混合检索——BM25 会串、向量该分开）
3. 留白区：**坚决不写**的主题，专门用于制造「检索失败型」样本
4. 噪声比例：20% 与所有主题无关的日常记录

骨架本身是纯数据，不依赖任何模型与数据库，便于评审和调整。
"""

import os

# 评测专用用户，与真实用户数据完全隔离（检索按 user_id 过滤）
#
# 🔴 2026-11-28 起支持环境变量覆盖：账号会被**反复灌库**，同一账号跑过多轮之后
# 库里会积累历史残留（实测旧账号 58 篇笔记 vs 语料 49 篇，多出的 9 篇是上一版
# 语料的孤儿数据，会成为检索干扰项）。做干净基线时用新账号：
#     EVAL_USER_ID=evaluser0000000000000002 python -m eval.seed_corpus
# 默认值保持旧账号不变 —— 历史 report.json / retrieval_baseline.json 里记的就是它，
# 改默认值会让「复现旧基线」变成一件需要翻 git 历史的事。
EVAL_USER_ID = os.environ.get("EVAL_USER_ID") or "evaluser0000000000000001"
EVAL_USERNAME = "eval_user"

# 跨域交叉项是本骨架最有价值的设计：
# 「索引」在数据库域与读书域都出现，关键词检索会串，语义检索应当分得开。
# 「缓存」在 CDN 域与认知域都出现，同理。
CROSS_DOMAIN_TRAPS = [
    {
        "term": "索引",
        "meaning_a": "数据库索引（B+树、查询计划、回表）",
        "meaning_b": "书籍索引（书末的条目检索表、主题索引）",
    },
    {
        "term": "缓存",
        "meaning_a": "CDN 缓存与 HTTP 缓存头",
        "meaning_b": "认知层面的记忆缓存（工作记忆、组块）",
    },
    {
        "term": "复盘",
        "meaning_a": "线上故障复盘（事后分析）",
        "meaning_b": "读书复盘（费曼学习法里的复述检验）",
    },
    {
        "term": "队列",
        "meaning_a": "消息队列（Kafka/RabbitMQ，削峰与幂等消费）",
        "meaning_b": "待办任务队列（排期表里的下一步行动、任务排队）",
    },
]

# 留白区主题：生成时**绝对不能出现**，否则造不出「应当拒答」的样本。
# keywords 用于自检匹配——只比对主题名会漏检（模型不会原样照抄主题名）。
# 关键词要选得够特异：像 operator / pod 这类通用词会误伤正常笔记。
BLANK_ZONE_TOPICS = [
    {
        "topic": "区块链共识算法（PoW/PoS/Raft）",
        "keywords": ["区块链", "共识算法", "智能合约", "比特币", "以太坊"],
    },
    {
        "topic": "Kubernetes 集群调优与 Operator 开发",
        "keywords": ["Kubernetes", "k8s", "K8s", "容器编排", "Helm"],
    },
    {
        "topic": "前端微前端架构与 Module Federation",
        "keywords": ["微前端", "Module Federation", "qiankun", "single-spa"],
    },
    {
        "topic": "自动驾驶感知算法与激光雷达标定",
        "keywords": ["自动驾驶", "激光雷达", "感知算法"],
    },
]

DOMAINS = [
    {
        "name": "技术笔记",
        "category": "study",
        "concepts": [
            "PostgreSQL 查询计划与 EXPLAIN 分析",
            "消息队列削峰与幂等消费",
            "CDN 缓存策略与缓存失效",
            "服务限流与降级策略",
        ],
    },
    {
        "name": "读书笔记",
        "category": "study",
        "concepts": [
            "《思考，快与慢》系统一与系统二",
            "费曼学习法与复述检验",
            "主题阅读与书籍索引的用法",
            "卡片笔记法（Zettelkasten）与知识网络",
        ],
    },
    {
        "name": "工作日志",
        "category": "work",
        "concepts": [
            "Q3 线上故障复盘（订单超时）",
            "需求评审会记录与结论",
            "季度 OKR 复盘与下季度目标",
            "项目排期与待办队列管理",
        ],
    },
    {
        "name": "生活记录",
        "category": "life",
        "concepts": [
            "家庭收纳与断舍离实践",
            "周末骑行路线与装备清单",
            "月度记账与预算控制",
            "睡眠作息与精力管理记录",
        ],
    },
    {
        "name": "产品与运营",
        "category": "work",
        "concepts": [
            "用户访谈与需求挖掘",
            "AB 实验设计与灰度发布",
            "数据埋点与转化漏斗分析",
            "竞品分析与市场调研",
        ],
    },
]

# 知识库文档：与笔记主题有重叠但不重复，用于检验双源合并
KNOWLEDGE_BASE_DOCS = [
    "PostgreSQL 官方文档导读：EXPLAIN 输出字段含义",
    "HTTP 缓存机制详解：Cache-Control 与 ETag",
    "《思考，快与慢》核心概念梳理",
    "费曼学习法实践指南",
    "线上故障复盘的标准流程（Postmortem 模板）",
    "消息队列选型对比：Kafka / RabbitMQ / RocketMQ",
    "卡片笔记法（Zettelkasten）操作手册",
    "AB 实验设计与统计显著性判断指南",
    "数据埋点规范与漏斗分析指标定义",
    "服务限流与降级：常用算法与落地实践",
]

# 生成配比（对齐方法论文档）
FRAGMENT_RATIO = 0.2
MEDIUM_RATIO = 0.5
NOISE_RATIO = 0.2

# 规模（2026-09-28 扩充：5 域 × 7 篇 + 6 篇噪声 = 41 篇；
# 其中长文偏低，再补生成约 8 篇长文后约 49 篇，支撑 ~82 条样本的抽样面）
NOTE_COUNT_RANGE = (38, 52)
KB_DOC_COUNT = len(KNOWLEDGE_BASE_DOCS)


def build_skeleton_text() -> str:
    """把骨架渲染成可嵌进生成 prompt 的文本"""
    lines = ["【主题域与概念】"]
    for domain in DOMAINS:
        lines.append(f"· {domain['name']}（category={domain['category']}）")
        for concept in domain["concepts"]:
            lines.append(f"    - {concept}")

    lines.append("\n【跨域交叉（必须体现，同一个词要出现在两个不同域的笔记里）】")
    for trap in CROSS_DOMAIN_TRAPS:
        lines.append(f"· 「{trap['term']}」：一处指 {trap['meaning_a']}；另一处指 {trap['meaning_b']}")

    lines.append("\n【留白区——以下主题绝对不能出现，连提都不能提】")
    for item in BLANK_ZONE_TOPICS:
        lines.append(f"· {item['topic']}")

    return "\n".join(lines)
