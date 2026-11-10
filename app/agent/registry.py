"""轻量 Tool / Expert 运行时。

这一版先覆盖系统助手真正需要的只读上下文工具：
- runtime_observe：服务器快照、资源、端口、Prometheus 概览
- alert_ticket_context：最近告警/工单和指定详情

设计成注册表，后续可以继续注册指标、日志、拓扑、MCP 工具，而不改聊天主流程。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.operational_context import OperationalCitation, build_operational_context
from app.runtime_probe import build_runtime_context


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    read_only: bool = True
    timeout_s: float = 6.0


@dataclass(slots=True)
class ToolResult:
    name: str
    ok: bool
    elapsed_ms: int
    data: Any = None
    error: str | None = None


@dataclass(slots=True)
class AgentContext:
    expert: str
    runtime_text: str
    operational_text: str
    operational_citations: list[OperationalCitation] = field(default_factory=list)
    traces: list[dict[str, Any]] = field(default_factory=list)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, tuple[ToolSpec, Callable[..., Awaitable[Any]]]] = {}

    def register(self, spec: ToolSpec, handler: Callable[..., Awaitable[Any]]) -> None:
        self._tools[spec.name] = (spec, handler)

    def specs(self) -> list[ToolSpec]:
        return [spec for spec, _ in self._tools.values()]

    async def run(self, name: str, **kwargs: Any) -> ToolResult:
        item = self._tools.get(name)
        if item is None:
            return ToolResult(name=name, ok=False, elapsed_ms=0, error="工具未注册")
        spec, handler = item
        started = time.perf_counter()
        try:
            data = await asyncio.wait_for(handler(**kwargs), timeout=spec.timeout_s)
            return ToolResult(
                name=name,
                ok=True,
                elapsed_ms=round((time.perf_counter() - started) * 1000),
                data=data,
            )
        except Exception as exc:  # noqa: BLE001 - 工具失败要降级，不拖垮聊天
            return ToolResult(
                name=name,
                ok=False,
                elapsed_ms=round((time.perf_counter() - started) * 1000),
                error=f"{type(exc).__name__}: {exc}",
            )


registry = ToolRegistry()


async def _runtime_observe(question: str) -> str:
    return await build_runtime_context(question)


async def _alert_ticket_context(question: str) -> Any:
    # 文件读取是同步的，但数据量很小；放进线程避免阻塞事件循环
    return await asyncio.to_thread(build_operational_context, question)


registry.register(
    ToolSpec("runtime_observe", "读取本机资源、端口、Prometheus 目标和告警的只读快照"),
    _runtime_observe,
)
registry.register(
    ToolSpec("alert_ticket_context", "读取最近告警/工单表，按 ID 展开指定详情"),
    _alert_ticket_context,
)


def route_expert(question: str) -> str:
    """确定性的专家路由；后续可替换为模型路由，但保留可解释的 fallback。"""
    q = question or ""
    if re.search(r"告警|工单|C\d{8}-|告警\s*[0-9a-f]{8,}", q, re.IGNORECASE):
        return "ops_expert"
    if re.search(r"端口|服务器|主机|CPU|内存|磁盘|负载|在线|状态", q, re.IGNORECASE):
        return "runtime_expert"
    if re.search(r"知识库|文档|规则|怎么用|是什么|架构|流程", q, re.IGNORECASE):
        return "knowledge_expert"
    return "general_expert"


async def build_agent_context(question: str) -> AgentContext:
    expert = route_expert(question)
    traces: list[dict[str, Any]] = [{"name": "expert_route", "expert": expert, "ok": True}]

    runtime_task = registry.run("runtime_observe", question=question)
    ops_task = registry.run("alert_ticket_context", question=question)
    runtime_result, ops_result = await asyncio.gather(runtime_task, ops_task)

    runtime_text = runtime_result.data if runtime_result.ok else "【运行时观测】采集失败；不要声称看到了实时状态。"
    traces.append(
        {
            "name": runtime_result.name,
            "ok": runtime_result.ok,
            "elapsed_ms": runtime_result.elapsed_ms,
            "error": runtime_result.error,
        }
    )

    if ops_result.ok and ops_result.data is not None:
        operational_text = ops_result.data.text
        operational_citations = list(ops_result.data.citations)
    else:
        operational_text = "【告警与工单】读取失败；不要编造不存在的告警或工单。"
        operational_citations = []
    traces.append(
        {
            "name": ops_result.name,
            "ok": ops_result.ok,
            "elapsed_ms": ops_result.elapsed_ms,
            "error": ops_result.error,
        }
    )

    return AgentContext(
        expert=expert,
        runtime_text=runtime_text,
        operational_text=operational_text,
        operational_citations=operational_citations,
        traces=traces,
    )
