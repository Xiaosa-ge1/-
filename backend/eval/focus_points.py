"""
Layer 4 粒度对齐：把「整篇要点集」裁成「本次提问真正问的那几条」

🔴 **这个模块存在的唯一原因**：首轮 Layer 4 跑出 34.1%，但那个数字
**测的不是答案质量**。逐条核对后发现根因是**要点粒度 vs 提问粒度错配**：

- 要点集是按**整篇语料**提炼的（每篇 3~5 条，覆盖该篇的各个侧面）
- 而一次提问通常只关心其中一个侧面

于是「问 A 侧面的题」被拿去跟「覆盖 A/B/C/D/E 的要点集」比，
答对了 A 却因B~E 没提到而得 1/5。两个极端都实测过：

- `q_010` 覆盖 **0/5**，但回答完整讲了「卡壳→重读→换讲法→隔天再讲→归档」，
  正是《费曼学习法实践指南》§4.3~4.6 的内容 ——
  只是该篇 5 条要点覆盖的是定义/误区/质量检查，跟「怎么补救」无关。
- `q_037` 覆盖 **5/5**，只因为它问的恰好是该篇要点的主题。

⇒ 修法不是放宽判定标准，而是**把分母对齐到提问**：
先判定「这条 query 关心哪几条要点」，只用那几条算覆盖率。

---

## 🔴 三条决定这个模块可信度的设计

### 1. 选要点时**绝对不能看回答**

这是最容易写错、也最容易把指标做废的地方。如果让裁判「看着答案选要点」，
它会挑答案实际答到的那几条 —— 覆盖率立刻变成 100%，指标彻底失效。

所以 `build_focus_prompt` 的入参**只有 query 和要点清单**，没有 answer，
`select_focus` 也不接受 answer 参数。这是靠**接口签名**保证的，不是靠自觉。

### 2. 选出的要点必须能在 query 里找到依据

与 `key_points._evidence_in_content` 同一套思路：裁判说「这条 query 关心第 3 条」，
必须同时给出 query 里的依据片段。该片段用 `_evidence_in_content` 做字面校验，
**校验不通过就整条丢弃**（不是整篇丢弃 —— 少一条 focus 只是分母变小）。

这一步挡掉的是「裁判凭标题臆想 relevance」—— 那等于把金标粒度的
错配从「整篇维度」挪到「单条维度」，问题没解决。

### 3. 离线预计算，与要点集同等对待

`focus_map.json` 和 `key_points.json` 一样是**语料+金标的属性**，
不是某一轮评测的属性。所以独立成脚本、落盘缓存、用 hash 做增量：

- 依赖 `query` 文本 + 该篇要点集内容的 hash，两者都没变就复用
- `--rejudge` 时直接读缓存，**不产生额外 API 调用**

否则每轮复算都多花 25 次调用，且中途改一次金标就让历史 Layer 4 数字失去可比性。
"""

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
FOCUS_MAP_JSON = EVAL_DIR / "focus_map.json"

#: 选要点时送给裁判的 query 上限（字符）。query 通常几十字，512 足够。
FOCUS_QUERY_MAX_LENGTH = 512

#: 每次调用的超时（秒）
FOCUS_EXTRACT_ENV = "FOCUS_EXTRACT_TIMEOUT_SECONDS"
FOCUS_TIMEOUT = float(os.getenv(FOCUS_EXTRACT_ENV) or 120)

#: 依据片段的最小长度：太短的片段（"是"、"不能"）到处都有，拿它做校验等于没校验。
#: 与 `key_points` 的 6 字门槛保持一致。
MIN_EVIDENCE_LENGTH = 6

FOCUS_JSON_PATTERN = r"\{.*\}"


def focus_signature(query: str, key_points: list[dict]) -> str:
    """
    计算 focus 的依赖指纹

    包含 **query 文本 + 全部要点文本**：
    改金标问法、或该篇要点被重新提炼，都会让缓存失效 ——
    只用 query 做key 的话，改了要点集却继续用旧 focus，裁出来的分母就是错的。

    :param query: 原始提问
    :param key_points: 该篇的要点列表
    :return: 12位短 hash
    """
    payload = query.strip() + "\x00" + "\x00".join(
        (kp.get("point") or "").strip() for kp in key_points
    )
    return hashlib.md5(payload.encode("utf-8")).hexdigest()[:12]


