"""
评测裁判：Layer 2 引用支撑判定 + Layer 4 要点覆盖度判定

**Layer 2（引用支撑）**：判断引用是否真的被来源支撑。
自动指标只能抓「编号越界」这种硬幻觉，抓不到**软幻觉**：
编号合法、但来源内容根本不支持那句话。这类只能靠裁判判断。

⚠️ 职责边界（实测踩过的坑）：
裁判只判「回答里真的出现、且编号在范围内」的引用是否被支撑。
「编造编号」是确定性可判的（编号 > 来源数即越界），**绝不能交给 LLM**——
实测中裁判会把「资料里没被引用的编号」误报成 fabricated，
某轮 30 条样本里刷出 30 条虚假「编造编号」，把引用支持率从 79% 压到 47%。
所以 fabricated 由 metrics.find_out_of_range_citations 独立计算。

裁判**与生产模型异源**（`deepseek-ai/DeepSeek-V4.1-Flash` @ SiliconFlow，见 `eval-plan.md` §1）：
若裁判用生产模型，等于既当运动员又当裁判，结果只能是偏宽容的上界估计。
模型由 `build_judge_model()` 独立构造，读 `JUDGE_*` 配置，与 `CHAT_*` 完全分离。

⚠️ 裁判服务商换过（2026-10-20）：DeepSeek 官方余额欠费（返 402），已切 SiliconFlow。
被测模型在阿里云百炼、裁判在 SiliconFlow，异源性依然成立。
换服务商时务必实测三件事：① `/v1/models` 里有这个 id；② `response_format` json_mode 可用；
③ 单条耗时（决定 `JUDGE_CALL_TIMEOUT_SECONDS` 是否还够）。

---

**Layer 4（要点覆盖）**：判断回答有没有答到标准来源里的要点（`build_coverage_prompt` 起）。

🔴 **两层问法相反，混用会直接把指标测歪**：
| | Layer 2 引用支撑 | Layer 4 要点覆盖 |
|---|---|---|
| 方向 | 保守（宁严勿松） | 宽松（宁松勿严） |
| 同义改写 | 削弱「有出处」 | **算命中** |
| 答到但说错 | 判 unsupported | 仍算 covered（错属Layer 3） |

把 Layer 4 的宽松口径套到 Layer 2（或反过来），会让两层的数字同时失真
且方向相反，很难事后分辨。
"""

import asyncio
import json
import os
import re

JUDGE_JSON_PATTERN = re.compile(r"\{.*\}", re.DOTALL)

# 单条来源送入裁判的正文上限（**snippet 版**口径）。
# ⚠️ `snippet` 在 source_formatter.py:201 就被 SNIPPET_MAX_LENGTH=200 截过，
# 因此这个 600 实际上只能拿到 200 字 —— 见下 FULL_TEXT_MAX_LENGTH 的修正。
SOURCE_MAX_LENGTH = 600

# 取全文后送入裁判的正文上限（**全文版**口径）。
# 笔记正文可达 2000+ 字；裁判要判断「这句话在原文里有没有出处」，
# 原文就该是全文，而不是「模型当时恰好被喂了哪一段片段」。
# 仍设上限，避免单篇过长 × 多条来源把 prompt 撑爆。实测语料最长 2014 字，3000 足够覆盖。
FULL_TEXT_MAX_LENGTH = 3000

# 裁判输出上限默认值。实测裁判推理占 84% 输出 token，
# 给小了会截断成空 content → 样本被误记「未判定」→ 指标分母悄悄缩水。
DEFAULT_JUDGE_MAX_TOKENS = 4096

# 单次裁判调用超时（秒）。🔴 2026-10-05 实测教训：长 prompt 单条可达 **50s+**；
# 而调用点原本**既无超时、成功时也不打日志** ——
# 一旦挂住就永久阻塞，从外面看与「正常串行跑」完全一样（都是零输出），
# 复算因此被误判成「卡死」。180s 足够宽松（正常 10~60s），只兜真正的 hang。
JUDGE_CALL_TIMEOUT_SECONDS = float(os.getenv("JUDGE_CALL_TIMEOUT_SECONDS") or 180)


