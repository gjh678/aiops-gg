"""知识库检索工具。

为什么要做成工具而不是塞进 system prompt：
- system prompt 里塞文档 = 每轮都付一次 token，且文档更新要改代码；
- 做成工具 = 按需检索，只把相关的 2–3 段拿进上下文，成本低一个数量级；
- 而且工具是惰性的：不需要知识的时候一分钱不花。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.base import BaseTool, ToolResult

_KB: Any = None
_KB_ERROR: str | None = None


def _get_kb():
    """懒加载单例。索引文件不存在时返回 None，由调用方给出明确提示。"""
    global _KB, _KB_ERROR
    if _KB is not None:
        return _KB
    if _KB_ERROR is not None:
        return None

    store_path = Path("artifacts/kb/index.json")
    if not store_path.exists():
        _KB_ERROR = f"知识库索引不存在：{store_path}，请先运行 scripts/index_kb.py"
        return None

    try:
        from rag.pipeline import KnowledgeBase

        _KB = KnowledgeBase(store_path=store_path)
    except Exception as exc:  # pragma: no cover
        _KB_ERROR = f"知识库加载失败：{type(exc).__name__}: {exc}"
        return None
    return _KB


class SearchKnowledgeTool(BaseTool):
    name = "search_knowledge"
    description = (
        "检索运维知识库（故障处置 SOP）。当你不确定某类故障的标准排查/处置流程时用它。"
        "返回带出处的文档片段，可直接作为 evidence 引用。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "用自然语言描述要查的问题"},
            "top_k": {
                "type": "integer",
                "description": "返回几条，默认 3",
                "default": 3,
                "minimum": 1,
                "maximum": 5,
            },
            "mode": {
                "type": "string",
                "enum": ["hybrid", "vector", "bm25"],
                "description": (
                    "检索模式。默认 hybrid；"
                    "问题里有精确术语（错误码、指标名、命令）时可试 bm25；"
                    "问题很口语化时 vector 通常更好"
                ),
                "default": "hybrid",
            },
            "rerank": {
                "type": "boolean",
                "description": "是否用 LLM 重排（更准，但多 2–3 秒）。默认 false；"
                "前面查过一轮但没找到合适文档时，再开这个重试一次",
                "default": False,
            },
        },
        "required": ["query"],
    }

    def __init__(self, max_chars: int = 500) -> None:
        self.max_chars = max_chars

    async def _run(
        self, query: str, top_k: int = 3, mode: str = "hybrid", rerank: bool = False
    ) -> ToolResult:
        kb = _get_kb()
        if kb is None:
            return ToolResult(ok=False, error=_KB_ERROR or "知识库不可用")
        if len(kb) == 0:
            return ToolResult(ok=False, error="知识库为空，请先建索引")

        hits = await kb.search(query, top_k=top_k, mode=mode, rerank=rerank)
        if not hits:
            return ToolResult(ok=True, data={"query": query, "hits": [], "note": "没有相关文档"})

        return ToolResult(
            ok=True,
            data={
                "query": query,
                "hits": [
                    {
                        "source": h.chunk.source,
                        "section": h.chunk.section,
                        "score": round(h.score, 5),
                        "matched_by": h.matched_by,
                        "text": h.chunk.text[: self.max_chars],
                    }
                    for h in hits
                ],
            },
        )
