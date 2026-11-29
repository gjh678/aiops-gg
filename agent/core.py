"""ReAct 内核。

循环本身只有几十行，但真正的工程量在四个地方，也是面试必问的：
1. **终止条件**（四重保险）：模型给结论 / 步数上限 / 预算闸门 / 无新增信息；
2. **重复动作检测**：同样的工具 + 同样的参数，第二次就该警惕，第三次直接停；
3. **观测压缩**：工具原始返回不直接进上下文，先转摘要，否则几千行日志会撑爆窗口；
4. **可回放**：每一步的 thought / action / observation / token / 成本全部落进 Step。
"""

from __future__ import annotations

import inspect
import json
import time
import uuid
from typing import Any, Awaitable, Callable, Sequence

from agent.context import ContextPolicy, ObservationStore, build_observation_text
from agent.prompts import FORCE_CONCLUDE, FORMAT_REMINDER, SYSTEM_PROMPT, build_user_prompt
from agent.types import Diagnosis, RunResult, Step, StopReason
from llm.base import (
    Completion,
    LLMBudgetExceeded,
    LLMClient,
    LLMError,
    Message,
)
from llm.cost import CostLedger
from llm.errors import classify_llm_error
from tools.registry import ToolRegistry

StepCallback = Callable[[Step], Awaitable[None] | None]

# 强制 JSON 收口也要花钱：给最终一次调用留出预算，避免工具循环把 $0.20 用干后
# 兜底总结自己被预算闸门拒绝，工单最终以 max_steps/budget 中止。
_FINALIZE_RESERVE_RATIO = 0.25
_FINALIZE_RESERVE_MIN_USD = 0.01