def build_judge_model():
    """
    构造评测裁判模型（异源：`qwen3.8-flash` @ 阿里云 maas，2026-11-28 起）

    🔴 思考开关已实测生效（2026-11-28，裸 httpx 直调端点）：
    `enable_thinking=false` → `reasoning_content` 为空；`true` → 数百字推理。
    所以 `JUDGE_ENABLE_THINKING=false` 是真的关掉了，不再有「传了但不生效」的问题。

    ⚠️ 但**不能靠日志判断开关是否生效**：走 langchain 时 `additional_kwargs` 里
    拿不到 `reasoning_content`（OpenAI 兼容层丢弃非标准字段），
    开关为 true 时日志照样显示 0 字。要验就直调端点，别看这层。

    三点设计：
    - **与生产 Agent 分离**：读 `JUDGE_*` 而非 `CHAT_*`。不拆开的话，
      "换模型"换不掉同源问题，异源裁判这条要求落不了地。
      （当前 Agent = DeepSeek @ SiliconFlow，裁判 = Qwen @ maas，两个端点两个 key。）
    - **关思考**：裁判只吐一行 JSON，思考纯属浪费额度与时间。
      注意关思考会削弱推理 —— 实测「9.11 vs 9.9」这类比较题会答错，
      但裁判任务是「给的证据是否支持这句话」，属判读而非推理，影响可接受；
      若发现引用支持率异常偏低，第一个该怀疑的就是这里。
    - **json_mode**：走 `response_format=json_object`，省掉正则兜底解析。
      `parse_judge_result` 仍保留作二次兜底，不删。
    """
    from app.utils.factory import build_openai_compat_chat_model

    max_tokens = int(os.getenv("JUDGE_MAX_TOKENS") or DEFAULT_JUDGE_MAX_TOKENS)

    return build_openai_compat_chat_model(
        "JUDGE",
        streaming=False,
        top_p=None,
        max_tokens=max_tokens,
        json_mode=True,
    )


def _source_body(item: dict, use_full_text: bool) -> str:
    """
    取一条来源送入裁判的正文

    :param item: 来源条目（可能带 `full_text`，由 attach_full_text 填充）
    :param use_full_text: True 用全文（`full_text`，截到 FULL_TEXT_MAX_LENGTH）；
                          False 用一级检索片段（`snippet`，截到 SOURCE_MAX_LENGTH）
    :return: 送入 prompt 的正文
    """
    if use_full_text:
        text = item.get("full_text")
        if text:
            return text[:FULL_TEXT_MAX_LENGTH]
    return (item.get("snippet") or "")[:SOURCE_MAX_LENGTH]


async def attach_full_text(sources: list[dict], user_id: str) -> list[dict]:
    """
    给每条来源按 `source_id` 补上 `full_text`（原文全文）

    ⚠️ 必要性（2026-09-29 自检发现）：`snippet` 只有前 200 字
    （`source_formatter.py:201` 的 `SNIPPET_MAX_LENGTH`），而笔记可达 2000+ 字。
    裁判只看得到前 200 字时，对正文后段的引用只能判「不支持」→ 支持率系统性低估。

    取不到全文（source_id 缺失 / 文档已删 / 归属不符）时**保持原样**，
    由 `_source_body` 回退到 snippet —— 宁可退回旧口径，也不让来源凭空消失。

    :param sources: 来源条目列表
    :param user_id: 用户 ID（笔记查询需要归属校验）
    :return: 新列表（带 `full_text` 的条目为新字典，未取到的原样返回）
    """
    from app.core.logger_handler import logger
    from app.rag.knowledge_search import get_document_detail

    enriched: list[dict] = []
    for item in sources or []:
        source_id = item.get("source_id")
        if not source_id:
            enriched.append(item)
            continue
        try:
            full = await get_document_detail(source_id, user_id)
        except Exception as e:  # 取全文失败不阻断判定
            logger.warning(f"【裁判】取全文失败 {source_id}: {e}")
            full = None
        enriched.append({**item, "full_text": full} if full else item)
    return enriched


