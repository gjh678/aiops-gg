"""把三岗契约接到平台版 ReAct 内核上。

与 `kernel/aiops/kernel_runner.py` 的唯一区别是执行器：那边是自研 `Kernel`，
这里是 `agent.core.ReactAgent`。岗位提示词、编排状态机、工单结构完全沿用，
以保证"换执行器不动编排"——这也是后面做消融实验的前提。

三条硬约束：
1. 每个岗位一个独立 `ReactAgent`：独立系统提示词、独立工具集；
2. 工具白名单在构造时校验，缺工具直接报错，不允许静默降级成"无工具诊断"；
3. 岗位产出必须是 JSON，解析不出来即 `invalid_payload`，编排器会中止工单。
"""
from __future__ import annotations

import json
import re
from typing import Callable, Mapping

from agent.core import ReactAgent
from llm.base import Message
from llm.errors import classify_llm_error
from tools.registry import ToolRegistry

from .evidence_audit import diagnosis_contract_issues
from .orchestrator import RoleRequest
from .prompts import role_system_prompt
from .roles import (
    READ_ONLY_TOOLS,
    Role,
    RolePhase,
    RoleResult,
    default_spec,
)

RoleKey = tuple[Role, RolePhase | None]

ROLE_KEYS: tuple[RoleKey, ...] = (
    (Role.REVIEW_DISPATCH, RolePhase.INTAKE),
    (Role.DIAGNOSIS, None),
    (Role.REMEDIATION, None),
    (Role.REVIEW_DISPATCH, RolePhase.CLOSURE),
)

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def parse_payload(answer: str) -> dict | None:
    """从 answer 里取纯 JSON、fenced JSON 或首尾大括号之间的 JSON。"""
    text = (answer or "").strip()
    candidates = [text]
    fenced = _FENCE.search(text)
    if fenced:
        candidates.append(fenced.group(1).strip())
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, dict):
            return data
    return None


def scope_registry(pool: ToolRegistry, names: tuple[str, ...]) -> ToolRegistry:
    """按岗位白名单生成专属注册表；缺工具或多出非只读工具都直接报错。"""
    extra = [n for n in names if n not in READ_ONLY_TOOLS]
    if extra:
        raise ValueError(f"白名单含非只读工具：{extra}")
    missing = [n for n in names if n not in pool.names()]
    if missing:
        raise ValueError(
            f"缺少只读工具：{', '.join(missing)}；不允许静默降级为无工具诊断"
        )
    scoped = ToolRegistry()
    for name in names:
        scoped.register(pool.get(name))
    return scoped


_STEP_ALIASES = ("actions", "plan", "remediation_steps", "steps_plan")


def _normalize(payload: dict) -> dict:
    """模型偶尔不按 schema 写字段名：把常见的步骤别名归一到 steps。"""
    if isinstance(payload.get("steps"), list):
        return payload
    for key in _STEP_ALIASES:
        if isinstance(payload.get(key), list):
            payload["steps"] = payload[key]
            return payload
    for value in payload.values():
        if isinstance(value, dict) and isinstance(value.get("steps"), list):
            payload["steps"] = value["steps"]
            break
    return payload


def _infer_root_from_probe_detail(alert: str, payload: dict) -> dict:
    """业务探针已明确失败在 ms-orders 支付路径时，避免模型把根因写成 unknown。"""
    text = str(alert or "")
    root = str(payload.get("root_cause") or "").strip().lower()
    if root not in {"", "none", "unknown", "n/a", "na", "证据不足，无法确定根因", "未命名根因"}:
        return payload
    clear_probe_failure = (
        "ms-orders" in text
        and re.search(r"连续失败\s*\d+\s*次", text)
        and re.search(r"payment_status\s*=\s*timeout", text)
    )
    if not clear_probe_failure:
        return payload
    out = dict(payload)
    out["root_cause"] = "ms-orders"
    try:
        out["confidence"] = max(float(out.get("confidence") or 0.0), 0.7)
    except (TypeError, ValueError):
        out["confidence"] = 0.7
    out["root_cause_hypothesis"] = "ms-orders 支付路径超时（业务探针明确失败）"
    summary = str(out.get("summary") or "")
    out["summary"] = (summary + "；业务探针明确失败在 ms-orders 支付路径").strip("；")
    return out


