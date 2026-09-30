"""中文友好的 BM25 分词器（字符 2-gram）。

**为什么需要它**
LangChain 的 `BM25Retriever` 默认 `preprocess_func` 是
`langchain_community.retrievers.bm25.default_preprocessing_func`，而它等于
`text.split()`（**按空格切**）。中文没有空格，实测整句话只会切出 **1 个 token**：

    '缓存没清，脑子也满'              -> ['缓存没清，脑子也满']
    '扫拖一体机器人的水箱容量怎么选'   -> ['扫拖一体机器人的水箱容量怎么选']

结果 BM25 只能匹配「完全相同的整句」，对中文检索几乎无效 ——
**等于一个摆设**。（原项目长文链路的 BM25 一直如此，只是那条链路无人走，
问题没被暴露；搬运到 Agent 链路前必须先修，否则只是换个地方摆。）

**为什么选 2-gram**
零新依赖（不需要 jieba），是中文检索的常用做法，对 BM25 的 TF/IDF 统计足够有效。
若日后要换 jieba，只需替换本函数并在调用处传入。
"""

import re

# 连续中文（基本区 + 扩展 A 区）｜连续 ASCII 字母/数字/下划线
_CHUNK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+|[A-Za-z0-9_]+")

# 判断某个 chunk 是不是中文块
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


def tokenize_zh(text: str | None) -> list[str]:
    """把文本切成 BM25 可用的 token 序列。

    规则：

    - 连续中文 → 字符 2-gram；单字则保留单字
    - 连续 ASCII 字母/数字/下划线 → 整词（转小写）
    - 标点、空白 → 丢弃（并**切断**中文块，不产生跨标点的 bigram）

    :param text: 待切分文本
    :return: token 列表；空输入返回空列表
    """
    if not text:
        return []

    tokens: list[str] = []
    for chunk in _CHUNK_RE.findall(text):
        if _CJK_RE.match(chunk):
            if len(chunk) == 1:
                tokens.append(chunk)
            else:
                tokens.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            tokens.append(chunk.lower())
    return tokens