def group_sources_by_index(sources: list[dict]) -> list[tuple[int, list[dict]]]:
    """
    按来源自带的 `index` 分组，还原「模型当时看到的编号」

    🔴 **为什么必须这么分组**（2026-10-28 逐条核对 29 条 unsupported 得出）：
    `format_for_model()` 每次工具调用都从 `[1]` 重新编号，Agent 多轮改写检索时，
    同一个编号会对应多条来源。`extract_sources_from_messages()` 跨轮累积去重后
    按**数组位置**返回，`index` 仍是模型当时看到的那个局部编号 ——
    实测 q_047 的 index 序列为 `[1,2,3,4,5,2,3,4,6,7,7,10]`。

    若裁判按数组位置重编号（原 `enumerate(sources, 1)`），
    模型写「第 3 轮的第 3 条」就会被读成「数组第 3 条」⇒ 系统性误判。
    实测：编号连续的 82 条样本支持率 92.00%，编号重复的 17 条仅 76.06%。

    ⚠️ **向后兼容**：编号本来就唯一且连续时（多数样本），分组结果与原
    `enumerate(sources, 1)` 完全一致。可以断言 `group_sources_by_index` 的
    键序列等于 `1..N` —— `tests/test_judge_source_grouping.py` 锁住了这点。

    :param sources: 来源条目（可能带 `index`；缺失或非法时退回数组位置）
    :return: [(编号, [该编号下的候选条目, 按出现顺序]), ...]
    """
    groups: dict[int, list[dict]] = {}
    order: list[int] = []
    for pos, item in enumerate(sources, 1):
        key = item.get("index")
        if not isinstance(key, int) or key <= 0:
            key = pos
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    return [(key, groups[key]) for key in order]


def build_judge_prompt(
    query: str,
    answer: str,
    sources: list[dict],
    judgeable: list[int],
    use_full_text: bool = False,
) -> str:
    """
    构造裁判 prompt

    :param judgeable: 待判定的引用编号（回答里实际出现且在范围内），
                      裁判只被允许对这批编号表态
    :param use_full_text: True 则用来源全文（需先经 attach_full_text 填充 `full_text`），
                          False 则用一级检索片段 `snippet`
    """
    blocks = []
    multi_candidate = False
    for key, items in group_sources_by_index(sources):
        if len(items) == 1:
            item = items[0]
            blocks.append(
                f"[{key}] ({item.get('source_type')}) {item.get('title')}\n"
                f"{_source_body(item, use_full_text)}"
            )
            continue
        multi_candidate = True
        sub = "\n\n".join(
            f"  <候选 {j}> ({item.get('source_type')}) {item.get('title')}\n"
            f"{_source_body(item, use_full_text)}"
            for j, item in enumerate(items, 1)
        )
        blocks.append(
            f"[{key}]（该编号下有 {len(items)} 条候选资料）\n{sub}"
        )
    # 🔴 分隔符必须保持 `\n`（不是 `\n\n`）：编号唯一时块内容本身不变，
    # 只有分隔符与旧版一致，才能保证「其它样本的 prompt 逐字节不变」。
    # 多候选块内部已经有 `\n\n`，视觉上照样分得开。
    source_block = "\n".join(blocks)

    # 🔴 多候选时追加的判定规则：只在这一类样本上生效，
    # 编号唯一的样本 prompt 与旧版逐字节相同（避免影响其它 83 条的判定）。
    candidate_rule = (
        "- **同一编号下有多条候选资料时**（多轮检索各自从 [1] 编号所致）："
        "只要**任意一条候选**能支撑该结论，就算 supported\n"
        if multi_candidate else ""
    )

    targets = "、".join(f"[{i}]" for i in judgeable)
    return f"""你是严格的引用审核员。下面是一段回答，以及它引用的资料。
回答里出现的引用编号只有：{targets}
请只针对这些编号逐条判断：标注 [n] 的结论，是否真的能从第 n 条资料里找到依据？

判定标准：
- 资料里明确写了 → 算 supported
- 资料只沾边、但结论明显超出资料范围 → 算 unsupported（这是过度引用）
- 资料里完全没有这个意思 → 算 unsupported
{candidate_rule}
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
    model,
    query: str,
    answer: str,
    sources: list[dict],
    judgeable: list[int],
    use_full_text: bool = False,
) -> dict | None:
    """
    让裁判判定一条回答的引用质量

    :param judgeable: 待判定的引用编号（见 align_judgement）
    :param use_full_text: True 用来源全文判定（sources 需先经 attach_full_text 补 `full_text`）
    :return: {"supported", "unsupported"}；调用或解析失败返回 None
    """
    from app.core.logger_handler import logger

    if not judgeable:
        # 没有可判定的引用，无需调模型——省一次调用，也避免模型凭空编造判定
        return {"supported": [], "unsupported": []}

    try:
        prompt = build_judge_prompt(query, answer, sources, judgeable, use_full_text=use_full_text)
        response = await asyncio.wait_for(
            model.ainvoke(prompt), timeout=JUDGE_CALL_TIMEOUT_SECONDS
        )
        text = response.content if hasattr(response, "content") else str(response)
        result = parse_judge_result(text)
        if result is None:
            logger.warning(f"【裁判】解析失败，原始输出: {text[:200]}")
            return None
        return align_judgement(result, judgeable)
    except TimeoutError:
        logger.error(
            f"【裁判】调用超时（>{JUDGE_CALL_TIMEOUT_SECONDS:.0f}s），跳过该条"
        )
        return None
    except Exception as e:
        logger.error(f"【裁判】调用失败: {e}")
        return None


def build_coverage_prompt(query: str, answer: str, key_points: list[dict]) -> str:
    """
    构造 Layer 4 要点覆盖度的裁判 prompt

    🔴 **与 Layer 2 引用判定是两种不同的问法，不能混用**：
    - Layer 2 问「这句话有没有出处」 → 是**保守**问题（宁严勿松）
    - Layer 4 问「这个要点答到了没有」 → 是**宽松**问题（宁松勿严）

    两者对「同义改写」的处理必须相反：Layer 2 里改写会削弱「有出处」，
    Layer 4 里改写**必须算命中**（用户用自己的话讲对了几件事，
    就是答到了点；要求逐字一致是评测而非能力）。

    🔴 **不把`evidence` 送进 prompt**（自检实测发现的诱导）：
    提炼出来的 evidence 往往与 `point` 几乎一字不差，裁判看到「参考原文」
    就会转向字面比对，与「同义改写算命中」这条指令直接打架 ——
    两道互相矛盾的指令会产出噪声判定。evidence 只用于入库前的幻觉校验，
    判定阶段一律不给裁判看。

    ⚠️ **只判覆盖、不判正确**。一条要点被答到但说错了，Layer 4 记 1覆盖
    （那是 Layer 3 的职责）。两层分开看，才能定位「召回对了但答错了」
    还是「压根没召回到」。

    :param key_points: 要点列表，每项含 `point`（要判定的话）
                       与 `evidence`（**只作参考**，帮助裁判理解要点含义）
    :return: prompt 文本
    """
    points_block = "\n".join(
        f"{i}. 要点：{kp['point']}"
        for i, kp in enumerate(key_points, 1)
    )
    return f"""你在判定一份回答的完整程度。逐条判断下面每个「要点」是否被回答覆盖。

