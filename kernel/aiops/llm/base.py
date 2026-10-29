# -*- coding: utf-8 -*-
"""LLM 层的数据契约。

刻意不依赖任何厂商 SDK：统一走 OpenAI 兼容协议，
这样换模型（DeepSeek / Qwen / Kimi / GLM / 本地 Ollama）只改 base_url + model 两个配置，
正是「模型档位对比实验」需要的能力。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ToolCall:
    """模型请求的一次工具调用。"""

    id: str
    name: str
    arguments: dict


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class LLMResponse:
    """一次 LLM 调用的归一化结果。"""

    content: str | None = None                 # 模型的自然语言输出（思考/结论）
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)

    def assistant_message(self) -> dict:
        """还原成 OpenAI 协议的 assistant 消息，用于回填对话。"""
        msg: dict = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": _dumps(tc.arguments)},
                }
                for tc in self.tool_calls
            ]
        return msg


def _dumps(obj: dict) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False)
