"""模型注册表：把"用哪个厂商的哪个模型"变成一处配置。

W2 的验收标准是"切换两个模型，成本统计误差 < 5%"。
只要改 .env 里的 LLM_PROVIDER + LLM_MODEL，其余代码一行不用动 —— 这就是这层的意义。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings, get_settings
from llm.cost import CostLedger
from llm.openai_compat import OpenAICompatibleClient


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    name: str
    base_url: str
    default_model: str
    note: str


PROVIDERS: dict[str, ProviderSpec] = {
    "deepseek": ProviderSpec(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        note="OpenAI 兼容；推理模型用 deepseek-reasoner",
    ),
    "qwen": ProviderSpec(
        name="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        note="阿里云百炼兼容模式；国内延迟低",
    ),
    "moonshot": ProviderSpec(
        name="moonshot",
        base_url="https://api.moonshot.cn/v1",
        default_model="moonshot-v1-8k",
        note="长上下文场景可用",
    ),
    "openai": ProviderSpec(
        name="openai",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        note="对照组；成本最高，只在消融实验里少量用",
    ),
    "local": ProviderSpec(
        name="local",
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5:7b",
        note="Ollama 本地推理，零 token 成本，跑批时用",
    ),
}


def get_provider(name: str) -> ProviderSpec:
    try:
        return PROVIDERS[name]
    except KeyError as exc:
        raise ValueError(
            f"未知 provider: {name}，可选：{', '.join(PROVIDERS)}"
        ) from exc


def describe_providers() -> list[dict[str, Any]]:
    return [
        {
            "name": p.name,
            "base_url": p.base_url,
            "default_model": p.default_model,
            "note": p.note,
        }
        for p in PROVIDERS.values()
    ]


def build_client(
    settings: Settings | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    ledger: CostLedger | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> OpenAICompatibleClient:
    """工厂：显式参数 > .env 配置 > provider 默认值。"""
    settings = settings or get_settings()
    provider_name = provider or settings.llm_provider
    spec = get_provider(provider_name)

    # provider 显式指定时，base_url 用该 provider 的；否则尊重 .env 里的覆盖值
    base_url = spec.base_url if provider else (settings.llm_base_url or spec.base_url)
    chosen_model = model or (
        settings.llm_model if settings.llm_model and not provider else spec.default_model
    )

    ledger = ledger or CostLedger(
        budget_per_run_usd=settings.budget_usd_per_run,
        budget_per_day_usd=settings.budget_usd_per_day,
    )

    return OpenAICompatibleClient(
        model=chosen_model,
        api_key=settings.llm_api_key,
        base_url=base_url,
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.llm_max_retries,
        ledger=ledger,
        temperature=settings.llm_temperature,
        max_tokens=settings.llm_max_tokens,
        transport=transport,
    )
