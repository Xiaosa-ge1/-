"""
**模型采样参数必须显式设置**（`utils/factory.py`）的测试

🔴 **背景：2026-10-21 发现的真bug**
`build_openai_compat_chat_model` 此前**只传 `top_p`、不传 `temperature`**，
而 `ChatOpenAI` 这两个参数的默认值都是 `None` ⇒ **请求里根本没有 temperature 字段**
⇒ 网关按默认（≈1.0）处理。

**只设 `top_p` 不构成约束**：`top_p` 是「累计概率到 0.7 就截断」，
在 temperature=1.0 下候选集仍含大量长尾 token ——
限了「取前几个」，没限「分布多陡」。

实测代价：同一prompt 连跑两次，Layer 4 判定差 **8.33pt**（3/11 样本不一致）；
Agent 改写query，**45.5%** 的样本两次不同
（极端例 q_037 仅分词差一个空格，标准来源就从第 4 名掉出 top5）。

⚠️ 修正后**没有完全消除**方差（两次仍差 4.17pt），
所以 3 票投票（`LAYER4_JUDGE_VOTES`）**依然必要**，不是被取代。
但显式设 temperature 是**正确方向**，且让判定对「采样噪声」免疫。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.factory import _default_sampling, _env_float, _env_int

# ======================================================================
# 按链路区分采样参数
# ======================================================================


def test_裁判链路必须零温度():
    """
    裁判做的是**分类判定**（「这条要点答到了没有」），判错就是判错⇒ 必须要确定性。
    """
    temperature, _top_p, seed = _default_sampling("JUDGE")
    assert temperature == 0.0, "裁判链路温度必须为 0，否则分类判定随机"
    assert seed is not None, "裁判链路应固定 seed"


def test_业务链路保留生成空间():
    """
    Agent 回答用户是**生成任务**，温度调到 0 会呆板、失去自然措辞。
    ⇒ 不能为了确定性把 Agent 也压成 greedy。
    """
    temperature, _top_p, seed = _default_sampling("CHAT")
    assert 0.0 < temperature <= 0.5, "CHAT 链路应保留一点表达空间，但不能太大（会让评测不可归因）"
    assert seed is not None


def test_未知前缀倾向确定性():
    """评测内部的结构化辅助等未知链路 → 倾向确定性。"""
    temperature, _top_p, _seed = _default_sampling("SOMETHING_ELSE")
    assert temperature == 0.0


# ======================================================================
# 🔴 核心：绝不能出现「temperature 未设置」
# ======================================================================


def test_默认表必须给出temperature而非None():
    """
    🔴 这条是防复发的关键 ——
    返回 None 会让 `ChatOpenAI` 不发 temperature 字段，即回到 bug 状态。
    """
    for prefix in ("CHAT", "JUDGE", "ANYTHING"):
        temperature, _top_p, _seed = _default_sampling(prefix)
        assert temperature is not None, f"{prefix} 链路的 temperature 不能是 None"


def test_调用方不传top_p时走链路默认值():
    """
    此前 `build_openai_compat_chat_model(top_p=0.7)` 把默认值写死，
    导致 `_default_sampling` 给 CHAT 设的 top_p 永远不生效。
    ⇒ 形参默认值必须是 None（= 不覆盖）。
    """
    import inspect

    sig = inspect.signature(
        __import__("app.utils.factory", fromlist=["x"]).build_openai_compat_chat_model
    )
    assert sig.parameters["top_p"].default is None, "top_p 形参默认必须是 None，否则覆盖链路默认值"


# ======================================================================
# 环境变量覆盖
# ======================================================================


def test_环境变量可覆盖温度(monkeypatch):
    monkeypatch.setenv("JUDGE_TEMPERATURE", "0.2")
    assert _env_float("JUDGE_TEMPERATURE", 0.0) == 0.2


def test_非法环境变量回落到默认(monkeypatch):
    """
    ⚠️ 宁可回落到默认，也不要静默变成 None ——
    「非法输入 ⇒ 不设温度」正是这次 bug 的形态。
    """
    monkeypatch.setenv("JUDGE_TEMPERATURE", "abc")
    assert _env_float("JUDGE_TEMPERATURE", 0.0) == 0.0


def test_非法seed回落到默认(monkeypatch):
    monkeypatch.setenv("JUDGE_SEED", "not-a-number")
    assert _env_int("JUDGE_SEED", 42) == 42
