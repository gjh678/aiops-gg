# -*- coding: utf-8 -*-
"""用自研 Kernel 执行三个岗位（P3-local，不接真实服务器）。

`Orchestrator` 只依赖 `RoleRunner` 协议。本模块把每个岗位映射到一个
独立配置的 `Kernel`：岗位提示词 + 岗位工具白名单 + 岗位步数/预算。
模型产出的 answer 必须是 JSON；解析失败即 `invalid_payload`，不吞错。
"""
from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Iterable, Mapping

from .config import Settings
from .loop import Kernel
from .orchestrator import RoleRequest
from .role_prompts import role_system_prompt
from .roles import (
    READ_ONLY_TOOLS,
    Organization,
    Role,
    RolePhase,
    RoleResult,
    RoleRunContext,
    RoleSpec,
    default_spec,
)
from .tools import Tool, ToolRegistry

RoleKey = tuple[Role, RolePhase | None]

_ROLE_KEYS: tuple[RoleKey, ...] = (
    (Role.REVIEW_DISPATCH, RolePhase.INTAKE),
    (Role.DIAGNOSIS, None),
    (Role.REMEDIATION, None),
    (Role.REVIEW_DISPATCH, RolePhase.CLOSURE),
)

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def parse_payload(answer: str) -> dict | None:
    """从 answer 里取纯 JSON 或 fenced JSON；取不到返回 None。"""
    text = (answer or "").strip()
    candidates = [text]
    fenced = _FENCE.search(text)
    if fenced:
        candidates.append(fenced.group(1).strip())
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, dict):
            return data
    return None


def _tool_pool(tools: Iterable[Tool] | ToolRegistry | None) -> list[Tool]:
    if tools is None:
        return []
    if isinstance(tools, ToolRegistry):
        return [t for t in (tools.get(n) for n in tools.names()) if t is not None]
    return list(tools)


def _registry_for(spec: RoleSpec, pool: dict[str, Tool]) -> ToolRegistry:
    """严格按 RoleSpec 白名单注册；白名单外的一律拿不到。

    白名单里的工具必须全部存在，缺一个就报错——不允许把诊断岗
    静默降级成「无工具诊断」。
    """
    allowed = spec.tools
    extra = [n for n in allowed if n not in READ_ONLY_TOOLS]
    if extra:
        raise ValueError(f"{spec.role.value} 的 RoleSpec 含非只读白名单工具：{extra}")
    missing = [n for n in allowed if n not in pool]
    if missing:
        raise ValueError(
            f"{spec.role.value} 缺少只读工具：{', '.join(missing)}；"
            "不允许静默降级为无工具诊断"
        )
    return ToolRegistry([pool[n] for n in allowed])


def build_kernel_role_kernels(
    settings: Settings,
    llm,
    tools: Iterable[Tool] | ToolRegistry | None = None,
    *,
    data_dir: str | None = None,
    few_shot: bool = False,
) -> dict[RoleKey, Kernel]:
    """按 default RoleSpec 创建四个岗位 Kernel，共用注入的 LLM。

    - diagnosis：仅注册 `READ_ONLY_TOOLS` 中实际提供的工具；
    - intake / remediation / closure：空 ToolRegistry；
    - 每岗使用自己的系统提示词，并把 max_steps / 费用预算收紧到岗位值。
    """
    pool = {t.name: t for t in _tool_pool(tools)}
    kernels: dict[RoleKey, Kernel] = {}
    for role, phase in _ROLE_KEYS:
        spec = default_spec(role, phase)
        role_settings = replace(
            settings, max_steps=spec.max_steps, max_cost_yuan=spec.budget_yuan,
        )
        kernels[(role, phase)] = Kernel(
            role_settings,
            llm,
            _registry_for(spec, pool),
            system_prompt=role_system_prompt(role, phase),
            few_shot=few_shot,
            data_dir=data_dir,
        )
    return kernels


class KernelRoleRunner:
    """把 `RoleRequest` 翻译成一次 `Kernel.run`，再把 answer JSON 变成 `RoleResult`。"""

    def __init__(self, kernels: Mapping[RoleKey, Kernel]) -> None:
        missing = [f"{r.value}/{p.value if p else 'main'}" for r, p in _ROLE_KEYS
                   if (r, p) not in kernels]
        if missing:
            raise ValueError(f"缺少岗位内核：{', '.join(missing)}")
        self.kernels = dict(kernels)

    async def run(self, request: RoleRequest) -> RoleResult:
        spec = default_spec(request.role, request.phase)
        kernel = self.kernels[(request.role, request.phase)]
        context = RoleRunContext(
            role=request.role,
            run_id=request.run_id,
            phase=request.phase,
            parent_run_id=request.parent_run_id,
            organization=Organization.MULTI_AGENT,
            input_refs=list(request.input_refs),
            prompt_version=spec.prompt_version,
            toolset_version=spec.toolset_version,
        )
        result = await kernel.run(_render_task(request), role_context=context)

        if not result.ok:
            return self._failed(request, result.stop_reason.value, result)

        payload = parse_payload(result.answer)
        if payload is None:
            return self._failed(request, "invalid_payload", result)

        return RoleResult(
            role=request.role,
            run_id=request.run_id,
            ok=True,
            stop_reason=result.stop_reason.value,
            summary=str(payload.get("summary") or payload.get("report") or "")[:400],
            output_refs=[result.trace_path],
            payload=payload,
            phase=request.phase,
            trace_path=result.trace_path,
        )

    @staticmethod
    def _failed(request: RoleRequest, reason: str, result) -> RoleResult:
        return RoleResult(
            role=request.role,
            run_id=request.run_id,
            ok=False,
            stop_reason=reason,
            summary=(result.answer or "")[:400],
            output_refs=[result.trace_path],
            phase=request.phase,
            trace_path=result.trace_path,
        )


def _render_task(request: RoleRequest) -> str:
    """岗位任务文本：上游指令 + 告警原文 + 结构化输入。

    `Kernel.run` 会统一加「告警：」前缀，这里不再重复该标签。
    """
    parts = [f"岗位任务：{request.instruction.strip()}"]
    alert = request.alert.strip()
    if alert:
        parts.append(f"告警原文：{alert}")
    parts.append("上游输入 JSON：\n" + json.dumps(request.inputs, ensure_ascii=False, indent=2))
    return "\n".join(parts)
