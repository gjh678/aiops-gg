# -*- coding: utf-8 -*-
"""将只读运维工具通过 MCP 暴露给任意兼容宿主。

默认使用 stdio（适合本机 IDE / Agent 宿主）；也可启动 Streamable HTTP：

    .venv/Scripts/python kernel/mcp_servers/ops_server.py \
        --transport streamable-http --host 127.0.0.1 --port 8765

安全边界：MCP 只暴露 Risk.READONLY 工具。docker_restart 等写操作不会出现
在工具清单中，外部客户端也就无法通过协议绕过内核的人工审批闸门。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许直接执行本文件，也允许作为 kernel/mcp_servers 包导入。
KERNEL_ROOT = Path(__file__).resolve().parents[1]
if str(KERNEL_ROOT) not in sys.path:
    sys.path.insert(0, str(KERNEL_ROOT))

from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.server.fastmcp.exceptions import ToolError as McpToolError  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

from aiops.config import Settings  # noqa: E402
from aiops.tools import Risk, ToolRegistry, build_ops_tools  # noqa: E402


READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

EXPOSED_TOOLS = (
    "query_prometheus",
    "docker_ps",
    "read_logs",
    "curl_endpoint",
    "search_knowledge",
)


def build_registry(settings: Settings | None = None) -> ToolRegistry:
    settings = settings or Settings.from_env()
    return ToolRegistry(
        build_ops_tools(settings),
        max_retries=settings.tool_max_retries,
        retry_backoff_s=settings.tool_retry_backoff_s,
        default_timeout_s=settings.tool_timeout_s,
    )


def build_server(
    registry: ToolRegistry | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> FastMCP:
    """构建 MCP Server；registry 可注入以便不碰真实环境地验证协议。"""
    registry = registry or build_registry()
    for name in EXPOSED_TOOLS:
        tool = registry.get(name)
        if tool is None:
            raise ValueError(f"MCP 所需工具未注册: {name}")
        if tool.risk is not Risk.READONLY:
            raise ValueError(f"MCP 拒绝暴露非只读工具: {name}")

    mcp = FastMCP(
        "AIops Ops Tools",
        instructions=(
            "只读微服务故障诊断工具。先查症状和容器状态，再读取相关日志；"
            "不得把观测结果表述为已经执行修复。"
        ),
        host=host,
        port=port,
        streamable_http_path="/mcp",
        log_level="WARNING",
    )

    async def invoke(name: str, arguments: dict) -> str:
        result = await registry.call(name, arguments)
        if result.ok:
            return result.content
        if result.blocked or result.error in ("bad_json_arguments", "invalid_arguments"):
            detail = result.content
        else:
            detail = result.error or result.content
        raise McpToolError(f"{name} 调用失败：{detail}")

    @mcp.tool(
        name="query_prometheus",
        description="查询 Prometheus 指标。query 必须是 PromQL 表达式。",
        annotations=READ_ONLY,
    )
    async def query_prometheus(query: str) -> str:
        """查询 Prometheus 指标。"""
        return await invoke("query_prometheus", {"query": query})

    @mcp.tool(
        name="docker_ps",
        description="列出被观测服务器上的全部容器及状态。",
        annotations=READ_ONLY,
    )
    async def docker_ps() -> str:
        """列出容器名称与运行状态。"""
        return await invoke("docker_ps", {})

    @mcp.tool(
        name="read_logs",
        description="读取指定容器的最近日志（1~2000 行）。",
        annotations=READ_ONLY,
    )
    async def read_logs(container: str, tail: int = 50) -> str:
        """读取容器最近日志。"""
        return await invoke("read_logs", {"container": container, "tail": tail})

    @mcp.tool(
        name="curl_endpoint",
        description="只读请求一个 HTTP 接口并返回状态码，例如 /cart。",
        annotations=READ_ONLY,
    )
    async def curl_endpoint(path: str) -> str:
        """探测接口状态码。"""
        return await invoke("curl_endpoint", {"path": path})

    @mcp.tool(
        name="search_knowledge",
        description="检索本地历史工单知识库，返回带引用的相似案例。",
        annotations=READ_ONLY,
    )
    async def search_knowledge(query: str, top_k: int = 5) -> str:
        """检索本地知识库。"""
        return await invoke("search_knowledge", {"query": query, "top_k": top_k})

    return mcp


def main() -> int:
    parser = argparse.ArgumentParser(description="AIOps 只读 MCP 工具服务")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="传输协议（默认 stdio）",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    server = build_server(host=args.host, port=args.port)
    server.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

