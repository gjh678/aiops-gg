# -*- coding: utf-8 -*-
"""四重终止条件。

Agent 死循环是工程上最容易翻车的地方（也是面试必问）。这里给四道闸门，
任意一道触发就停，且**记录是哪一道停的**——「为什么停」本身就是评测数据：

    ① FINISH        模型显式调用 finish 工具给出结论
    ② MAX_STEPS     步数上限
    ③ BUDGET        预算耗尽（token 或 费用）
    ④ TIMEOUT       墙钟超时
    ⑤ REPEAT        重复动作检测（连续若干轮做同一件事，且警告后仍不改）
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class StopReason(str, Enum):
    FINISH = "finish"
    MAX_STEPS = "max_steps"
    BUDGET_TOKENS = "budget_tokens"
    BUDGET_COST = "budget_cost"
    TIMEOUT = "timeout"
    REPEAT = "repeat_action"

    @property
    def is_clean(self) -> bool:
        """干净的结束：模型自己给出结论。其余都算「被闸门拦下」。"""
        return self is StopReason.FINISH


@dataclass
class Budget:
    max_steps: int
    timeout_s: float
    max_tokens: int
    max_cost_yuan: float

    def verdict(self, *, step: int, elapsed_s: float, tokens: int, cost_yuan: float) -> StopReason | None:
        """返回应触发的中止原因；都没触发则返回 None。

        注意顺序：先判最便宜的（步数/时间），再判预算，保证同一状态下结论稳定。
        """
        if elapsed_s >= self.timeout_s:
            return StopReason.TIMEOUT
        if step > self.max_steps:
            return StopReason.MAX_STEPS
        if tokens >= self.max_tokens:
            return StopReason.BUDGET_TOKENS
        if cost_yuan >= self.max_cost_yuan:
            return StopReason.BUDGET_COST
        return None


class RepeatDetector:
    """连续做同一件事的检测。

    判据是「调用签名完全相同」——同一工具 + 同一参数。参数里带分页/时间戳的
    情况不会误报，因为那种调用的签名并不相同。
    """

    def __init__(self, window: int = 3) -> None:
        self.window = max(2, window)
        self._recent: list[frozenset[tuple[str, str]]] = []
        self.warned = False

    def observe(self, calls: list[tuple[str, str]]) -> bool:
        """记录一轮调用，返回是否为「重复」。

        连续 window 轮签名一致 → True（第一次 True 是警告，第二次 True 才终止）。
        """
        sig = frozenset(calls)
        if not sig:
            return False
        self._recent.append(sig)
        if len(self._recent) > self.window:
            self._recent.pop(0)
        if len(self._recent) < self.window:
            return False
        return len(set(self._recent)) == 1