判定标准（按宽松口径，宁松勿严）：
- 回答里用**自己的话**表达了要点的意思 → 算 covered
- 回答里有等价说法、同义改写、或更具体/更概括的表述 → 算 covered
- 回答只沾边但没说到这个要点本身（如只说了话题、没说结论）→ 算 missed
- 回答完全没提这个方向 → 算 missed
- 回答**先说「资料里没有记录这件事」但随后补充了相关内容** →
  只要补充部分覆盖了要点，就算 covered。开头的能力说明不是答案的一部分。

⚠️ 只判断「答没答到」，**不判断答得对不对**。
一条要点被提到但细节说错了，这里依然算 covered（准确性是另一层的职责）。

⚠️ **不要要求逐字一致**。用户用自己的话讲对了几件事，就是答到了点；
拿字面重合当标准会把「说得更好」误判成「没答到」。

🔴 **不要把「答案没按要点的原句复述」当成 missed**（2026-10-21 实测加）。
实测两次误判都是这个形态：
  · 要点写「先合上书用自己的话讲，讲不顺说明没真懂」，
    答案写「写不出一句自己的话就回去重读」→ **同义，却判成 missed**；
  · 要点写「cost 是相对成本单位，不是毫秒」，
    答案写「cost 和 rows 会骗人，尤其数据倾斜时」→ **同义，却判成 missed**。
判断依据只能是「读者能不能从答案里得到这条要点的信息」，
**不是**「答案有没有照抄要点的措辞」。

