"""验证网关是否真的遵守 temperature=0（否则显式传参等于没改）。"""
import asyncio
import hashlib
import os
import sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv()

async def main():
    from app.utils.factory import build_openai_compat_chat_model
    model = build_openai_compat_chat_model("JUDGE", streaming=False)

    prompt = ("判断下面这句话是否表达了「复盘要无指责」的意思，只回答 是 或 否：\n"
              "「别把会议开成追责大会」")
    outs = []
    for i in range(5):
        r = await model.ainvoke(prompt)
        text = (r.content or "").strip()
        outs.append(text)
        h = hashlib.md5(text.encode()).hexdigest()[:8]
        print(f"  第{i+1}次 md5={h}  内容={text[:60]!r}")

    uniq = len(set(outs))
    print(f"\n5 次调用中不同输出的个数: {uniq}")
    print(f"temperature={model.temperature} top_p={model.top_p} seed={getattr(model,'seed',None)}")
    print()
    if uniq == 1:
        print("⇒ ✅ 网关遵守 temperature=0（同 prompt 输出逐字相同）")
    else:
        print(f"⇒ 🔴 网关**不遵守** temperature=0（同 prompt 出现 {uniq} 种输出）")
        print("   ⇒ 显式传 temperature 是正确方向，但**不足以消除方差**")

asyncio.run(main())
