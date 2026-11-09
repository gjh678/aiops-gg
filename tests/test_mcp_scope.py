# -*- coding: utf-8 -*-
"""W5 补口：MCP 作用域（asset/service scope）与越权过滤。

分两层验证：
1. 纯函数层：Scope 解析与四类数据结构的过滤；
2. 进程层：真起 MCP 子进程，带 --scope 调用容器类工具，必须被拒绝而非返回数据。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tools.scope import (
    Scope,
    filter_alerts,
    filter_logs,
    filter_series,
    filter_targets,
)


class TestParse:
    def test_empty_means_disabled(self):
        assert Scope.parse("").enabled is False
        assert Scope.parse(None).enabled is False

    def test_asset_and_service_prefixes(self):
        s = Scope.parse("asset:host-vm-01, service:svc-orders;svc-carts")
        assert s.assets == frozenset({"host-vm-01"})
        # 不带前缀时按命名约定推断：svc-* 归服务，其余归资产
        assert s.services == frozenset({"svc-orders", "svc-carts"})

    def test_host_alias(self):
        assert Scope.parse("host:host-a").assets == frozenset({"host-a"})

    def test_describe(self):
        d = Scope.parse("asset:a-01").describe()
        assert d["enabled"] is True and d["assets"] == ["a-01"]


class TestFilter:
    def test_passthrough_when_disabled(self):
        data = {"targets": [{"instance": "x", "health": "up"}], "total": 1, "down": 0}
        out, dropped = filter_targets(data, Scope())
        assert dropped == 0 and out["total"] == 1

    def test_targets_filtered_by_asset(self):
        data = {
            "total": 2,
            "down": 1,
            "targets": [
                {"instance": "a", "asset_id": "host-a", "health": "up"},
                {"instance": "b", "asset_id": "host-b", "health": "down"},
            ],
        }
        out, dropped = filter_targets(data, Scope.parse("asset:host-a"))
        assert dropped == 1
        assert out["total"] == 1 and out["down"] == 0
        assert out["targets"][0]["instance"] == "a"

    def test_object_without_owner_is_dropped(self):
        # fail closed：没有 asset_id 的序列无法判定归属，一律不返回
        data = {"series_count": 2, "returned": 2, "series": [
            {"metric": {"instance": "x"}},
            {"metric": {"asset_id": "host-a"}},
        ]}
        out, dropped = filter_series(data, Scope.parse("asset:host-a"))
        assert dropped == 1 and out["returned"] == 1

    def test_alerts_by_service(self):
        data = {"count": 2, "alerts": [
            {"name": "A", "asset_id": "host-a", "service": "svc-a"},
            {"name": "B", "asset_id": "host-b", "service": "svc-b"},
        ]}
        out, dropped = filter_alerts(data, Scope.parse("service:svc-b"))
        assert dropped == 1 and out["alerts"][0]["name"] == "B"
        assert out["count"] == 1

    def test_logs_by_service(self):
        data = {"returned": 3, "logs": [
            {"labels": {"service": "svc-a"}, "line": "x"},
            {"labels": {"service": "svc-b"}, "line": "y"},
            {"labels": {}, "line": "z"},
        ]}
        out, dropped = filter_logs(data, Scope.parse("service:svc-a"))
        assert dropped == 2 and out["returned"] == 1


SERVER = str(Path(__file__).resolve().parents[1] / "mcp_servers" / "aiops_tools.py")


async def _call(tool: str, args: dict, scope: str):
    params = StdioServerParameters(
        command=sys.executable, args=[SERVER, "--scope", scope]
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool, args)
            return json.loads(result.content[0].text)


async def test_container_tool_denied_when_self_asset_out_of_scope():
    payload = await _call("list_containers", {}, "asset:host-cloud-01")
    assert payload["ok"] is False
    assert "越权" in payload["error"]


async def test_container_logs_denied_when_self_asset_out_of_scope():
    payload = await _call("get_container_logs", {"name": "ms-orders"}, "service:svc-orders")
    assert payload["ok"] is False
    assert "越权" in payload["error"]


async def test_query_logs_schema_present():
    params = StdioServerParameters(command=sys.executable, args=[SERVER])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert "query_logs" in tools
            assert "query" in tools["query_logs"].input_schema["properties"]


@pytest.mark.parametrize("scope", ["", "asset:host-vm-01"])
async def test_list_tools_stable_across_scope(scope):
    params = StdioServerParameters(command=sys.executable, args=[SERVER, "--scope", scope])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            assert {"query_metrics", "query_logs", "get_targets", "get_alerts"} <= names