def build_focus_prompt(query: str, key_points: list[dict]) -> str:
    """
    构造「这条提问关心哪几条要点」的判定 prompt

    🔴 **只送 query，不送 answer** —— 见模块文档 §1。理由写进 prompt 是为了
    防止实现时有人「顺手」把 answer 也拼进来。

    :param query: 用户提问
    :param key_points: 该篇要点清单
    :return: prompt 文本
    """
    points_block = "\n".join(
        f"{i}. {kp['point']}" for i, kp in enumerate(key_points, 1)
    )
    return f"""下面是一份资料的「要点清单」，以及用户针对这份资料提的一个问题。

请判断：**这个问题的提问范围，实际关心清单里的哪几条要点？**

判定规则：
- 只要问题问的内容与某条要点**指向同一件事**，就选它 ——
  即使用词完全不同。「打开时东西太多会乱」与「人一次能处理的组块有限，
  大约4到7个」说的是同一件事，必须选上
- ⚠️ **不要因为「问题没提要点里的具体名词」就不选**。
  金标问题大多是口语化的指代（「怎么改来着」「当时怎么做的」），
  要点却是书面表述，两者词面重合度天然很低。
  **要按语义判断，不要按字面重合判断**
- 问题是开放式的（一次问了好几个方面）→ 就把那几条都选上
- 问题只问了一个很窄的点 → 选那一条**及直接支撑它的前提要点**
- ⚠️ 只有当问题问的内容与**每一条**要点都毫无关联时，才返回空列表。
  拿不准时**倾向于选**，空列表是少数情况

对每条选中的要点，必须给出**问题里的原句片段**作为依据
（`query_evidence`），用来证明这条确实与问题相关。
依据要与问题**讲的是同一件事**，允许不是逐字一致的短句。

【要点清单】
{points_block}

【用户问题】
{query[:FOCUS_QUERY_MAX_LENGTH]}

请只输出 JSON，不要任何其他文字：
{{"focus": [{{"index": 要点编号, "query_evidence": "问题里与之对应的原句"}}]}}"""


