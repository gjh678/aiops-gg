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
from typing import Mapping

from agent.core import ReactAgent
from tools.registry import ToolRegistry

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


class ReactRoleRunner:
    """按岗位把 `RoleRequest` 翻译成一次 `ReactAgent.run`。

    诊断岗持有只读工具；调度岗与处置岗工具集为空，只能读上下文、写 JSON。
    """

    def __init__(self, agents: Mapping[RoleKey, ReactAgent]) -> None:
        missing = [key for key in ROLE_KEYS if key not in agents]
        if missing:
            labels = [f"{r.value}/{p.value if p else 'main'}" for r, p in missing]
            raise ValueError(f"缺少岗位执行器：{', '.join(labels)}")
        self.agents: dict[RoleKey, ReactAgent] = dict(agents)

    @classmethod
    def build(
        cls,
        llm,
        registry: ToolRegistry,
        *,
        max_steps: dict[RoleKey, int] | None = None,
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
        return cls(agents)

    async def run(self, request: RoleRequest) -> RoleResult:
        agent = self.agents[(request.role, request.phase)]
        try:
            result = await agent.run(render_task(request), run_id=request.run_id)
        except Exception as exc:  # noqa: BLE001 - 工具/模型异常都要落到岗位上，不能整单 500
            return RoleResult(
                role=request.role,
                run_id=request.run_id,
                ok=False,
                stop_reason=f"runner_error:{type(exc).__name__}",
                summary=str(exc)[:300],
                phase=request.phase,
            )

        if result.status != "answered":
            return self._failed(request, result, result.status)

        payload = parse_payload(result.diagnosis.raw_answer)
        if payload is None:
            return self._failed(request, result, "invalid_payload")
        payload = _normalize(payload)

        return RoleResult(
            role=request.role,
            run_id=request.run_id,
            ok=True,
            stop_reason=result.status,
            summary=_summarize(payload),
            payload=payload,
            phase=request.phase,
            elapsed_ms=result.elapsed_ms,
            tokens=result.total_tokens,
            cost_usd=result.total_cost_usd,
        )

    @staticmethod
    def _failed(request: RoleRequest, result, reason: str) -> RoleResult:
        return RoleResult(
            role=request.role,
            run_id=request.run_id,
            ok=False,
            stop_reason=reason,
            summary=(result.diagnosis.raw_answer or "")[:400],
            payload={},
            phase=request.phase,
        )
