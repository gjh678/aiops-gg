"""W6：MCP Server 契约测试。

只验证协议层（能否拉起子进程、能否列出工具、schema 是否正确）。
真实工具调用放在 scripts/smoke_mcp.py，因为那需要 Prometheus 可达。
"""

from __future__ import annotations

import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = str(Path(__file__).resolve().parents[1] / "mcp_servers" / "aiops_tools.py")

EXPECTED = {
    "query_metrics",
    "query_logs",
    "get_targets",
    "get_alerts",
    "query_alerts",
    "query_tickets",
    "get_ticket",
    "list_containers",
    "get_container_logs",
}


async def test_mcp_server_lists_all_tools():
    params = StdioServerParameters(command=sys.executable, args=[SERVER])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
            names = {tool.name for tool in result.tools}
            assert names == EXPECTED


async def test_query_metrics_schema_has_promql():
    params = StdioServerParameters(command=sys.executable, args=[SERVER])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
            tool = next(t for t in result.tools if t.name == "query_metrics")
            # MCP 2.x 用 snake_case 字段名
            assert "promql" in tool.input_schema["properties"]
            assert tool.input_schema["required"] == ["promql"]
            assert tool.description and "PromQL" in tool.description
