"""中文分词器（BM25 用）的契约测试

背景：LangChain 的 `BM25Retriever` 默认 `preprocess_func = text.split()`（按空格切）。
中文没有空格 → 整句话只会切出 **1 个 token**（实测）→ BM25 对中文完全失效。
本模块提供字符 2-gram 分词，**零新依赖**。
"""

from app.rag.retrievers.zh_tokenizer import tokenize_zh


class TestChineseBigram:
    def test_two_char_word_kept_as_one(self):
        assert tokenize_zh("缓存") == ["缓存"]

    def test_longer_chinese_sliced_by_bigram(self):
        assert tokenize_zh("缓存没清") == ["缓存", "存没", "没清"]

    def test_single_chinese_char_kept(self):
        assert tokenize_zh("好") == ["好"]

    def test_punctuation_is_dropped(self):
        assert tokenize_zh("缓存没清，脑子也满") == [
            "缓存",
            "存没",
            "没清",
            "脑子",
            "子也",
            "也满",
        ]

    def test_chinese_punctuation_between_runs_splits_bigrams(self):
        """标点会切断中文块 —— 「快，慢」不应产生跨标点的 bigram「快慢」"""
        assert tokenize_zh("快，慢") == ["快", "慢"]


class TestAsciiTokens:
    def test_ascii_word_lowercased_as_whole_token(self):
        assert tokenize_zh("BGE Reranker") == ["bge", "reranker"]

    def test_alnum_kept(self):
        assert tokenize_zh("v2 模型") == ["v2", "模型"]

    def test_mixed_zh_en(self):
        assert tokenize_zh("用BGE重排") == ["用", "bge", "重排"]


class TestEdgeCases:
    def test_empty_string(self):
        assert tokenize_zh("") == []

    def test_none(self):
        assert tokenize_zh(None) == []

    def test_whitespace_only(self):
        assert tokenize_zh("   \n\t ") == []


class TestMultiTokenRecall:
    """分词的意义：整句不再退化成 1 个 token"""

    def test_sentence_produces_many_tokens(self):
        tokens = tokenize_zh("扫拖一体机器人的水箱容量怎么选")
        assert len(tokens) > 3
        assert "水箱" in tokens
        assert "容量" in tokens
