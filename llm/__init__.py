"""LLM 适配层。"""

from llm.base import (
    Completion,
    LLMBadRequest,
    LLMBudgetExceeded,
    LLMClient,
    LLMError,
    LLMNotConfigured,
    LLMProviderError,
    LLMRateLimited,
    LLMTimeout,
    Message,
    Usage,
)
from llm.cost import CostLedger, ModelPrice, estimate_cost, price_for
from llm.errors import classify_llm_error
from llm.openai_compat import OpenAICompatibleClient
from llm.registry import PROVIDERS, build_client, describe_providers

__all__ = [
    "Completion",
    "CostLedger",
    "LLMBadRequest",
    "LLMBudgetExceeded",
    "LLMClient",
    "LLMError",
    "LLMNotConfigured",
    "LLMProviderError",
    "LLMRateLimited",
    "LLMTimeout",
    "Message",
    "ModelPrice",
    "OpenAICompatibleClient",
    "PROVIDERS",
    "Usage",
    "build_client",
    "classify_llm_error",
    "describe_providers",
    "estimate_cost",
    "price_for",
]
