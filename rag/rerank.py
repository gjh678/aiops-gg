"""LLM 重排（LLM-as-reranker）。

为什么自己实现而不是用厂商 rerank API：
- DashScope 的 gte-rerank 端点对本账号返回 403（未开通），兼容模式也不支持；
- 用现成的 chat 模型做重排，效果够用、成本可控（一次几百 token），且不引入新依赖；
- 面试时能讲清"cross-encoder 与 LLM-as-reranker 的取舍"。

代价：每次多一次 LLM 调用，延迟增加 2–3 秒。所以只在 top_k 候选上做，不对全库做。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.logging import get_logger
from llm.base import LLMClient, Message

logger = get_logger(__name__)

RERANK_PROMPT = """你是检索结果重排器。判断每个候选文档与用户问题的相关性，打 0-10 分。

评分标准：
- 9-10：直接回答了问题，是目标文档
- 6-8：高度相关，能提供关键信息
- 3-5：部分相关，只沾边
- 0-2：不相关

只输出 JSON 数组，不要解释。格式：[{"id": 1, "score": 9}, {"id": 2, "score": 3}]

用户问题：{query}

候选文档：
{candidates}"""


class LLMReranker:
    def __init__(
        self,
        llm: LLMClient | None = None,
        *,
        max_candidates: int = 8,
        max_chars: int = 220,
    ) -> None:
        self._llm = llm
        self.max_candidates = max_candidates
        self.max_chars = max_chars

    def _get_llm(self) -> LLMClient:
        if self._llm is None:
            from llm.registry import build_client

            self._llm = build_client()
        return self._llm

    async def rerank(self, query: str, hits: list[Any], top_k: int = 3) -> list[Any]:
        """hits 是 Retrieved 列表；返回按 LLM 打分重排后的前 top_k 条。"""
        if len(hits) <= 1:
            return hits[:top_k]

        candidates = hits[: self.max_candidates]
        blocks = []
        for i, h in enumerate(candidates, 1):
            snippet = h.chunk.text[: self.max_chars].replace("\n", " ")
            blocks.append(f"[{i}] {snippet}")

        # 注意：这里不能用 str.format()，prompt 里的 JSON 示例 {"id": 1} 会被当成占位符
        prompt = RERANK_PROMPT.replace("{query}", query).replace(
            "{candidates}", "\n".join(blocks)
        )

        try:
            completion = await self._get_llm().chat(
                [Message(role="user", content=prompt)],
                temperature=0.0,
                max_tokens=512,
                ledger_tag="rerank",
            )
            scores = self._parse_scores(completion.text, len(candidates))
        except Exception as exc:  # 重排失败不能影响主流程
            logger.warning("rerank failed, fallback to original order: %s", exc)
            return hits[:top_k]

        if not scores:
            return hits[:top_k]

        # 按 LLM 分数降序，同分保持原顺序（稳定排序）
        order = sorted(range(len(candidates)), key=lambda i: (-scores.get(i + 1, 0), i))
        reranked = []
        for idx in order:
            h = candidates[idx]
            h.score = scores.get(idx + 1, 0) / 10.0  # 分数归一化，便于展示
            h.matched_by = (h.matched_by or "") + "+rerank"
            reranked.append(h)
        return reranked[:top_k]

    @staticmethod
    def _parse_scores(text: str, n: int) -> dict[int, float]:
        """容错解析模型输出。模型经常加代码块或解释文字。"""
        if not text:
            return {}
        cleaned = text.strip()
        start, end = cleaned.find("["), cleaned.rfind("]")
        if start == -1 or end <= start:
            return {}
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            # 退一步：用正则捞 id/score 对
            pairs = re.findall(r'"id"\s*:\s*(\d+)\s*,\s*"score"\s*:\s*([\d.]+)', cleaned)
            data = [{"id": int(a), "score": float(b)} for a, b in pairs]

        scores: dict[int, float] = {}
        for item in data:
            try:
                idx = int(item.get("id"))
                score = float(item.get("score"))
            except (TypeError, ValueError, AttributeError):
                continue
            if 1 <= idx <= n:
                scores[idx] = max(0.0, min(10.0, score))
        return scores
