# -*- coding: utf-8 -*-
"""决策轨迹（trace）落盘。

论文的「可回放」和「稳定性方差」两个卖点都建立在这上面：
每次运行落一份完整的 JSON，包含 task / config / 逐步 thought-action-observation /
护栏事件 / 成本 / 结果。没有它，实验数据无从复算。

schema 与蓝图 §3.4 对齐，字段名保持稳定——评测 harness 按这些字段读数。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Step:
    idx: int
    thought: str = ""
    action: str = ""
    args: dict = field(default_factory=dict)
    obs_digest: str = ""
    raw_ref: str = ""
    ok: bool = True
    blocked: bool = False
    error: str | None = None
    duration_ms: int = 0
    attempts: int = 1
    deduplicated: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0


@dataclass
class Trace:
    trace_id: str
    task: dict
    config: dict
    steps: list[Step] = field(default_factory=list)
    guardrails: dict = field(default_factory=dict)
    outcome: dict = field(default_factory=dict)
    started_at: str = ""
    ended_at: str = ""
    # ---- 多岗位运行元数据：单 Agent 运行时保持默认值，旧字段一个不动 ----
    run_id: str = ""
    parent_run_id: str | None = None
    role: str | None = None
    role_phase: str | None = None
    organization: str = "single_agent"
    handoffs: list[dict] = field(default_factory=list)
    prompt_version: str = ""
    toolset_version: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class TraceRecorder:
    """累积一次运行的 trace，结束时原子写盘（先写 .tmp 再 rename，避免半截文件）。"""

    def __init__(
        self,
        trace_id: str,
        task: dict,
        config: dict,
        base_dir: str | Path,
        *,
        run_id: str = "",
        parent_run_id: str | None = None,
        role: str | None = None,
        role_phase: str | None = None,
        organization: str = "single_agent",
        handoffs: list[dict] | None = None,
        prompt_version: str = "",
        toolset_version: str = "",
    ) -> None:
        self.trace = Trace(
            trace_id=trace_id,
            task=task,
            config=config,
            run_id=run_id or trace_id,
            parent_run_id=parent_run_id,
            role=role,
            role_phase=role_phase,
            organization=organization,
            handoffs=list(handoffs or []),
            prompt_version=prompt_version,
            toolset_version=toolset_version,
        )
        self._dir = Path(base_dir) / "traces"
        self._dir.mkdir(parents=True, exist_ok=True)

    # ---- 写入 ----
    def add_step(self, step: Step) -> None:
        self.trace.steps.append(step)

    def bump_guardrail(self, key: str) -> None:
        self.trace.guardrails[key] = self.trace.guardrails.get(key, 0) + 1

    def finish(self, *, reason: str, root_cause: str | None, answer: str, metrics: dict, now: str) -> Path:
        self.trace.ended_at = now
        self.trace.outcome = {
            "stop_reason": reason,
            "root_cause": root_cause,
            "answer": answer,
            **metrics,
        }
        return self.save()

    def save(self) -> Path:
        p = self._dir / f"{self.trace.trace_id}.json"
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.trace.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(p)
        return p