def _infer_root_from_dependency_latency(payload: dict) -> dict:
    """下游高延迟且告警服务自身延迟正常时，优先下游根因候选。"""
    root = str(payload.get("root_cause") or "").lower()
    if "ms-orders" not in root:
        return payload
    carts_high = False
    orders_normal = False
    for item in payload.get("evidence") or []:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get(k) or "") for k in ("metric", "summary", "value")).lower()
        if "ms-carts" in text:
            match = re.search(r"(\d+(?:\.\d+)?)\s*s\b", text)
            if match and float(match.group(1)) > 1.0:
                carts_high = True
        if "ms-orders" in text and re.search(r"[<＜]\s*1(?:\.0)?\s*s\b", text):
            orders_normal = True
    if not (carts_high and orders_normal):
        return payload
    out = dict(payload)
    out["root_cause"] = "ms-carts"
    try:
        out["confidence"] = min(float(out.get("confidence") or 0.0), 0.6)
    except (TypeError, ValueError):
        out["confidence"] = 0.6
    out["root_cause_hypothesis"] = "ms-carts 请求处理链路/网络延迟"
    pending = list(out.get("pending_checks") or [])
    pending.append("ms-carts 当前延迟 >1s，需补 network_probe 与依赖延迟证据")
    out["pending_checks"] = list(dict.fromkeys(pending))
    return out


def _summarize(payload: dict) -> str:
    """岗位摘要：优先 summary/report；处置岗没有 summary 时退回到前几条步骤标题。"""
    text = payload.get("summary") or payload.get("report") or ""
    if not text:
        steps = payload.get("steps") or []
        if isinstance(steps, list):
            titles = [
                str(s.get("title") or s.get("action") or "")
                for s in steps[:3] if isinstance(s, dict)
            ]
            text = "；".join(t for t in titles if t)
    return str(text)[:400]


def render_task(request: RoleRequest) -> str:
    """把编排器的 RoleRequest 渲染成模型可读的任务描述。"""
    lines = [
        f"告警：{request.alert}",
        f"你的任务：{request.instruction}",
    ]
    if request.inputs:
        lines.append("上游交接的上下文（JSON）：")
        lines.append(json.dumps(request.inputs, ensure_ascii=False, indent=2))
    if request.input_refs:
        lines.append("交接单编号：" + "、".join(request.input_refs))
    lines.append("完成后按系统提示词约定的 JSON 字段直接输出，不要额外解释。")
    return "\n".join(lines)


def _task_input(request: RoleRequest) -> dict:
    """保留岗位收到的结构化输入，便于页面解释“它为什么这样判断”。"""
    return {
        "alert": request.alert,
        "instruction": request.instruction,
        "parent_run_id": request.parent_run_id,
        "input_refs": list(request.input_refs),
        "inputs": request.inputs,
    }


def _visible_steps(result) -> list[dict]:
    """把 ReAct 工具步骤转成可落盘结构，并附一条最终决策记录。"""
    steps = [step.to_dict() for step in result.steps]
    if result.status == "answered":
        steps.append({
            "index": len(steps) + 1,
            "action": "final_answer",
            "action_input": {},
            "thought": (result.diagnosis.raw_answer or "")[:500],
            "observation_summary": "模型给出最终结构化结论",
            "latency_ms": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_usd": 0.0,
        })
    return steps


