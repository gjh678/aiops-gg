"""工具注册表：agent 通过名字调用工具，模型只看到 schema。

这层是后面 MCP 化的基础 —— W6 会把它包成一个 MCP Server，
外部客户端（Claude Desktop / cc-haha）就能复用同一批工具。
"""

from __future__ import annotations

from typing import Any

from tools.base import BaseTool, ToolResult
from tools.cgroup_tools import CgroupMemoryTool
from tools.docker_tools import GetContainerLogsTool, ListContainersTool
from tools.host_detail_tools import CheckDiskUsageTool, MemoryDetailTool
from tools.knowledge_tool import SearchKnowledgeTool
from tools.loki import QueryLogsTool
from tools.network_tools import NetworkProbeTool
from tools.prometheus import GetAlertsTool, GetTargetsTool, QueryMetricsTool
from tools.redis_tools import RedisHealthTool
from tools.system_tools import ListProcessesTool


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> "ToolRegistry":
        if not tool.name:
            raise ValueError("工具必须有 name")
        if tool.name in self._tools:
            raise ValueError(f"工具重名: {tool.name}")
        self._tools[tool.name] = tool
        return self

    def get(self, name: str) -> BaseTool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"未注册的工具: {name}，可用: {self.names()}") from exc

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self._tools.values()]

    def describe(self) -> list[dict[str, str]]:
        return [{"name": t.name, "description": t.description} for t in self._tools.values()]

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> ToolResult:
        tool = self.get(name)
        return await tool.run(**(arguments or {}))


def build_default_registry() -> ToolRegistry:
    return (
        ToolRegistry()
        .register(QueryMetricsTool())
        .register(GetTargetsTool())
        .register(GetAlertsTool())
        .register(ListContainersTool())
        .register(GetContainerLogsTool())
        .register(QueryLogsTool())
        .register(ListProcessesTool())
        .register(CheckDiskUsageTool())
        .register(MemoryDetailTool())
        .register(CgroupMemoryTool())
        .register(RedisHealthTool())
        .register(NetworkProbeTool())
        .register(SearchKnowledgeTool())
    )
