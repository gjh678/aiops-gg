"""模型档位（profile）定义。

一个 profile = provider + model + endpoint + 用哪个环境变量取 Key + 价格/能力。
这里只放“非秘密”信息；Key 永远从服务端环境变量读取，不落库、不下发前端。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class LLMProfile:
    id: str
    label: str
    provider: str
    model: str
    base_url: str
    api_key_env: str
    api_key_fallback: str = ""
    input_per_1m: float = 1.0
    output_per_1m: float = 3.0
    price_known: bool = True
    supports_json: bool = True
    supports_tools: bool = True
    api_key_required: bool = True
    note: str = ""

    def to_public_dict(self, *, key_configured: bool | None = None) -> dict[str, Any]:
        data = asdict(self)
        # 永远不要下发 Key 或 Key 的值；只告诉前端“是否已配置”。
        data.pop("api_key_env", None)
        data.pop("api_key_fallback", None)
        data["key_configured"] = bool(key_configured) if key_configured is not None else False
        data["price"] = {
            "input_per_1m": self.input_per_1m,
            "output_per_1m": self.output_per_1m,
            "currency": "USD",
            "known": self.price_known,
        }
        return data


BUILTIN_PROFILES: tuple[LLMProfile, ...] = (
    LLMProfile(
        id="qwen-plus",
        label="Qwen Plus",
        provider="qwen",
        model="qwen-plus",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="QWEN_API_KEY",
        api_key_fallback="LLM_API_KEY",
        input_per_1m=0.40,
        output_per_1m=1.20,
        note="默认档；国内延迟低，支持工具调用",
    ),
    LLMProfile(
        id="qwen-turbo",
        label="Qwen Turbo",
        provider="qwen",
        model="qwen-turbo",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="QWEN_API_KEY",
        api_key_fallback="LLM_API_KEY",
        input_per_1m=0.05,
        output_per_1m=0.10,
        note="低成本档；切换前必须跑 JSON/工具冒烟",
    ),
    LLMProfile(
        id="deepseek-chat",
        label="DeepSeek Chat",
        provider="deepseek",
        model="deepseek-chat",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        input_per_1m=0.27,
        output_per_1m=1.10,
        note="低成本对照档；需要单独的 DeepSeek Key",
    ),
    LLMProfile(
        id="deepseek-reasoner",
        label="DeepSeek Reasoner",
        provider="deepseek",
        model="deepseek-reasoner",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        input_per_1m=0.55,
        output_per_1m=2.19,
        note="推理档；更贵，适合复杂根因对照",
    ),
    LLMProfile(
        id="deepseek-v4-flash",
        label="DeepSeek V4 Flash",
        provider="deepseek",
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        input_per_1m=1.0,
        output_per_1m=3.0,
        price_known=False,
        note="已验证可用；价格未登记，成本按保守价估算",
    ),
    LLMProfile(
        id="moonshot-v1-8k",
        label="Moonshot 8K",
        provider="moonshot",
        model="moonshot-v1-8k",
        base_url="https://api.moonshot.cn/v1",
        api_key_env="MOONSHOT_API_KEY",
        input_per_1m=1.68,
        output_per_1m=1.68,
        note="长上下文备选；需要单独的 Moonshot Key",
    ),
    LLMProfile(
        id="gpt-4o-mini",
        label="GPT-4o mini",
        provider="openai",
        model="gpt-4o-mini",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        input_per_1m=0.15,
        output_per_1m=0.60,
        note="对照组；需要可访问 OpenAI 的网络与 Key",
    ),
    LLMProfile(
        id="local-qwen2.5-7b",
        label="本地 Qwen2.5 7B",
        provider="local",
        model="qwen2.5:7b",
        base_url="http://127.0.0.1:11434/v1",
        api_key_env="",
        api_key_required=False,
        input_per_1m=0.0,
        output_per_1m=0.0,
        supports_json=True,
        supports_tools=True,
        note="Ollama 本地推理；零 token 成本，速度取决于 VM",
    ),
)


def profile_map() -> dict[str, LLMProfile]:
    return {p.id: p for p in BUILTIN_PROFILES}


def provider_specs() -> dict[str, dict[str, Any]]:
    """按 provider 汇总发现模型所需的信息（不包含 Key 值）。"""
    specs: dict[str, dict[str, Any]] = {}
    for profile in BUILTIN_PROFILES:
        if profile.provider in specs:
            continue
        specs[profile.provider] = {
            "provider": profile.provider,
            "label": {
                "qwen": "Qwen",
                "deepseek": "DeepSeek",
                "moonshot": "Moonshot",
                "openai": "OpenAI",
                "local": "Local",
            }.get(profile.provider, profile.provider.title()),
            "base_url": profile.base_url,
            "api_key_env": profile.api_key_env,
            "api_key_fallback": profile.api_key_fallback,
            "api_key_required": profile.api_key_required,
        }
    return specs
