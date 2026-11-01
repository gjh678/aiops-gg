"""Embedding 客户端（DashScope / OpenAI 兼容协议）。

要点：
- 批量提交（DashScope 单次上限 10 条），否则一条一请求会慢到不可用；
- 本地缓存：同一段文本只花一次钱，重建索引时命中缓存；
- 缓存按内容 hash，不按 id —— 文档改名不会失效。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import httpx

from app.config import get_settings
from app.logging import get_logger

logger = get_logger(__name__)


class EmbeddingError(Exception):
    pass


class Embedder:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = "text-embedding-v3",
        batch_size: int = 10,
        cache_path: str | Path = "artifacts/embed_cache.json",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.llm_api_key
        self.base_url = (base_url or settings.llm_base_url).rstrip("/")
        self.model = model
        self.batch_size = batch_size
        self.cache_path = Path(cache_path)
        self._transport = transport
        self._cache: dict[str, list[float]] = {}
        self._load_cache()
        self.calls = 0  # 实际产生的 API 调用批次数，用于成本核算

    # ---------- 缓存 ----------

    def _load_cache(self) -> None:
        if self.cache_path.exists():
            try:
                self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self._cache = {}

    def save_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps(self._cache, ensure_ascii=False), encoding="utf-8"
        )

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    # ---------- 主接口 ----------

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if not self.api_key:
            raise EmbeddingError("未配置 LLM_API_KEY，无法调用 embedding")

        # 先查缓存
        pending: list[tuple[int, str]] = []
        for idx, text in enumerate(texts):
            if self._key(text) not in self._cache:
                pending.append((idx, text))

        if pending:
            vectors = await self._embed_batches([t for _, t in pending])
            for (idx, text), vec in zip(pending, vectors):
                self._cache[self._key(text)] = vec
            self.save_cache()

        return [self._cache[self._key(t)] for t in texts]

    async def _embed_batches(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(
            base_url=self.base_url, timeout=httpx.Timeout(60.0), transport=self._transport
        ) as client:
            for start in range(0, len(texts), self.batch_size):
                batch = texts[start : start + self.batch_size]
                payload = {"model": self.model, "input": batch}

                last_exc: Exception | None = None
                for attempt in range(3):
                    try:
                        resp = await client.post("/embeddings", headers=headers, json=payload)
                        if resp.status_code == 429 or resp.status_code >= 500:
                            raise EmbeddingError(f"HTTP {resp.status_code}")
                        if resp.status_code >= 400:
                            raise EmbeddingError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                        data = resp.json()
                        self.calls += 1
                        # 兼容不同返回顺序：按 index 排序
                        items = sorted(data["data"], key=lambda d: d.get("index", 0))
                        out.extend([item["embedding"] for item in items])
                        last_exc = None
                        break
                    except (EmbeddingError, httpx.TransportError) as exc:
                        last_exc = exc
                        await asyncio.sleep(0.6 * (2**attempt))
                if last_exc is not None:
                    raise EmbeddingError(f"embedding 失败：{last_exc}")
        return out
