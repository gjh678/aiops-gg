"""向量存储。

为什么不用向量数据库：
- 语料规模是几百个 chunk，不是百万级；
- 纯 Python 点积（向量已 L2 归一化）在这个量级是毫秒级；
- 少一个依赖、少一个要运维的进程，答辩时也少一个"为什么选它"的追问。

真的到十万级以上再换 FAISS / Qdrant，那时候有 benchmark 数据支撑选型。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from rag.chunker import Chunk


def normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine_normalized(a: list[float], b: list[float]) -> float:
    """两边都已归一化时，点积即余弦相似度。"""
    return sum(x * y for x, y in zip(a, b))


@dataclass(slots=True)
class IndexedItem:
    chunk: Chunk
    vector: list[float]

    def to_dict(self) -> dict:
        return {"chunk": self.chunk.to_dict(), "vector": self.vector}


class VectorStore:
    def __init__(self) -> None:
        self.items: list[IndexedItem] = []

    def add(self, chunk: Chunk, vector: list[float]) -> None:
        self.items.append(IndexedItem(chunk=chunk, vector=normalize(vector)))

    def extend(self, pairs: list[tuple[Chunk, list[float]]]) -> None:
        for chunk, vec in pairs:
            self.add(chunk, vec)

    def search(self, query_vector: list[float], top_k: int = 10) -> list[tuple[int, Chunk, float]]:
        """返回 (索引, chunk, 相似度)。带索引是为了让混合检索能按位置融合两路结果。"""
        if not self.items:
            return []
        q = normalize(query_vector)
        scored = [
            (i, item.chunk, cosine_normalized(q, item.vector))
            for i, item in enumerate(self.items)
        ]
        scored.sort(key=lambda x: x[2], reverse=True)
        return scored[:top_k]

    def __len__(self) -> int:
        return len(self.items)

    # ---------- 持久化 ----------

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps([i.to_dict() for i in self.items], ensure_ascii=False),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: str | Path) -> "VectorStore":
        p = Path(path)
        store = cls()
        if not p.exists():
            return store
        for row in json.loads(p.read_text(encoding="utf-8")):
            c = row["chunk"]
            store.items.append(
                IndexedItem(
                    chunk=Chunk(id=c["id"], text=c["text"], source=c["source"], section=c["section"]),
                    vector=row["vector"],
                )
            )
        return store
