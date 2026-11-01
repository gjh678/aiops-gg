"""工具层公共抽象。

三条硬约束（后面会一再用到）：
1. 每个工具必须给出 JSON Schema —— 这是 function calling / MCP 的共同语言；
2. 返回值必须可序列化、有大小上限 —— 否则上下文会被原始数据撑爆；
3. 失败要区分"环境错"和"参数错"，前者可重试、后者不该重试。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(slots=True)
class ToolResult:
    ok: bool
    data: Any = None
    error: str | None = None
    latency_ms: float = 0.0
    truncated: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": self.ok, "latency_ms": round(self.latency_ms, 2)}
        if self.ok:
            out["data"] = self.data
        else:
            out["error"] = self.error
        if self.truncated:
            out["truncated"] = True
        if self.meta:
            out["meta"] = self.meta
        return out


class Tool(Protocol):
    name: str
    description: str
    parameters: dict[str, Any]

    async def run(self, **kwargs: Any) -> ToolResult: ...


class BaseTool:
    """提供 schema() 与计时包装，子类只需实现 _run()。"""

    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {}

    def schema(self) -> dict[str, Any]:
        """OpenAI / MCP 通用的 function 描述。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    async def run(self, **kwargs: Any) -> ToolResult:
        started = time.perf_counter()
        try:
            result = await self._run(**kwargs)
        except Exception as exc:  # 工具内部异常不往上抛，转成结构化失败
            result = ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        result.latency_ms = (time.perf_counter() - started) * 1000
        return result

    async def _run(self, **kwargs: Any) -> ToolResult:  # pragma: no cover
        raise NotImplementedError
