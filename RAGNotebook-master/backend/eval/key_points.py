"""
Layer 4 要点集：从语料原文离线提炼「可被提问的要点」

对应 `docs/notes/eval-plan.md` §二 Layer 4 的定义 —— 答案正确性 = 回答覆盖了
标准来源里的几个要点。检索对了不代表答对了：Agent 可能召回了金标却只复述了
标题里那一句（q_046 就是这种「召回到但答不出」的极端例子）。

⚠️ **三条决定分数可信度的口径设计**（都是踩过才知道的）：

1. **要点必须来自原文，不能来自模型「觉得这篇该考什么」。**
   裁判若凭标题臆想要点，就能把任何回答都判成「漏了要点」——
   那样 Layer 4 测的是裁判的想象力，不是Agent 的能力。

2. **要点要「可判定」而非「可���想」。**
   提炼时强制要求每条要点能在原文里指认出处（`evidence` 字段），
   并在入库前用**字面包含**校验：原文里找不到该要点的，判为不合格直接丢弃。
   这一步是纯本地校验、零API 成本，能挡掉绝大多数幻觉要点。

3. **simple 类样本绝不进分母。**
   定位型问题（「我那篇笔记在哪」）的正确答案是**位置**而不是内容，
   拿要点去卡必然0 分，是假阴性。分池见 `metrics.summary_layer4`。
"""

import asyncio
import json
import os
import re
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
CORPUS_JSON = EVAL_DIR / "corpus.json"
KEY_POINTS_JSON = EVAL_DIR / "key_points.json"

# 提炼要点时送给裁判的原文上限（字符）。
# 实测语料最长约 2000 字，3000足够覆盖，且不会把 prompt 撑爆。
EXTRACT_MAX_LENGTH = 3000

# 每篇要点数量区间。少于 MIN 会被 `validate_key_points` 拒绝（提炼失败或原文太薄），
# 多于 MAX 的按 MAX 截断 —— 要点越多，覆盖率的分数步进越细、区分度越差。
MIN_KEY_POINTS = 3
MAX_KEY_POINTS = 5

EXTRACT_JSON_PATTERN = r"\{.*\}"
KEY_POINTS_EXTRACT_ENV = "KEY_POINTS_EXTRACT_TIMEOUT_SECONDS"
EXTRACT_TIMEOUT = float(os.getenv(KEY_POINTS_EXTRACT_ENV) or 180)


def load_corpus() -> dict[str, dict]:
    """
    读语料，返回 `{title: {"content", "category", "source"}}`

    notes 与 kb_docs 合并成一张按标题索引的表 —— Layer 4 只关心「这篇原文写了什么」，
    不关心它来自笔记还是知识库（那是 Layer 2 的事）。
    """
    raw = json.loads(CORPUS_JSON.read_text(encoding="utf-8"))
    table: dict[str, dict] = {}
    for doc in raw.get("notes") or []:
        table[doc["title"]] = {**doc, "source": "note"}
    for doc in raw.get("kb_docs") or []:
        table[doc["title"]] = {**doc, "source": "kb"}
    return table


def build_extract_prompt(title: str, content: str) -> str:
    """构造要点提炼 prompt"""
    return f"""你在为一份资料建立「考点清单」。稍后会有人就这份资料提问，
你需要判断他的回答有没有答到点子上。

请从下面这份资料里提炼 **3 到 5 条关键要点**，用于后续判定回答是否完整。

提炼标准：
- 每条要点必须是**资料里真实写了的**具体信息（结论、数据、步骤、结论性判断）
- 要点是**可判定的陈述句**，不是「讲了什么」的标题式短语
  ✅「订单超时的根因是下游库存服务在促销期间响应变慢」
  ❌「关于订单超时的问题」「订单超时部分」
- **不要提提炼问题、不要提问、不要输出任何解释**
- 每条要点必须能在原文里找到对应的原句，把那段原句放进 evidence

【资料标题】{title}

【资料正文】
{content[:EXTRACT_MAX_LENGTH]}

请只输出 JSON，不要任何其他文字：
{{"key_points": [{{"point": "要点陈述", "evidence": "原文里对应的原句"}}]}}"""


