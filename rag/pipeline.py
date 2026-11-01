"""混合检索：向量 + BM25，用 RRF 融合。

为什么是 RRF 而不是加权求和：
- 两种检索的分数尺度完全不同（余弦在 0–1，BM25 可以到十几），直接加权要调一个说不清道理的系数；
- RRF 只看**名次**，不需要归一化，参数只有一个 k（经验值 60），答辩时能讲清楚。

这也是"混合检索"最主流的工程做法。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rag.chunker import Chunk, chunk_markdown
from rag.embedder import Embedder
from rag.lexical import BM25
from rag.store import VectorStore


@dataclass(slots=True)
class Retrieved:
    chunk: Chunk
    score: float
    matched_by: str  # "vector" / "bm25" / "both"

    def to_dict(self) -> dict:
        return {
            "id": self.chunk.id,
            "source": self.chunk.source,
            "section": self.chunk.section,
            "score": round(self.score, 5),
            "matched_by": self.matched_by,
            "text": self.chunk.text,
        }


def rrf_fuse(rankings: list[list[tuple[int, float]]], *, k: int = 60) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion：score = Σ 1/(k + rank)。"""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, (idx, _score) in enumerate(ranking, start=1):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank)
    return sorted(fused.items(), key=lambda kv: kv[1], reverse=True)


class HybridRetriever:
    def __init__(self, store: VectorStore, *, rrf_k: int = 60) -> None:
        self.store = store
        self.rrf_k = rrf_k
        self._bm25: BM25 | None = None
        self._bm25_size = -1

    def _ensure_bm25(self) -> BM25:
        # 语料变了要重建（用 index 数量做失效判断）
        if self._bm25 is None or self._bm25_size != len(self.store):
            docs = [f"{i.chunk.section} {i.chunk.text}" for i in self.store.items]
            self._bm25 = BM25(docs)
            self._bm25_size = len(self.store)
        return self._bm25

    def search(
        self,
        query: str,
        query_vector: list[float],
        *,
        top_k: int = 5,
        mode: str = "hybrid",
        recall_k: int = 20,
    ) -> list[Retrieved]:
        if len(self.store) == 0:
            return []

        vec_hits = self.store.search(query_vector, top_k=recall_k) if mode in ("vector", "hybrid") else []
        bm25_hits = self._ensure_bm25().search(query, top_k=recall_k) if mode in ("bm25", "hybrid") else []

        if mode == "vector":
            return [Retrieved(chunk=c, score=s, matched_by="vector") for _i, c, s in vec_hits[:top_k]]
        if mode == "bm25":
            items = self.store.items
            return [
                Retrieved(chunk=items[idx].chunk, score=s, matched_by="bm25")
                for idx, s in bm25_hits[:top_k]
            ]

        # hybrid：把两路结果换成 (index, score) 再融合
        vec_idx = [(i, s) for i, _c, s in vec_hits]
        ranked = rrf_fuse([vec_idx, bm25_hits], k=self.rrf_k)

        vec_set = {i for i, _ in vec_idx}
        bm25_set = {i for i, _ in bm25_hits}

        out: list[Retrieved] = []
        for idx, score in ranked[:top_k]:
            if idx in vec_set and idx in bm25_set:
                by = "both"
            elif idx in vec_set:
                by = "vector"
            else:
                by = "bm25"
            out.append(Retrieved(chunk=self.store.items[idx].chunk, score=score, matched_by=by))
        return out


class KnowledgeBase:
    """索引 + 检索的统一入口。"""

    def __init__(
        self,
        embedder: Embedder | None = None,
        *,
        store_path: str | Path = "artifacts/kb/index.json",
        rrf_k: int = 60,
        reranker=None,
    ) -> None:
        self.embedder = embedder or Embedder()
        self.store_path = Path(store_path)
        self.store = VectorStore.load(self.store_path)
        self.retriever = HybridRetriever(self.store, rrf_k=rrf_k)
        self.reranker = reranker

    async def index_texts(self, docs: list[tuple[str, str]]) -> dict:
        """docs: [(source, text)] → 切分、向量化、入索引。"""
        all_chunks: list[Chunk] = []
        for source, text in docs:
            all_chunks.extend(chunk_markdown(text, source))

        if not all_chunks:
            return {"chunks": 0, "docs": 0, "embed_calls": 0}

        existing = {item.chunk.id for item in self.store.items}
        new_chunks = [c for c in all_chunks if c.id not in existing]
        if not new_chunks:
            return {"chunks": 0, "docs": len(docs), "embed_calls": 0, "note": "全部已存在"}

        vectors = await self.embedder.embed([c.text for c in new_chunks])
        self.store.extend(list(zip(new_chunks, vectors)))
        self.retriever = HybridRetriever(self.store, rrf_k=self.retriever.rrf_k)
        self.store.save(self.store_path)

        return {
            "docs": len(docs),
            "chunks": len(new_chunks),
            "total_chunks": len(self.store),
            "embed_calls": self.embedder.calls,
        }

    async def index_dir(self, directory: str | Path = "rag/corpus") -> dict:
        d = Path(directory)
        docs = [(p.stem, p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.md"))]
        return await self.index_texts(docs)

    async def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        mode: str = "hybrid",
        recall_k: int = 20,
        rerank: bool = False,
    ) -> list[Retrieved]:
        if len(self.store) == 0:
            return []
        qvec = (await self.embedder.embed([query]))[0]
        # 要重排就多召回几条，否则重排没有意义
        search_k = max(top_k, 8) if rerank else top_k
        hits = self.retriever.search(query, qvec, top_k=search_k, mode=mode, recall_k=recall_k)

        if rerank and hits:
            if self.reranker is None:
                from rag.rerank import LLMReranker

                self.reranker = LLMReranker()
            hits = await self.reranker.rerank(query, hits, top_k=top_k)
        return hits

    def __len__(self) -> int:
        return len(self.store)
