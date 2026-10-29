# -*- coding: utf-8 -*-
"""纯 Python 检索组件：分词、BM25、hashing embedding、RRF、简单 rerank。

全部离线、确定性；hashing embedder 只用于测试向量通路，
**不是生产语义模型**，生产向量后端待接入。
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Protocol, Sequence

from .chunking import Chunk

_LATIN = re.compile(r"[a-z0-9][a-z0-9_.\-]*")
_CJK = re.compile(r"[一-鿿]")


def _index_text(chunk: Chunk) -> str:
    return f"{chunk.title}\n{chunk.section}\n{chunk.text}"


def tokenize(text: str) -> list[str]:
    """英文/数字按词，中文按单字 + 二元组；无第三方分词依赖。"""
    lowered = (text or "").lower()
    latin = _LATIN.findall(lowered)
    cjk = _CJK.findall(lowered)
    bigrams = [cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)]
    return latin + cjk + bigrams


@dataclass
class Hit:
    chunk: Chunk
    score: float
    bm25_score: float | None = None
    vector_score: float | None = None
    rrf_score: float = 0.0

    @property
    def citation(self) -> str:
        return self.chunk.citation()


class BM25:
    """标准 Okapi BM25，语料规模只有几十块，无需倒排优化。"""

    def __init__(self, chunks: Sequence[Chunk], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.chunks = list(chunks)
        self.k1 = k1
        self.b = b
        self._docs = [tokenize(_index_text(c)) for c in self.chunks]
        self._lengths = [len(d) for d in self._docs]
        self._avgdl = (sum(self._lengths) / len(self._lengths)) if self._docs else 0.0
        self._df: dict[str, int] = {}
        for doc in self._docs:
            for token in set(doc):
                self._df[token] = self._df.get(token, 0) + 1
        self._tf = [{t: d.count(t) for t in set(d)} for d in self._docs]

    def search(self, query: str, top_k: int = 10) -> list[Hit]:
        terms = tokenize(query)
        n = len(self._docs)
        scores: list[float] = []
        for idx in range(n):
            score = 0.0
            for term in terms:
                df = self._df.get(term, 0)
                if not df:
                    continue
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                tf = self._tf[idx].get(term, 0)
                dl = self._lengths[idx] or 1
                denom = tf + self.k1 * (1 - self.b + self.b * dl / (self._avgdl or 1))
                score += idf * tf * (self.k1 + 1) / denom
            scores.append(score)
        ranked = sorted(
            (Hit(chunk=c, score=s, bm25_score=s) for c, s in zip(self.chunks, scores)),
            key=lambda h: h.score, reverse=True,
        )
        return [h for h in ranked[:top_k] if h.score > 0]


class EmbeddingProvider(Protocol):
    name: str
    dimension: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """确定性哈希向量：只为离线打通向量检索与融合链路。

    **不是语义模型**，不能代表生产 embedding 质量；生产后端通过
    实现 `EmbeddingProvider` 协议接入。
    """

    name = "hashing-test-only"
    dimension = 256

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dimension
            for token in tokenize(text):
                digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
                bucket = int.from_bytes(digest[:4], "little") % self.dimension
                sign = 1.0 if digest[4] & 1 else -1.0
                vec[bucket] += sign
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        return vectors


class VectorIndex:
    def __init__(
        self,
        chunks: Sequence[Chunk],
        embedder: EmbeddingProvider,
        *,
        require_lexical_overlap: bool = True,
    ) -> None:
        self.chunks = list(chunks)
        self.embedder = embedder
        self._vectors = embedder.embed([_index_text(c) for c in self.chunks])
        # 哈希向量会因桶碰撞产生伪相似度，测试通道要求至少共享一个词；
        # 接入真正的语义 embedding 后应关闭此约束。
        self.require_lexical_overlap = require_lexical_overlap

    def search(self, query: str, top_k: int = 10) -> list[Hit]:
        if not self.chunks:
            return []
        qvec = self.embedder.embed([query])[0]
        query_terms = set(tokenize(query))
        scored = []
        for chunk, vec in zip(self.chunks, self._vectors):
            if self.require_lexical_overlap:
                if not query_terms & set(tokenize(_index_text(chunk))):
                    continue
            sim = sum(a * b for a, b in zip(qvec, vec))
            scored.append(Hit(chunk=chunk, score=sim, vector_score=sim))
        ranked = sorted(scored, key=lambda h: h.score, reverse=True)
        return [h for h in ranked[:top_k] if h.score > 0]


def rrf_fuse(rankings: Sequence[Sequence[Hit]], *, k: int = 60) -> list[Hit]:
    """Reciprocal Rank Fusion，按 chunk.id 去重合并。"""
    merged: dict[str, Hit] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            current = merged.get(hit.chunk.id)
            if current is None:
                current = Hit(
                    chunk=hit.chunk, score=0.0,
                    bm25_score=hit.bm25_score, vector_score=hit.vector_score,
                )
                merged[hit.chunk.id] = current
            if current.bm25_score is None:
                current.bm25_score = hit.bm25_score
            if current.vector_score is None:
                current.vector_score = hit.vector_score
            current.rrf_score += 1.0 / (k + rank)
            current.score = current.rrf_score
    return sorted(merged.values(), key=lambda h: h.rrf_score, reverse=True)


class Reranker(Protocol):
    def rerank(self, query: str, hits: Sequence[Hit], top_k: int) -> list[Hit]: ...


_ACTION_INTENT = ("处理", "怎么", "恢复", "解决", "处置")
_SECTION_ACTION = ("执行情况", "处置动作", "恢复", "处置")
_TEXT_ACTION = ("docker start", "已恢复", "恢复动作", "执行情况", "执行成功", "重新启动")
_SECTION_CONTEXT = ("审批", "根因", "时间线", "证据")
_OPS_TERMS = ("根因", "处置", "恢复", "重启", "审批", "处理", "修复", "停止", "故障")


class KeywordOverlapReranker:
    """轻量重排：RRF + 标题/章节命中 + 正文词覆盖 + 动作意图。

    当查询是「怎么处理 / 如何恢复」这类动作意图时，优先把包含
    「执行情况、处置动作、恢复」的章节提到前面；否则退回通用运维词覆盖。
    不是语义模型，只做可解释的加权打分；同分保留 RRF 顺序。
    """

    def __init__(
        self,
        *,
        rrf_weight: float = 0.25,
        coverage_weight: float = 0.15,
        heading_weight: float = 0.20,
        action_weight: float = 0.40,
    ) -> None:
        self.rrf_weight = rrf_weight
        self.coverage_weight = coverage_weight
        self.heading_weight = heading_weight
        self.action_weight = action_weight

    def rerank(self, query: str, hits: Sequence[Hit], top_k: int) -> list[Hit]:
        terms = set(tokenize(query))
        if not hits:
            return []
        intent = any(word in query for word in _ACTION_INTENT)
        max_rrf = max(h.rrf_score for h in hits) or 1.0
        scored = []
        for index, hit in enumerate(hits):
            chunk = hit.chunk
            body_terms = set(tokenize(_index_text(chunk)))
            heading_terms = set(tokenize(f"{chunk.title} {chunk.section}"))
            coverage = (len(terms & body_terms) / len(terms)) if terms else 0.0
            heading = (len(terms & heading_terms) / len(terms)) if terms else 0.0
            if intent:
                if any(word in chunk.section for word in _SECTION_ACTION):
                    action = 1.0
                elif any(word in chunk.section for word in _SECTION_CONTEXT):
                    # 审批/时间线等上下文章节只能算部分满足，不能因为正文
                    # 提到过 docker start 就压过真正的执行情况章节。
                    action = 0.5
                elif any(word in chunk.text for word in _TEXT_ACTION):
                    action = 0.8
                else:
                    action = 0.0
            else:
                ops_hit = sum(1 for word in _OPS_TERMS
                              if word in chunk.text or word in chunk.section)
                action = min(ops_hit, 3) / 3
            score = (
                self.rrf_weight * (hit.rrf_score / max_rrf)
                + self.coverage_weight * coverage
                + self.heading_weight * heading
                + self.action_weight * action
            )
            scored.append((score, hit.rrf_score, -index, hit))
        scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        return [item[3] for item in scored[:top_k]]
