"""内核用到的数据结构。

把"一次运行"完整记录成可回放的结构 —— 这是后面做评测、tracing、
以及回答"你怎么知道它诊断得对"的地基。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

StopReason = Literal[
    "answered",       # 模型给出最终结论
    "max_steps",      # 步数用尽
    "budget",         # 预算闸门拦截
    "no_progress",    # 重复动作 / 无新增信息
    "error",          # 未预期异常
]


@dataclass(slots=True)
class Step:
    index: int
    thought: str = ""
    action: str | None = None
    action_input: dict[str, Any] = field(default_factory=dict)
    observation: dict[str, Any] | None = None
    observation_summary: str = ""
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "thought": self.thought,
            "action": self.action,
            "action_input": self.action_input,
            "observation_summary": self.observation_summary,
            "latency_ms": round(self.latency_ms, 2),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": round(self.cost_usd, 8),
        }


@dataclass(slots=True)
class Diagnosis:
    """模型给出的结构化结论。字段缺失时用兜底值，不抛异常。"""

    root_cause: str = ""
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    suggested_action: str = ""
    risk: str = "unknown"
    raw_answer: str = ""
    parsed: bool = False  # 是否成功解析出结构化 JSON（内部用，不对外输出）

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_cause": self.root_cause,
            "confidence": round(self.confidence, 3),
            "evidence": self.evidence,
            "suggested_action": self.suggested_action,
            "risk": self.risk,
        }


@dataclass(slots=True)
class RunResult:
    run_id: str
    query: str
    status: StopReason
    diagnosis: Diagnosis
    steps: list[Step]
    total_cost_usd: float
    total_tokens: int
    elapsed_ms: float
    model: str = ""
    notes: list[str] = field(default_factory=list)
    # 结构化的 LLM 错误：{code,title,message,action,...}；成功时为 None
    error: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "query": self.query,
            "status": self.status,
            "model": self.model,
            "diagnosis": self.diagnosis.to_dict(),
            "steps": [s.to_dict() for s in self.steps],
            "total_cost_usd": round(self.total_cost_usd, 8),
            "total_tokens": self.total_tokens,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "notes": self.notes,
            "error": self.error or {},
        }