def _evidence_in_content(evidence: str, content: str) -> bool:
    """
    判断 evidence 是否出自原文（归一化 + 逐句命中）

    🔴 **三次误杀 + 一次漏洞都是这轮实测踩出来的**：

    1. **必须归一化，不能用裸 `in`**：模型引用Markdown 标题行时会带 `###`，
       原文里可能是 `####`；还会把「」写成""、句末补句号。
       → 只抹掉**排版差异**（空白、Markdown 标记、引号样式），不动实义字符。
    2. **必须容忍拼接**：模型习惯把多段原句用 `……` 掐接、或抹掉列表 `- ` 前缀
       后连续拼接（《Postmortem 模板》§9 五条误区就是这么来的）——
       **每句都出自原文、整串却不是子串**。首版没处理，16 篇里误杀 9 篇。
    3. 🔴 **不能让两种策略互相兜底**：曾按「省略号分段全命中」与
       「句号切分过半命中」两条策略各判一次、用任一通过即放行——
       结果**编造内容能借另一条策略通过**（省略号里的假句被句号策略捞回来，
       反之亦然），真幻觉就这么漏进来了。现在改成**先切分、再统一要求每句命中**。

    :param evidence: 裁判给的原文片段
    :param content: 原文
    :return: 是否出自原文
    """
    def norm(text: str) -> str:
        text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
        text = re.sub(r"[*_~`>#]", "", text)
        text = re.sub(r"[「」『』“”‘’]", "", text)
        text = re.sub(r"\s+", "", text)
        return text.strip()

    body = norm(content)
    needle = norm(evidence)
    if not needle:
        return False
    if needle in body:
        return True

    # 统一切分：省略号**与**句号都当切点，得到「句」列表
    units = re.split(r"[…]+|\.{3,}|[。！？；]", evidence)
    units = [norm(u) for u in units]
    units = [u for u in units if len(u) >= 6]

    # ⚠️ 少于 6 字的片段一律不参与判定：像「是」「对」「不能」这种到处都有，
    # 拿它们做匹配等于没校验。而短片段又无法证伪，所以直接忽略。
    if not units:
        return False

    # **每句都必须命中**。这是唯一一条规则，两种拼接形态共用 ——
    # 也就没有「互相兜底」可钻了。
    return all(unit in body for unit in units)


def validate_key_points(candidate: dict, content: str) -> tuple[bool, str]:
    """
    校验提炼结果（**纯本地、零API 成本**）

    三道闸门：
    1. 条数在 [3, 5] 区间
    2. 每条都有非空 point 与 evidence
    3. **evidence 必须能在原文里找到**（归一化后）—— 挡住幻觉要点最有效

    ⚠️ 第 3 条用子串匹配而非语义相似：宁可漏掉那些「同义改写后仍算覆盖」的要点，
    也不能收进来「原文根本没这句」的点 —— 前者只是判严一点（分数偏低），
    后者会让整层指标失去意义。

    :param candidate: 裁判返回的单篇结果
    :param content: 原文
    :return: (是否合格, 原因)
    """
    points = candidate.get("key_points")
    if not isinstance(points, list) or not points:
        return False, "缺少 key_points 列表"

    # ⚠️ **只拒过少，不拒过多**：要点超上限时截断到 MAX（见 extract_one）——
    # 整篇丢弃太浪费，《周末综合记录》那种「骑行+收纳+预算+睡眠+订单履约」
    # 的杂记天然就多，硬卡上限等于让这类样本永远进不了 Layer 4。
    # 少于 MIN 才说明提炼失败或原文太薄，必须拒。
    if len(points) < MIN_KEY_POINTS:
        return False, f"要点数 {len(points)} 少于下限 {MIN_KEY_POINTS}"

    for i, item in enumerate(points, 1):
        if not isinstance(item, dict):
            return False, f"第 {i} 条不是字典"
        point = (item.get("point") or "").strip()
        evidence = (item.get("evidence") or "").strip()
        if not point:
            return False, f"第 {i} 条要点为空"
        if not evidence:
            return False, f"第 {i} 条缺少 evidence"
        if not _evidence_in_content(evidence, content):
            return False, f"第 {i} 条的 evidence 在原文里找不到（幻觉要点）"

    return True, "ok"