def parse_focus_result(text: str) -> list[dict] | None:
    """解析裁判输出；失败返回 None（由调用方判不合格，不默认通过）"""
    if not text:
        return None
    match = re.search(FOCUS_JSON_PATTERN, text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    focus = data.get("focus")
    if not isinstance(focus, list):
        return None
    return focus


def validate_focus(candidate: list[dict], query: str, total: int) -> tuple[list[int], list[dict]]:
    """
    校验并清洗选出的要点编号（**纯本地、零 API 成本**）

    三步：
    1. 编号越界丢弃、非字典丢弃
    2. **`query_evidence` 必须在 query 里字面存在**（复用
       `key_points._evidence_in_content`）—— 挡掉「凭标题臆想 relevance」
    3. 去重并保持升序

    ⚠️ **逐条丢弃而不是整篇判失败**：某条要点拿不出依据只说明这一条的
    relevance 是编的，丢掉它剩下的仍然可用。若整篇丢弃，一次幻觉就会
    让这条样本永远进不了 Layer 4，代价太大。

    🔴 **空列表是合法结果，不是失败**：问题问的内容要点集一条都没覆盖，
    这是真实情况（例如问的是文档里的流程而要点全在讲定义）。
    这种情况必须显式返回空、上层标记为 `focus_miss`，而**不是**退回
    「用全部要点」—— 退回就等于错配又回来了，而且没人看得见。

    :param candidate: 裁判返回的 focus 列表
    :param query: 原始提问（用于依据校验）
    :param total: 要点总数
    :return: (合法编号升序列表, 被丢弃的原始条目)
    """
    from eval.key_points import _evidence_in_content

    kept: list[int] = []
    dropped: list[dict] = []
    for item in candidate:
        if not isinstance(item, dict):
            continue
        raw_index = item.get("index")
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            dropped.append({"item": item, "reason": "index 不是数字"})
            continue
        if not 1 <= index <= total:
            dropped.append({"item": item, "reason": f"index {index} 越界（1~{total}）"})
            continue

        evidence = (item.get("query_evidence") or "").strip()
        if not evidence:
            dropped.append({"item": item, "reason": "缺少 query_evidence"})
            continue
        if not _evidence_in_content(evidence, query):
            dropped.append({"item": item, "reason": "query_evidence 在问题里找不到"})
            continue

        if index not in kept:
            kept.append(index)

    kept.sort()
    return kept, dropped


async def select_focus_one(model, sample_id: str, query: str, key_points: list[dict]) -> dict:
    """
    为单条样本选要点，**校验不合格时返回 ok=False 而不是抛错**

    :return: `{id, ok, focus, reason, dropped, total, signature}`
    """
    from app.core.logger_handler import logger

    signature = focus_signature(query, key_points)
    base = {"id": sample_id, "total": len(key_points), "signature": signature}

    try:
        prompt = build_focus_prompt(query, key_points)
        response = await asyncio.wait_for(
            model.ainvoke(prompt), timeout=FOCUS_TIMEOUT
        )
        text = response.content if hasattr(response, "content") else str(response)
        parsed = parse_focus_result(text)
    except TimeoutError:
        logger.error(f"【粒度对齐】超时（>{FOCUS_TIMEOUT:.0f}s）: {sample_id}")
        return base | {"ok": False, "reason": "timeout", "focus": []}
    except Exception as e:
        logger.error(f"【粒度对齐】调用失败 {sample_id}: {e}")
        return base | {"ok": False, "reason": f"call_failed: {e}", "focus": []}

    if parsed is None:
        return base | {"ok": False, "reason": "parse_failed", "focus": []}

    focus, dropped = validate_focus(parsed, query, len(key_points))
    return base | {
        "ok": True,
        "focus": focus,
        "dropped": dropped,
        # 空列表要**合法但显式**：上层据此标记 focus_miss，而不是默默退回全集
        "reason": "ok" if focus else "no_relevant_point",
    }


async def build_focus_map(pending: list[dict]) -> dict[str, dict]:
    """
    批量选要点（并发受控，与要点提炼同口径）

    :param pending: `[{"id", "query", "key_points"}, ...]`
    :return: `{sample_id: 结果}`
    """
    from eval.judge import build_judge_model

    model = build_judge_model()
    semaphore = asyncio.Semaphore(3)

    async def worker(item: dict) -> tuple[str, dict]:
        async with semaphore:
            result = await select_focus_one(
                model, item["id"], item["query"], item["key_points"]
            )
            return item["id"], result

    pairs = await asyncio.gather(*(worker(i) for i in pending))
    return dict(pairs)


def save_focus_map(data: dict) -> Path:
    from datetime import datetime

    data["generated_at"] = datetime.now().isoformat(timespec="seconds")
    FOCUS_MAP_JSON.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return FOCUS_MAP_JSON


def load_focus_map() -> dict[str, dict]:
    """
    读粒度对齐表，返回**样本字典** `{sample_id: {...}}`

    ⚠️ 文件顶层是 `{total, ok, samples: {...}}`，样本都在 `samples` 下面。
    曾经直接返回整个 JSON，而 `resolve_focus` 按顶层键取样本 ——
    结果永远取不到，**所有样本静默退回整篇分母**，而指标看起来完全正常。
    （真实踩到过：`scope_counts` 全是 `full`，裁剪一条都没生效。）

    文件不存在时返回空 dict —— 上层据此判断「还没建过」，
    而不是把空 dict 误当成「判定结果全为空 focus」。

    :return: `{sample_id: 判定结果}`
    """
    if not FOCUS_MAP_JSON.exists():
        return {}
    raw = json.loads(FOCUS_MAP_JSON.read_text(encoding="utf-8"))
    samples = raw.get("samples")
    return samples if isinstance(samples, dict) else {}


def resolve_focus(sample_id: str, query: str, key_points: list[dict]) -> dict | None:
    """
    取一条样本的 focus，**校验指纹是否仍然匹配**

    🔴 指纹校验不能省：金标改问法、或要点被重新提炼之后，
    旧 focus 裁出来的分母对应的是**另一个问题**。直接复用会让数字
    「看起来正常但含义已经变了」——这正是本项目反复踩的静默失效类型。

    :return: 匹配则返回 focus 结果，不匹配/缺失返回 None
    """
    entry = load_focus_map().get(sample_id)
    if not entry:
        return None
    if not entry.get("ok"):
        return None
    if entry.get("signature") != focus_signature(query, key_points):
        return None
    return entry
