# -*- coding: utf-8 -*-
"""并发三岗任务的预算账本必须隔离。

线上事故：两个 run 同时启动，共用一个进程级 Orchestrator/LLM client，
一个 run 的 $0.1689 被算进另一个 run 的 $0.20 预算，导致后者误中止。
"""

from __future__ import annotations

from app.api import team_routes
from team.roles import READ_ONLY_TOOLS, Role
from tools.base import BaseTool, ToolResult
from tools.registry import ToolRegistry


class _StubTool(BaseTool):
    description = "测试替身"

    def __init__(self, name: str) -> None:
        self.name = name
        self.parameters = {"type": "object", "properties": {}}

    async def _run(self, **kwargs):
        return ToolResult(ok=True, data={})


class _FakeClient:
    def __init__(self) -> None:
        self.model = "fake-model"
        self.ledger = object()


class _FakeRuntime:
    def __init__(self) -> None:
        self.clients: list[_FakeClient] = []

    def key_configured(self) -> bool:
        return True

    def build_client(self) -> _FakeClient:
        client = _FakeClient()
        self.clients.append(client)
        return client


def _stub_registry() -> ToolRegistry:
    registry = ToolRegistry()
    for name in READ_ONLY_TOOLS:
        registry.register(_StubTool(name))
    return registry


def test_each_team_run_gets_its_own_llm_ledger(monkeypatch):
    runtime = _FakeRuntime()
    monkeypatch.setattr(team_routes, "get_runtime", lambda: runtime)
    monkeypatch.setattr(team_routes, "build_default_registry", _stub_registry)

    first = team_routes.get_orchestrator()
    second = team_routes.get_orchestrator()

    assert first is not second
    assert len(runtime.clients) == 2

    key = (Role.DIAGNOSIS, None)
    first_agent = first.runner.agents[key]
    second_agent = second.runner.agents[key]
    assert first_agent.llm is not second_agent.llm
    assert first_agent.llm.ledger is not second_agent.llm.ledger