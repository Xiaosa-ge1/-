"""托管式重排序客户端，支持两种协议：

| `RERANK_API_PROTOCOL` | 端点 | 请求体 | 响应 |
|---|---|---|---|
| `dashscope` | `dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank` | `{model, input:{query,documents}, parameters}` | `output.results[]` |
| `openai` | 任意 OpenAI 风格 `/v1/rerank`（硅基流动等） | `{model, query, documents, top_n}` | `results[]` |

当前默认走 `openai` 协议 + `Qwen/Qwen3-Reranker-8B`（硅基流动）。

为什么要有它
------------
本地 `bge-reranker-v2-m3` 是 568M 参数的 CrossEncoder：磁盘 2.2G，
加载后常驻约 2.3G，再加上 `import torch` 的运行时开销，一共吃掉约 2.6G 内存。

为什么换后端不用重标阈值
------------------------
重排分数在 `knowledge_search._rerank_items` 里**只用于排序**
（`sorted(key=scores[i])`），不做绝对阈值过滤；拒答用的是向量距离
`RELEVANCE_DISTANCE_CEILING`，与重排分数无关。
⇒ 不同模型给的分数量纲不同（本地是 logits，API 是 0~1），**只要相对顺序对就不影响结果**。

模型选型（2026-11-05 实测，同一组 query/文档：1 条相关 + 3 条无关）
```
Qwen/Qwen3-Reranker-8B    0.67598 / 0.00006 / 0.00001 / 0.00001   ← 当前默认
Qwen/Qwen3-Reranker-0.6B  0.99732 / 0.00102 / 0.00004 / 0.00001
qwen3.7-text-rerank       0.86140 / 0.06510 / 0.01560 / 0.00040   ← 阿里云 dashscope
BAAI/bge-reranker-v2-m3   0.71540 / 0.00130 / 0.00000 / 0.00000   ← 硅基流动
```
8B 的区分度最好：相关项与次相关项差 4 个数量级，无关项被压到 1e-5。
硬约束实测：7500 字长文档 200 OK；20 条候选一次调用 0.65s。

⚠️ 纯文本场景下 `query` 直接传**字符串**，不是 `{"image": ...}`
——后者是 `Qwen3-VL-Reranker` 的多模态入参格式。

对外契约
--------
只要求一个鸭子类型 `predict(pairs, batch_size) -> list[float]`，
签名与 `sentence_transformers.CrossEncoder.predict` 对齐，
上层 `_predict_rerank_scores` 不需要知道后端是谁。
"""
from __future__ import annotations

import os

import httpx
from dotenv import load_dotenv

from app.core.logger_handler import logger

# 与 reorder_service 一致：独立导入本模块时也能读到 .env
load_dotenv()

#: DashScope 原生重排端点（不是 OpenAI 兼容路径，不能用 `/compatible-mode/v1`）
DASHSCOPE_RERANK_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
)


def _resolve_protocol(protocol: str | None) -> str:
    value = (protocol or os.getenv("RERANK_API_PROTOCOL", "dashscope")).strip().lower()
    return value if value in ("dashscope", "openai") else "dashscope"


def _resolve_url(protocol: str) -> str:
    """显式 URL 优先；否则按协议给默认值。"""
    explicit = os.getenv("RERANK_API_URL", "").strip()
    if explicit:
        return explicit
    if protocol == "dashscope":
        return DASHSCOPE_RERANK_URL
    base = os.getenv("RERANK_API_BASE", "").strip() or "https://api.siliconflow.cn/v1"
    return f"{base.rstrip('/')}/rerank"


def _resolve_api_key(protocol: str) -> str:
    """按协议挑密钥，全部留空则返回空串（由调用方报错）。

    - `RERANK_API_KEY` 显式指定，优先
    - `dashscope` → 复用阿里云 key（embedding/vision 已经在用同一个）
    - `openai`  → 复用**同供应商**的那条 key：先 `CHAT_API_KEY`，再退回 `JUDGE_API_KEY`

    🔴 **2026-11-28 踩过的坑**：这里原本只退回 `JUDGE_API_KEY`，因为历史上裁判
    就挂在 SiliconFlow。后来 CHAT / JUDGE 两个角色对调（CHAT 去 SiliconFlow、
    JUDGE 去阿里云 maas），而 `RERANK_API_BASE` 仍指向 SiliconFlow ——
    于是重排拿着 maas 的 key 去请求硅基流动，**401 Token is invalid**。
    更麻烦的是它**静默降级**（`_rerank_items` 捕获后保持向量顺序），
    跑了 23 分钟的全量评测，报告里却写着「重排序：已加载」。
    所以顺序改成「CHAT 优先」——CHAT 与 RERANK 现在同供应商，语义才对得上。
    `.env` 里也已显式配 `RERANK_API_KEY`，双保险。
    """
    explicit = os.getenv("RERANK_API_KEY", "").strip()
    if explicit:
        return explicit
    if protocol == "dashscope":
        return (
            os.getenv("ALIYUN_ACCESS_KEY_SECRET", "").strip()
            or os.getenv("DASHSCOPE_API_KEY", "").strip()
        )
    return (
        os.getenv("CHAT_API_KEY", "").strip()
        or os.getenv("JUDGE_API_KEY", "").strip()
    )