def _extract_tool_call(tc: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """从 OpenAI 格式的 tool_call 里取出 (name, args, id)。"""
    fn = tc.get("function") or {}
    name = fn.get("name") or ""
    raw_args = fn.get("arguments") or "{}"
    if isinstance(raw_args, dict):
        args = raw_args
    else:
        try:
            args = json.loads(raw_args)
        except json.JSONDecodeError:
            args = {"_raw": raw_args}
    return name, args, tc.get("id") or f"call_{uuid.uuid4().hex[:8]}"


def parse_diagnosis(text: str) -> Diagnosis:
    """容错解析模型输出。模型不听话是常态，不能因此崩掉整次运行。"""
    raw = (text or "").strip()
    cleaned = raw
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        return Diagnosis(root_cause=raw[:300] or "模型未给出结论", confidence=0.0, raw_answer=raw)

    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return Diagnosis(root_cause=raw[:300], confidence=0.0, raw_answer=raw)

    evidence = data.get("evidence") or []
    if isinstance(evidence, str):
        evidence = [evidence]
    try:
        confidence = float(data.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0

    return Diagnosis(
        root_cause=str(data.get("root_cause") or "").strip() or "未命名根因",
        confidence=max(0.0, min(1.0, confidence)),
        evidence=[str(e) for e in evidence][:10],
        suggested_action=str(data.get("suggested_action") or "").strip(),
        risk=str(data.get("risk") or "unknown").lower(),
        raw_answer=raw,
        parsed=True,
    )


class ReactAgent:
    def __init__(
        self,
        llm: LLMClient,
        registry: ToolRegistry,
        *,
        system_prompt: str = SYSTEM_PROMPT,
        max_steps: int = 8,
        observation_limit: int = 1500,
        max_repeats: int = 2,
        max_format_retries: int = 1,
        context_policy: ContextPolicy = ContextPolicy.REFERENCE,
        observation_store: ObservationStore | None = None,
        on_step: StepCallback | None = None,
    ) -> None:
        self.llm = llm
        self.registry = registry
        self.system_prompt = system_prompt
        self.max_steps = max_steps
        self.observation_limit = observation_limit
        self.max_repeats = max_repeats
        self.max_format_retries = max_format_retries
        self.context_policy = context_policy
        self.observation_store = observation_store or ObservationStore()
        self.on_step = on_step

    def reset_budget(self) -> None:
        """每次运行开始前重置 run 级预算计数。

        踩过的坑：CostLedger 挂在进程级单例上，_run_usd 会一直累加。
        不重置的话，服务连续跑几次后就会误判"超预算"并拒绝所有请求
        （实测累计到 0.045 时就触发，而单次上限是 0.05）。
        """
        ledger = getattr(self.llm, "ledger", None)
        if ledger is not None and hasattr(ledger, "reset_run"):
            ledger.reset_run()

    async def run(
        self,
        query: str,
        *,
        run_id: str | None = None,
        max_steps: int | None = None,
        on_step: StepCallback | None = None,
    ) -> RunResult:
        self.reset_budget()
        run_id = run_id or uuid.uuid4().hex[:12]
        limit = max_steps or self.max_steps
        started = time.perf_counter()

        messages: list[Message] = [
            Message(role="system", content=self.system_prompt),
            Message(role="user", content=build_user_prompt(query)),
        ]
        steps: list[Step] = []
        total_cost = 0.0
        total_tokens = 0
        model_name = getattr(self.llm, "model", "")
        notes: list[str] = []
        reserve_stop = False

        seen_actions: set[str] = set()
        repeat_count = 0
        last_obs_hash: int | None = None
        same_obs_count = 0
        format_retries = 0

        status: StopReason = "max_steps"
        diagnosis = Diagnosis()
        error_payload: dict | None = None

        for index in range(1, limit + 1):
            if self._finalize_reserve_hit():
                reserve_stop = True
                notes.append("为最终 JSON 收口预留预算，提前停止工具调用")
                break
            try:
                completion = await self.llm.chat(
                    messages,
                    tools=self.registry.schemas(),
                    ledger_tag=f"run:{run_id}:step:{index}",
                )
            except LLMBudgetExceeded as exc:
                notes.append(f"预算闸门触发：{exc}")
                error_payload = classify_llm_error(exc)
                status = "budget"
                break
            except LLMError as exc:
                notes.append(f"LLM 调用失败：{type(exc).__name__}: {exc}")
                error_payload = classify_llm_error(exc)
                status = "error"
                break

            total_cost += completion.cost_usd
            total_tokens += completion.usage.total_tokens
            model_name = completion.model or model_name

            # ---- 没有工具调用 = 模型认为可以结论了 ----
            if not completion.tool_calls:
                diagnosis = parse_diagnosis(completion.text)
                if not diagnosis.parsed and format_retries < self.max_format_retries:
                    # 模型不守输出契约是常态：追加一次纠正，别直接吞下不可解析的答案
                    format_retries += 1
                    notes.append("模型未按 JSON 契约输出，已追加一次格式纠正")
                    messages.append(Message(role="assistant", content=completion.text))
                    messages.append(Message(role="user", content=FORMAT_REMINDER))
                    continue

                status = "answered"
                await self._emit(
                    Step(
                        index=index,
                        thought=completion.text[:500],
                        latency_ms=completion.latency_ms,
                        prompt_tokens=completion.usage.prompt_tokens,
                        completion_tokens=completion.usage.completion_tokens,
                        cost_usd=completion.cost_usd,
                    ),
                    on_step,
                )
                break

            messages.append(
                Message(role="assistant", content=completion.text, tool_calls=completion.tool_calls)
            )

            stop_early = False
            for tc_index, tc in enumerate(completion.tool_calls):
                name, args, call_id = _extract_tool_call(tc)
                action_key = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"

                if action_key in seen_actions:
                    repeat_count += 1
                else:
                    seen_actions.add(action_key)
                    repeat_count = 0

                result = await self.registry.call(name, args)
                observation_text = build_observation_text(
                    result.to_dict(),
                    tool=name,
                    policy=self.context_policy,
                    store=self.observation_store,
                    run_id=run_id,
                    step=index,
                    limit=self.observation_limit,
                )
                messages.append(
                    Message(role="tool", content=observation_text, tool_call_id=call_id, name=name)
                )

                step = Step(
                    index=index,
                    thought=(completion.text or "")[:500],
                    action=name,
                    action_input=args,
                    observation=result.to_dict(),
                    observation_summary=observation_text[:300],
                    latency_ms=completion.latency_ms,
                    prompt_tokens=completion.usage.prompt_tokens,
                    completion_tokens=completion.usage.completion_tokens,
                    cost_usd=completion.cost_usd,
                )
                steps.append(step)
                await self._emit(step, on_step)

                obs_hash = hash(json.dumps(result.data, sort_keys=True, ensure_ascii=False, default=str))
                if obs_hash == last_obs_hash:
                    same_obs_count += 1
                else:
                    same_obs_count = 0
                    last_obs_hash = obs_hash

                if repeat_count >= self.max_repeats:
                    notes.append(f"检测到重复动作 {repeat_count + 1} 次：{action_key[:120]}")
                    status = "no_progress"
                    stop_early = True
                if same_obs_count >= 2:
                    notes.append("连续多轮观测无新增信息，判定为原地打转")
                    status = "no_progress"
                    stop_early = True

                if stop_early:
                    # 一个 assistant message 可能带多个 tool_calls；提前停止时
                    # 必须给未执行的调用补 tool 消息，否则兜底总结会因消息序列
                    # 不完整被模型 API 以 400 拒绝。
                    for rest in completion.tool_calls[tc_index + 1:]:
                        rest_name, _, rest_call_id = _extract_tool_call(rest)
                        messages.append(
                            Message(
                                role="tool",
                                content="已跳过：检测到重复动作或无新增信息",
                                tool_call_id=rest_call_id,
                                name=rest_name,
                            )
                        )
                    break

            if stop_early:
                break

        # 步数用尽或判定原地打转、但还没拿到结论：追加一次不带工具的强制总结。
        # 之前只兜底了 max_steps，no_progress 会直接返回空 root_cause，
        # 对上游来说等于“跑完了但什么也没说”。
        if status in {"max_steps", "no_progress"} and not diagnosis.root_cause:
            fallback_reason = status
            try:
                final = await self.llm.chat(
                    [*messages, Message(role="user", content=FORCE_CONCLUDE)],
                    tools=None,
                    ledger_tag=f"run:{run_id}:conclude",
                    max_tokens=4096,
                )
                total_cost += final.cost_usd
                total_tokens += final.usage.total_tokens
                model_name = final.model or model_name
                diagnosis = parse_diagnosis(final.text)
                if diagnosis.parsed:
                    status = "answered"
                    notes.append("兜底总结已给出可解析结论")
                if fallback_reason == "max_steps":
                    if reserve_stop:
                        notes.append("预算预留后已触发兜底总结")
                    else:
                        notes.append(f"达到步数上限 {limit}，已触发兜底总结")
                else:
                    notes.append("判定为原地打转，已触发兜底总结")
            except Exception as exc:  # 兜底失败不能把整个运行搞崩
                notes.append(f"兜底总结失败：{type(exc).__name__}: {exc}")
                if error_payload is None:
                    error_payload = classify_llm_error(exc)

        if status == "max_steps" and not notes:
            notes.append(f"达到步数上限 {limit}，未给出最终结论")

        return RunResult(
            run_id=run_id,
            query=query,
            status=status,
            diagnosis=diagnosis,
            steps=steps,
            total_cost_usd=total_cost,
            total_tokens=total_tokens,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            model=model_name,
            notes=notes,
            error=error_payload,
        )

    async def _emit(self, step: Step, callback: StepCallback | None = None) -> None:
        emit = callback or self.on_step
        if emit is None:
            return
        result = emit(step)
        if inspect.isawaitable(result):
            await result

    def _finalize_reserve_hit(self) -> bool:
        ledger = getattr(self.llm, "ledger", None)
        budget = getattr(ledger, "budget_per_run_usd", None)
        if budget is None:
            return False
        try:
            budget = float(budget)
            spent = float(getattr(ledger, "run_usd", 0.0) or 0.0)
        except (TypeError, ValueError):
            return False
        reserve = max(_FINALIZE_RESERVE_MIN_USD, budget * _FINALIZE_RESERVE_RATIO)
        return budget - spent <= reserve
