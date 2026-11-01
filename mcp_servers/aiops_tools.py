"""把 AIOps 工具暴露成 MCP Server。

为什么值得做（面试常问"你为什么不直接写 function calling"）：
- function calling 是**模型侧的调用格式**，工具实现嵌在宿主进程里；
- MCP 是**协议层标准**，工具跑在独立进程，可被任何支持 MCP 的宿主复用
  （Claude Desktop、cc-haha、自己写的客户端），也天然支持远程部署与权限隔离。

跑法：
    python mcp_servers/aiops_tools.py            # stdio，供宿主拉起
    python mcp_servers/aiops_tools.py --http     # streamable-http，供远程接入
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from tools import build_default_registry  # noqa: E402

mcp = MCPServer(
    name="aiops-tools",
    version="0.1.0",
    instructions=(
        "AIOps 只读诊断工具集。所有工具都不会修改被观测系统："
        "query_metrics 查 PromQL、get_targets 看采集健康、get_alerts 看 firing 告警、"
        "list_containers 看容器状态、get_container_logs 取日志。"
    ),
)

_registry = build_default_registry()


def _dump(result) -> str:
    return json.dumps(result.to_dict(), ensure_ascii=False, default=str)


@mcp.tool(
    name="query_metrics",
    description=(
        "用 PromQL 查询 Prometheus 指标。返回精简后的序列值与原始表达式，"
        "便于对照表达式解读数值（例如 100-(idle*100) 的结果本身就是忙碌率百分比）。"
    ),
)
async def query_metrics(promql: str, max_series: int = 10, max_points: int = 10) -> str:
    return _dump(
        await _registry.call(
            "query_metrics", {"promql": promql, "max_series": max_series, "max_points": max_points}
        )
    )


@mcp.tool(
    name="get_targets",
    description="查看 Prometheus 抓取目标及其健康状态，用于区分'采集断了'和'服务真的挂了'。",
)
async def get_targets() -> str:
    return _dump(await _registry.call("get_targets", {}))


@mcp.tool(name="get_alerts", description="查看当前处于 firing 状态的告警。")
async def get_alerts() -> str:
    return _dump(await _registry.call("get_alerts", {}))


@mcp.tool(
    name="list_containers",
    description="列出主机上的容器及状态、镜像、端口，用于判断服务是否在运行或反复重启。",
)
async def list_containers(include_stopped: bool = False) -> str:
    return _dump(await _registry.call("list_containers", {"include_stopped": include_stopped}))


@mcp.tool(
    name="get_container_logs",
    description="获取指定容器最近日志，自动摘出疑似错误行，并截断超长内容。",
)
async def get_container_logs(name: str, tail: int = 100, since: str | None = None) -> str:
    return _dump(
        await _registry.call("get_container_logs", {"name": name, "tail": tail, "since": since})
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true", help="以 streamable-http 方式启动")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    if args.http:
        # 注意：只绑回环，外部通过 SSH 隧道访问
        mcp.settings.host = "127.0.0.1"
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