class HostedReranker:
    """远端重排的轻量客户端。

    ⚠️ 不保留任何本地状态，也不 import torch —— 这正是它存在的意义。
    """

    def __init__(
        self,
        protocol: str | None = None,
        url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 20.0,
    ):
        self.protocol = _resolve_protocol(protocol)
        self.url = url or _resolve_url(self.protocol)
        self.api_key = api_key or _resolve_api_key(self.protocol)
        default_model = (
            "qwen3.7-text-rerank" if self.protocol == "dashscope" else "Qwen/Qwen3-Reranker-8B"
        )
        self.model = model or os.getenv("RERANK_API_MODEL", "").strip() or default_model
        self.timeout = timeout

        # 显式声明：上层用 `getattr(model, "tokenizer", None)` 探测，
        # 拿不到就降级为字符估算（证据扩容默认关，当前无影响）
        self.tokenizer = None

        if not self.api_key:
            raise RuntimeError(
                "重排 API 缺少密钥：请配置 RERANK_API_KEY，"
                "或确保 ALIYUN_ACCESS_KEY_SECRET（dashscope）/ JUDGE_API_KEY（openai）已配置"
            )

    def _build_payload(self, query: str, documents: list[str]) -> dict:
        if self.protocol == "dashscope":
            return {
                "model": self.model,
                "input": {"query": query, "documents": documents},
                # top_n 必须等于文档数：小于它只会返回前 N 个，
                # 剩下的分数留在 0.0，排序会被悄悄打乱
                "parameters": {"return_documents": False, "top_n": len(documents)},
            }
        return {
            "model": self.model,
            "query": query,
            "documents": documents,
            "top_n": len(documents),
            "return_documents": False,
        }

    def _extract_results(self, body: dict) -> list:
        if self.protocol == "dashscope":
            return ((body.get("output") or {}).get("results")) or []
        return body.get("results") or []

    def predict(self, pairs: list[tuple[str, str]], batch_size: int = 1) -> list[float]:
        """对 (query, document) 打分，返回与 `pairs` **等长同序**的分数。

        失败直接抛异常 —— 由 `knowledge_search._rerank_items` 捕获后
        降级为向量顺序。**绝不返回半截结果**，那会让排序静默错乱。
        """
        if not pairs:
            return []

        # 正常情况只有一个 query（一个查询对 N 个候选）；
        # 分组是为了兼容混批，否则只能取第一个 query 去打分，其余全错。
        groups: dict[str, list[tuple[int, str]]] = {}
        for index, (query, document) in enumerate(pairs):
            groups.setdefault(query, []).append((index, document))

        scores = [0.0] * len(pairs)

        with httpx.Client(timeout=self.timeout) as client:
            for query, items in groups.items():
                payload = self._build_payload(query, [doc for _, doc in items])
                response = client.post(
                    self.url,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                if response.status_code != 200:
                    # 带上响应体前 200 字：DashScope 的 400 会明确说是 token 超限还是模型不存在
                    raise RuntimeError(
                        f"重排接口 {response.status_code}: {response.text[:200]}"
                    )

                results = self._extract_results(response.json())
                if not isinstance(results, list) or len(results) != len(items):
                    raise RuntimeError(
                        f"重排接口返回条数异常：期望 {len(items)}，实际 "
                        f"{len(results) if isinstance(results, list) else type(results).__name__}"
                    )

                for item in results:
                    local_index = items[int(item["index"])][0]
                    scores[local_index] = float(item["relevance_score"])

        logger.debug(
            f"【重排 API】{len(pairs)} 对，协议={self.protocol}，模型={self.model}，"
            f"分数区间 [{min(scores):.4f}, {max(scores):.4f}]"
        )
        return scores