⚠️ **判 missed 前先自问一句**：把答案里对应的段落读一遍，
它传达的信息与这条要点是否真的不同？只是用词不同 → 必须算 covered。
拿不准时**算 covered**。

🔴 **要点是「原则/要求/标准」时，答案不必复述原则的名字**（2026-10-21 实测加）。
实测误判就是这个形态 —— 要点写「复盘应遵循无指责原则、事实优先原则、
可行动原则和及时原则」，答案写的是**四条对应的具体做法**：
「别把人为失误当最终根因」（事实优先）、「行动项别贪多」（可行动）、
「复盘别拖」（及时）、「别让会议变成追责」（无指责）
⇒ **四个原则全部体现，却判成 missed**。
判断标准是「答案里有没有把这���原则的**内容**讲出来」，
**不是**「答案里有没有出现『无指责原则』这几个字」。

🔴 **反向表述（否定句）同样算覆盖**（2026-10-21 实测加）。
要点写「质量检查要求避免未解释术语、至少有一个具体例子、能说明因果关系、
能区分相关概念」，答案写的是**四种对应的失败信号**：
「说不清因果、无法举例、混淆边界、依赖术语但不会解释术语」
⇒ 逐条对应，却判成 missed。
**「不要 X」「别 X」「避免 X」这类表述，等价于把 X 的内容讲了出来。**

🔴 **但「同义改写」不等于「提到关键词就算覆盖」**（2026-10-21 实测加）。
上面两条规则容易被过度泛化，实测出现过这种过松：
· 要点写「CDN 拆分 TTL：js/css 带 hash 长期驻留，HTML 短期驻留，接口不驻留」，
  答案只说「静态资源加 hash」「HTML 带 version」「头字段按资源类型分开设」
  —— **动作有了，但三个 TTL 档位一个都没说** ⇒ 仍应算 missed；
· 要点写「EXPLAIN 只出计划不执行，EXPLAIN ANALYZE 实际执行并给运行时统计」，
  答案只是**用了** `EXPLAIN (ANALYZE, BUFFERS)` 并解释了字段
  —— **两者的区别根本没讲** ⇒ 仍应算 missed。
判断标准：**要点里的关键限定（具体档位、方法名、数量、比例、区别）有没有被说到**。
只沾边、只用了同样的名词、只做了类似的动作 → 算 missed。

🔴 **要点要求「N 个要素 / N 类 / N 个档位」时，N 项都要出现**（2026-10-21 实测加）。
这条专门用来收住上面两条规则的过度泛化：
要点写「把评判性语言拆解为观察、感受、需要和请求**四个要素**」，
答案只给了一个具体请求的例子（「这周你负责两次晚饭，可以吗？」），
虽然同样是「把指责换成具体说法」，但**四个要素一个都没列** ⇒ 仍应算 missed。
同理：答案若只举了 N 项里的**一个例子**，不能算「覆盖了 N 项的那个要点」。
⚠️ 但**不要**因此走向另一个极端：要点只要求「提到某个要素」时，
答案举了别的要素但**实质讲了同一件事**，仍算 covered。

【用户问题】
{query}

【回答】
{answer}

【要点清单】
{points_block}

请只输出 JSON，不要任何其他文字：
{{"covered": [被覆盖的要点编号], "missed": [未覆盖的要点编号]}}"""


def parse_coverage_result(text: str) -> dict | None:
    """
    解析 Layer 4 裁判输出，结构与 `parse_judge_result` 同构

    :return: {"covered", "missed"}；解析失败返回 None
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
        key: sorted(int(x) for x in data.get(key) or []
                    if isinstance(x, (int, str)) and str(x).isdigit())
        for key in ("covered", "missed")
    }


def align_coverage(result: dict, total: int) -> dict:
    """
    把覆盖度判定对齐到要点全集（防虚增 / 防漏判）

    规则与 `align_judgement` 一致：
    - 越界编号丢弃
    - 同时出现在两边的算 covered
    - **漏判的一律算 missed** —— 未被证明覆盖就不算覆盖

    :param result: parse_coverage_result 的产物
    :param total: 要点总数
    """
    valid = set(range(1, total + 1))
    covered = {i for i in result.get("covered") or [] if i in valid}
    missed = {i for i in result.get("missed") or [] if i in valid}
    missed -= covered
    missed |= {i for i in valid if i not in (covered | missed)}
    return {"covered": sorted(covered), "missed": sorted(missed)}


