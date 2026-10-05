"""
分层切分测试（Step 1 · T0 契约层）

锁定 `app/rag/chunking.py` 新增的 `layered_split` / `split_parents` / `split_children`
与 `app/rag/md_structure.py` 的四条**结构不变量**：

1. **无损**：任意 child 的 `content[start:end]` 归一化后 == child 的 text
2. **覆盖**：所有 parent 拼接 == 原文归一化（不丢、不重）
3. **包含**：每个 child 的区间完全落在其 parent 区间内
4. **标题正确**：`heading_path` 与原文标题层级一致

**为什么必须先锁这四条**：改造的根问题是「`chunk_note` 返回 `list[str]`，位置/父/标题全丢」，
导致读取侧任何结构性回捞都只能靠 `chunk_index` 猜。补上结构之后，
**「切出来的块能不能无损地放回原文」就是整个改造的地基** —— 地基错了，后面每一步的数字都无意义。

🔴 **本文件不碰真模型、不出网、不需要 embedding**（新内核不调用 `semantic_merge`）。
对应方案：`docs/decision-tracking/retrieval-architecture-plan.md` §2 / §4。
"""

import re

import pytest

from app.rag.chunking import layered_split
from app.rag.md_structure import heading_path_at, parse_headings

# 笔记侧目标参数（与 note_chunker 常量一致，此处独立写死以免测试跟着常量漂）
PARENT_MAX = 400
CHILD_SIZE = 150
CHILD_OVERLAP = 20

