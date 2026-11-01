"""W6 冒烟：通过 MCP 协议真实调用工具。

验证的不是"函数能跑"，而是"外部客户端能通过标准协议拿到数据"。
前置：SSH 隧道 -L 9090:127.0.0.1:9090 已建立。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = str(Path(__file__).resolve().parents[1] / "mcp_servers" / "aiops_tools.py")


def _text(result) -> str:
    """兼容不同版本的 content 结构。"""
    content = getattr(result, "content", None) or []
    if content and hasattr(content[0], "text"):
        return content[0].text
    return json.dumps(getattr(result, "structuredContent", {}) or {}, ensure_ascii=False)


async def main() -> None:
    params = StdioServerParameters(command=sys.executable, args=[SERVER])

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            listed = await session.list_tools()
            print("=== 已注册工具 ===")
            for tool in listed.tools:
                print(f"  - {tool.name}: {tool.description[:60] if tool.description else ''}")

            cases = [
                ("get_alerts", {}),
                ("get_targets", {}),
                (
                    "query_metrics",
                    {"promql": '100-(avg(rate(node_cpu_seconds_total{mode="idle"}[2m]))*100)'},
                ),
            ]

            print("\n=== 真实调用 ===")
            for name, args in cases:
                result = await session.call_tool(name, args)
                text = _text(result)
                print(f"\n[{name}] {text[:320]}")

    print("\n>>> MCP 协议链路打通")


if __name__ == "__main__":
    asyncio.run(main())
