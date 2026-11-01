"""RAG 层测试（全部离线，不打 embedding API）。"""

from __future__ import annotations

import pytest

from rag.chunker import chunk_markdown
from rag.lexical import BM25, tokenize
from rag.pipeline import rrf_fuse
from rag.store import VectorStore, cosine_normalized, normalize

DOC = """# 磁盘空间不足

## 现象

根分区使用率超过 85%，应用报 No space left on device。

## 常见原因

1. 日志未轮转
2. 容器日志占满

## 排查步骤

用 du 看目录，用 df 看总量。如果 du 加起来小于 df，说明有被删除但仍被打开的文件，用 lsof +L1 确认。
"""


def test_chunker_splits_by_section():
    chunks = chunk_markdown(DOC, "disk-full")
    sections = [c.section for c in chunks]
    assert "现象" in sections
    assert "常见原因" in sections
    assert "排查步骤" in sections
    # 一级标题不应该成为一节
    assert "磁盘空间不足" not in sections


def test_chunk_text_carries_source_for_citation():
    chunks = chunk_markdown(DOC, "disk-full")
    assert all(c.text.startswith("【disk-full") for c in chunks)
    assert all(c.source == "disk-full" for c in chunks)


def test_chunk_ids_are_unique():
    chunks = chunk_markdown(DOC, "disk-full")
    assert len({c.id for c in chunks}) == len(chunks)


def test_long_section_is_packed_into_blocks():
    long_doc = "## 大节\n\n" + "\n\n".join(f"第 {i} 段内容，用来测试切分是否会把长节拆开。" * 3 for i in range(20))
    chunks = chunk_markdown(long_doc, "long", max_chars=300, overlap=40)
    assert len(chunks) > 1
    assert all(len(c.text) < 900 for c in chunks)


def test_tokenize_handles_cjk_and_ascii():
    # 连续中文会产生 bigram；被空格切开的短词只有自身
    toks = tokenize("OOMKilled 导致内存不足")
    assert "oomkilled" in toks
    assert "内存" in toks
    assert "存不" in toks  # 连续中文的 bigram
    assert "不足" in toks


def test_bm25_ranks_exact_term_first():
    docs = [
        "CPU 使用率过高，用进程工具定位",
        "磁盘空间不足，清理日志文件",
        "容器 OOMKilled 反复重启",
    ]
    bm25 = BM25(docs)
    hits = bm25.search("OOMKilled 重启")
    assert hits, "应该至少命中一条"
    assert hits[0][0] == 2  # 第三条


def test_bm25_returns_empty_for_unseen_terms():
    bm25 = BM25(["磁盘空间不足"])
    assert bm25.search("完全无关的词组zzz") == []


def test_rrf_fuse_ranks_by_reciprocal_rank():
    # 索引 0 在两路里都是第一，应该融合后排第一
    fused = rrf_fuse([[(0, 9.9), (1, 1.0)], [(0, 0.8), (2, 0.1)]], k=60)
    assert fused[0][0] == 0
    assert fused[0][1] > fused[1][1]


def test_vector_store_roundtrip(tmp_path):
    chunks = chunk_markdown(DOC, "disk-full")
    store = VectorStore()
    for i, c in enumerate(chunks):
        store.add(c, [1.0, float(i + 1), 0.5])

    path = tmp_path / "idx.json"
    store.save(path)
    loaded = VectorStore.load(path)

    assert len(loaded) == len(chunks)
    hits = loaded.search([1.0, 1.0, 0.5], top_k=1)
    assert len(hits) == 1
    assert hits[0][0] == 0  # 返回索引
    assert hits[0][2] > 0  # 相似度


def test_normalize_and_cosine():
    a = normalize([3.0, 4.0])
    b = normalize([3.0, 4.0])
    assert cosine_normalized(a, b) == pytest.approx(1.0)
    c = normalize([-4.0, 3.0])
    assert cosine_normalized(a, c) == pytest.approx(0.0, abs=1e-6)


def test_empty_store_search_is_safe():
    assert VectorStore().search([1.0, 2.0], top_k=3) == []
