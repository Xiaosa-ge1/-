"""
笔记块「进embedding 的文本」构造（2026-10-21 · 项3a 标题进 embedding）

**背景**：块向量目前只由正文决定，标题只在 `metadata["title"]` 里。
于是「用标题里的词提问、正文不含该词」的查询召不回这块——
比如题面问「卡片笔记法那个练习」，而这一块的正文恰好没复述「卡片笔记法」四个字。

**为什么单独一个模块**：`page_content` 同时承担两个角色 ——
①被 `Chroma.add_texts` 送去embedding；②被 `source_formatter` 截成 snippet 喂给模型与裁判。
若把标题直接拼进 `page_content`，标题会**同时**出现在 snippet 里，
而裁判的 prompt 里标题已经单独出现过一次（`build_judge_prompt` 的 `[i] (...) title`）
⇒同一个标题被当两次证据 ⇒ **Layer 3 支持率因重复计数而虚高**，
且这个虚高会被误读成「3a 有效」。

所以本模块只负责产出**向量用的文本**，
由 `note_service` 用它算向量、再把**干净的正文**写进 `page_content`。

**三条约束**：

1.🔴 **不得把标题拼进 `page_content`**（理由见上）。测试
   `test_embed_text_不污染_page_content` 从调用侧锁住这一点。
2. 🔴 **不改变向量维度与归一化假设** —— 走同一个 `embed_model`，
   不引入第二个 embedding 模型，`source_formatter` 的距离口径才继续可比。
3. ⚠️ **标题为空时必须退化为纯正文**，不能拼出 `"None\n正文"` /
   前导空行—— 那会实打实改变向量（多一个 token）而不留痕迹。
"""

# 标题与正文之间的分隔符。
# ⚠️ 选`\n` 而非空串 / 空格：`text-embedding-v4` 按句段切分，
# `\n` 让标题成为独立的一行，标题与正文的语义不会被直接粘连成一个词组。
TITLE_BODY_SEPARATOR = "\n"


def build_embed_text(title: str | None, chunk: str) -> str:
    """
    构造**送去做 embedding** 的文本：标题 + 正文。

    🔴 这个返回值**只用于算向量**，绝不能当作 `page_content` 写库
    （否则标题会漏进 snippet，污染 Layer 3，见模块 docstring）。

    :param title: 笔记标题；`None` / 空串 / 纯空白都视为「无标题」
    :param chunk: 块正文（纯正文，不含标题）
    :return: `"标题\\n正文"`；无标题时**原样返回正文**（不加分隔符、不加空行）
    """
    body = chunk or ""
    clean_title = (title or "").strip()
    if not clean_title:
        #⚠️ 必须原样返回：多一个 `\n` 也是对向量的改动，
        # 而「无标题笔记的向量不该因为这个开关而变化」。
        return body
    return f"{clean_title}{TITLE_BODY_SEPARATOR}{body}"


def should_embed_title(title: str | None, enabled: bool) -> bool:
    """
    这个块是否需要走「标题 + 正文」的向量。

    单独给一个判定函数，是为了让 `note_service` 能**整篇一次性决定**
    走哪条写入路径，而不是逐块判断后混着写两条路径
    （同一篇笔记的块一半带标题一半不带，向量口径不一致且极难排查）。

    :param title: 笔记标题
    :param enabled: 开关（`NOTE_EMBED_TITLE`）。关闭时一律退回旧行为
    :return: True 表示该篇笔记按「标题 + 正文」算向量
    """
    if not enabled:
        return False
    return bool((title or "").strip())