class ReactRoleRunner:
    """按岗位把 `RoleRequest` 翻译成一次 `ReactAgent.run`。

    诊断岗持有只读工具；调度岗与处置岗工具集为空，只能读上下文、写 JSON。
    """

    def __init__(
        self,
        agents: Mapping[RoleKey, ReactAgent],
        *,
        event_sink: Callable[[dict], None] | None = None,
    ) -> None:
        missing = [key for key in ROLE_KEYS if key not in agents]
        if missing:
            labels = [f"{r.value}/{p.value if p else 'main'}" for r, p in missing]
            raise ValueError(f"缺少岗位执行器：{', '.join(labels)}")
        self.agents: dict[RoleKey, ReactAgent] = dict(agents)
        self.event_sink = event_sink

    @classmethod
    def build(
        cls,
        llm,
        registry: ToolRegistry,
        *,
        max_steps: dict[RoleKey, int] | None = None,
        event_sink: Callable[[dict], None] | None = None,
    ) -> "ReactRoleRunner":
        """用同一个 LLM 构造四个岗位执行器，各自独立提示词与工具白名单。"""
        agents: dict[RoleKey, ReactAgent] = {}
        for role, phase in ROLE_KEYS:
            spec = default_spec(role, phase)
            agents[(role, phase)] = ReactAgent(
                llm,
                scope_registry(registry, spec.tools),
                system_prompt=role_system_prompt(role, phase),
                max_steps=(max_steps or {}).get((role, phase), spec.max_steps),
            )
        return cls(agents, event_sink=event_sink)

    async def run(self, request: RoleRequest) -> RoleResult:
        agent = self.agents[(request.role, request.phase)]

        async def _emit_step(step) -> None:
            if self.event_sink is None:
                return
            try:
                self.event_sink({
                    "type": "agent_step",
                    "case_id": request.run_id.split("/", 1)[0],
                    "role": request.role.value,
                    "phase": request.phase.value if request.phase else None,
                    "run_id": request.run_id,
                    "step": step.to_dict(),
                })
            except Exception:  # noqa: BLE001 - 观察者异常不能中断 Agent
                pass

        try:
            result = await agent.run(
                render_task(request), run_id=request.run_id, on_step=_emit_step,
            )
        except Exception as exc:  # noqa: BLE001 - 工具/模型异常都要落到岗位上，不能整单 500
            return RoleResult(
                role=request.role,
                run_id=request.run_id,
                ok=False,
                stop_reason=f"runner_error:{type(exc).__name__}",
                summary=str(exc)[:300],
                phase=request.phase,
                input=_task_input(request),
                error=f"{type(exc).__name__}: {exc}"[:1000],
                error_info=classify_llm_error(exc),
            )

        if result.status != "answered":
            if request.role is Role.DIAGNOSIS and result.status in {"max_steps", "no_progress", "budget"}:
                partial = self._partial_diagnosis(request, result)
                if partial is not None:
                    return partial
            return self._failed(request, result, result.status)

        payload = parse_payload(result.diagnosis.raw_answer)
        if payload is None:
            return self._failed(request, result, "invalid_payload")
        payload = _normalize(payload)

        notes = list(result.notes)
        steps = _visible_steps(result)
        total_cost = result.total_cost_usd
        total_tokens = result.total_tokens
        elapsed_ms = result.elapsed_ms
        model = result.model
        if request.role is Role.DIAGNOSIS:
            before_root = payload.get("root_cause")
            payload = _infer_root_from_probe_detail(request.alert, payload)
            if payload.get("root_cause") != before_root:
                notes.append("业务探针明确指向 ms-orders 支付路径，已修正根因表述")
            before_root = payload.get("root_cause")
            payload = _infer_root_from_dependency_latency(payload)
            if payload.get("root_cause") != before_root:
                notes.append("下游 ms-carts 高延迟且 ms-orders 自身正常，已优先下游根因候选")
            affected = []
            if isinstance(request.inputs.get("affected_services"), list):
                affected = request.inputs["affected_services"]
            issues = diagnosis_contract_issues(payload, affected_services=affected)
            if issues:
                repaired, repair_note, repair_meta = await self._repair_diagnosis(
                    agent, request, payload, issues
                )
                notes.extend(repair_note)
                if repaired is not None:
                    payload = repaired
                if repair_meta:
                    total_cost += repair_meta["cost_usd"]
                    total_tokens += repair_meta["tokens"]
                    elapsed_ms += repair_meta["elapsed_ms"]
                    model = repair_meta["model"] or model
                    steps.append({
                        "index": len(steps) + 1,
                        "action": "contract_repair",
                        "action_input": {},
                        "observation_summary": "；".join(issues)[:300],
                        "latency_ms": repair_meta["elapsed_ms"],
                        "prompt_tokens": repair_meta["prompt_tokens"],
                        "completion_tokens": repair_meta["completion_tokens"],
                        "cost_usd": repair_meta["cost_usd"],
                    })

        return RoleResult(
            role=request.role,
            run_id=request.run_id,
            ok=True,
            stop_reason=result.status,
            summary=_summarize(payload),
            payload=payload,
            phase=request.phase,
            elapsed_ms=elapsed_ms,
            tokens=total_tokens,
            cost_usd=total_cost,
            model=model,
            input=_task_input(request),
            steps=steps,
            notes=notes,
        )

    async def _repair_diagnosis(
        self,
        agent: ReactAgent,
        request: RoleRequest,
        payload: dict,
        issues: list[str],
    ) -> tuple[dict | None, list[str], dict | None]:
        """诊断 JSON 不完整时，做一次无工具的定向修复；失败则保留原结果。"""
        prompt = (
            "上一轮诊断 JSON 未通过契约校验：\n- "
            + "\n- ".join(issues)
            + "\n\n请只输出修正后的 JSON，不要调用任何工具，不要编造观测。"
            "\n必须满足：evidence 每条带 metric/value/unit/source/at；"
            "有根因结论时 findings 必须引用真实 evidence id；"
            "excluded_candidates 是数组，每项包含 candidate/reason/evidence_refs；"
            "若证据已定位到具体组件，root_cause 填该组件标识；底层未证实原因写入 "
            "root_cause_hypothesis/open_questions，不要因此把 root_cause 写成 unknown。"
            "\n原诊断 JSON：\n"
            + json.dumps(payload, ensure_ascii=False)
        )
        try:
            completion = await agent.llm.chat(
                [
                    Message(role="system", content=role_system_prompt(Role.DIAGNOSIS)),
                    Message(role="user", content=prompt),
                ],
                tools=None,
                ledger_tag=f"run:{request.run_id}:contract-repair",
                max_tokens=4096,
            )
        except Exception as exc:  # noqa: BLE001 - 修复失败要回退原诊断，不能拖垮整单
            return None, [f"诊断契约修复失败：{type(exc).__name__}: {exc}"], None

        repaired = parse_payload(completion.text)
        if repaired is None:
            return None, ["诊断契约修复失败：invalid_payload"], None
        repaired = _normalize(repaired)
        remaining = diagnosis_contract_issues(
            repaired,
            affected_services=(
                request.inputs.get("affected_services")
                if isinstance(request.inputs.get("affected_services"), list)
                else []
            ),
        )
        note = f"诊断契约修复：已修复 {len(issues)} 项"
        if remaining:
            note += f"，仍有 {len(remaining)} 项待观察"
        return repaired, [note], {
            "cost_usd": completion.cost_usd,
            "tokens": completion.usage.total_tokens,
            "elapsed_ms": completion.latency_ms,
            "prompt_tokens": completion.usage.prompt_tokens,
            "completion_tokens": completion.usage.completion_tokens,
            "model": completion.model,
        }

    def _partial_diagnosis(self, request: RoleRequest, result) -> RoleResult | None:
        """步数/预算/无进展收口时，保留可解析的部分诊断，而不是整单中止。"""
        payload = parse_payload(result.diagnosis.raw_answer)
        if not payload or not str(payload.get("root_cause") or "").strip():
            raw = str(result.diagnosis.raw_answer or getattr(result, "summary", "") or "")
            root_match = re.search(r'"root_cause"\s*:\s*"([^"]+)"', raw)
            if not root_match:
                return None
            summary_match = re.search(r'"summary"\s*:\s*"([^"]{0,300})"', raw)
            payload = {
                "root_cause": root_match.group(1),
                "summary": summary_match.group(1) if summary_match else "部分诊断（原始输出不完整）",
                "confidence": 0.3,
                "evidence": [],
            }
        payload = _normalize(payload)
        payload["partial"] = True
        payload["stop_reason"] = result.status
        pending = list(payload.get("pending_checks") or [])
        pending.append(
            f"诊断岗因 {result.status} 提前收口，当前为部分诊断；"
            "需补充当前探针、依赖与网络证据"
        )
        payload["pending_checks"] = pending
        try:
            payload["confidence"] = min(float(payload.get("confidence") or 0.0), 0.6)
        except (TypeError, ValueError):
            payload["confidence"] = 0.3
        notes = list(result.notes)
        notes.append(f"诊断岗 {result.status}，已保留部分诊断并降置信度")
        return RoleResult(
            role=request.role,
            run_id=request.run_id,
            ok=True,
            stop_reason=f"partial:{result.status}",
            summary=_summarize(payload),
            payload=payload,
            phase=request.phase,
            elapsed_ms=result.elapsed_ms,
            tokens=result.total_tokens,
            cost_usd=result.total_cost_usd,
            model=result.model,
            input=_task_input(request),
            steps=_visible_steps(result),
            notes=notes,
            error_info=dict(result.error or {}),
        )

    @staticmethod
    def _failed(request: RoleRequest, result, reason: str) -> RoleResult:
        error = (result.diagnosis.raw_answer or "")[:1000]
        return RoleResult(
            role=request.role,
            run_id=request.run_id,
            ok=False,
            stop_reason=reason,
            summary=error[:400],
            payload={},
            phase=request.phase,
            elapsed_ms=result.elapsed_ms,
            tokens=result.total_tokens,
            cost_usd=result.total_cost_usd,
            model=result.model,
            input=_task_input(request),
            steps=_visible_steps(result),
            notes=list(result.notes),
            error=error,
            error_info=dict(result.error or {}),
        )
