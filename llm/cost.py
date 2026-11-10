"""成本记账。

为什么单独一层：
- 面试高频问题"你的 agent 成本怎么控制"，答案不能是"大概几十块"；
- 每一次调用都要留下 (model, prompt_tokens, completion_tokens, cost) 的可审计记录；
- 预算闸门要在**调用前**拦住，而不是事后算账。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable

from llm.base import LLMBudgetExceeded, Usage


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """单价：美元 / 百万 token。"""

    input_per_1m: float
    output_per_1m: float


# 参考价（USD / 1M tokens）。价格随厂商调整，用之前对照官网校准一次。
# 这里的 key 同时用作前缀匹配，例如 deepseek-chat-2026 会命中 deepseek-chat。
PRICES: dict[str, ModelPrice] = {
    "deepseek-chat": ModelPrice(0.27, 1.10),
    "deepseek-reasoner": ModelPrice(0.55, 2.19),
    "qwen-plus": ModelPrice(0.40, 1.20),
    "qwen-turbo": ModelPrice(0.05, 0.10),
    "moonshot-v1-8k": ModelPrice(1.68, 1.68),
    "gpt-4o-mini": ModelPrice(0.15, 0.60),
    "gpt-4o": ModelPrice(2.50, 10.00),
}

# 未知模型用这个兜底：故意取高位，避免"新模型很便宜"的错觉导致预算失控
DEFAULT_PRICE = ModelPrice(1.00, 3.00)


def price_for(model: str) -> ModelPrice:
    """精确匹配优先，其次前缀匹配，最后兜底。"""
    if model in PRICES:
        return PRICES[model]
    for key, price in PRICES.items():
        if model.startswith(key):
            return price
    return DEFAULT_PRICE


def estimate_cost(model: str, usage: Usage) -> float:
    price = price_for(model)
    return (
        usage.prompt_tokens / 1_000_000 * price.input_per_1m
        + usage.completion_tokens / 1_000_000 * price.output_per_1m
    )


@dataclass(slots=True)
class CostRecord:
    model: str
    usage: Usage
    cost_usd: float
    tag: str = ""
    at: str = ""


@dataclass(slots=True)
class LedgerSnapshot:
    calls: int
    prompt_tokens: int
    completion_tokens: int
    total_usd: float
    by_model: dict[str, float]
    day: str


class CostLedger:
    """进程内累加器。真正的持久化账本留到 W9（评测）再做，这里先保证口径正确。"""

    def __init__(
        self,
        *,
        budget_per_run_usd: float | None = None,
        budget_per_day_usd: float | None = None,
        sink: Callable[[dict[str, Any]], None] | None = None,
        profile_id: str = "",
        provider: str = "",
    ) -> None:
        self.budget_per_run_usd = budget_per_run_usd
        self.budget_per_day_usd = budget_per_day_usd
        self._sink = sink
        self.profile_id = profile_id
        self.provider = provider
        self._lock = threading.Lock()
        self._records: list[CostRecord] = []
        self._run_usd = 0.0
        self._day_usd = 0.0
        self._day = date.today().isoformat()

    # ---------- 写入 ----------

    def record(self, model: str, usage: Usage, *, tag: str = "") -> CostRecord:
        cost = estimate_cost(model, usage)
        total_tokens = usage.total_tokens or (usage.prompt_tokens + usage.completion_tokens)
        with self._lock:
            self._rollover_day_if_needed()
            rec = CostRecord(
                model=model,
                usage=usage,
                cost_usd=cost,
                tag=tag,
                at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            )
            self._records.append(rec)
            self._run_usd += cost
            self._day_usd += cost
            if self._sink is not None:
                try:
                    self._sink(
                        {
                            "at": rec.at,
                            "profile_id": self.profile_id,
                            "provider": self.provider,
                            "model": model,
                            "prompt_tokens": usage.prompt_tokens,
                            "completion_tokens": usage.completion_tokens,
                            "total_tokens": total_tokens,
                            "cost_usd": cost,
                            "tag": tag,
                        }
                    )
                except Exception:
                    # 记账失败不能中断正在跑的诊断
                    pass
            return rec

    def reset_run(self) -> None:
        """每跑一次诊断调用一次，run 级预算随之重置（日预算不重置）。"""
        with self._lock:
            self._run_usd = 0.0

    # ---------- 闸门 ----------

    def ensure_within_budget(self, projected_usd: float = 0.0) -> None:
        """在发起调用前检查。projected_usd 是本次预估花费。"""
        with self._lock:
            self._rollover_day_if_needed()
            if self.budget_per_run_usd is not None:
                if self._run_usd + projected_usd > self.budget_per_run_usd:
                    raise LLMBudgetExceeded(
                        f"单次运行预算超限：已用 ${self._run_usd:.4f} + 预估 ${projected_usd:.4f} "
                        f"> 上限 ${self.budget_per_run_usd:.4f}"
                    )
            if self.budget_per_day_usd is not None:
                if self._day_usd + projected_usd > self.budget_per_day_usd:
                    raise LLMBudgetExceeded(
                        f"当日预算超限：已用 ${self._day_usd:.4f} + 预估 ${projected_usd:.4f} "
                        f"> 上限 ${self.budget_per_day_usd:.4f}"
                    )

    # ---------- 读取 ----------

    @property
    def run_usd(self) -> float:
        with self._lock:
            return self._run_usd

    @property
    def day_usd(self) -> float:
        with self._lock:
            self._rollover_day_if_needed()
            return self._day_usd

    def snapshot(self) -> LedgerSnapshot:
        with self._lock:
            self._rollover_day_if_needed()
            prompt = sum(r.usage.prompt_tokens for r in self._records)
            completion = sum(r.usage.completion_tokens for r in self._records)
            by_model: dict[str, float] = {}
            for r in self._records:
                by_model[r.model] = by_model.get(r.model, 0.0) + r.cost_usd
            return LedgerSnapshot(
                calls=len(self._records),
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_usd=sum(r.cost_usd for r in self._records),
                by_model=by_model,
                day=self._day,
            )

    def records(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "model": r.model,
                    "prompt_tokens": r.usage.prompt_tokens,
                    "completion_tokens": r.usage.completion_tokens,
                    "cost_usd": round(r.cost_usd, 8),
                    "tag": r.tag,
                    "at": r.at,
                }
                for r in self._records
            ]

    # ---------- 内部 ----------

    def _rollover_day_if_needed(self) -> None:
        today = date.today().isoformat()
        if today != self._day:
            self._day = today
            self._day_usd = 0.0