def parse_extract_result(text: str) -> list[dict] | None:
    """解析裁判输出；失败返回 None（由调用方计入失败，不默认通过）"""
    if not text:
        return None
    match = re.search(EXTRACT_JSON_PATTERN, text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    points = data.get("key_points")
    return points if isinstance(points, list) else None


async def extract_one(model, title: str, content: str) -> dict:
    """提炼单篇要点，**校验不合格时返回 ok=False 而不是抛错**"""
    from app.core.logger_handler import logger

    try:
        prompt = build_extract_prompt(title, content)
        response = await asyncio.wait_for(
            model.ainvoke(prompt), timeout=EXTRACT_TIMEOUT
        )
        text = response.content if hasattr(response, "content") else str(response)
        points = parse_extract_result(text)
    except TimeoutError:
        logger.error(f"【要点提炼】超时（>{EXTRACT_TIMEOUT:.0f}s）: {title}")
        return {"title": title, "ok": False, "reason": "timeout", "key_points": []}
    except Exception as e:
        logger.error(f"【要点提炼】调用失败 {title}: {e}")
        return {"title": title, "ok": False, "reason": f"call_failed: {e}", "key_points": []}

    if points is None:
        return {"title": title, "ok": False, "reason": "parse_failed", "key_points": []}

    ok, reason = validate_key_points({"key_points": points}, content)
    if not ok:
        return {"title": title, "ok": False, "reason": reason, "key_points": points}

    kept = points[:MAX_KEY_POINTS]
    return {
        "title": title,
        "ok": True,
        "truncated": len(points) > MAX_KEY_POINTS,
        "key_points": [
            {"point": (p.get("point") or "").strip(),
             "evidence": (p.get("evidence") or "").strip()}
            for p in kept
        ],
    }


async def build_key_points(titles: list[str]) -> dict:
    """对指定标题批量提炼要点（并发受控，避免打爆第三方网关）"""
    from eval.judge import build_judge_model

    corpus = load_corpus()
    model = build_judge_model()

    semaphore = asyncio.Semaphore(3)

    async def worker(title: str) -> dict:
        async with semaphore:
            doc = corpus.get(title)
            if not doc:
                return {"title": title, "ok": False, "reason": "语料里没有这篇", "key_points": []}
            result = await extract_one(model, title, doc["content"])
            result["source"] = doc["source"]
            result["category"] = doc.get("category")
            return result

    results = await asyncio.gather(*(worker(t) for t in titles))
    return {
        "generated_at": None,
        "total": len(results),
        "ok": sum(1 for r in results if r["ok"]),
        "docs": sorted(results, key=lambda r: r["title"]),
    }


def save_key_points(data: dict) -> Path:
    from datetime import datetime

    data["generated_at"] = datetime.now().isoformat(timespec="seconds")
    KEY_POINTS_JSON.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return KEY_POINTS_JSON


def load_key_points() -> dict[str, list[dict]]:
    """读要点集，返回 `{title: [要点, ...]}`（只含合格的篇目）"""
    if not KEY_POINTS_JSON.exists():
        return {}
    data = json.loads(KEY_POINTS_JSON.read_text(encoding="utf-8"))
    return {
        doc["title"]: doc["key_points"]
        for doc in data.get("docs") or []
        if doc.get("ok") and doc.get("key_points")
    }