def vote_coverage(runs: list[dict], total: int) -> dict:
    """
    多次判定的**要点级多数投票**（self-consistency）。

    🔴 **为什么需要它**（2026-10-21 实测）：
    同一份 prompt、同一批数据**连跑两次**，Layer 4 判定就有 3/11 条样本不一致，
    覆盖率从 66.67% 掉到 58.33%（**−8.33pt**）——
    也就是说**单次判定的方差 ≈ 全部 prompt 调整带来的收益**。
    在这种方差下比较两个 prompt 版本，等于在噪声里挑结果。

    ⇒ 解决办法不是「把 prompt 调到最好」，而是**让判定本身稳定**：
    同一条要点判 N 次，取**多数**。

    投票粒度是**要点**而不是样本 —— 一个要点被多数次判 covered 才算 covered。
    样本级投票会把「这条样本整体判 covered/missed」当成一个单位，
    丢掉要点级的信息。

    :param runs: 每次判定的结果（`{"covered": [编号], "missed": [编号], ...}`）
    :param total: 要点总数
    :return: {"covered", "missed", "votes", "disputed", "disagreement_rate", "runs"}
        · `disputed` —— 各次判定不一致的要点编号
        · `disagreement_rate` —— 不一致的要点占比（**这个指标有多可信**的直接度量）
    """
    if not runs:
        return {
            "covered": [], "missed": [], "votes": {},
            "disputed": [], "disagreement_rate": None, "runs": 0,
        }

    valid = [r for r in runs if r]
    if not valid:
        return {
            "covered": [], "missed": [], "votes": {},
            "disputed": [], "disagreement_rate": None, "runs": 0,
        }

    votes: dict[int, int] = {}
    for run in valid:
        for idx in run.get("covered") or []:
            votes[int(idx)] = votes.get(int(idx), 0) + 1

    n = len(valid)
    # 多数（≥⌈n/2⌉）才算 covered；平票（n 为偶数）按「未过半数 = 不算」处理
    threshold = (n + 1) // 2
    covered = sorted(i for i, c in votes.items() if c >= threshold and 1 <= i <= total)
    missed = sorted(i for i in range(1, total + 1) if i not in set(covered))

    # 分歧：该要点在各次判定里的 covered 次数不是 0 或 n
    disputed = sorted(i for i in votes if 0 < votes[i] < n)
    # 没被任何一次判为 covered 的要点不算分歧（大家都判它没覆盖，是一致的）
    disputed_total = len(votes)

    return {
        "covered": covered,
        "missed": missed,
        "votes": {str(i): votes[i] for i in sorted(votes)},
        "disputed": disputed,
        "disagreement_rate": (len(disputed) / disputed_total) if disputed_total else 0.0,
        "runs": n,
    }


async def judge_coverage(model, query: str, answer: str, key_points: list[dict]) -> dict | None:
    """
    判定一份回答覆盖了多少要点（Layer 4）

    :param key_points: 要点列表（`eval/key_points.py` 提炼）
    :return: {"covered", "missed", "coverage_rate"}；调用或解析失败返回 None
    """
    from app.core.logger_handler import logger

    if not key_points:
        return {"covered": [], "missed": [], "coverage_rate": 0.0}

    try:
        prompt = build_coverage_prompt(query, answer, key_points)
        response = await asyncio.wait_for(
            model.ainvoke(prompt), timeout=JUDGE_CALL_TIMEOUT_SECONDS
        )
        text = response.content if hasattr(response, "content") else str(response)
        result = parse_coverage_result(text)
        if result is None:
            logger.warning(f"【覆盖度裁判】解析失败，原始输出: {text[:200]}")
            return None
        aligned = align_coverage(result, len(key_points))
    except TimeoutError:
        logger.error(
            f"【覆盖度裁判】调用超时（>{JUDGE_CALL_TIMEOUT_SECONDS:.0f}s），跳过该条"
        )
        return None
    except Exception as e:
        logger.error(f"【覆盖度裁判】调用失败: {e}")
        return None

    return aligned | {"coverage_rate": len(aligned["covered"]) / len(key_points)}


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
