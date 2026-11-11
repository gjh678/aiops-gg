"""把 AIOps 工具暴露成 MCP Server。

为什么值得做（面试常问"你为什么不直接写 function calling"）：
- function calling 是**模型侧的调用格式**，工具实现嵌在宿主进程里；
- MCP 是**协议层标准**，工具跑在独立进程，可被任何支持 MCP 的宿主复用
  （Claude Desktop、cc-haha、自己写的客户端），也天然支持远程部署与权限隔离。

作用域（asset/service scope）：
    进程边界上再裁一次数据。工具本身是"全量只读"，接入层决定"这个客户端能看多少"。
        AIOPS_MCP_SCOPE=asset:host-vm-01 python mcp_servers/aiops_tools.py
    越权对象不是报错，而是**不返回**——报错会泄露"存在但你不能看"的信息。

跑法：
    python mcp_servers/aiops_tools.py            # stdio，供宿主拉起
    python mcp_servers/aiops_tools.py --http     # streamable-http，供远程接入
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from app import alerts as alert_store  # noqa: E402
from app.config import get_settings  # noqa: E402
from team.store import TicketStore  # noqa: E402
from tools import build_default_registry  # noqa: E402
from tools.scope import (  # noqa: E402
    ENV_SCOPE,
    Scope,
    filter_alerts,
    filter_logs,
    filter_series,
    filter_targets,
    self_asset_id,
)

mcp = MCPServer(
    name="aiops-tools",
    version="0.2.2",
    instructions=(
        "AIOps 只读诊断工具集。所有工具都不会修改被观测系统："
        "query_metrics 查 PromQL、query_logs 查 Loki 日志、get_targets 看采集健康、"
        "get_alerts 看 firing 告警、query_alerts 查最近告警、query_tickets 查最近工单、"
        "get_ticket 读工单详情、list_containers 看容器状态、get_container_logs 取日志。"
        "调用方可能只被授权部分资产，越权对象会被直接过滤掉。"
    ),
)

_registry = build_default_registry()
# 进程级作用域：CLI 参数优先，其次环境变量
_scope = Scope.from_env()


def set_scope(scope: Scope) -> None:
    """测试与 --scope 参数用。"""
    global _scope
    _scope = scope


def current_scope() -> Scope:
    return _scope


def _dump(result) -> str:
    return json.dumps(result.to_dict(), ensure_ascii=False, default=str)


def _denied(tool: str, reason: str) -> str:
    return json.dumps({"ok": False, "error": f"越权：{tool} {reason}"}, ensure_ascii=False)


@mcp.tool(
    name="query_metrics",
    description=(
        "用 PromQL 查询 Prometheus 指标。返回精简后的序列值与原始表达式，"
        "便于对照表达式解读数值（例如 100-(idle*100) 的结果本身就是忙碌率百分比）。"
    ),
)
async def query_metrics(promql: str, max_series: int = 10, max_points: int = 10) -> str:
    result = await _registry.call(
        "query_metrics", {"promql": promql, "max_series": max_series, "max_points": max_points}
    )
    if result.ok:
        result.data, _ = filter_series(result.data, _scope)
    return _dump(result)


@mcp.tool(
    name="query_logs",
    description=(
        "用 LogQL 查询 Loki 日志，确认服务是否在报错、异常从何时开始。"
        "查询串需带流选择器，例如 {service=\"svc-orders\"} |= \"error\"。"
    ),
)
async def query_logs(query: str, minutes: int = 15, limit: int = 100, keyword: str | None = None) -> str:
    result = await _registry.call(
        "query_logs", {"query": query, "minutes": minutes, "limit": limit, "keyword": keyword}
    )
    if result.ok:
        result.data, _ = filter_logs(result.data, _scope)
    return _dump(result)


@mcp.tool(
    name="get_targets",
    description="查看 Prometheus 抓取目标及其健康状态，用于区分'采集断了'和'服务真的挂了'。",
)
async def get_targets() -> str:
    result = await _registry.call("get_targets", {})
    if result.ok:
        result.data, _ = filter_targets(result.data, _scope)
    return _dump(result)


@mcp.tool(name="get_alerts", description="查看当前处于 firing 状态的告警。")
async def get_alerts() -> str:
    result = await _registry.call("get_alerts", {})
    if result.ok:
        result.data, _ = filter_alerts(result.data, _scope)
    return _dump(result)


@mcp.tool(
    name="query_alerts",
    description="查看最近的告警记录（包含 state、严重度、实例和关联工单）。",
)
async def query_alerts(limit: int = 20) -> str:
    data = {"alerts": alert_store.recent(max(1, min(int(limit), 50)))}
    data, _ = filter_alerts(data, _scope)
    return json.dumps({"ok": True, **data, "count": len(data["alerts"])}, ensure_ascii=False, default=str)


@mcp.tool(
    name="query_tickets",
    description="查看最近的三岗协同工单（状态、关联告警、创建/更新时间）。",
)
async def query_tickets(limit: int = 20) -> str:
    items = TicketStore(get_settings().tickets_dir).list_recent(max(1, min(int(limit), 50)))
    if _scope.enabled:
        items = [
            item for item in items
            if _scope.allows_labels({
                "asset_id": item.get("asset_id"),
                "service": (item.get("affected_services") or [None])[0],
            })
        ]
    return json.dumps({"ok": True, "count": len(items), "tickets": items}, ensure_ascii=False, default=str)


@mcp.tool(
    name="get_ticket",
    description="按工单号读取完整工单：诊断、处置方案、审批、验证和复盘。",
)
async def get_ticket(case_id: str) -> str:
    case = TicketStore(get_settings().tickets_dir).load(case_id)
    if case is None:
        return json.dumps({"ok": False, "error": "工单不存在"}, ensure_ascii=False)
    data = case.to_dict()
    if _scope.enabled and not _scope.allows_labels({
        "asset_id": data.get("asset_id"),
        "service": (data.get("affected_services") or [None])[0],
    }):
        return _denied("get_ticket", "工单不属于当前作用域")
    return json.dumps({"ok": True, "ticket": data}, ensure_ascii=False, default=str)


@mcp.tool(
    name="list_containers",
    description="列出主机上的容器及状态、镜像、端口，用于判断服务是否在运行或反复重启。",
)
async def list_containers(include_stopped: bool = False) -> str:
    # 容器工具只能看到本机：作用域不含本机资产时直接拒绝，而不是返回空列表
    if _scope.enabled and self_asset_id() not in _scope.assets:
        return _denied("list_containers", f"不包含本机资产 {self_asset_id()}")
    return _dump(
        await _registry.call("list_containers", {"include_stopped": include_stopped})
    )


@mcp.tool(
    name="get_container_logs",
    description="获取指定容器最近日志，自动摘出疑似错误行，并截断超长内容。",
)
async def get_container_logs(name: str, tail: int = 100, since: str | None = None) -> str:
    if _scope.enabled and self_asset_id() not in _scope.assets:
        return _denied("get_container_logs", f"不包含本机资产 {self_asset_id()}")
    return _dump(
        await _registry.call("get_container_logs", {"name": name, "tail": tail, "since": since})
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true", help="以 streamable-http 方式启动")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--scope",
        default=os.environ.get(ENV_SCOPE, ""),
        help="逗号分隔的作用域，如 asset:host-vm-01,service:svc-orders；留空=全量",
    )
    args = parser.parse_args()
    set_scope(Scope.parse(args.scope))

    if args.http:
        # 注意：只绑回环，外部通过 SSH 隧道访问
        mcp.settings.host = "127.0.0.1"
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