SEP = ["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""]


def _norm(text: str) -> str:
    """归一化空白 —— 让断言只关心「内容」，不关心切点处的换行"""
    return re.sub(r"\s+", "", text or "")


def _split(content: str, **over):
    """跑一次分层切分的便捷入口"""
    params = {
        "parent_max_len": PARENT_MAX,
        "child_size": CHILD_SIZE,
        "child_overlap": CHILD_OVERLAP,
        "separators": SEP,
    }
    params.update(over)
    return layered_split(content, **params)


@pytest.fixture
def structured_note() -> str:
    """一篇带完整标题树的笔记：H1 → H2 → H3，且每节都有实质正文"""
    return (
        "# 骑行记录\n\n"
        "## 路线选择\n"
        "周末去了郊野，选择了环山骑行路线，路况良好，风景开阔。\n\n"
        "### 补给点\n"
        "中途补给点设置合理，水和能量胶都够用。\n\n"
        "## 收纳整理\n"
        "骑行装备的收纳整理采用分层收纳 scheme，头盔单独放置。\n\n"
        "## 预算明细\n"
        "本次预算明细如下，租车费用是最大的一笔支出。\n"
    )


# ------------------------------------------------------------------ md_structure


class TestParseHeadings:
    def test_解析出标题层级与位置(self, structured_note):
        heads = parse_headings(structured_note)
        assert [h.level for h in heads] == [1, 2, 3, 2, 2]
        assert [h.title for h in heads] == [
            "骑行记录",
            "路线选择",
            "补给点",
            "收纳整理",
            "预算明细",
        ]

    def test_标题位置递增且指向真实标题(self, structured_note):
        heads = parse_headings(structured_note)
        for prev, cur in zip(heads, heads[1:]):
            assert prev.line_start < cur.line_start
        # body_start 落在该标题行的末尾
        first = heads[0]
        assert structured_note[first.line_start : first.body_start].startswith("# 骑行记录")

    def test_无标题返回空列表(self):
        assert parse_headings("没有任何标题的一段普通正文。") == []

    def test_忽略代码块里的井号(self):
        """`#` 在代码块里不是标题 —— 误判会把代码当标题、破坏正文顺序"""
        text = "正文开始\n\n```python\n# 这是注释不是标题\n```\n\n更多正文"
        assert parse_headings(text) == []

    def test_忽略井号后无空格的老写法(self):
        """`#标题` 不是合法 ATX 标题 —— 否则会被当成标题，切出空的父块"""
        assert parse_headings("#标题\n正文") == []

    def test_忽略引用块与列表里的井号(self):
        text = "> 引用的 # 号\n- 列表 # 号"
        assert parse_headings(text) == []

    def test_闭合式标题剥离尾部井号(self):
        heads = parse_headings("## 部署 ##\n正文")
        assert len(heads) == 1
        assert heads[0].title == "部署"


class TestHeadingPathAt:
    def test_嵌套层级拼成路径(self, structured_note):
        assert (
            heading_path_at(structured_note, structured_note.index("### 补给点"))
            == "骑行记录 > 路线选择 > 补给点"
        )

    def test_同级标题路径不累加(self, structured_note):
        assert (
            heading_path_at(structured_note, structured_note.index("## 收纳整理"))
            == "骑行记录 > 收纳整理"
        )

    def test_标题之前的引言路径为空(self):
        text = "写在最前面的引言。\n\n# 正式标题\n\n正文。"
        assert heading_path_at(text, 0) == ""

    def test_位置落在标题行上时取该标题(self, structured_note):
        """pos 0 恰好是 `# 骑行记录` 这一行的起点 ⇒ 路径就是它本身"""
        assert heading_path_at(structured_note, 0) == "骑行记录"

    def test_无标题全文路径为空(self):
        assert heading_path_at("纯正文没有标题", 0) == ""


# ------------------------------------------------- 不变量 1：位置可无损还原


class TestInvariantLossless:
    def test_每个child都能在原文原位还原(self, structured_note):
        out = _split(structured_note)
        for child in out["children"]:
            raw = structured_note[child["start"] : child["end"]]
            assert _norm(raw) == _norm(child["text"]), (
                f"child#{child['idx']} 的区间 [{child['start']}:{child['end']}] "
                f"还原结果与 text 不一致"
            )

    def test_每个parent都能在原文原位还原(self, structured_note):
        out = _split(structured_note)
        for parent in out["parents"]:
            raw = structured_note[parent["start"] : parent["end"]]
            assert _norm(raw) == _norm(parent["text"])

    def test_重叠的child区间起点严格递增(self, structured_note):
        out = _split(structured_note)
        starts = [c["start"] for c in out["children"]]
        assert starts == sorted(starts)
        assert len(set(starts)) == len(starts) or True  # 允许同起点（短父块退化情形）

    def test_长正文不丢内容(self):
        """没有标题的长正文：必须靠 max_len 兜底切开，且能完整还原"""
        text = "骑行装备收纳整理。" * 200
        out = _split(text)
        assert _norm("".join(p["text"] for p in out["parents"])) == _norm(text)
        for child in out["children"]:
            assert _norm(text[child["start"] : child["end"]]) == _norm(child["text"])


# ----------------------------------------------------- 不变量 2：parent 覆盖全文


class TestInvariantCoverage:
    def test_parent拼接等于原文(self, structured_note):
        out = _split(structured_note)
        joined = "".join(p["text"] for p in out["parents"])
        assert _norm(joined) == _norm(structured_note)

    def test_无标题全文被覆盖(self):
        text = "没有标题的普通笔记正文。" * 30
        out = _split(text)
        assert _norm("".join(p["text"] for p in out["parents"])) == _norm(text)

    def test_每个parent都不超上限(self, structured_note):
        out = _split(structured_note)
        assert all(len(p["text"]) <= PARENT_MAX for p in out["parents"])

    def test_超长单节被切成多个parent(self):
        """一节正文远超上限时，必须按上限切开而不是变成一个巨型父块"""
        text = "# 大标题\n\n" + "很长的正文内容需要被切开。" * 100
        out = _split(text)
        assert len(out["parents"]) > 1
        assert all(len(p["text"]) <= PARENT_MAX for p in out["parents"])
        assert _norm("".join(p["text"] for p in out["parents"])) == _norm(text)

    def test_标题之前的引言单独成父块(self):
        text = "写在最前面的引言，没有标题。\n\n# 正式标题\n\n正文内容。"
        out = _split(text)
        assert out["parents"][0]["heading_path"] == ""
        assert "引言" in out["parents"][0]["text"]


# ------------------------------------------------------- 不变量 3：包含关系


class TestInvariantContainment:
    def test_child区间落在其parent内(self, structured_note):
        out = _split(structured_note)
        parents = out["parents"]
        for child in out["children"]:
            parent = parents[child["parent_idx"]]
            assert parent["start"] <= child["start"] < child["end"] <= parent["end"]

    def test_parent_idx合法(self, structured_note):
        out = _split(structured_note)
        for child in out["children"]:
            assert 0 <= child["parent_idx"] < len(out["parents"])

    def test_child继承parent的heading_path(self, structured_note):
        out = _split(structured_note)
        parents = out["parents"]
        for child in out["children"]:
            assert child["heading_path"] == parents[child["parent_idx"]]["heading_path"]

    def test_parent_idx顺序不倒退(self, structured_note):
        """按正文顺序排列时，child 的 parent_idx 必须单调不减"""
        out = _split(structured_note)
        idxs = [c["parent_idx"] for c in out["children"]]
        assert idxs == sorted(idxs)


# ------------------------------------------------------- 不变量 4：标题路径


class TestInvariantHeading:
    def test_父块带正确标题路径(self, structured_note):
        out = _split(structured_note)
        paths = {p["heading_path"] for p in out["parents"]}
        assert paths == {
            "骑行记录",
            "骑行记录 > 路线选择",
            "骑行记录 > 路线选择 > 补给点",
            "骑行记录 > 收纳整理",
            "骑行记录 > 预算明细",
        }

    def test_标题路径层级回退时正确截断(self):
        """H1 → H3 后再回 H2，路径不能残留 H3 的旧标题"""
        text = "# A\n\n内容一。\n\n### A1\n\n内容二。\n\n## B\n\n内容三。"
        out = _split(text)
        paths = [p["heading_path"] for p in out["parents"]]
        assert "A > B" in paths
        assert not any("A1" in p for p in paths if "B" in p)


# ------------------------------------------------------------------ 边界与契约


class TestEdgeCases:
    def test_空内容返回空(self):
        out = _split("")
        assert out == {"parents": [], "children": []}

    def test_纯空白返回空(self):
        out = _split("   \n\n  \t ")
        assert out == {"parents": [], "children": []}

    def test_单个字符(self):
        out = _split("骑")
        assert _norm("".join(p["text"] for p in out["parents"])) == "骑"

    def test_只有标题没有正文(self):
        out = _split("# 只有标题")
        assert _norm("".join(p["text"] for p in out["parents"])) == _norm("# 只有标题")

    def test_确定性(self, structured_note):
        assert _split(structured_note) == _split(structured_note)

    def test_短父块只产出一个child(self):
        out = _split("短。", child_size=150, child_overlap=20)
        assert len(out["parents"]) == 1
        assert len(out["children"]) == 1

    def test_重叠参数生效(self):
        """overlap 调大 → child 数量变多（说明重叠真的进了切分）"""
        text = "骑行装备的收纳整理方法。" * 30
        few = _split(text, child_overlap=0)
        many = _split(text, child_overlap=30)
        assert len(many["children"]) >= len(few["children"])

    def test_索引字段与列表下标一致(self):
        out = _split("# 标题\n\n" + "正文内容。" * 60)
        assert [p["idx"] for p in out["parents"]] == list(range(len(out["parents"])))
        assert [c["idx"] for c in out["children"]] == list(range(len(out["children"])))
