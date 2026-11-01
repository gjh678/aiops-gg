"""BM25 关键词检索。

为什么向量检索不够：
- "OOMKilled"、"5xx"、"Connection refused" 这类**精确术语**，向量容易模糊掉；
- 而运维场景里，恰恰是这些关键词决定能不能找到正确文档。

中文没有空格，这里用字符 bigram 做近似分词（不引 jieba，少一个依赖）：
"磁盘空间不足" → ["磁盘", "盘空", "空间", "间不", "不足"]。
在短文本 + 专业术语场景下，bigram 的召回通常优于坏的分词器。
"""

from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    text = text.lower()
    tokens: list[str] = [m.group() for m in _TOKEN_RE.finditer(text)]
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class BM25:
    def __init__(self, docs: list[str], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.doc_tokens: list[Counter[str]] = []
        self.doc_len: list[int] = []
        df: Counter[str] = Counter()

        for doc in docs:
            toks = tokenize(doc)
            counter = Counter(toks)
            self.doc_tokens.append(counter)
            self.doc_len.append(len(toks))
            for term in counter:
                df[term] += 1

        self.n_docs = len(docs)
        self.avg_len = (sum(self.doc_len) / self.n_docs) if self.n_docs else 0.0
        # BM25 的 idf（加 0.5 平滑，避免除零与负值）
        self.idf = {
            term: math.log(1 + (self.n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def search(self, query: str, top_k: int = 10) -> list[tuple[int, float]]:
        if not self.n_docs:
            return []
        q_terms = tokenize(query)
        scores: list[tuple[int, float]] = []

        for idx, counter in enumerate(self.doc_tokens):
            dl = self.doc_len[idx] or 1
            score = 0.0
            for term in q_terms:
                tf = counter.get(term, 0)
                if not tf:
                    continue
                idf = self.idf.get(term, 0.0)
                denom = tf + self.k1 * (1 - self.b + self.b * dl / self.avg_len)
                score += idf * (tf * (self.k1 + 1)) / denom
            if score > 0:
                scores.append((idx, score))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_k]
