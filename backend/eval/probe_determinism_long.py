"""定位长 prompt 下的残余方差来源：思考过程 vs 模型本身的浮点/批处理。"""
import asyncio
import hashlib
import os
import sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv()


def h(text: str) -> str:
    return hashlib.md5((text or "").strip().encode()).hexdigest()[:8]


async def probe(label: str, thinking: bool, prompt: str, n: int = 4):
    """同一 prompt 连调 n 次，看输出是否稳定"""
    from app.utils.factory import build_openai_compat_chat_model
    model = build_openai_compat_chat_model(
        "JUDGE", streaming=False
    )
    # enable_thinking 是 extra_body，构造后改不了绑定 —— 走环境变量重建
    import app.utils.factory as f
    os.environ["PROBE_ENABLE_THINKING"] = "1" if thinking else "0"
    model = f.build_openai_compat_chat_model("JUDGE", streaming=False)
    model = model.bind() if hasattr(model, "bind") else model

    outs = []
    for _ in range(n):
        r = await model.ainvoke(prompt)
        outs.append(h(getattr(r, "content", "")))
    uniq = len(set(outs))
    print(f"  {label:<34} {n} 次 → {uniq} 种输出  {outs}")
    return uniq


async def main():
    # 用真实的长 prompt（L4 判定的长度量级）
    long_prompt = (
        "你在判定一份回答的完整程度。逐条判断下面每个「要点」是否被回答覆盖。\n"
        "判定标准（按宽松口径，宁松勿严）：用��己的话表达了要点的意思 → 算 covered。\n\n"
        "【用户问题】上次系统崩了，会后那套记录咋写来着？\n\n"
        "【回答】你资料里那套是「线上故障复盘 Postmortem 模板」，会后按这 11 个字段依次填：\n"
        "1. 标题与编号 2. 严重等级 3. 摘要 4. 影响范围与量化数据 5. 时间线\n"
        "6. 检测方式 7. 缓解措施 8. 根因分析 9. 遗留风险 10. 行动项列表\n"
        "写的时候避开这几个坑：别把「人为失误」当最终根因；行动项别贪多；复盘别拖；"
        "别让会议变成追责。\n\n"
        "【要点清单】\n"
        "1. 复盘应遵循无指责原则、事实优先原则、可行动原则和及时原则\n"
        "2. 根因分析需要区分直接原因、触发条件、系统原因和流程原因\n"
        "3. 行动项必须明确负责人、截止时间、验收标准和优先级\n\n"
        '请只输出 JSON：{"covered": [编号], "missed": [编号]}'
    )

    print("=== 长 prompt（真实判定长度量级）===")
    # 需要分别测 thinking on/off —— 走两次独立进程更可靠，这里用环境变量隔离
    thinking = os.getenv("PROBE_THINKING", "1") == "1"
    await probe(f"enable_thinking={thinking}", thinking, long_prompt)
    print()
    print("判定标准：1 种输出 = 确定；>1 种 = 有残余方差")


if __name__ == "__main__":
    asyncio.run(main())
