"""LLM 层的公共数据模型与异常。

设计原则：
1. 上层（agent / tools）只依赖这里的抽象，不依赖具体厂商 SDK —— 换模型只改配置；
2. Usage 必须结构化，否则成本记账无法审计（面试会问"你的成本怎么算的"）；
3. 异常分类型，因为重试策略要对不同错误区别对待（429 该退避，400 不该重试）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, Sequence

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(slots=True)
class Message:
    role: Role
    content: str = ""
    name: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None

    def to_api(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.name:
            payload["name"] = self.name
        if self.tool_calls:
            payload["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        return payload


@dataclass(slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_api(cls, raw: dict[str, Any] | None) -> "Usage":
        raw = raw or {}
        prompt = int(raw.get("prompt_tokens") or 0)
        completion = int(raw.get("completion_tokens") or 0)
        total = int(raw.get("total_tokens") or (prompt + completion))
        return cls(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )


@dataclass(slots=True)
class Completion:
    text: str
    model: str
    usage: Usage
    finish_reason: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    attempts: int = 1


# ---------------- 异常 ----------------


class LLMError(Exception):
    """LLM 调用失败的基类。"""


class LLMNotConfigured(LLMError):
    """没有配置 API Key，或配置不完整。"""


class LLMTimeout(LLMError):
    """超时（可重试）。"""


class LLMRateLimited(LLMError):
    """429 / 限流（可重试，需退避）。"""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class LLMBudgetExceeded(LLMError):
    """超出预算闸门。这是主动中断，不是故障 —— 审计里要单独标记。"""


class LLMBadRequest(LLMError):
    """4xx 参数错误（不可重试）。"""


class LLMClient(Protocol):
    """所有模型客户端必须实现的最小接口。"""

    model: str

    async def chat(
        self,
        messages: Sequence[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion: ...
