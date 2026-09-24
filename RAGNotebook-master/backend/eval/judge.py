"""
Layer 2 裁判：判断引用是否真的被来源支撑

自动指标只能抓「编号越界」这种硬幻觉，抓不到**软幻觉**：
编号合法、但来源内容根本不支持那句话。这类只能靠裁判判断。

⚠️ 职责边界（实测踩过的坑）：
裁判只判「回答里真的出现、且编号在范围内」的引用是否被支撑。
「编造编号」是确定性可判的（编号 > 来源数即越界），**绝不能交给 LLM**——
实测中裁判会把「资料里没被引用的编号」误报成 fabricated，
某轮 30 条样本里刷出 30 条虚假「编造编号」，把引用支持率从 79% 压到 47%。
所以 fabricated 由 metrics.find_out_of_range_citations 独立计算。

裁判用与生产相同的模型（qwen3-max）。已知局限：同一模型既当运动员又当裁判，
会偏宽容；所以本层结果是「上界估计」，报告中必须如实说明。
"""

import json
import re

JUDGE_JSON_PATTERN = re.compile(r"\{.*\}", re.DOTALL)

# 单条来源送入裁判的正文上限，避免超长 prompt 拖慢判定
SOURCE_MAX_LENGTH = 600


def build_judge_prompt(query: str, answer: str, sources: list[dict], judgeable: list[int]) -> str:
    """
    构造裁判 prompt

    :param judgeable: 待判定的引用编号（回答里实际出现且在范围内），
                      裁判只被允许对这批编号表态
    """
    source_block = "\n".join(
        f"[{i}] ({item.get('source_type')}) {item.get('title')}\n{item.get('snippet', '')[:SOURCE_MAX_LENGTH]}"
        for i, item in enumerate(sources, 1)
    )
    targets = "、".join(f"[{i}]" for i in judgeable)
    return f"""你是严格的引用审核员。下面是一段回答，以及它引用的资料。
回答里出现的引用编号只有：{targets}
请只针对这些编号逐条判断：标注 [n] 的结论，是否真的能从第 n 条资料里找到依据？

判定标准：
- 资料里明确写了 → 算 supported
- 资料只沾边、但结论明显超出资料范围 → 算 unsupported（这是过度引用）
- 资料里完全没有这个意思 → 算 unsupported

【用户问题】
{query}

【回答】
{answer}

【资料】
{source_block if source_block else "（本次回答没有任何可用资料）"}

请只输出 JSON，不要任何其他文字：
{{"supported": [被正确支撑的编号], "unsupported": [编号合法但资料不支撑的编号]}}"""


def parse_judge_result(text: str) -> dict | None:
    """
    解析裁判输出

    模型常把 JSON 包在 ```json 里或加解释文字，所以用最大的 {...} 块兜底提取。
    解析失败返回 None，由调用方标记为「未判定」，绝不默认成通过。

    只认 supported / unsupported 两个字段；模型即使多吐一个 fabricated 也忽略
    （该口径已改由确定性函数负责，见模块文档）。

    :param text: 裁判原始输出
    :return: {"supported", "unsupported"}；解析失败返回 None
    """
    if not text:
        return None

    match = JUDGE_JSON_PATTERN.search(text)
    if not match:
        return None

    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None

    if not isinstance(data, dict):
        return None

    return {
        key: sorted(int(x) for x in data.get(key) or [] if isinstance(x, (int, str)) and str(x).isdigit())
        for key in ("supported", "unsupported")
    }


def align_judgement(result: dict, judgeable: list[int]) -> dict:
    """
    把裁判输出对齐到待判定集合，防止 LLM 虚增或遗漏引用

    裁判可能报出没让它判的编号（虚增，会把分母做大、指标好看），
    也可能漏判某个编号。为了让指标可复算：
    - 超出 judgeable 的编号一律丢弃
    - 同时出现在两个列表里的编号按 supported 处理（避免重复计入分母）
    - 漏判的编号归入 unsupported（未被证明支撑就算不支持，宁可严不可松）

    :param result: parse_judge_result 的产物
    :param judgeable: 允许出现的编号集合
    :return: {"supported", "unsupported"}，两者是 judgeable 的一个划分
    """
    allowed = set(judgeable)
    supported = sorted({i for i in result.get("supported") or [] if i in allowed})
    unsupported = {i for i in result.get("unsupported") or [] if i in allowed}
    unsupported -= set(supported)
    mentioned = set(supported) | unsupported
    unsupported |= {i for i in judgeable if i not in mentioned}
    return {"supported": supported, "unsupported": sorted(unsupported)}


async def judge_citations(
    model, query: str, answer: str, sources: list[dict], judgeable: list[int]
) -> dict | None:
    """
    让裁判判定一条回答的引用质量

    :param judgeable: 待判定的引用编号（见 align_judgement）
    :return: {"supported", "unsupported"}；调用或解析失败返回 None
    """
    from app.core.logger_handler import logger

    if not judgeable:
        # 没有可判定的引用，无需调模型——省一次调用，也避免模型凭空编造判定
        return {"supported": [], "unsupported": []}

    try:
        response = await model.ainvoke(build_judge_prompt(query, answer, sources, judgeable))
        text = response.content if hasattr(response, "content") else str(response)
        result = parse_judge_result(text)
        if result is None:
            logger.warning(f"【裁判】解析失败，原始输出: {text[:200]}")
            return None
        return align_judgement(result, judgeable)
    except Exception as e:
        logger.error(f"【裁判】调用失败: {e}")
        return None


def summarize_judgement(judgements: list[dict | None]) -> dict:
    """
    汇总裁判结果

    未判定（None）的样本被排除在分母外——把它算成「通过」会虚高指标，
    算成「失败」又会冤枉系统。

    分母只含「范围内且被实际引用」的编号，与自动判定的越界引用互不重叠。

    :param judgements: 每条样本的裁判结果（可为 None）
    :return: 指标字典
    """
    valid = [j for j in judgements if j]
    supported = sum(len(j.get("supported") or []) for j in valid)
    unsupported = sum(len(j.get("unsupported") or []) for j in valid)
    total_citations = supported + unsupported

    return {
        "judged_records": len(valid),
        "unjudged_records": len(judgements) - len(valid),
        "total_citations": total_citations,
        "supported_citations": supported,
        "unsupported_citations": unsupported,
        # 引用支持率：带引用的结论里，真被资料支撑的比例
        "citation_support_rate": supported / total_citations if total_citations else 0.0,
    }
