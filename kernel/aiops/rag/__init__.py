"""本地 RAG MVP（离线）：Markdown 切块、BM25、向量、RRF、rerank 与引用。"""

from .chunking import Chunk, chunk_markdown, load_markdown_dir
from .retriever import HybridRetriever, format_hit
from .scoring import (
    BM25,
    EmbeddingProvider,
    HashingEmbedder,
    Hit,
    KeywordOverlapReranker,
    Reranker,
    VectorIndex,
    rrf_fuse,
    tokenize,
)

__all__ = [
    "BM25",
    "Chunk",
    "EmbeddingProvider",
    "HashingEmbedder",
    "Hit",
    "HybridRetriever",
    "KeywordOverlapReranker",
    "Reranker",
    "VectorIndex",
    "chunk_markdown",
    "format_hit",
    "load_markdown_dir",
    "rrf_fuse",
    "tokenize",
]
