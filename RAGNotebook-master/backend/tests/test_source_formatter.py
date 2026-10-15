from app.rag.source_formatter import (
    assign_chunk_ids,
    build_source_id,
    build_source_item,
    derive_chunk_id,
)


def test_source_id_stable_across_content_change():
    """笔记内容修订后，只要 note_id 不变，source_id 必须保持不变（不依赖内容 hash）"""
    before = {"source_type": "note", "note_id": "n_001", "title": "红黑树"}
    after = {"source_type": "note", "note_id": "n_001", "title": "红黑树（修订版）"}
    assert build_source_id(before) == build_source_id(after)


def test_source_id_distinguishes_note_and_kb():
    """笔记与知识库文档 ID 空间可能冲突，必须带类型前缀"""
    note_meta = {"source_type": "note", "note_id": "same_id"}
    kb_meta = {"source_type": "knowledge_base", "source": "doc.pdf"}
    assert build_source_id(note_meta) != build_source_id(kb_meta, chroma_id="same_id")


def test_build_source_item_has_required_fields():
    """结构化条目必须含溯源所需的全部字段"""
    item = build_source_item(
        page_content="索引失效的常见原因",
        metadata={"source_type": "note", "note_id": "n_001", "title": "MySQL 索引"},
        chroma_id="n_001",
    )
    assert {"source_id", "source_type", "title", "snippet"} <= set(item)
    assert item["source_id"] == "note:n_001"
    assert item["source_type"] == "note"


# ---------- 知识库切片 ID（二级检索的命脉） ----------

def test_build_source_id_prefers_chunk_id_from_metadata():
    """知识库来源必须用写入时落下的 chunk_id，它是二级检索唯一的钥匙"""
    meta = {"source_type": "knowledge_base", "chunk_id": "c_abc_3", "source": "/tmp/tmp9x.md"}
    assert build_source_id(meta) == "kb:c_abc_3"


def test_build_source_id_avoids_temp_file_path_when_chunk_id_present():
    """有 chunk_id 时绝不能用临时文件路径——那指向磁盘上已被删除的文件"""
    meta = {"source_type": "knowledge_base", "chunk_id": "c_abc_0", "source": "/tmp/tmpdead.md"}
    assert "/tmp" not in build_source_id(meta)


def test_derive_chunk_id_is_stable_for_same_md5_and_index():
    """同一文件同一位置必须推导出同一个 id，否则重复上传会产生重复来源"""
    assert derive_chunk_id("md5xyz", 2, "u1") == derive_chunk_id("md5xyz", 2, "u1")


def test_derive_chunk_id_differs_by_index_and_md5():
    """同文件的不同切片、不同文件的同序号都不能撞 id"""
    assert derive_chunk_id("md5xyz", 0, "u1") != derive_chunk_id("md5xyz", 1, "u1")
    assert derive_chunk_id("md5aaa", 0, "u1") != derive_chunk_id("md5bbb", 0, "u1")


class _Doc:
    """最小 Document 替身：只需要 metadata 属性"""

    def __init__(self, metadata=None):
        self.metadata = dict(metadata or {})


def test_assign_chunk_ids_writes_metadata_and_returns_matching_ids():
    """分配的 id 必须与切片一一对应，并写进 metadata（检索侧读的就是它）"""
    docs = [_Doc(), _Doc(), _Doc()]
    ids = assign_chunk_ids(docs, "md5xyz", "u1")
    assert len(ids) == 3
    assert [d.metadata["chunk_id"] for d in docs] == ids


def test_assign_chunk_ids_preserves_existing():
    """调用方已设定 chunk_id 时不能覆盖，稳定标识优先于默认推导"""
    docs = [_Doc({"chunk_id": "my_own_id"}), _Doc()]
    ids = assign_chunk_ids(docs, "md5xyz", "u1")
    assert ids[0] == "my_own_id"
    assert ids[1] == derive_chunk_id("md5xyz", 1, "u1")


def test_assign_chunk_ids_handles_missing_metadata():
    """metadata 为 None 的切片也要能处理，不能崩"""
    doc = _Doc()
    doc.metadata = None
    ids = assign_chunk_ids([doc], "md5xyz", "u1")
    assert ids == [derive_chunk_id("md5xyz", 0, "u1")]
    assert doc.metadata["chunk_id"] == ids[0]


def test_assign_chunk_ids_empty_list():
    assert assign_chunk_ids([], "md5xyz", "u1") == []


