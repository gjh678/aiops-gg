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
class StreamChunk:
    """流式响应的一小段；最后一个 chunk 可带 usage/cost。"""

    text: str = ""
    model: str = ""
    usage: Usage | None = None
    finish_reason: str | None = None
    cost_usd: float = 0.0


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


class LLMProviderError(LLMError):
    """模型服务/鉴权/配额类错误，带可被前端消费的结构化字段。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_code: str = "",
        code: str = "provider_error",
        user_message: str = "",
        retryable: bool = False,
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider_code = provider_code
        self.code = code
        self.user_message = user_message or message
        self.retryable = retryable
        self.detail = detail or message


class LLMNotConfigured(LLMProviderError):
    """没有配置 API Key，或配置不完整。"""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="not_configured",
            user_message="未配置模型密钥，请在服务端配置后再试",
        )


class LLMTimeout(LLMProviderError):
    """超时（可重试）。"""

    def __init__(self, message: str, *, code: str = "upstream_timeout") -> None:
        super().__init__(
            message,
            code=code,
            user_message="模型服务超时或不可达，请稍后重试",
            retryable=True,
        )


class LLMRateLimited(LLMProviderError):
    """429 / 限流（可重试，需退避）。"""

    def __init__(
        self,
        message: str,
        retry_after_s: float | None = None,
        *,
        status_code: int = 429,
        provider_code: str = "",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            provider_code=provider_code,
            code="rate_limited",
            user_message="模型服务限流，请稍后重试",
            retryable=True,
        )
        self.retry_after_s = retry_after_s


class LLMBudgetExceeded(LLMProviderError):
    """超出预算闸门。这是主动中断，不是故障 —— 审计里要单独标记。"""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="platform_budget_exceeded",
            user_message="平台预算已用尽，请调整预算或切换低价模型",
            retryable=False,
        )


class LLMBadRequest(LLMProviderError):
    """4xx 参数错误（不可重试）。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_code: str = "",
        code: str = "bad_request",
        user_message: str = "",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            provider_code=provider_code,
            code=code,
            user_message=user_message or "模型请求被拒绝，请检查参数或模型能力",
            retryable=False,
        )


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
