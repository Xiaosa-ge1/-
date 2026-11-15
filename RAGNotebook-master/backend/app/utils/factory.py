import os
from abc import ABC, abstractmethod

from dotenv import load_dotenv
from langchain_community.chat_models.tongyi import ChatTongyi
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_ollama import ChatOllama, OllamaEmbeddings

from app.core.logger_handler import logger

# 加载环境变量
load_dotenv()


class DashScopeEmbeddingsWrapper(Embeddings):
    """阿里云DashScope嵌入模型封装"""

    def __init__(self, model_name: str = "qwen3-embedding", api_key: str = None):
        try:
            import dashscope
            self.dashscope = dashscope
            self.dashscope.api_key = api_key or os.getenv("ALIYUN_ACCESS_KEY_SECRET")
            self.model_name = model_name
        except ImportError:
            raise ImportError("需要安装 dashscope 库: pip install dashscope")

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """批量嵌入文档 — 按 batch_size 分组合并 API 调用"""
        if not texts:
            return []
        batch_size = 10
        results = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            resp = self.dashscope.TextEmbedding.call(
                model=self.model_name,
                input=batch if len(batch) > 1 else batch[0],
            )
            if resp.status_code == 200:
                results.extend([emb['embedding'] for emb in resp.output['embeddings']])
            else:
                logger.error(f"阿里云嵌入调用失败: {resp.message}")
                raise RuntimeError(f"嵌入调用失败: {resp.message}")
        return results

    def embed_query(self, text: str) -> list[float]:
        """嵌入单个查询"""
        resp = self.dashscope.TextEmbedding.call(
            model=self.model_name,
            input=text
        )
        if resp.status_code == 200:
            return resp.output['embeddings'][0]['embedding']
        else:
            logger.error(f"阿里云嵌入调用失败: {resp.message}")
            return []


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型环境变量，兼容 true/1/yes/on（大小写不敏感）"""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float | None) -> float | None:
    """读取浮点型环境变量；缺省或非法时返回 `default`"""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning(f"[factory] {name}={raw!r} 不是合法数字，回落到默认 {default}")
        return default


def _env_int(name: str, default: int | None) -> int | None:
    """读取整型环境变量；缺省或非法时返回 `default`"""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning(f"[factory] {name}={raw!r} 不是合法整数，回落到默认 {default}")
        return default


def _default_sampling(prefix: str) -> tuple[float | None, float | None, int | None]:
    """
    按**链路性质**给采样参数默认值（2026-10-21）。

    为什么不设一个全局值：不同链路的任务性质不同，
    用同一个温度会同时伤害两边 ——
    · 裁判做**分类判定**（「这条要点答到了没有」），判错就是判错 ⇒ 想要确定性；
    · Agent 回答用户是**生成任务**，温度太低会变得呆板、失去自然措辞。

    | prefix | 性质 | temperature | top_p | seed |
    |---|---|---|---|---|
    | `JUDGE` | 分类判定（引用/要点/幻觉） | **0.0** | 0.7 | 42 |
    | `CHAT` | 生成（Agent 回答用户） | **0.3** | 0.9 | 42 |
    | 其它前缀 | 视用途，倾向确定性 | 0.0 | 0.7 | 42 |

    ⚠️ **seed 未必被所有网关尊重** —— 部分实现忽略 seed。
    所以温度是主要手段，seed 只是「多一层保险」。
    ⚠️ `temperature=0` 也不保证逐字节确定（浮点、批处理、服务端负载都可能影响），
    它只是把分布压成 greedy，**显著**降低方差而非消除。
    实测是否真的收敛，要跑方差测试验证 —— 不能假设。

    :param prefix: 环境变量前缀（CHAT / JUDGE / …）
    :return: (temperature, top_p, seed)
    """
    # 裁判链路：分类判定，必须确定性
    if prefix.upper() == "JUDGE":
        return 0.0, 0.7, 42
    # 业务链路：保留一点自然措辞的表达空间
    if prefix.upper() == "CHAT":
        return 0.3, 0.9, 42
    # 其它（评测内部的结构化辅助等）：倾向确定性
    return 0.0, 0.7, 42


def build_openai_compat_chat_model(
    prefix: str = "CHAT",
    *,
    model_name: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    streaming: bool = True,
    top_p: float | None = None,
    max_tokens: int | None = None,
    json_mode: bool = False,
    thinking: bool | None = None,
    send_thinking: bool = True,
    send_sampling: bool = True,
) -> BaseChatModel:
    """
    构造「OpenAI 兼容协议」的聊天模型（新网关 maas.qianwenaiapi.com）。

    :param base_url: 覆盖 `{prefix}_BASE_URL`。用户自定义网关时走这里，
        **不写进程级环境变量** —— 否则一次切换会影响所有并发请求与评测链路。
    :param api_key: 覆盖 `{prefix}_API_KEY`，同上。
    :param send_thinking: 是否把 `enable_thinking` 放进 extra_body。
        这是通义网关的私有字段，部分第三方网关会当作非法参数直接 400，
        所以自定义配置默认不发。
    :param send_sampling: 是否发 temperature / top_p / seed。
        推理类模型（o1 系）拒绝 temperature != 1，此时要能整体关掉。

    与 ChatTongyi 分支的关键差异：
    - 走标准 OpenAI 协议，**不需要** `_NormalizedTongyi` 那个修流式 tool_calls 的补丁；
    - 该网关模型**默认开启思考**，用 extra_body={"enable_thinking": ...} 控制。
      实测思考内容不会混进 content，无需额外剔除。

    🔴 **temperature 必须显式设置**（2026-10-21 实测发现）：
    此前本函数**只传 `top_p`、不传 `temperature`**，而 `ChatOpenAI` 两者的默认值
    都是 `None` ⇒ **请求里根本没有 temperature 字段** ⇒ 网关按默认（≈1.0）处理。

    **只设 `top_p` 不构成约束**：`top_p` 是「累计概率到 0.7 就截断」，
    在 temperature=1.0 下候选集仍含大量长尾 token —— 限了「取前几个」，
    没限「分布多陡」。

    这就是评测方差的主因（实测）：
    · 同一 prompt 连跑两次，Layer 4 判定差 **8.33pt**（3/11 样本不一致）
    · Agent 改写 query，**45.5%** 的样本两次不同
      （极端例 q_037 仅分词差一个空格，标准来源就从第 4 名掉出 top5）
    裁判链路（`JUDGE_*`）走同一工厂，同样中招 ——
    而裁判做的是**分类判定**，用 1.0 温度判「要点有没有答到」纯属浪费确定性。

    ⇒ 按链路性质区分（见 `_default_sampling`），并支持环境变量覆盖。

    入参去向（按 langchain-openai 官方约定）：
    - enable_thinking 是厂商自定义参数 → 走 extra_body
    - response_format 是标准 OpenAI 参数 → 走 model_kwargs（会平铺进请求体）

    :param prefix: 环境变量前缀。CHAT_* = 业务/被测 Agent；JUDGE_* = 评测裁判
    :param model_name: 覆盖模型名（不传则读 {prefix}_MODEL）
    :param top_p: **缺省为 None ⇒ 走 `_default_sampling` 里该链路的默认值**。
        之前这里硬编码 0.7，导致 CHAT 链路传不传都是 0.7，
        使 `_default_sampling` 给 CHAT 设的 0.9 永远不生效 —— 已修。
    :param max_tokens: 输出上限。裁判必须给足——实测思考占 84% token，
                       给小了会截断成空返回，样本被误记「未判定」，分母悄悄缩水
    :param json_mode: 要求输出 JSON 对象（裁判用，省掉解析兜底）
    :param thinking: 覆盖 `{prefix}_ENABLE_THINKING`。
        **None（默认）表示沿用环境变量**，行为与改造前完全一致；
        传 False 只对本次构造的模型生效，不改全局配置。
        用途：语音链路按请求关思考（2026-11-09，`voice=true` 时传 False）。
        ⚠️ 只有本函数（OPENAI_COMPAT）支持，ALIYUN / OLLAMA 分支会忽略该参数。
    """
    from langchain_openai import ChatOpenAI

    resolved_base_url = base_url or os.getenv(f"{prefix}_BASE_URL")
    resolved_api_key = api_key or os.getenv(f"{prefix}_API_KEY")
    resolved_model = model_name or os.getenv(f"{prefix}_MODEL")

    missing = [
        key
        for key, value in (
            (f"{prefix}_BASE_URL", resolved_base_url),
            (f"{prefix}_API_KEY", resolved_api_key),
            (f"{prefix}_MODEL", resolved_model),
        )
        if not value
    ]
    if missing:
        raise ValueError(f"OpenAI 兼容模型配置缺失: {', '.join(missing)}")

    # 显式入参优先，None 才回落到环境变量（保持既有行为不变）
    thinking = _env_bool(f"{prefix}_ENABLE_THINKING", True) if thinking is None else thinking

    # 🔴 采样参数：**必须有默认值**（按 prefix 区分职责），环境变量可覆盖
    default_temperature, default_top_p, default_seed = _default_sampling(prefix)
    temperature = _env_float(f"{prefix}_TEMPERATURE", default_temperature)
    resolved_top_p = _env_float(f"{prefix}_TOP_P", default_top_p if top_p is None else top_p)
    seed = _env_int(f"{prefix}_SEED", default_seed)

    kwargs: dict = {
        "model": resolved_model,
        "api_key": resolved_api_key,
        "base_url": resolved_base_url,
        "streaming": streaming,
    }
    if send_thinking:
        kwargs["extra_body"] = {"enable_thinking": thinking}
    if send_sampling:
        if temperature is not None:
            kwargs["temperature"] = temperature
        if resolved_top_p is not None:
            kwargs["top_p"] = resolved_top_p
        if seed is not None:
            kwargs["seed"] = seed
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    if json_mode:
        kwargs["model_kwargs"] = {"response_format": {"type": "json_object"}}

    # base_url 打日志：换模型时第一件事就是确认请求打到哪儿了
    logger.info(
        f"📦 ChatModel 使用 OpenAI 兼容网关: {resolved_model} @ {resolved_base_url} "
        f"(thinking={thinking if send_thinking else 'off'}, json_mode={json_mode}, "
        f"sampling={'on' if send_sampling else 'off'})"
    )
    return ChatOpenAI(**kwargs)


class BaseModelFactory(ABC):
    """基础模型工厂"""

    @abstractmethod
    def generator(self) -> Embeddings | BaseChatModel | None:
        """生成模型"""
        pass


class ChatModelFactory(BaseModelFactory):
    """聊天模型工厂 - 支持阿里云百炼和Ollama"""

    def generator(self) -> Embeddings | BaseChatModel | None:
        """根据LLM_TYPE生成对应的聊天模型"""
        llm_type = os.getenv("LLM_TYPE", "ALIYUN").upper()

        if llm_type == "OLLAMA":
            model_name = os.getenv("OLLAMA_MODEL_NAME", os.getenv("OLLAMA_CHAT_MODEL_NAME", "qwen3:7b"))
            base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

            logger.info(f"📦 ChatModel 使用Ollama模型: {model_name}, 地址: {base_url}")

            return ChatOllama(
                model=model_name,
                base_url=base_url,
                streaming=True,
                top_p=0.7,
            )

        elif llm_type == "ALIYUN":
            model_name = os.getenv("ALIYUN_MODEL_NAME", os.getenv("CHAT_MODEL_NAME", "qwen3-max"))
            api_key = os.getenv("ALIYUN_ACCESS_KEY_SECRET")
            base_url = os.getenv("ALIYUN_BASE_URL")

            logger.info(f"📦 ChatModel 使用阿里云百炼模型: {model_name}")

            return ChatTongyi(
                model=model_name,
                api_key=api_key,
                base_url=base_url,
                streaming=True,
                top_p=0.7,
            )

        elif llm_type == "OPENAI_COMPAT":
            # 新网关（OpenAI 兼容协议）。不套 _NormalizedTongyi —— 那是修 ChatTongyi 的。
            # 不传 top_p → 走 `_default_sampling('CHAT')` 的按链路默认值
            return build_openai_compat_chat_model("CHAT", streaming=True)

        else:
            raise ValueError(
                f"不支持的LLM_TYPE: {llm_type}，可选值: ALIYUN, OLLAMA, OPENAI_COMPAT"
            )


class EmbedModelFactory(BaseModelFactory):
    """嵌入模型工厂 - 支持Ollama和阿里云百炼"""
    def generator(self) -> Embeddings | BaseChatModel | None:
        """根据EMBED_MODEL_TYPE生成对应的嵌入模型"""
        embed_type = os.getenv("EMBED_MODEL_TYPE", "OLLAMA").upper()

        if embed_type == "OLLAMA":
            model_name = os.getenv("TEXT_EMBEDDING_MODEL_NAME", "qwen3-embedding:0.6b")
            base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

            logger.info(f"📦 EmbedModel 使用Ollama嵌入模型: {model_name}, 地址: {base_url}")

            return OllamaEmbeddings(
                model=model_name,
                base_url=base_url
            )

        elif embed_type == "ALIYUN":
            model_name = os.getenv("ALIYUN_EMBED_MODEL_NAME", "qwen3-embedding")
            api_key = os.getenv("ALIYUN_ACCESS_KEY_SECRET")

            logger.info(f"📦 EmbedModel 使用阿里云嵌入模型: {model_name}")

            return DashScopeEmbeddingsWrapper(
                model_name=model_name,
                api_key=api_key
            )

        else:
            raise ValueError(f"不支持的EMBED_MODEL_TYPE: {embed_type}，可选值: OLLAMA, ALIYUN")


class VisionModelFactory(BaseModelFactory):
    """
    视觉模型工厂 - 支持阿里云百炼和Ollama多模态模型。
    用于 PDF 多模态加载场景：将 PDF 页面渲染为图片，然后调用视觉模型进行图片理解，
    提取纯文本提取难以获取的图表、表格、流程图等视觉信息。

    之所以单独为一个视觉模型工厂而不是复用 ChatModelFactory，是因为：
    1. ChatModel 使用 streaming=True（流式输出），而视觉模型只能用 streaming=False
       （图片理解不适合流式）
    2. 视觉模型可能有独立的模型配置（如 VISION_OLLAMA_MODEL_NAME 区分于 OLLAMA_MODEL_NAME）
    3. 部分用户可能希望视觉模型使用更大的参数量或专门的多模态模型（如 qwen-vl 系列）
    """

    def generator(self) -> BaseChatModel | None:
        """根据VISION_MODEL_TYPE生成对应的视觉模型"""
        # 未设置 VISION_MODEL_TYPE 时，默认跟随 LLM_TYPE（保持向后兼容）
        vision_type = os.getenv("VISION_MODEL_TYPE", "").upper() or os.getenv("LLM_TYPE", "ALIYUN").upper()

        if vision_type == "OLLAMA":
            model_name = os.getenv("VISION_OLLAMA_MODEL_NAME") or os.getenv("OLLAMA_MODEL_NAME") or "qwen-vl:7b"
            base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

            logger.info(f"🎨 VisionModel 使用Ollama多模态模型: {model_name}, 地址: {base_url}")

            return ChatOllama(
                model=model_name,
                base_url=base_url,
                # 视觉模型禁用 streaming，因为图片理解需要在完整的上下文上做推理
                streaming=False,
                top_p=0.7,
            )

        elif vision_type == "ALIYUN":
            model_name = os.getenv("VISION_CHAT_MODEL_NAME") or os.getenv("CHAT_MODEL_NAME") or "qwen3-max"
            api_key = os.getenv("ALIYUN_ACCESS_KEY_SECRET")
            base_url = os.getenv("ALIYUN_BASE_URL")

            logger.info(f"🎨 VisionModel 使用阿里云百炼多模态模型: {model_name}")

            return ChatTongyi(
                model=model_name,
                api_key=api_key,
                base_url=base_url,
                streaming=False,
                top_p=0.7,
            )

        else:
            raise ValueError(f"不支持的VISION_MODEL_TYPE: {vision_type}，可选值: ALIYUN, OLLAMA")


class RerankerModelFactory(BaseModelFactory):
    """重排序模型工厂 - 已废弃，使用CrossEncoder模型"""
    def generator(self) -> Embeddings | BaseChatModel | None:
        """生成模型"""
        return None


chat_model = None
embed_model = None
reranker_model = None
vision_model = None
