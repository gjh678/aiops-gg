"""轻量 Tool / Expert 运行时。

这一版先覆盖系统助手真正需要的只读上下文工具：
- runtime_observe：服务器快照、资源、端口、Prometheus 概览
- alert_ticket_context：最近告警/工单和指定详情

设计成注册表，后续可以继续注册指标、日志、拓扑、MCP 工具，而不改聊天主流程。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.agent.audit import record_tool_trace
from app.config import get_settings
from app.operational_context import OperationalCitation, build_operational_context
from app.runtime_probe import build_runtime_context
from tools.registry import build_default_registry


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
    extra_text: str = ""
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


async def _query_alerts(limit: int = 8) -> Any:
    from app import alerts as alert_store

    items = alert_store.recent(max(1, min(int(limit), 20)))
    return {"ok": True, "count": len(items), "alerts": items}


async def _query_tickets(limit: int = 8, tenant_id: str = "default") -> Any:
    from team.store import TicketStore

    items = TicketStore(get_settings().tickets_dir).list_recent(max(1, min(int(limit), 20)))
    # 工单目录是平台级文件，目前没有 tenant_id 字段；非默认租户不返回，
    # 避免把别的租户/平台的工单当成当前租户上下文。
    if tenant_id != "default":
        items = [item for item in items if item.get("tenant_id") == tenant_id]
    return {"ok": True, "count": len(items), "tickets": items}


registry.register(
    ToolSpec("runtime_observe", "读取本机资源、端口、Prometheus 目标和告警的只读快照"),
    _runtime_observe,
)

_toolset = build_default_registry()


async def _query_metrics(promql: str, max_series: int = 8, max_points: int = 6) -> Any:
    result = await _toolset.call(
        "query_metrics",
        {"promql": promql, "max_series": max_series, "max_points": max_points},
    )
    return result.to_dict()


async def _query_logs(query: str, minutes: int = 10, limit: int = 60) -> Any:
    result = await _toolset.call(
        "query_logs",
        {"query": query, "minutes": minutes, "limit": limit},
    )
    return result.to_dict()


async def _get_targets() -> Any:
    result = await _toolset.call("get_targets", {})
    return result.to_dict()


async def _get_alerts() -> Any:
    result = await _toolset.call("get_alerts", {})
    return result.to_dict()


async def _get_topology() -> Any:
    try:
        data = json.loads(Path(get_settings().assets_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    hosts = data.get("hosts") or data.get("assets") or []
    services = data.get("services") or []
    return {
        "ok": True,
        "hosts": [
            {
                "asset_id": h.get("asset_id") or h.get("id"),
                "hostname": h.get("hostname") or h.get("name"),
                "address": h.get("address") or h.get("host"),
                "kind": h.get("kind"),
            }
            for h in hosts[:30]
        ],
        "services": [
            {
                "name": s.get("name") or s.get("service"),
                "asset_id": s.get("asset_id"),
                "port": s.get("port"),
            }
            for s in services[:50]
        ],
    }


registry.register(ToolSpec("query_metrics", "PromQL 指标查询"), _query_metrics)
registry.register(ToolSpec("query_logs", "Loki 日志查询"), _query_logs)
registry.register(ToolSpec("get_targets", "Prometheus 抓取目标健康"), _get_targets)
registry.register(ToolSpec("get_alerts", "Prometheus firing 告警"), _get_alerts)
registry.register(ToolSpec("get_topology", "主机、服务、网络资产拓扑"), _get_topology)


def _metric_queries(question: str) -> list[tuple[str, str]]:
    q = question or ""
    out: list[tuple[str, str]] = []
    if re.search(r"CPU|cpu|处理器", q):
        out.append(("cpu_busy_percent", '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)'))
    if re.search(r"内存|memory|mem", q, re.IGNORECASE):
        out.append(("memory_used_percent", '100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)'))
    if re.search(r"磁盘|disk|filesystem", q, re.IGNORECASE):
        out.append(("disk_used_percent", '100 * (1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"} / node_filesystem_size_bytes{fstype!~"tmpfs|overlay"})'))
    return out[:3]


async def _extra_tools(
    question: str, *, tenant_id: str = "default", role: str = "owner"
) -> tuple[str, list[dict[str, Any]]]:
    """按意图调用少量专家工具，避免每次聊天都扫全部数据。"""
    q = question or ""
    calls: list[tuple[str, Awaitable[Any]]] = []
    for name, promql in _metric_queries(q):
        calls.append((f"query_metrics:{name}", _query_metrics(promql)))
    if re.search(r"日志|log|报错|异常|重启|容器", q, re.IGNORECASE):
        calls.append(("query_logs", _query_logs('{container=~".+"} |~ "(?i)error|exception|failed"')))
    if re.search(r"拓扑|资产|服务清单|主机清单", q, re.IGNORECASE):
        calls.append(("get_topology", _get_topology()))
    if tenant_id == "default" and re.search(r"告警|alert", q, re.IGNORECASE):
        calls.append(("query_alerts", _query_alerts()))
    if tenant_id == "default" and re.search(r"工单|ticket|case", q, re.IGNORECASE):
        calls.append(("query_tickets", _query_tickets(tenant_id=tenant_id)))

    if not calls:
        return "", []
    results = await asyncio.gather(*(call for _, call in calls), return_exceptions=True)
    lines: list[str] = []
    traces: list[dict[str, Any]] = []
    for (name, _), result in zip(calls, results):
        if isinstance(result, Exception):
            traces.append({"name": name, "ok": False, "error": f"{type(result).__name__}: {result}"})
            continue
        traces.append({"name": name, "ok": bool(result.get("ok")), "error": result.get("error")})
        lines.append(f"- {name}: " + json.dumps(result, ensure_ascii=False, default=str)[:2600])
    return "\n【专家工具观测】\n" + "\n".join(lines), traces
registry.register(
    ToolSpec("alert_ticket_context", "读取最近告警/工单表，按 ID 展开指定详情"),
    _alert_ticket_context,
)
registry.register(ToolSpec("query_alerts", "查询最近告警"), _query_alerts)
registry.register(ToolSpec("query_tickets", "查询最近工单"), _query_tickets)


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


async def build_agent_context(
    question: str,
    *,
    tenant_id: str = "default",
    user_id: str = "owner",
    role: str = "owner",
) -> AgentContext:
    expert = route_expert(question)
    traces: list[dict[str, Any]] = [{"name": "expert_route", "expert": expert, "ok": True}]

    runtime_task = registry.run("runtime_observe", question=question)
    if tenant_id == "default":
        ops_task = registry.run("alert_ticket_context", question=question)
    else:
        async def _tenant_scope_result() -> ToolResult:
            return ToolResult(
                name="alert_ticket_context",
                ok=False,
                elapsed_ms=0,
                error="非默认租户未启用平台级告警/工单上下文",
            )

        ops_task = _tenant_scope_result()
    runtime_result, ops_result = await asyncio.gather(runtime_task, ops_task)
    extra_text, extra_traces = await _extra_tools(
        question, tenant_id=tenant_id, role=role
    )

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

    context = AgentContext(
        expert=expert,
        runtime_text=runtime_text,
        operational_text=operational_text,
        operational_citations=operational_citations,
        extra_text=extra_text,
        traces=traces + extra_traces,
    )
    for trace in context.traces:
        record_tool_trace(trace, tenant_id=tenant_id, user_id=user_id, role=role)
    return context