# ---------- S2：切片 ID 必须含用户维度（多租户覆盖 bug）----------
#
# 🔴 **为什么这是 bug 而非优化**：`derive_chunk_id` 曾只由「内容 md5 + 分块序号」派生，
# 而`rag_collection` 里所有用户的文档混在同一个 collection、检索时按 metadata.user_id 过滤。
# 两个用户上传**同一份文件** ⇒ 推导出**完全相同**的 Chroma ID ⇒ 按 ID upsert ⇒
# 后灌的覆盖先灌的（连带user_id metadata 被改写）⇒ **先灌的那个用户再也检索不到自己的文件**。
#
# 实证（seed_corpus.py 的注释记录）：曾出现 evaluser 的 20 块被 admin 覆盖为 0，
# 评测的「笔记 + 知识库」双源检索直接失效。


def test_same_file_two_users_get_different_chunk_ids():
    """
    🔴 核心回归：同一份文件、两个用户，推导出的 ID **必须不同**。
    修复前两者相等 ⇒ 会互相覆盖。
    """
    alice = derive_chunk_id("md5same", 0, "alice")
    bob = derive_chunk_id("md5same", 0, "bob")

    assert alice != bob


def test_same_user_reupload_keeps_same_id():
    """
    去重语义**必须不变**：同一用户重复上传同一文件仍得同一批 ID，
    否则 md5 去重（`check_md5_hex`）与「已存在则跳过」逻辑会失效。
    """
    assert derive_chunk_id("md5same", 3, "alice") == derive_chunk_id("md5same", 3, "alice")


def test_user_dimension_is_part_of_the_hash_not_a_prefix():
    """
    user_id 必须**融进哈希**而不是简单加前缀。

    理由：加前缀虽然也能避免碰撞，但会让 ID 长度随user_id 变化，
    且不同文件在同一用户下仍可能因前缀拼接歧义而撞车（md5 与下标边界不清）。
    混哈希的写法与 `eval/seed_corpus.py` 既有做法一致。
    """
    id_a = derive_chunk_id("md5a", 0, "alice")
    assert id_a == derive_chunk_id("md5a", 0, "alice")
    # 换用户即换哈希 ⇒ 整段不同
    assert derive_chunk_id("md5a", 0, "bob") != id_a


def test_chunk_id_shape_preserved():
    """形状保持 `c_<32位hex>_<序号>` —— 前端/接口与既有数据都依赖这个形态"""
    cid = derive_chunk_id("md5xyz", 7, "alice")

    prefix, digest, index = cid.split("_")
    assert prefix == "c"
    assert len(digest) == 32
    assert int(digest, 16) >= 0  # 是合法十六进制
    assert index == "7"


def test_public_scope_has_stable_placeholder():
    """
    公共知识库（user_id 为 None）必须有一个**稳定的占位**，
    不能因为 None 而跳过混哈希 —— 否则公共库与任何用户库都可能撞 ID。
    """
    assert derive_chunk_id("md5x", 0, None) == derive_chunk_id("md5x", 0, None)
    assert derive_chunk_id("md5x", 0, None) != derive_chunk_id("md5x", 0, "alice")


def test_assign_chunk_ids_two_users_no_collision():
    """端到端：两批切片（一用户一批）分配后 ID 集合必须互不相交"""
    alice_docs = [_Doc(), _Doc()]
    bob_docs = [_Doc(), _Doc()]

    alice_ids = assign_chunk_ids(alice_docs, "identical_md5", "alice")
    bob_ids = assign_chunk_ids(bob_docs, "identical_md5", "bob")

    assert len(set(alice_ids)) == 2
    assert len(set(bob_ids)) == 2
    assert not (set(alice_ids) & set(bob_ids))


def test_seed_corpus_existing_ids_stay_valid():
    """
    🔴 **防重灌断言**：eval 语料已由 `seed_corpus.py` 用
    `md5(f"{user_id}:{md5}")` 作种子的等价写法灌入库中（88 块）。
    本次改动必须与它**完全一致**，否则那88 块会因ID 变化而需要重灌，
    评测基线（Recall@5 78.7%等）就失去可比性。

    语料 `eval/corpus.json` 第一篇知识库文档的 md5 与期望 ID 是已固化的事实。
    """
    import hashlib
    import json
    from pathlib import Path

    corpus = json.loads(Path("eval/corpus.json").read_text(encoding="utf-8"))
    first_doc = corpus["kb_docs"][0]
    content_md5 = hashlib.md5(first_doc["content"].encode("utf-8")).hexdigest()
    eval_user = "evaluser0000000000000001"

    legacy_seed = hashlib.md5(f"{eval_user}:{content_md5}".encode("utf-8")).hexdigest()
    legacy_id = f"c_{legacy_seed}_0"

    assert derive_chunk_id(content_md5, 0, eval_user) == legacy_id
