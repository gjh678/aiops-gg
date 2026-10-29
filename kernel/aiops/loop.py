# -*- coding: utf-8 -*-
"""ReAct 主循环——内核本体。

这就是「自研内核」四个字指的东西：一个可观测、可断点、可换策略的
「思考 → 行动 → 观察」状态机。约 150 行，没有黑盒。

一次 run() 的流程：
    [预算检查] → 问模型 → 判断是否 finish → 并发执行工具 → 观测入草稿 → 重复检测 → 回到开头
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from .config import Settings, resolve_data_dir
from .context import Evidence, Observation, RawStore, Scratchpad, digest
from .llm import CostLedger, LLMClient
from .prompts import build_system_prompt
from .roles import RoleRunContext
from .termination import Budget, RepeatDetector, StopReason
from .tools import ToolRegistry, ToolResult
from .trace import Step, TraceRecorder

FINISH_TOOL = "finish"

FINISH_SCHEMA = {
    "type": "function",
    "function": {
        "name": FINISH_TOOL,
        "description": "给出诊断结论并结束任务。证据充分时调用；不要反复确认同一件事。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_cause": {
                    "type": "string",
                    "description": "根因所在的服务/组件标识，例如 carts-db",
                },
                "answer": {"type": "string", "description": "面向值班人员的结论：证据链 + 处置建议"},
                "confidence": {"type": "number", "description": "0~1，你对该结论的置信度"},
            },
            "required": ["root_cause", "answer"],
        },
    },
}


class FinishArgs(BaseModel):
    root_cause: str = Field(..., description="根因服务/组件")
    answer: str = Field(..., description="结论正文")
    confidence: float = Field(0.5, ge=0.0, le=1.0)


@dataclass
class KernelResult:
    trace_id: str
    stop_reason: StopReason
    root_cause: str | None
    answer: str
    steps: int
    elapsed_s: float
    cost: dict
    guardrails: dict
    trace_path: str

    @property
    def ok(self) -> bool:
        return self.stop_reason.is_clean


def _now() -> tuple[str, float]:
    """返回 (ISO8601+08:00 字符串, monotonic 秒)。"""
    ts = datetime.now(timezone.utc).astimezone().isoformat()
    return ts, time.perf_counter()


class Kernel:
    """自研 ReAct 内核。

    依赖全部从外面注入（llm / registry / settings），所以：
      - 换模型 = 换 LLMClient
      - 换工具集 = 换 ToolRegistry
      - 换提示词 = 传 system_prompt
    这三件事正是实验里的「配置对比」变量。
    """

    def __init__(
        self,
        settings: Settings,
        llm: LLMClient,
        registry: ToolRegistry,
        *,
        system_prompt: str | None = None,
        few_shot: bool = False,
        data_dir: str | Path | None = None,
    ) -> None:
        self.s = settings
        self.llm = llm
        self.registry = registry
        self.system_prompt = system_prompt or build_system_prompt(few_shot=few_shot)
        self.data_dir = resolve_data_dir(data_dir or settings.data_dir)
        self.raw_store = RawStore(self.data_dir / "raw")

    # ------------------------------------------------------------------
    async def run(self, alert: str, *, role_context: RoleRunContext | None = None) -> KernelResult:
        """跑一次 ReAct。

        传 `role_context` 就按岗位记录 trace（三岗用）；不传则行为与以前完全一致，
        organization 默认 `single_agent`，run_id 取 trace_id。
        """
        started_iso, t0 = _now()
        trace_id = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"

        role_meta = role_context.trace_fields() if role_context is not None else {}

        recorder = TraceRecorder(
            trace_id,
            task={"type": "diagnose", "alert": alert},
            config={
                "model": self.s.model,
                "max_steps": self.s.max_steps,
                "repeat_window": self.s.repeat_window,
                "tools": self.registry.names(),
            },
            base_dir=self.data_dir,
            **role_meta,
        )
        ledger = CostLedger(model=self.s.model)
        scratch = Scratchpad(task=alert)
        detector = RepeatDetector(self.s.repeat_window)
        budget = Budget(
            max_steps=self.s.max_steps,
            timeout_s=self.s.timeout_s,
            max_tokens=self.s.max_tokens,
            max_cost_yuan=self.s.max_cost_yuan,
        )

        messages: list[dict] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": f"告警：{alert}"},
        ]
        schemas = self.registry.schemas() + [FINISH_SCHEMA]

        for step in range(1, self.s.max_steps + 1):
            # ---- ① 闸门：预算 / 超时 / 步数 ----
            verdict = budget.verdict(
                step=step,
                elapsed_s=time.perf_counter() - t0,
                tokens=ledger.total_tokens,
                cost_yuan=ledger.cost_yuan,
            )
            if verdict is not None:
                return self._close(recorder, ledger, scratch, verdict, step - 1, t0, trace_id, started_iso)

            # ---- ② 问模型 ----
            t_llm = time.perf_counter()
            resp = await self.llm.chat(messages, tools=schemas)
            latency_ms = int((time.perf_counter() - t_llm) * 1000)
            ledger.record(step, resp.usage.prompt_tokens, resp.usage.completion_tokens, latency_ms)

            # ---- ③ 显式 finish（最高优先，同一轮里若同时给了别的调用也以它为准）----
            fin = next((tc for tc in resp.tool_calls if tc.name == FINISH_TOOL), None)
            if fin is not None:
                return self._finish(
                    recorder, ledger, scratch, fin.arguments, step, latency_ms,
                    t0, trace_id, started_iso, messages,
                )

            # ---- ④ 模型没调工具 → 视作文本结论（兼容不熟 finish 协议的模型）----
            if not resp.tool_calls:
                return self._finish(
                    recorder, ledger, scratch,
                    {"root_cause": _extract_root_cause(resp.content or ""),
                     "answer": resp.content or "(模型未给出内容)"},
                    step, latency_ms, t0, trace_id, started_iso, messages,
                )

            # ---- ⑤ 并发执行（互不依赖的取证并行跑）----
            results: list[ToolResult] = await asyncio.gather(
                *(self.registry.call(tc.name, tc.arguments) for tc in resp.tool_calls)
            )

            messages.append(resp.assistant_message())

            # 每个工具调用记一条 step（对齐蓝图 trace schema）。
            # 必须逐调用记录，否则「工具调用准确率 / 无效调用率 / 参数错误率」
            # 这三项没有数据来源——它们是五维指标里「工具使用」那一维。
            for i, (tc, res) in enumerate(zip(resp.tool_calls, results)):
                raw_ref = ""
                if res.ok and res.raw:
                    raw_ref = self.raw_store.save(trace_id, step, tc.name, res.raw)

                summary = digest(res.content or "", self.s.obs_summary_chars)
                scratch.add_observation(
                    Observation(step=step, tool=tc.name, args=tc.arguments, summary=summary,
                                raw_ref=raw_ref, ok=res.ok, blocked=res.blocked,
                                duration_ms=res.duration_ms)
                )
                if res.ok and not res.blocked:
                    scratch.add_evidence(
                        Evidence(step=step, by_tool=tc.name,
                                 source=_describe(tc.name, tc.arguments),
                                 summary=summary, raw_ref=raw_ref)
                    )
                if res.blocked:
                    recorder.bump_guardrail(f"blocked_{res.risk.value}")

                recorder.add_step(Step(
                    idx=len(recorder.trace.steps) + 1,
                    thought=(resp.content or "") if i == 0 else "",
                    action=tc.name,
                    args=tc.arguments,
                    obs_digest=summary,
                    raw_ref=raw_ref,
                    ok=res.ok,
                    blocked=res.blocked,
                    error=res.error,
                    duration_ms=res.duration_ms,
                    attempts=res.attempts,
                    deduplicated=res.deduplicated,
                    # token 与延迟只挂在同一轮的第一条上，避免重复计数
                    prompt_tokens=resp.usage.prompt_tokens if i == 0 else 0,
                    completion_tokens=resp.usage.completion_tokens if i == 0 else 0,
                    latency_ms=latency_ms if i == 0 else 0,
                ))

                messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "content": res.to_message()}
                )

            # ---- ⑥ 重复动作检测 ----
            sigs = [(tc.name, repr(sorted(tc.arguments.items()))) for tc in resp.tool_calls]
            if detector.observe(sigs):
                if detector.warned:
                    return self._close(recorder, ledger, scratch, StopReason.REPEAT,
                                       step, t0, trace_id, started_iso)
                detector.warned = True
                scratch.add_note("检测到重复动作，已要求更换取证角度")
                messages.append(
                    {"role": "user",
                     "content": "你连续几轮做了相同的调用。请换一个角度取证，或直接调用 finish 给出结论。"}
                )

        return self._close(recorder, ledger, scratch, StopReason.MAX_STEPS,
                           self.s.max_steps, t0, trace_id, started_iso)

    # ------------------------------------------------------------------
    # 收尾：统一在这里落 trace，保证任何退出路径都留下证据
    # ------------------------------------------------------------------
    def _finish(self, recorder, ledger, scratch, args: dict, step, latency_ms,
                t0, trace_id, started_iso, messages) -> KernelResult:
        try:
            fa = FinishArgs(**args)
        except ValidationError:
            fa = FinishArgs(
                root_cause=args.get("root_cause") or "(未提供)",
                answer=args.get("answer") or "(模型给的 finish 参数不合法)",
            )
        recorder.add_step(Step(
            idx=len(recorder.trace.steps) + 1,
            action=FINISH_TOOL,
            args={"root_cause": fa.root_cause},
            obs_digest=(fa.answer or "")[:160],
            latency_ms=latency_ms,
        ))
        return self._close(recorder, ledger, scratch, StopReason.FINISH, step, t0,
                           trace_id, started_iso, root_cause=fa.root_cause,
                           answer=fa.answer if not fa.root_cause.startswith("(") else
                           f"{fa.answer}\n\n根因：{fa.root_cause}",
                           confidence=getattr(fa, "confidence", None))

    def _close(self, recorder, ledger, scratch, reason: StopReason, step,
               t0, trace_id, started_iso, *, root_cause=None, answer=None, confidence=None) -> KernelResult:
        elapsed = time.perf_counter() - t0
        ended_iso, _ = _now()
        if answer is None:
            answer = (
                f"未能在预算内得出结论（终止原因：{reason.value}）。"
                f"已收集 {len(scratch.evidence)} 条证据、执行 {len(scratch.observations)} 次工具调用。"
            )
        metrics = {
            "steps": len(recorder.trace.steps),
            "elapsed_s": round(elapsed, 2),
            "confidence": confidence,
            **{k: v for k, v in ledger.snapshot().items() if k != "model"},
        }
        path = recorder.finish(
            reason=reason.value, root_cause=root_cause, answer=answer,
            metrics=metrics, now=ended_iso,
        )
        recorder.trace.started_at = started_iso
        recorder.save()
        return KernelResult(
            trace_id=trace_id, stop_reason=reason, root_cause=root_cause, answer=answer,
            steps=step, elapsed_s=round(elapsed, 2), cost=ledger.snapshot(),
            guardrails=recorder.trace.guardrails, trace_path=str(path),
        )


# ---------------- 小工具 ----------------

def _describe(tool: str, args: dict) -> str:
    if not args:
        return tool
    return f"{tool}({', '.join(f'{k}={v!r}' for k, v in args.items())})"


_CAUSE_PATTERNS = [
    re.compile(r"根因(?:服务|组件)?\s*[:：]\s*([A-Za-z0-9_.\-]+)"),
    re.compile(r"root[_ ]cause\s*[:：]\s*([A-Za-z0-9_.\-]+)", re.I),
]


def _extract_root_cause(text: str) -> str | None:
    """从自由文本里尽力提取根因标识；提不到就返回 None，不硬猜。"""
    for pat in _CAUSE_PATTERNS:
        m = pat.search(text or "")
        if m:
            return m.group(1)
    return None
