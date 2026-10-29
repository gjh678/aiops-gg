# -*- coding: utf-8 -*-
"""本地混合检索 MVP：BM25 + 向量 → RRF → 简单 rerank → 带引用输出。"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

from .chunking import Chunk, load_markdown_dir
from .scoring import (
    BM25,
    EmbeddingProvider,
    HashingEmbedder,
    Hit,
    KeywordOverlapReranker,
    Reranker,
    VectorIndex,
    rrf_fuse,
)


class HybridRetriever:
    """对本地 Markdown 知识库做离线混合检索；不联网、不调 LLM。"""

    def __init__(
        self,
        chunks: Sequence[Chunk],
        *,
        embedder: EmbeddingProvider | None = None,
        reranker: Reranker | None = None,
        bm25_k1: float = 1.5,
        bm25_b: float = 0.75,
    ) -> None:
        self.chunks = list(chunks)
        self.bm25 = BM25(self.chunks, k1=bm25_k1, b=bm25_b)
        self.embedder = embedder
        self.vector = VectorIndex(self.chunks, embedder) if (
            embedder is not None and self.chunks
        ) else None
        self.reranker = reranker

    @classmethod
    def from_dir(
        cls,
        root: str | Path,
        *,
        embedder: EmbeddingProvider | None = None,
        reranker: Reranker | None = None,
    ) -> "HybridRetriever":
        return cls(
            load_markdown_dir(root),
            embedder=embedder if embedder is not None else HashingEmbedder(),
            reranker=reranker if reranker is not None else KeywordOverlapReranker(),
        )

    def search(
        self, query: str, *, top_k: int = 5, candidates: int = 20,
    ) -> list[Hit]:
        """检索 top-k；空索引返回空列表，非法参数直接报错。"""
        query = (query or "").strip()
        if not query:
            raise ValueError("查询不能为空")
        if top_k <= 0 or candidates <= 0:
            raise ValueError("top_k 与 candidates 必须为正整数")
        if not self.chunks:
            return []

        rankings = [self.bm25.search(query, top_k=candidates)]
        if self.vector is not None:
            rankings.append(self.vector.search(query, top_k=candidates))
        fused = rrf_fuse(rankings)
        if self.reranker is not None:
            return self.reranker.rerank(query, fused, top_k)
        return fused[:top_k]


def format_hit(hit: Hit, *, snippet_chars: int = 160) -> str:
    """单条命中的人读格式，含工单号、章节、分数与引用。"""
    snippet = " ".join(hit.chunk.text.split())[:snippet_chars]
    parts = [f"{hit.chunk.citation()} {hit.chunk.title}"]
    if hit.bm25_score is not None:
        parts.append(f"bm25={hit.bm25_score:.3f}")
    if hit.vector_score is not None:
        parts.append(f"vector={hit.vector_score:.3f}")
    parts.append(f"rrf={hit.rrf_score:.4f}")
    parts.append(f"source={hit.chunk.source_path}")
    return " | ".join(parts) + f"\n    {snippet}"
