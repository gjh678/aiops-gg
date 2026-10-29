# -*- coding: utf-8 -*-
"""成本记账。

论文要出「准确率 vs 单次成本 vs 耗时」曲线，所以每一次 LLM 调用都必须记账，
且账要能归因到单个案例（由 TraceRecorder 负责落盘）。

价格单位：元 / 百万 token。**价格会变，跑实验前请核对官方价目页。**
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 元 / 百万 token（输入, 输出）。2026-09 口径，仅作默认值。
PRICES: dict[str, tuple[float, float]] = {
    "deepseek-chat": (1.0, 2.0),
    "deepseek-reasoner": (4.0, 16.0),
    "qwen-plus": (0.8, 2.0),
    "moonshot-v1-8k": (12.0, 12.0),
    "glm-4-flash": (0.0, 0.0),          # 免费档，用于「平价模型」对照组
    "__default__": (1.0, 2.0),          # 未知模型按此估算，并在账本上标记估算
}


@dataclass
class CostLedger:
    """累加型账本。一次任务一个实例，跑完写进 trace。"""

    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0
    estimated: bool = False             # 模型不在价目表里 → 费用是估算值
    per_call: list[dict] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def cost_yuan(self) -> float:
        pin, pout = PRICES.get(self.model, PRICES["__default__"])
        return round(
            self.prompt_tokens / 1_000_000 * pin + self.completion_tokens / 1_000_000 * pout, 6
        )

    def record(self, step: int, prompt_tokens: int, completion_tokens: int, latency_ms: int) -> None:
        self.calls += 1
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        if self.model not in PRICES:
            self.estimated = True
        self.per_call.append(
            {
                "step": step,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "latency_ms": latency_ms,
                "cost_yuan": self._call_cost(prompt_tokens, completion_tokens),
            }
        )

    def _call_cost(self, pin: int, pout: int) -> float:
        in_p, out_p = PRICES.get(self.model, PRICES["__default__"])
        return round(pin / 1_000_000 * in_p + pout / 1_000_000 * out_p, 6)

    def snapshot(self) -> dict:
        return {
            "model": self.model,
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_yuan": self.cost_yuan,
            "cost_is_estimate": self.estimated,
        }
